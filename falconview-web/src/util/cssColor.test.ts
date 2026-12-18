import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearCssColorCache,
  onCssColorEnvironmentChange,
  resolveCssColor,
  resolveCssFont,
} from "./cssColor";

afterEach(() => {
  clearCssColorCache();
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("resolveCssColor", () => {
  it("resolves a computed color from the hidden DOM probe", () => {
    const spy = vi.spyOn(window, "getComputedStyle").mockImplementation(
      () =>
        ({
          color: "rgb(29, 100, 216)",
        }) as CSSStyleDeclaration,
    );

    const color = resolveCssColor("--accent", "#000000", null, "light");
    expect(color).toBe("rgb(29, 100, 216)");
    expect(spy).toHaveBeenCalledTimes(1);

    const probe = document.body.querySelector('span[aria-hidden="true"]');
    expect(probe).not.toBeNull();
  });

  it("falls back when getComputedStyle returns unresolved light-dark() or var()", () => {
    vi.spyOn(window, "getComputedStyle").mockImplementationOnce(
      () =>
        ({
          color: "light-dark(#1d64d8, #5e9beb)",
        }) as CSSStyleDeclaration,
    );
    expect(resolveCssColor("--accent", "#1d64d8", null, "light")).toBe(
      "#1d64d8",
    );

    clearCssColorCache();
    vi.spyOn(window, "getComputedStyle").mockImplementationOnce(
      () =>
        ({
          color: "var(--accent)",
        }) as CSSStyleDeclaration,
    );
    expect(resolveCssColor("--accent", "#1d64d8", null, "light")).toBe(
      "#1d64d8",
    );
  });

  it("caches per scheme key and clears on clearCssColorCache()", () => {
    const spy = vi
      .spyOn(window, "getComputedStyle")
      .mockImplementationOnce(
        () => ({ color: "rgb(29, 100, 216)" }) as CSSStyleDeclaration,
      )
      .mockImplementationOnce(
        () => ({ color: "rgb(94, 155, 235)" }) as CSSStyleDeclaration,
      )
      .mockImplementationOnce(
        () => ({ color: "rgb(10, 20, 30)" }) as CSSStyleDeclaration,
      );

    expect(resolveCssColor("--accent", "#1d64d8", null, "light")).toBe(
      "rgb(29, 100, 216)",
    );
    // Cached hit for "light"
    expect(resolveCssColor("--accent", "#1d64d8", null, "light")).toBe(
      "rgb(29, 100, 216)",
    );
    expect(spy).toHaveBeenCalledTimes(1);

    // Different scheme key recomputes
    expect(resolveCssColor("--accent", "#5e9beb", null, "dark")).toBe(
      "rgb(94, 155, 235)",
    );
    expect(spy).toHaveBeenCalledTimes(2);

    // Clearing cache forces recompute
    clearCssColorCache();
    expect(resolveCssColor("--accent", "#1d64d8", null, "light")).toBe(
      "rgb(10, 20, 30)",
    );
    expect(spy).toHaveBeenCalledTimes(3);
  });
});

describe("resolveCssColor environment", () => {
  function mockComputedColors(...colors: string[]) {
    const spy = vi.spyOn(window, "getComputedStyle");
    for (const color of colors) {
      spy.mockImplementationOnce(() => ({ color }) as CSSStyleDeclaration);
    }
    return spy;
  }

  function mockMedia(initial: Record<string, boolean>) {
    const state = { ...initial };
    const listeners = new Map<string, Set<() => void>>();
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          get matches() {
            return state[query] ?? false;
          },
          media: query,
          addEventListener: (_: string, cb: () => void) => {
            if (!listeners.has(query)) listeners.set(query, new Set());
            listeners.get(query)?.add(cb);
          },
          removeEventListener: (_: string, cb: () => void) => {
            listeners.get(query)?.delete(cb);
          },
        }) as unknown as MediaQueryList,
    );
    return {
      set(query: string, matches: boolean) {
        state[query] = matches;
        for (const cb of listeners.get(query) ?? []) cb();
      },
      listenerCount: (query: string) => listeners.get(query)?.size ?? 0,
    };
  }

  it("does not cache the fallback while document.body is missing", () => {
    const body = document.body;
    body.remove();
    try {
      expect(resolveCssColor("--accent", "#123456", null, "light")).toBe(
        "#123456",
      );
    } finally {
      document.documentElement.appendChild(body);
    }

    mockComputedColors("rgb(1, 2, 3)");
    expect(resolveCssColor("--accent", "#123456", null, "light")).toBe(
      "rgb(1, 2, 3)",
    );
  });

  it("probes inside the scope element, or a canvas's parent", () => {
    const scope = document.createElement("div");
    const canvas = document.createElement("canvas");
    scope.appendChild(canvas);
    document.body.appendChild(scope);
    mockComputedColors("rgb(4, 5, 6)", "rgb(7, 8, 9)");

    expect(resolveCssColor("--accent", "#000", scope, "light")).toBe(
      "rgb(4, 5, 6)",
    );
    expect(scope.querySelector(':scope > span[aria-hidden="true"]')).not.toBe(
      null,
    );
    // The body-scoped cache is separate from the scoped one.
    expect(resolveCssColor("--accent", "#000", null, "light")).toBe(
      "rgb(7, 8, 9)",
    );

    clearCssColorCache();
    mockComputedColors("rgb(10, 11, 12)");
    expect(resolveCssColor("--accent", "#000", canvas, "light")).toBe(
      "rgb(10, 11, 12)",
    );
    expect(canvas.childElementCount).toBe(0);
  });

  it("keys the cache on contrast and forced colors media state", () => {
    const media = mockMedia({});
    const spy = mockComputedColors("rgb(1, 1, 1)", "rgb(2, 2, 2)");

    expect(resolveCssColor("--accent", "#000", null, "light")).toBe(
      "rgb(1, 1, 1)",
    );
    media.set("(forced-colors: active)", true);
    expect(resolveCssColor("--accent", "#000", null, "light")).toBe(
      "rgb(2, 2, 2)",
    );
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("clears the cache and notifies on a contrast preference change", () => {
    const media = mockMedia({});
    const listener = vi.fn();
    const off = onCssColorEnvironmentChange(listener);
    const spy = mockComputedColors("rgb(1, 1, 1)", "rgb(3, 3, 3)");

    expect(resolveCssColor("--accent", "#000", null, "light")).toBe(
      "rgb(1, 1, 1)",
    );
    media.set("(prefers-contrast: more)", true);
    expect(listener).toHaveBeenCalledTimes(1);
    media.set("(prefers-contrast: more)", false);
    expect(listener).toHaveBeenCalledTimes(2);
    // Same media state as the first call, yet the cache was cleared.
    expect(resolveCssColor("--accent", "#000", null, "light")).toBe(
      "rgb(3, 3, 3)",
    );
    expect(spy).toHaveBeenCalledTimes(2);

    off();
    expect(media.listenerCount("(prefers-contrast: more)")).toBe(0);
  });
});

describe("resolveCssFont", () => {
  it("reads the font custom property or returns fallback", () => {
    vi.spyOn(window, "getComputedStyle").mockImplementationOnce(
      () =>
        ({
          getPropertyValue: (name: string) =>
            name === "--font-mono" ? ' "Geist Mono", monospace ' : "",
        }) as unknown as CSSStyleDeclaration,
    );
    expect(resolveCssFont("--font-mono", "monospace")).toBe(
      '"Geist Mono", monospace',
    );

    vi.spyOn(window, "getComputedStyle").mockImplementationOnce(
      () =>
        ({
          getPropertyValue: () => "",
        }) as unknown as CSSStyleDeclaration,
    );
    expect(resolveCssFont("--font-mono", "monospace")).toBe("monospace");
  });
});
