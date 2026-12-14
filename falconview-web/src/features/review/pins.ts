/** Local device persistence for pinned Review items (DESIGN.md section 7.3). */

export const REVIEW_PINS_STORAGE_KEY = "fv-review-pins";

export function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readPinnedReviewIds(storage: Storage | null): string[] {
  try {
    const raw = storage?.getItem(REVIEW_PINS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === "string");
  } catch {
    return [];
  }
}

export function writePinnedReviewIds(
  storage: Storage | null,
  ids: readonly string[],
): void {
  try {
    if (ids.length === 0) {
      storage?.removeItem(REVIEW_PINS_STORAGE_KEY);
    } else {
      storage?.setItem(REVIEW_PINS_STORAGE_KEY, JSON.stringify([...ids]));
    }
  } catch {
    // ignore storage errors in private mode
  }
}

export function togglePinnedId(
  current: readonly string[],
  id: string,
): { next: string[]; pinned: boolean } {
  if (current.includes(id)) {
    return { next: current.filter((item) => item !== id), pinned: false };
  }
  return { next: [id, ...current], pinned: true };
}
