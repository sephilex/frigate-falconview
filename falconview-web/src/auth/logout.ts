/** Sign out (GET /api/logout) and when the shell offers it. */
import { getLoginUrl, setRedirectingToLogin } from "@/api/authRedirect";
import { isHaIngress } from "@/api/baseUrl";
import { apiClient } from "@/api/client";
import { pageNavigation } from "@/api/navigation";

/** Signs out through GET /api/logout, then opens the login page. */
export async function logout(): Promise<void> {
  setRedirectingToLogin(true);
  try {
    await apiClient.get("logout");
  } catch {
    // the session cookie is cleared server side; the login page decides
  }
  pageNavigation.assign(getLoginUrl());
}

/**
 * The shell shows its own sign out entry only when the server requires
 * login and Home Assistant Ingress does not own the session.
 */
export function showsLogout(isAuthenticated: boolean): boolean {
  return isAuthenticated && !isHaIngress();
}
