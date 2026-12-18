/**
 * Shell chrome geometry: AppShell measures everything stacked above the page
 * (the mobile nav bar, global banners and the top bar) and publishes it as
 * CSS variables on the document root, so portaled layers such as popovers
 * resolve the same values as in-flow pages. Views that measure their own
 * offset from the viewport subscribe to the change event, because a banner
 * appearing moves them without resizing them.
 */

export const SHELL_CHROME_EVENT = "fv:shell-chrome-change";

export interface ShellChromeSize {
  /** Height the sticky mobile nav occupies, margins included (0 on desktop). */
  navH: number;
  /** Mobile nav plus global banners plus the top bar. */
  topOffset: number;
}

/** Writes the chrome variables to `root`; returns whether anything changed. */
export function applyShellChrome(
  root: HTMLElement,
  { navH, topOffset }: ShellChromeSize,
): boolean {
  const nav = navH > 0 ? `${Math.round(navH)}px` : "";
  const top = topOffset > 0 ? `${Math.round(topOffset)}px` : "";
  const changed =
    root.style.getPropertyValue("--mobile-nav-h") !== nav ||
    root.style.getPropertyValue("--page-top-offset") !== top;
  if (nav) root.style.setProperty("--mobile-nav-h", nav);
  else root.style.removeProperty("--mobile-nav-h");
  if (top) root.style.setProperty("--page-top-offset", top);
  else root.style.removeProperty("--page-top-offset");
  return changed;
}

export function clearShellChrome(root: HTMLElement): void {
  root.style.removeProperty("--mobile-nav-h");
  root.style.removeProperty("--page-top-offset");
}

/** Calls `listener` whenever the shell chrome above the page changes size. */
export function onShellChromeChange(listener: () => void): () => void {
  window.addEventListener(SHELL_CHROME_EVENT, listener);
  return () => window.removeEventListener(SHELL_CHROME_EVENT, listener);
}
