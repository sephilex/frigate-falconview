/** Switching back to the classic UI (entry redirect preference). */
import { getBasePath } from "@/api/baseUrl";

/** Cookie read by nginx (`map $cookie_fv_ui`) to pick the entry UI. */
export const UI_COOKIE = "fv_ui";

export function setUiPreference(doc: Document, value: "classic" | "fv"): void {
  doc.cookie = `${UI_COOKIE}=${value}; path=/; SameSite=Lax`;
}

/**
 * Stores the classic preference so nginx stops redirecting entry pages to
 * /fv/, then opens `path` (relative to window.baseUrl) in the classic UI.
 */
export function switchToClassic(path = "", win: Window = window): void {
  setUiPreference(win.document, "classic");
  win.location.assign(`${getBasePath()}${path.replace(/^\/+/, "")}`);
}
