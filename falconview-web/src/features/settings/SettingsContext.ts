/**
 * Shared context for staged edits across all Zero-YAML settings views.
 */
import { createContext, useContext } from "react";
import type { FrigateFullConfig, PendingPatch } from "./types";

export type SettingsContextValue = {
  config: FrigateFullConfig | undefined;
  dirtyMap: Readonly<Record<string, PendingPatch>>;
  fieldErrors: Readonly<Record<string, string>>;
  recentlySavedPaths: ReadonlySet<string>;
  activeProfile: string | null;
  getValue: <T = unknown>(path: string, fallback?: T) => T;
  getSavedValue: <T = unknown>(path: string, fallback?: T) => T;
  isDirty: (path: string) => boolean;
  stagePatch: (
    path: string,
    nextValue: unknown,
    options?: { explicitTopic?: string; explicitRequiresRestart?: boolean },
  ) => void;
  refreshConfig: () => Promise<void>;
  markImmediateSaved: (paths: readonly string[]) => void;
};

export const SettingsContext = createContext<SettingsContextValue | null>(null);

export function useSettingsContext(): SettingsContextValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) {
    throw new Error("useSettingsContext must be used inside SettingsWorkspace");
  }
  return ctx;
}
