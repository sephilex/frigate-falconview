/**
 * Config path accessors, redacted credential sentinel protection, batching
 * for PUT /api/config/set (including 503 lock contention and partial failure
 * handling), inheritance resolution, and normalized canvas polygon parsing.
 */
import { apiClient } from "@/api/client";
import { httpStatus } from "@/api/errors";
import { classifyEffect, resolveUpdateTopic } from "./effectMeta";
import type { CanvasPoint, PendingPatch, SaveBatchResult } from "./types";

export const REDACTED_CREDENTIAL_SENTINEL = "********";

/** Returns true when a camera stream path contains backend-masked credentials. */
export function hasMaskedStreamCredentials(path: string | undefined): boolean {
  if (!path) return false;
  return path.includes("://*:*@") || path.includes("user=*&password=*");
}

/** Reads a value at a dot-delimited config path safely. */
export function getConfigPath(obj: unknown, path: string): unknown {
  if (!obj || typeof obj !== "object") return undefined;
  const parts = path.split(".");
  let cursor: unknown = obj;
  for (const part of parts) {
    if (cursor === null || typeof cursor !== "object") return undefined;
    cursor = (cursor as Record<string, unknown>)[part];
  }
  return cursor;
}

/** Writes a value into a nested config_data object at a dotted path. */
export function setNestedValue(
  target: Record<string, unknown>,
  path: string,
  value: unknown,
): void {
  const parts = path.split(".");
  let cursor: Record<string, unknown> = target;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const part = parts[i];
    const existing = cursor[part];
    if (!existing || typeof existing !== "object" || Array.isArray(existing)) {
      cursor[part] = {};
    }
    cursor = cursor[part] as Record<string, unknown>;
  }
  const leaf = parts[parts.length - 1];
  cursor[leaf] = value;
}

export function valuesEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  return JSON.stringify(a) === JSON.stringify(b);
}

/**
 * Strips patches whose next value is still the backend's redacted sentinel
 * or unchanged from the initial value.
 */
export function filterEffectivePatches(
  patches: readonly PendingPatch[],
): PendingPatch[] {
  return patches.filter((patch) => {
    if (patch.nextValue === REDACTED_CREDENTIAL_SENTINEL) return false;
    if (valuesEqual(patch.previousValue, patch.nextValue)) return false;
    return true;
  });
}

export type ConfigSetBatch = {
  key: string;
  paths: string[];
  config_data: Record<string, unknown>;
  requires_restart: 0 | 1;
  update_topic?: string;
  patches: PendingPatch[];
};

/**
 * Groups staged patches by `(requires_restart, update_topic)` so each PUT
 * /api/config/set call publishes exact hot-reload / reconnect / restart flags.
 */
export function buildConfigSetBatches(
  patches: readonly PendingPatch[],
): ConfigSetBatch[] {
  const effective = filterEffectivePatches(patches);
  const groups = new Map<string, ConfigSetBatch>();

  for (const patch of effective) {
    const tier =
      patch.explicitRequiresRestart === true
        ? "restart"
        : patch.explicitRequiresRestart === false
          ? "immediate"
          : classifyEffect(patch.path);
    const requiresRestart: 0 | 1 = tier === "restart" ? 1 : 0;
    const topic =
      requiresRestart === 1
        ? undefined
        : resolveUpdateTopic(patch.path, patch.explicitTopic);
    const groupKey = `${requiresRestart}::${topic ?? "restart"}`;

    let batch = groups.get(groupKey);
    if (!batch) {
      batch = {
        key: groupKey,
        paths: [],
        config_data: {},
        requires_restart: requiresRestart,
        ...(topic ? { update_topic: topic } : {}),
        patches: [],
      };
      groups.set(groupKey, batch);
    }

    batch.paths.push(patch.path);
    batch.patches.push(patch);
    setNestedValue(
      batch.config_data,
      patch.path,
      patch.nextValue === undefined ? null : patch.nextValue,
    );
  }

  return Array.from(groups.values());
}

