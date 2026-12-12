/**
 * Browser detection replacing react-device-detect in the player kernel.
 * Only the two flags the players branch on are provided.
 */

export type BrowserFlags = {
  isIOS: boolean;
  isSafari: boolean;
};

export function detectBrowser(
  userAgent: string,
  maxTouchPoints: number,
): BrowserFlags {
  // iPadOS 13+ reports a desktop Mac user agent, so touch support decides
  const isIOS =
    /iPad|iPhone|iPod/.test(userAgent) ||
    (/Macintosh/.test(userAgent) && maxTouchPoints > 1);
  const isSafari =
    /Safari/i.test(userAgent) &&
    !/Chrome|Chromium|CriOS|FxiOS|EdgiOS|Edg\/|OPR\/|Android/i.test(userAgent);
  return { isIOS, isSafari };
}

let cached: BrowserFlags | null = null;

export function browserFlags(): BrowserFlags {
  if (!cached) {
    cached =
      typeof navigator === "undefined"
        ? { isIOS: false, isSafari: false }
        : detectBrowser(navigator.userAgent, navigator.maxTouchPoints ?? 0);
  }
  return cached;
}

/** True on Safari and on every iOS browser (all use WebKit). */
export function isSafariOrIOS(): boolean {
  const { isIOS, isSafari } = browserFlags();
  return isIOS || isSafari;
}

type MediaSourceCtor = typeof MediaSource;

/** iOS 17.1+ only exposes ManagedMediaSource; desktop exposes MediaSource. */
export function managedMediaSource(): MediaSourceCtor | undefined {
  return (window as Window & { ManagedMediaSource?: MediaSourceCtor })
    .ManagedMediaSource;
}
