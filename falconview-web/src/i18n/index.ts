/**
 * i18n setup.
 *
 * Shared dictionaries (common, objects, config/global, config/cameras, ...)
 * are the classic UI assets under `${window.baseUrl}locales/`. Namespaces
 * prefixed with "fv/" belong to FalconView and are served from
 * `${window.baseUrl}fv/locales/` (falconview-web/public/locales).
 */
import i18n, { type InitOptions } from "i18next";
import HttpBackend from "i18next-http-backend";
import { initReactI18next } from "react-i18next";
import { getBasePath } from "@/api/baseUrl";

export const FV_NAMESPACE_PREFIX = "fv/";
export const FV_LANGUAGES = ["en", "zh-CN"] as const;
export const DEFAULT_NAMESPACE = "fv/common";
export const I18N_LOAD_MODE = "currentOnly" as const;
/**
 * Shared object labels (person, car, ...). Loaded with the default namespace
 * at init so the first page that translates a label does not suspend the root
 * boundary and blank the whole shell while the dictionary loads.
 */
export const OBJECTS_NAMESPACE = "objects";

/** Builds the dictionary URL for one language and namespace. */
export function resolveLoadPath(
  lng: string,
  ns: string,
  basePath: string = getBasePath(),
): string {
  const root = ns.startsWith(FV_NAMESPACE_PREFIX)
    ? `${basePath}fv/locales/`
    : `${basePath}locales/`;
  return `${root}${lng}/${ns}.json`;
}

/** Maps a browser language tag to a language the dictionaries provide. */
export function pickLanguage(candidates: readonly string[]): string {
  for (const tag of candidates) {
    const lower = tag.toLowerCase();
    if (lower.startsWith("zh")) return "zh-CN";
    if (lower.startsWith("en")) return "en";
  }
  return "en";
}

/** A manual language choice; without one the browser language applies. */
export const LANGUAGE_STORAGE_KEY = "fv-lang";

export type FvLanguage = (typeof FV_LANGUAGES)[number];

export function isFvLanguage(value: unknown): value is FvLanguage {
  return (FV_LANGUAGES as readonly unknown[]).includes(value);
}

export function readStoredLanguage(storage: Storage | null): FvLanguage | null {
  try {
    const value = storage?.getItem(LANGUAGE_STORAGE_KEY);
    return isFvLanguage(value) ? value : null;
  } catch {
    return null;
  }
}

function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** Switches and persists the interface language. */
export async function setLanguage(lng: FvLanguage): Promise<void> {
  try {
    safeStorage()?.setItem(LANGUAGE_STORAGE_KEY, lng);
  } catch {
    // applies to this page view only
  }
  document.documentElement.lang = lng;
  await i18n.changeLanguage(lng);
}

/** The language the dictionaries currently resolve to. */
export function currentLanguage(lng: string | undefined): FvLanguage {
  return pickLanguage(lng ? [lng] : []) as FvLanguage;
}

export function buildI18nOptions(lng: string): InitOptions {
  return {
    lng,
    load: I18N_LOAD_MODE,
    fallbackLng: "en",
    ns: [DEFAULT_NAMESPACE, OBJECTS_NAMESPACE],
    defaultNS: DEFAULT_NAMESPACE,
    // Namespaces contain "/" so ":" keeps the default separator usable.
    nsSeparator: ":",
    interpolation: { escapeValue: false },
    backend: {
      loadPath: (lngs: string[], namespaces: string[]) =>
        resolveLoadPath(lngs[0], namespaces[0]),
      requestOptions: { cache: "no-cache" },
    },
    react: { useSuspense: true },
  };
}

export function initI18n() {
  const lng =
    readStoredLanguage(safeStorage()) ??
    pickLanguage(navigator.languages ?? [navigator.language]);
  document.documentElement.lang = lng;

  return i18n
    .use(HttpBackend)
    .use(initReactI18next)
    .init(buildI18nOptions(lng));
}

export default i18n;
