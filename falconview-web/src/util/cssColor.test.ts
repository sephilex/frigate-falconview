import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearCssColorCache,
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
