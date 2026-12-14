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
import { commitConfigBatches, getConfigPath, valuesEqual } from "./configOps";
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
      if (Object.prototype.hasOwnProperty.call(dirtyMap, path)) {
        const nextVal = dirtyMap[path].nextValue;
        return (nextVal !== undefined ? nextVal : fallback) as T;
      }
      return getSavedValue(path, fallback);
    },
    [dirtyMap, getSavedValue],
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
        if (valuesEqual(previousValue, nextValue)) {
          if (!Object.prototype.hasOwnProperty.call(prev, path)) return prev;
          const copy = { ...prev };
          delete copy[path];
          return copy;
        }
        return {
          ...prev,
          [path]: {
            path,
            previousValue,
            nextValue,
            explicitTopic: options?.explicitTopic,
            explicitRequiresRestart: options?.explicitRequiresRestart,
          },
        };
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

  const handleSave = async () => {
    if (saving || patches.length === 0) return;
    setSaving(true);
    setLockContention503(false);
    setFieldErrors({});

    const result = await commitConfigBatches(patches);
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

    if (result.anyRestartRequired) {
      toast.info(t("saveBar.savedRestart"), {
        action: result.undoPatches.length
          ? {
              label: t("saveBar.undo"),
              onClick: () => {
                void commitConfigBatches(result.undoPatches).then(async () => {
                  await refreshConfig();
                  toast.info(t("saveBar.undone"));
                });
              },
            }
          : undefined,
      });
    } else {
      markImmediateSaved(result.succeededPaths);
      toast.success(t("saveBar.savedImmediate"), {
        action: result.undoPatches.length
          ? {
              label: t("saveBar.undo"),
              onClick: () => {
                void commitConfigBatches(result.undoPatches).then(async () => {
                  await refreshConfig();
                  toast.info(t("saveBar.undone"));
                });
              },
            }
          : undefined,
      });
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
