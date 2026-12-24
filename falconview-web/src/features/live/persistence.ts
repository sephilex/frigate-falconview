/**
 * Local storage persistence for camera order, saved wall presets, stream prefs,
 * and shareable URL query encoding/decoding.
 */
import { isTranscodeQualityId } from "@/api/transcode";
import { isWallLayout } from "./packing";
import { isLiveProtocolSetting } from "./liveProtocol";
import type {
  TileStreamPreference,
  WallLayout,
  WallMode,
  WallPreset,
} from "./types";

export const LIVE_ORDER_STORAGE_KEY = "fv-live-order";
export const LIVE_PRESETS_STORAGE_KEY = "fv-live-presets";
export const LIVE_STREAM_PREFS_STORAGE_KEY = "fv-live-stream-prefs";

export function safeLocalStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readStoredOrder(storage: Storage | null): string[] {
  try {
    const raw = storage?.getItem(LIVE_ORDER_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === "string");
  } catch {
    return [];
  }
}

export function writeStoredOrder(
  storage: Storage | null,
  order: readonly string[],
): void {
  try {
    storage?.setItem(LIVE_ORDER_STORAGE_KEY, JSON.stringify([...order]));
  } catch {
    // keep in memory when storage is unavailable
  }
}

export function readStoredPresets(storage: Storage | null): WallPreset[] {
  try {
    const raw = storage?.getItem(LIVE_PRESETS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is WallPreset =>
        Boolean(item) &&
        typeof item === "object" &&
        typeof item.id === "string" &&
        typeof item.name === "string" &&
        typeof item.group === "string" &&
        isWallLayout(item.layout) &&
        Array.isArray(item.big),
    );
  } catch {
    return [];
  }
}

export function writeStoredPresets(
  storage: Storage | null,
  presets: readonly WallPreset[],
): void {
  try {
    storage?.setItem(LIVE_PRESETS_STORAGE_KEY, JSON.stringify([...presets]));
  } catch {
    // keep in memory when storage is unavailable
  }
}

export function readStreamPrefs(
  storage: Storage | null,
): Record<string, TileStreamPreference> {
  try {
    const raw = storage?.getItem(LIVE_STREAM_PREFS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const out: Record<string, TileStreamPreference> = {};
    for (const [cam, pref] of Object.entries(
      parsed as Record<string, unknown>,
    )) {
      if (!pref || typeof pref !== "object") continue;
      const p = pref as Record<string, unknown>;
      const protocol = isLiveProtocolSetting(p.protocol) ? p.protocol : "auto";
      const quality =
        p.quality === "main" ||
        p.quality === "sub" ||
        p.quality === "auto" ||
        isTranscodeQualityId(p.quality)
          ? p.quality
          : "auto";
      out[cam] = { protocol, quality };
    }
    return out;
  } catch {
    return {};
  }
}

export function writeStreamPrefs(
  storage: Storage | null,
  prefs: Record<string, TileStreamPreference>,
): void {
  try {
    storage?.setItem(LIVE_STREAM_PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // ignore storage failures
  }
}

export type ParsedWallSearchState = {
  group?: string;
  layout?: WallLayout;
  big?: string[];
  mode?: WallMode;
  t?: number;
  anchor?: string;
  play?: boolean;
  motionSearch?: boolean;
};

/**
 * Parses shareable URL query state (`group`, `layout`, `big`, `mode`, `t`,
 * `anchor`, `play`, `ms`), dropping unauthorized camera references.
 */
export function parseWallSearchParams(
  params: URLSearchParams,
  options: {
    allowedCameras: readonly string[];
    availableGroups: readonly string[];
  },
): ParsedWallSearchState {
  const allowedSet = new Set(options.allowedCameras);
  const groupSet = new Set(options.availableGroups);
  const state: ParsedWallSearchState = {};

  const group = params.get("group");
  if (group && groupSet.has(group)) {
    state.group = group;
  }

  const layout = params.get("layout");
  if (layout && isWallLayout(layout)) {
    state.layout = layout;
  }

  if (params.has("big")) {
    const rawBig = params.get("big") ?? "";
    state.big = rawBig
      .split(",")
      .map((s) => s.trim())
      .filter((cam) => cam.length > 0 && allowedSet.has(cam));
  }

  const tRaw = params.get("t");
  if (tRaw !== null && tRaw !== "") {
    const parsedT = Number(tRaw);
    if (Number.isFinite(parsedT) && parsedT > 0) {
      state.t = parsedT;
      state.mode = "rec";
    }
  }

  const mode = params.get("mode");
  if (mode === "live" || mode === "rec") {
    state.mode = state.t !== undefined ? "rec" : mode;
  }

  const anchor = params.get("anchor");
  if (anchor && allowedSet.has(anchor)) {
    state.anchor = anchor;
  }

  if (params.get("play") === "1") {
    state.play = true;
  }

  if (params.get("ms") === "1") {
    state.motionSearch = true;
  }

  return state;
}

export type WallShareInput = {
  group: string;
  layout: WallLayout;
  big: ReadonlySet<string>;
  mode: WallMode;
  t: number | null;
  anchor: string | null;
};

/** Builds query parameters for a shareable wall link. */
export function buildWallSearchParams(input: WallShareInput): URLSearchParams {
  const params = new URLSearchParams();
  params.set("group", input.group);
  params.set("layout", input.layout);
  if (input.big.size > 0) {
    params.set("big", [...input.big].join(","));
  }
  params.set("mode", input.mode);
  if (input.mode === "rec" && input.t !== null && Number.isFinite(input.t)) {
    params.set("t", String(Math.floor(input.t)));
    if (input.anchor) {
      params.set("anchor", input.anchor);
    }
  }
  return params;
}
