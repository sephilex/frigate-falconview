/**
 * Base path helpers.
 *
 * nginx injects `window.baseUrl` (for example "/" or the Home Assistant
 * Ingress prefix "/api/hassio_ingress/<token>/") into the page. The API root
 * is always derived from it, and the FalconView router lives one level below
 * at `${window.baseUrl}fv`, so the two never mix.
 */

declare global {
  interface Window {
    baseUrl?: string;
  }
}

/** Normalizes a base path so it starts and ends with a single slash. */
export function normalizeBasePath(raw: string | undefined | null): string {
  if (!raw) return "/";
  let path = raw.trim();
  if (!path.startsWith("/")) path = `/${path}`;
  if (!path.endsWith("/")) path = `${path}/`;
  return path.replace(/\/{2,}/g, "/");
}

/** Path prefix shared with the classic UI, always ending in "/". */
export function getBasePath(): string {
  return normalizeBasePath(window.baseUrl);
}

/** Absolute origin plus base path, for example "https://host/". */
export function getBaseUrl(): string {
  return `${window.location.protocol}//${window.location.host}${getBasePath()}`;
}

/** Root for REST calls, for example "/api/". */
export function getApiBase(): string {
  return `${getBasePath()}api/`;
}

/** React Router basename, for example "/fv" (no trailing slash). */
export function getRouterBasename(): string {
  return `${getBasePath()}fv`;
}

/** WebSocket origin plus base path, for example "wss://host/". */
export function getWsBaseUrl(): string {
  return getBaseUrl().replace(/^http/, "ws");
}

// Home Assistant serves add-ons below /api/hassio_ingress/<token>/; some
// proxies strip the leading /api, so both forms are recognized.
const HA_INGRESS_RE = /(^|\/)(api\/)?hassio_ingress\//;

/**
 * True when the page is served through Home Assistant Ingress. Home
 * Assistant then owns sign in and sign out, so the shell hides its own
 * logout entry (DESIGN.md section 7.8).
 */
export function isHaIngress(basePath: string = getBasePath()): boolean {
  return HA_INGRESS_RE.test(basePath);
}
