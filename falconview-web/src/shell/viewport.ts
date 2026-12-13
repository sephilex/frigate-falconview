/**
 * Phone viewport policy (DESIGN.md section 7.1, D11): a screen whose longer
 * side is below 1024px gets the desktop layout at width=1024, except safe
 * mode (and the login page), which must work at phone width.
 */

export const DESKTOP_VIEWPORT = "width=1024";
export const DEVICE_VIEWPORT = "width=device-width, initial-scale=1";
export const PHONE_NOTE_STORAGE_KEY = "fv-phone-note";

export function isPhoneScreen(
  screen: Pick<Screen, "width" | "height"> = window.screen,
): boolean {
  return Math.max(screen.width, screen.height) < 1024;
}

/** Writes the viewport meta tag for the current mode. */
export function applyViewport(
  doc: Document,
  phone: boolean,
  safeMode: boolean,
): void {
  const meta = doc.querySelector<HTMLMetaElement>('meta[name="viewport"]');
  if (!meta) return;
  meta.content = phone && !safeMode ? DESKTOP_VIEWPORT : DEVICE_VIEWPORT;
}

export function isPhoneNoteDismissed(storage: Storage | null): boolean {
  try {
    return storage?.getItem(PHONE_NOTE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function dismissPhoneNote(storage: Storage | null): void {
  try {
    storage?.setItem(PHONE_NOTE_STORAGE_KEY, "1");
  } catch {
    // dismissed for this visit only
  }
}
