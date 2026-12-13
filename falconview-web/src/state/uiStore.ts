/** UI state: theme, sidebar width and the live probe configuration. */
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

/** Sidebar preference; 1024 to 1199px always shows the icon rail. */
export const NAV_COLLAPSED_STORAGE_KEY = "fv-nav-collapsed";
export const REDUCED_VIDEO_BLUR_STORAGE_KEY = "fv-reduced-video-blur";

export function readNavCollapsed(storage: Storage | null): boolean {
  try {
    return storage?.getItem(NAV_COLLAPSED_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function writeNavCollapsed(storage: Storage | null, collapsed: boolean) {
  try {
    if (collapsed) storage?.setItem(NAV_COLLAPSED_STORAGE_KEY, "1");
    else storage?.removeItem(NAV_COLLAPSED_STORAGE_KEY);
  } catch {
    // blocked storage keeps the choice for this page view only
  }
}

export function readReducedVideoBlur(storage: Storage | null): boolean {
  try {
    return storage?.getItem(REDUCED_VIDEO_BLUR_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function writeReducedVideoBlur(storage: Storage | null, reduced: boolean) {
  try {
    if (reduced) storage?.setItem(REDUCED_VIDEO_BLUR_STORAGE_KEY, "1");
    else storage?.removeItem(REDUCED_VIDEO_BLUR_STORAGE_KEY);
  } catch {
    // blocked storage keeps the choice for this page view only
  }
}

type UiState = {
  theme: ThemePreference;
  systemDark: boolean;
  resolvedScheme: ResolvedScheme;
  probe: ProbeConfig;
  navCollapsed: boolean;
  reducedVideoBlur: boolean;
  setTheme: (theme: ThemePreference) => void;
  setNavCollapsed: (collapsed: boolean) => void;
  setReducedVideoBlur: (reduced: boolean) => void;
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
    navCollapsed: readNavCollapsed(safeLocalStorage()),
    reducedVideoBlur: readReducedVideoBlur(safeLocalStorage()),
    setNavCollapsed: (collapsed) => {
      writeNavCollapsed(safeLocalStorage(), collapsed);
      set({ navCollapsed: collapsed });
    },
    setReducedVideoBlur: (reduced) => {
      writeReducedVideoBlur(safeLocalStorage(), reduced);
      set({ reducedVideoBlur: reduced });
    },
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
