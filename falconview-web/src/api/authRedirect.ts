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

/** Login page URL shared with the classic UI, for example "/login". */
export function getLoginUrl(): string {
  return `${getBasePath()}login`;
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
