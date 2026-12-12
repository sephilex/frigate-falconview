/** UI state: theme preference and the live probe configuration. */
import { create } from "zustand";
import {
  applyTheme,
  readAppliedTheme,
  resolveScheme,
  systemPrefersDark,
  type ResolvedScheme,
  type ThemePreference,
} from "./theme";

export type ProbeProtocol = "mse" | "webrtc";
export type ProbeSource = "live" | "mock";
export type ProbeBlurBlocks = 0 | 1 | 3;

export const PROBE_BLUR_OPTIONS: readonly ProbeBlurBlocks[] = [0, 1, 3];

export type ProbeConfig = {
  protocol: ProbeProtocol;
  source: ProbeSource;
  blurBlocks: ProbeBlurBlocks;
};

type UiState = {
  theme: ThemePreference;
  systemDark: boolean;
  resolvedScheme: ResolvedScheme;
  probe: ProbeConfig;
  setTheme: (theme: ThemePreference) => void;
  setSystemDark: (dark: boolean) => void;
  setProbe: (patch: Partial<ProbeConfig>) => void;
};

function safeLocalStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export const DEFAULT_PROBE_CONFIG: ProbeConfig = {
  protocol: "mse",
  source: "live",
  blurBlocks: 0,
};

/** Creates the store; exported for tests so each test gets a fresh one. */
export function createUiStore() {
  // The meta tag already reflects the stored value or the ?theme= override
  // applied by the pre-paint script, so it is the source of truth here.
  const initialTheme = readAppliedTheme(document);
  const initialDark = systemPrefersDark(window);

  return create<UiState>()((set, get) => ({
    theme: initialTheme,
    systemDark: initialDark,
    resolvedScheme: resolveScheme(initialTheme, initialDark),
    probe: { ...DEFAULT_PROBE_CONFIG },
    setTheme: (theme) => {
      applyTheme(theme, document, safeLocalStorage());
      set({ theme, resolvedScheme: resolveScheme(theme, get().systemDark) });
    },
    setSystemDark: (dark) => {
      set({
        systemDark: dark,
        resolvedScheme: resolveScheme(get().theme, dark),
      });
    },
    setProbe: (patch) => set({ probe: { ...get().probe, ...patch } }),
  }));
}

export const useUiStore = createUiStore();
