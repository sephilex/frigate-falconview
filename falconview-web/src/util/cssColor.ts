/**
 * Resolves CSS custom properties (including light-dark() tokens) to concrete
 * color strings for 2D canvas drawing, with scheme-keyed caching.
 */

const colorCache = new Map<string, string>();
let probeEl: HTMLSpanElement | null = null;

function getProbe(): HTMLSpanElement | null {
  if (typeof document === "undefined" || !document.body) return null;
  if (!probeEl || !probeEl.isConnected) {
    probeEl = document.createElement("span");
    probeEl.setAttribute("aria-hidden", "true");
    probeEl.style.cssText =
      "position: fixed; visibility: hidden; pointer-events: none; inset: 0; width: 0; height: 0;";
    document.body.appendChild(probeEl);
  }
  return probeEl;
}

/** Clears the cached CSS color resolutions (intended for tests). */
export function clearCssColorCache(): void {
  colorCache.clear();
}

/**
 * Resolves a CSS color variable via a hidden DOM probe element so light-dark()
 * and nested var() expressions evaluate to a concrete computed color.
 */
export function resolveCssColor(
  varName: string,
  fallback: string,
  _scopeEl?: Element | null,
  cacheKey?: string,
): string {
  const key = `${cacheKey ?? "default"}|${varName}`;
  const cached = colorCache.get(key);
  if (cached !== undefined) return cached;

  const probe = getProbe();
  let resolved = fallback;
  if (probe) {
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
  }

  colorCache.set(key, resolved);
  return resolved;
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
