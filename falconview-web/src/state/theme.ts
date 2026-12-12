/**
 * Three-state theme handling (DESIGN.md section 2.6, brief section 6.1).
 *
 * - "system" removes the stored value and sets the meta tag back to
 *   "light dark", so the first visit never persists a default.
 * - "light" and "dark" are persisted and written to the meta tag, which the
 *   token CSS maps back to `color-scheme`.
 *
 * The synchronous script in index.html applies the stored value before the
 * first paint and must use the same key and values.
 */

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedScheme = "light" | "dark";

export const THEME_STORAGE_KEY = "fv-theme";
export const THEME_PREFERENCES: readonly ThemePreference[] = [
  "system",
  "light",
  "dark",
];

const DARK_QUERY = "(prefers-color-scheme: dark)";

function colorSchemeMeta(doc: Document): HTMLMetaElement | null {
  return doc.querySelector('meta[name="color-scheme"]');
}

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === "system" || value === "light" || value === "dark";
}

/** Reads the persisted preference; anything unknown means "system". */
export function readStoredTheme(storage: Storage | null): ThemePreference {
  let stored: string | null = null;
  try {
    stored = storage?.getItem(THEME_STORAGE_KEY) ?? null;
  } catch {
    stored = null;
  }
  return stored === "light" || stored === "dark" ? stored : "system";
}

/** Reads the preference the pre-paint script applied to the meta tag. */
export function readAppliedTheme(doc: Document): ThemePreference {
  const content = colorSchemeMeta(doc)?.content;
  return content === "light" || content === "dark" ? content : "system";
}

/** Persists (or clears) the preference and updates the meta tag. */
export function applyTheme(
  preference: ThemePreference,
  doc: Document,
  storage: Storage | null,
): void {
  try {
    if (preference === "system") {
      storage?.removeItem(THEME_STORAGE_KEY);
    } else {
      storage?.setItem(THEME_STORAGE_KEY, preference);
    }
  } catch {
    // Storage can be unavailable (private mode, blocked cookies); the meta
    // tag still applies the choice for this page view.
  }

  const meta = colorSchemeMeta(doc);
  if (meta) {
    meta.content = preference === "system" ? "light dark" : preference;
  }
}

export function systemPrefersDark(win: Window): boolean {
  return win.matchMedia?.(DARK_QUERY).matches ?? false;
}

export function resolveScheme(
  preference: ThemePreference,
  prefersDark: boolean,
): ResolvedScheme {
  if (preference === "system") return prefersDark ? "dark" : "light";
  return preference;
}

/** Subscribes to system scheme changes; returns the unsubscribe function. */
export function watchSystemScheme(
  win: Window,
  onChange: (prefersDark: boolean) => void,
): () => void {
  const query = win.matchMedia?.(DARK_QUERY);
  if (!query) return () => {};
  const listener = (event: MediaQueryListEvent) => onChange(event.matches);
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
}
