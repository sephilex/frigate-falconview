import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  applyTheme,
  readAppliedTheme,
  readStoredTheme,
  resolveScheme,
  THEME_STORAGE_KEY,
  watchSystemScheme,
} from "./theme";
import { createUiStore } from "./uiStore";

function setMeta(content: string) {
  let meta = document.querySelector<HTMLMetaElement>(
    'meta[name="color-scheme"]',
  );
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "color-scheme";
    document.head.appendChild(meta);
  }
  meta.content = content;
  return meta;
}

function fakeMatchMedia(initialDark: boolean) {
  const listeners = new Set<(e: MediaQueryListEvent) => void>();
  const query = {
    matches: initialDark,
    addEventListener: (_: string, l: (e: MediaQueryListEvent) => void) =>
      listeners.add(l),
    removeEventListener: (_: string, l: (e: MediaQueryListEvent) => void) =>
      listeners.delete(l),
  };
  return {
    matchMedia: vi.fn(() => query as unknown as MediaQueryList),
    fire: (dark: boolean) => {
      query.matches = dark;
      listeners.forEach((l) => l({ matches: dark } as MediaQueryListEvent));
    },
    listeners,
  };
}

describe("theme preference", () => {
  beforeEach(() => {
    localStorage.clear();
    setMeta("light dark");
  });

  it("does not persist anything for the first visit", () => {
    expect(readStoredTheme(localStorage)).toBe("system");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });

  it("persists a manual choice and writes it to the meta tag", () => {
    applyTheme("dark", document, localStorage);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(readAppliedTheme(document)).toBe("dark");

    applyTheme("light", document, localStorage);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
    expect(
      document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')!
        .content,
    ).toBe("light");
  });

  it("removes the stored value when returning to system", () => {
    applyTheme("dark", document, localStorage);
    applyTheme("system", document, localStorage);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    expect(readAppliedTheme(document)).toBe("system");
    expect(
      document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]')!
        .content,
    ).toBe("light dark");
  });

  it("treats unknown stored values as system", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "sepia");
    expect(readStoredTheme(localStorage)).toBe("system");
  });

  it("still updates the meta tag when storage throws", () => {
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    } as unknown as Storage;
    applyTheme("dark", document, broken);
    expect(readAppliedTheme(document)).toBe("dark");
    expect(readStoredTheme(broken)).toBe("system");
  });

  it("resolves system against the OS preference", () => {
    expect(resolveScheme("system", true)).toBe("dark");
    expect(resolveScheme("system", false)).toBe("light");
    expect(resolveScheme("light", true)).toBe("light");
    expect(resolveScheme("dark", false)).toBe("dark");
  });

  it("follows prefers-color-scheme change events", () => {
    const fake = fakeMatchMedia(false);
    const win = { matchMedia: fake.matchMedia } as unknown as Window;
    const seen: boolean[] = [];
    const stop = watchSystemScheme(win, (dark) => seen.push(dark));
    fake.fire(true);
    fake.fire(false);
    stop();
    fake.fire(true);
    expect(seen).toEqual([true, false]);
    expect(fake.listeners.size).toBe(0);
  });
});

describe("ui store theme states", () => {
  const originalMatchMedia = window.matchMedia;

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
    localStorage.clear();
  });

  it("cycles system, light and dark and tracks the resolved scheme", () => {
    const fake = fakeMatchMedia(true);
    window.matchMedia = fake.matchMedia;
    setMeta("light dark");
    const store = createUiStore();

    expect(store.getState().theme).toBe("system");
    expect(store.getState().resolvedScheme).toBe("dark");

    store.getState().setTheme("light");
    expect(store.getState().resolvedScheme).toBe("light");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");

    store.getState().setTheme("dark");
    expect(store.getState().resolvedScheme).toBe("dark");

    store.getState().setTheme("system");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    store.getState().setSystemDark(false);
    expect(store.getState().resolvedScheme).toBe("light");
  });

  it("starts from the theme the pre-paint script applied", () => {
    setMeta("dark");
    const store = createUiStore();
    expect(store.getState().theme).toBe("dark");
    expect(store.getState().resolvedScheme).toBe("dark");
  });

  it("merges probe configuration patches", () => {
    const store = createUiStore();
    store.getState().setProbe({ blurBlocks: 3 });
    store.getState().setProbe({ protocol: "webrtc" });
    expect(store.getState().probe).toEqual({
      protocol: "webrtc",
      source: "live",
      blurBlocks: 3,
    });
  });
});
