/**
 * Full page navigation. Leaving the single page app (login, classic UI,
 * safe mode) always goes through this object so tests can observe it:
 * jsdom does not allow spying on window.location itself.
 */
export const pageNavigation = {
  assign(url: string): void {
    window.location.assign(url);
  },
  replace(url: string): void {
    window.location.replace(url);
  },
};

export type PageNavigation = typeof pageNavigation;
