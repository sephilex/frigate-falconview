/**
 * Settings Workspace (/settings/*): coordinates draft patches, 3-tier
 * batching via PUT /api/config/set, 4-second green immediate feedback,
 * Undo toast, restart-state revalidation, and 9 task-grouped sections.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { mutate } from "swr";
import { CONFIG_KEY } from "@/auth/AuthProvider";
import { useAuth } from "@/auth/useAuth";
import { useToast } from "@/components/toastContext";
import {
  RESTART_STATE_KEY,
  TELEMETRY_KEY,
  useActiveProfile,
} from "@/shell/adminData";
import { AdvancedSection } from "./AdvancedSection";
import { AiSection } from "./AiSection";
import { CamerasSection } from "./CamerasSection";
import { CanvasSection } from "./CanvasSection";
import {
  commitConfigBatches,
  getConfigPath,
  setNestedValue,
  valuesEqual,
} from "./configOps";
import { NetworkSection } from "./NetworkSection";
import { ProfilesSection } from "./ProfilesSection";
import { RecordSection } from "./RecordSection";
import { SaveBar } from "./SaveBar";
import { SettingsContext } from "./SettingsContext";
import type { FrigateFullConfig, PendingPatch, SettingsSection } from "./types";
import { UsersSection } from "./UsersSection";
import { YamlSection } from "./YamlSection";
import styles from "./Settings.module.css";

const WIDE_SECTIONS: ReadonlySet<SettingsSection> = new Set([
  "cameras",
  "canvas",
  "users",
  "network",
  "yaml",
]);

function isPlainRecord(val: unknown): val is Record<string, unknown> {
  return Boolean(val) && typeof val === "object" && !Array.isArray(val);
}

function clonePlainObject(val: unknown): Record<string, unknown> {
  if (!isPlainRecord(val)) return {};
  return structuredClone(val);
}

function deleteNestedValue(
  target: Record<string, unknown>,
  relPath: string,
): void {
  const parts = relPath.split(".");
  let cursor: Record<string, unknown> = target;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const child = cursor[parts[i]];
    if (!isPlainRecord(child)) return;
    cursor = child;
  }
  delete cursor[parts[parts.length - 1]];
}

export function SettingsWorkspace({ section }: { section: SettingsSection }) {
  const { t } = useTranslation(["fv/settings"]);
  const { config: shellConfig, cameraLabel } = useAuth();
  const { data: activeProfile } = useActiveProfile();
  const toast = useToast();

  const fullConfig = shellConfig as FrigateFullConfig | undefined;

  const [dirtyMap, setDirtyMap] = useState<Record<string, PendingPatch>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [lockContention503, setLockContention503] = useState(false);
  const [recentlySavedPaths, setRecentlySavedPaths] = useState<Set<string>>(
    () => new Set(),
  );
  const savedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (savedTimerRef.current !== null) {
        window.clearTimeout(savedTimerRef.current);
      }
    };
  }, []);

  const markImmediateSaved = useCallback((paths: readonly string[]) => {
    if (paths.length === 0) return;
    if (savedTimerRef.current !== null) {
      window.clearTimeout(savedTimerRef.current);
    }
    setRecentlySavedPaths(new Set(paths));
    savedTimerRef.current = window.setTimeout(() => {
      setRecentlySavedPaths(new Set());
      savedTimerRef.current = null;
    }, 4000);
  }, []);

  const refreshConfig = useCallback(async () => {
    await Promise.all([
      mutate(CONFIG_KEY),
      mutate(RESTART_STATE_KEY),
      mutate(TELEMETRY_KEY),
    ]);
  }, []);

  const getSavedValue = useCallback(
    <T = unknown,>(path: string, fallback?: T): T => {
      const val = getConfigPath(fullConfig, path);
      return (val !== undefined ? val : fallback) as T;
    },
    [fullConfig],
  );

  const getValue = useCallback(
    <T = unknown,>(path: string, fallback?: T): T => {
      const hasDirect = Object.prototype.hasOwnProperty.call(dirtyMap, path);
      const baseRaw = hasDirect
        ? dirtyMap[path].nextValue
        : getSavedValue(path, undefined);

      const childPrefix = `${path}.`;
      const descendants = Object.keys(dirtyMap)
        .filter((k) => k.startsWith(childPrefix))
        .sort((a, b) => a.split(".").length - b.split(".").length);

      if (descendants.length === 0) {
        return (baseRaw !== undefined ? baseRaw : fallback) as T;
      }

      if (baseRaw === null) {
        return fallback as T;
      }

      const cloned = clonePlainObject(baseRaw);
      for (const fullKey of descendants) {
        const rel = fullKey.slice(childPrefix.length);
        const childNext = dirtyMap[fullKey].nextValue;
        if (childNext === null) {
          deleteNestedValue(cloned, rel);
        } else {
          setNestedValue(
            cloned,
            rel,
            childNext === undefined
              ? getConfigPath(fullConfig, fullKey)
              : childNext,
          );
        }
      }
      return cloned as T;
    },
    [dirtyMap, fullConfig, getSavedValue],
  );

  const isDirty = useCallback(
    (path: string) => Object.prototype.hasOwnProperty.call(dirtyMap, path),
    [dirtyMap],
  );

  const stagePatch = useCallback(
    (
      path: string,
      nextValue: unknown,
      options?: { explicitTopic?: string; explicitRequiresRestart?: boolean },
    ) => {
      const previousValue = getConfigPath(fullConfig, path);
      setLockContention503(false);
      setDirtyMap((prev) => {
        const copy = { ...prev };
        const childPrefix = `${path}.`;

        // If deleting an item that is null-marked, discard stale child patches too
        if (nextValue === null) {
          for (const key of Object.keys(copy)) {
            if (key.startsWith(childPrefix)) {
              delete copy[key];
            }
          }
        }

        // Deleting a brand-new item that does not exist in saved config reverts it locally
        if (nextValue === null && previousValue === undefined) {
          delete copy[path];
          return copy;
        }

        // If a dirty ancestor object (e.g. a newly added mask) owns this field, fold inside it
        const parts = path.split(".");
        for (let i = parts.length - 1; i >= 1; i -= 1) {
          const ancestorPath = parts.slice(0, i).join(".");
          const ancestorPatch = copy[ancestorPath];
          if (ancestorPatch && isPlainRecord(ancestorPatch.nextValue)) {
            const rel = parts.slice(i).join(".");
            const updatedObj = clonePlainObject(ancestorPatch.nextValue);
            if (nextValue === null) {
              deleteNestedValue(updatedObj, rel);
            } else {
              setNestedValue(updatedObj, rel, nextValue);
            }
            if (valuesEqual(ancestorPatch.previousValue, updatedObj)) {
              delete copy[ancestorPath];
            } else {
              copy[ancestorPath] = { ...ancestorPatch, nextValue: updatedObj };
            }
            return copy;
          }
        }

        if (valuesEqual(previousValue, nextValue)) {
          delete copy[path];
          return copy;
        }

        copy[path] = {
          path,
          previousValue,
          nextValue,
          explicitTopic: options?.explicitTopic,
          explicitRequiresRestart: options?.explicitRequiresRestart,
        };
        return copy;
      });
    },
    [fullConfig],
  );

  const patches = useMemo(() => Object.values(dirtyMap), [dirtyMap]);

  const handleDiscard = () => {
    setDirtyMap({});
    setFieldErrors({});
    setLockContention503(false);
  };

  const handleUndo = async (
    undoPatches: readonly PendingPatch[],
    skippedSecrets: number,
  ) => {
    if (undoPatches.length === 0) {
      if (skippedSecrets > 0) {
        toast.info(t("saveBar.undoSkippedSecrets"));
      }
      return;
    }

    const undoResult = await commitConfigBatches(
      undoPatches,
      t("saveBar.requestFailed"),
    );
    if (undoResult.succeededPaths.length > 0) {
      await refreshConfig();
    }

    const failedUndoCount = Object.keys(undoResult.failedErrors).length;
    if (undoResult.lockContention503) {
      toast.error(t("saveBar.lockContention"));
    } else if (failedUndoCount > 0) {
      toast.error(t("saveBar.undoFailed", { failed: failedUndoCount }));
    } else if (skippedSecrets > 0) {
      toast.info(t("saveBar.undonePartialSecrets"));
    } else {
      toast.info(t("saveBar.undone"));
    }
  };

  const handleSave = async () => {
    if (saving || patches.length === 0) return;
    setSaving(true);
    setLockContention503(false);
    setFieldErrors({});

    const result = await commitConfigBatches(
      patches,
      t("saveBar.requestFailed"),
    );
    setSaving(false);

    if (result.lockContention503) {
      setLockContention503(true);
      setFieldErrors(result.failedErrors);
      toast.error(t("saveBar.lockContention"));
      return;
    }

    const failedCount = Object.keys(result.failedErrors).length;
    if (result.succeededPaths.length > 0) {
      setDirtyMap((prev) => {
        const next = { ...prev };
        for (const p of result.succeededPaths) {
          delete next[p];
        }
        return next;
      });
      await refreshConfig();
    }

    if (failedCount > 0) {
      setFieldErrors(result.failedErrors);
      toast.error(
        t("saveBar.partialFailure", {
          ok: result.succeededPaths.length,
          failed: failedCount,
        }),
      );
      return;
    }

    const undoAction =
      result.undoPatches.length > 0
        ? {
            label: t("saveBar.undo"),
            onClick: () => {
              void handleUndo(
                result.undoPatches,
                result.skippedCredentialUndoCount,
              );
            },
          }
        : undefined;

    if (result.anyRestartRequired) {
      toast.info(t("saveBar.savedRestart"), { action: undoAction });
    } else {
      markImmediateSaved(result.succeededPaths);
      toast.success(t("saveBar.savedImmediate"), { action: undoAction });
    }
  };

  const contextValue = useMemo(
    () => ({
      config: fullConfig,
      dirtyMap,
      fieldErrors,
      recentlySavedPaths,
      activeProfile: activeProfile?.active_profile ?? null,
      getValue,
      getSavedValue,
      isDirty,
      stagePatch,
      refreshConfig,
      markImmediateSaved,
    }),
    [
      fullConfig,
      dirtyMap,
      fieldErrors,
      recentlySavedPaths,
      activeProfile,
      getValue,
      getSavedValue,
      isDirty,
      stagePatch,
      refreshConfig,
      markImmediateSaved,
    ],
  );

  const isWide = WIDE_SECTIONS.has(section);

  return (
    <SettingsContext.Provider value={contextValue}>
      <div
        className={`${styles.page} ${isWide ? styles.widePage : ""}`}
        data-section={`settings/${section}`}
      >
        {section === "cameras" ? <CamerasSection /> : null}
        {section === "canvas" ? <CanvasSection /> : null}
        {section === "record" ? <RecordSection /> : null}
        {section === "ai" ? <AiSection /> : null}
        {section === "profiles" ? <ProfilesSection /> : null}
        {section === "users" ? <UsersSection /> : null}
        {section === "network" ? <NetworkSection /> : null}
        {section === "advanced" ? <AdvancedSection /> : null}
        {section === "yaml" ? <YamlSection /> : null}

        {section !== "yaml" ? (
          <SaveBar
            patches={patches}
            saving={saving}
            lockContention503={lockContention503}
            cameraLabel={cameraLabel}
            onDiscard={handleDiscard}
            onSave={handleSave}
          />
        ) : null}
      </div>
    </SettingsContext.Provider>
  );
}
