/**
 * Single login redirect guard, mirroring web/src/api/auth-redirect.ts.
 *
 * Several SWR requests usually fail with 401 at the same time (profile,
 * config, any page data), and both the global SWR error handler and the
 * auth provider react to it. The module level flag makes sure only the first
 * one starts the full page load to the login page, and lets the router show
 * a plain loading indicator instead of rendering lazy routes mid navigation.
 */
import { getBasePath } from "./baseUrl";
import { pageNavigation, type PageNavigation } from "./navigation";

let redirectingToLogin = false;

export function isRedirectingToLogin(): boolean {
  return redirectingToLogin;
}

export function setRedirectingToLogin(value: boolean): void {
  redirectingToLogin = value;
}

/** FalconView login page URL, for example "/fv/login". */
export function getLoginUrl(): string {
  return `${getBasePath()}fv/login`;
}

/**
 * Opens the login page once. Returns false when a redirect is already in
 * progress, so callers can tell a duplicate apart.
 */
export function redirectToLogin(
  navigation: PageNavigation = pageNavigation,
): boolean {
  if (redirectingToLogin) return false;
  redirectingToLogin = true;
  navigation.assign(getLoginUrl());
  return true;
}

/** Clears the guard between tests. */
export function resetAuthRedirectForTest(): void {
  redirectingToLogin = false;
}

/**
 * Resolves a safe same-origin post-login path within FalconView (`/fv/`),
 * rejecting open redirects, backslash tricks, control characters, and loops
 * back to the login page.
 */
export function resolvePostLoginUrl(
  search: string,
  basePath: string = getBasePath(),
  origin: string = window.location.origin,
): string {
  const fallback = `${basePath}fv/`;
  const rawNext = new URLSearchParams(search).get("next");
  if (!rawNext) return fallback;
  if (!rawNext.startsWith("/") || rawNext.startsWith("//")) return fallback;
  if (rawNext.includes("\\")) return fallback;
  const hasControlChar = Array.from(rawNext).some((ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || code === 0x7f;
  });
  if (hasControlChar) return fallback;

  let parsed: URL;
  try {
    parsed = new URL(rawNext, origin);
  } catch {
    return fallback;
  }

  if (parsed.origin !== origin) return fallback;

  const fvBase = `${basePath}fv`;
  const inFvScope =
    parsed.pathname === fvBase || parsed.pathname.startsWith(`${fvBase}/`);
  if (!inFvScope) return fallback;

  if (
    parsed.pathname === `${fvBase}/login` ||
    parsed.pathname === `${fvBase}/login.html`
  ) {
    return fallback;
  }

  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}
