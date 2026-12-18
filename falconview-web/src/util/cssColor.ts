/**
 * Resolves CSS custom properties (including light-dark() tokens) to concrete
 * color strings for 2D canvas drawing, cached per scope, scheme and contrast
 * media state.
 */

const colorCache = new Map<string, string>();
const scopedCaches = new WeakMap<Element, Map<string, string>>();
const probes = new WeakMap<Element, HTMLSpanElement>();
let scopeGeneration = 0;

/**
 * Media states that change what a color token resolves to without changing
 * the color scheme; they are part of every cache key.
 */
export const CSS_COLOR_MEDIA_QUERIES = [
  "(prefers-contrast: more)",
  "(forced-colors: active)",
] as const;

function mediaKey(): string {
  if (typeof window === "undefined" || !window.matchMedia) return "";
  return CSS_COLOR_MEDIA_QUERIES.map((query) =>
    window.matchMedia(query).matches ? "1" : "0",
  ).join("");
}

/**
 * Picks the element the probe lives in. A canvas cannot host rendered
 * children, so its parent stands in; scoped token overrides on the canvas's
 * ancestors still apply there.
 */
function probeHost(scopeEl?: Element | null): Element | null {
  if (typeof document === "undefined") return null;
  if (scopeEl?.isConnected) {
    const host =
      scopeEl instanceof HTMLCanvasElement ? scopeEl.parentElement : scopeEl;
    if (host) return host;
  }
  return document.body ?? null;
}

function getProbe(host: Element): HTMLSpanElement {
  let probe = probes.get(host);
  if (!probe || probe.parentElement !== host) {
    probe = document.createElement("span");
    probe.setAttribute("aria-hidden", "true");
    probe.style.cssText =
      "position: fixed; visibility: hidden; pointer-events: none; inset: 0; width: 0; height: 0;";
    host.appendChild(probe);
    probes.set(host, probe);
  }
  return probe;
}

/** Clears the cached CSS color resolutions, scoped ones included. */
export function clearCssColorCache(): void {
  colorCache.clear();
  // Scoped caches are weakly held per element; bumping the generation makes
  // every key they hold unreachable without having to enumerate them.
  scopeGeneration += 1;
}

/**
 * Calls `listener` after clearing the cache whenever a contrast or forced
 * colors preference changes, so canvases can redraw with the new tokens.
 */
export function onCssColorEnvironmentChange(listener: () => void): () => void {
  if (typeof window === "undefined" || !window.matchMedia) return () => {};
  const handler = () => {
    clearCssColorCache();
    listener();
  };
  const lists = CSS_COLOR_MEDIA_QUERIES.map((query) =>
    window.matchMedia(query),
  );
  for (const list of lists) list.addEventListener?.("change", handler);
  return () => {
    for (const list of lists) list.removeEventListener?.("change", handler);
  };
}

/**
 * Resolves a CSS color variable via a hidden DOM probe element so light-dark()
 * and nested var() expressions evaluate to a concrete computed color. With a
 * connected `scopeEl`, the probe is placed inside it so token overrides scoped
 * to that subtree are honored.
 */
export function resolveCssColor(
  varName: string,
  fallback: string,
  scopeEl?: Element | null,
  cacheKey?: string,
): string {
  const host = probeHost(scopeEl);
  // Without a document to probe, answer with the fallback but do not cache
  // it, or the key would stay wrong after the DOM is ready.
  if (!host) return fallback;

  const cache = cacheFor(host);
  const key = `${cacheKey ?? "default"}|${mediaKey()}|${scopeGeneration}|${varName}`;
  const cached = cache.get(key);
  if (cached !== undefined) return cached;

  const probe = getProbe(host);
  let resolved = fallback;
  probe.style.color = "";
  probe.style.color = `var(${varName})`;
  const computed = getComputedStyle(probe).color.trim();
  if (
    computed &&
    !computed.includes("light-dark(") &&
    !computed.includes("var(")
  ) {
    resolved = computed;
  }

  cache.set(key, resolved);
  return resolved;
}

function cacheFor(host: Element): Map<string, string> {
  if (host === document.body) return colorCache;
  let cache = scopedCaches.get(host);
  if (!cache) {
    cache = new Map();
    scopedCaches.set(host, cache);
  }
  return cache;
}

/** Resolves a CSS font custom property to a computed font-family list. */
export function resolveCssFont(
  varName: string,
  fallback: string,
  scopeEl?: Element | null,
): string {
  if (typeof document === "undefined") return fallback;
  const target = scopeEl ?? document.documentElement;
  if (!target) return fallback;
  const value = getComputedStyle(target).getPropertyValue(varName).trim();
  return value || fallback;
}