function extractApiErrorMessage(err: unknown, fallbackError: string): string {
  if (
    err &&
    typeof err === "object" &&
    "response" in err &&
    (err as { response?: { data?: { message?: string } } }).response?.data
      ?.message
  ) {
    return String(
      (err as { response: { data: { message: string } } }).response.data
        .message,
    );
  }
  if (err instanceof Error && err.message) return err.message;
  return fallbackError;
}

/** Commits all staged patches sequentially so lock contention is clean. */
export async function commitConfigBatches(
  patches: readonly PendingPatch[],
  fallbackError = "",
): Promise<SaveBatchResult> {
  const batches = buildConfigSetBatches(patches);
  const succeededPaths: string[] = [];
  const failedErrors: Record<string, string> = {};
  const undoPatches: PendingPatch[] = [];
  let lockContention503 = false;
  let anyRestartRequired = false;
  let skippedCredentialUndoCount = 0;

  for (const batch of batches) {
    try {
      await apiClient.put("config/set", {
        config_data: batch.config_data,
        requires_restart: batch.requires_restart,
        ...(batch.update_topic ? { update_topic: batch.update_topic } : {}),
      });
      if (batch.requires_restart === 1) anyRestartRequired = true;
      for (const patch of batch.patches) {
        succeededPaths.push(patch.path);
        if (patch.previousValue === REDACTED_CREDENTIAL_SENTINEL) {
          skippedCredentialUndoCount += 1;
          continue;
        }
        undoPatches.push({
          path: patch.path,
          previousValue: patch.nextValue,
          nextValue: patch.previousValue,
          explicitTopic: patch.explicitTopic,
          explicitRequiresRestart: patch.explicitRequiresRestart,
        });
      }
    } catch (err) {
      const msg = extractApiErrorMessage(err, fallbackError);
      if (httpStatus(err) === 503) {
        lockContention503 = true;
        for (const p of batch.paths) {
          failedErrors[p] = msg;
        }
        break;
      }
      for (const p of batch.paths) {
        failedErrors[p] = msg;
      }
    }
  }

  return {
    succeededPaths,
    failedErrors,
    lockContention503,
    anyRestartRequired,
    undoPatches,
    skippedCredentialUndoCount,
  };
}

/** Determines whether a camera field inherits global or overrides it. */
export function resolveInheritance(
  cameraValue: unknown,
  globalValue: unknown,
  profileValue?: unknown,
): "profile" | "overridden" | "inherited" {
  if (profileValue !== undefined) return "profile";
  if (cameraValue === undefined) return "inherited";
  if (!valuesEqual(cameraValue, globalValue)) return "overridden";
  return "inherited";
}

/** Parses "0.1,0.2,0.8,0.2,0.8,0.9" normalized coordinates into points. */
export function parseCoordinateString(
  coords: string | undefined,
): CanvasPoint[] {
  if (!coords) return [];
  const nums = coords
    .split(",")
    .map((part) => parseFloat(part.trim()))
    .filter((n) => Number.isFinite(n));
  const points: CanvasPoint[] = [];
  for (let i = 0; i + 1 < nums.length; i += 2) {
    const x = Math.min(1, Math.max(0, Number(nums[i].toFixed(3))));
    const y = Math.min(1, Math.max(0, Number(nums[i + 1].toFixed(3))));
    points.push([x, y]);
  }
  return points;
}

/** Formats canvas points back into Frigate's normalized comma string. */
export function formatCoordinateString(points: readonly CanvasPoint[]): string {
  return points
    .map(
      ([x, y]) =>
        `${Math.min(1, Math.max(0, x)).toFixed(3)},${Math.min(1, Math.max(0, y)).toFixed(3)}`,
    )
    .join(",");
}

export function formatReadableValue(value: unknown): string {
  if (value === undefined || value === null || value === "") return "-";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) return value.join(", ") || "-";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
