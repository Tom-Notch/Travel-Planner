/**
 * Locale primitives — kept dependency-free so `lib/utils` and other pure
 * modules can read the active locale without importing React or the store.
 *
 * A module-level "current locale" lets pure formatters (formatDate, …) pick
 * the right language by default. The UI store owns the source of truth and
 * calls `setCurrentLocale` whenever the user toggles, so the two stay in sync.
 */

export type Locale = "zh" | "en";

export const LOCALES: readonly Locale[] = ["zh", "en"] as const;

const BCP47: Record<Locale, string> = {
  zh: "zh-CN",
  en: "en-US",
};

/** Map an app locale to its BCP-47 tag for the Intl.* APIs. */
export function bcp47(locale: Locale): string {
  return BCP47[locale] ?? "en-US";
}

// Amap JS API label languages: "zh_cn" | "en" | "zh_en".
const AMAP_LANG: Record<Locale, string> = {
  zh: "zh_cn",
  en: "en",
};

/** Amap map label language for the current locale. */
export function amapLang(locale: Locale): string {
  return AMAP_LANG[locale] ?? "zh_cn";
}

// Google Maps JS accepts a `language` (BCP-47-ish) + `region` at load time.
const GOOGLE_REGION: Record<Locale, string> = {
  zh: "CN",
  en: "US",
};

export function googleRegion(locale: Locale): string {
  return GOOGLE_REGION[locale] ?? "US";
}

export function isLocale(value: unknown): value is Locale {
  return value === "zh" || value === "en";
}

// Safe default for SSR / tests where no browser or store exists yet.
let current: Locale = "en";

export function getCurrentLocale(): Locale {
  return current;
}

export function setCurrentLocale(locale: Locale): void {
  current = locale;
}

const STORAGE_KEY = "tp.locale";
const URL_PARAM = "lang";
// English is the canonical/clean URL; other languages carry a `?lang=` suffix.
const DEFAULT_LOCALE: Locale = "en";

/** Read an explicit locale from the URL query (`?lang=zh`), if present. */
export function localeFromUrl(): Locale | null {
  if (typeof window === "undefined") return null;
  try {
    const value = new URL(window.location.href).searchParams.get(URL_PARAM);
    return isLocale(value) ? value : null;
  } catch {
    return null;
  }
}

/** URL (shareable) → persisted choice → browser language → English. */
export function detectLocale(): Locale {
  const fromUrl = localeFromUrl();
  if (fromUrl) return fromUrl;
  if (typeof window !== "undefined") {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (isLocale(saved)) return saved;
    } catch {
      // localStorage can throw in private mode — fall through to navigator.
    }
  }
  if (typeof navigator !== "undefined" && navigator.language) {
    return navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
  }
  return DEFAULT_LOCALE;
}

/**
 * Reflect the locale in the URL so it survives refresh and is shareable.
 * English (the default) keeps a clean URL; other languages add `?lang=<code>`.
 * Uses replaceState so it doesn't spam browser history.
 */
export function syncUrlLocale(locale: Locale): void {
  if (typeof window === "undefined") return;
  try {
    const url = new URL(window.location.href);
    if (locale === DEFAULT_LOCALE) url.searchParams.delete(URL_PARAM);
    else url.searchParams.set(URL_PARAM, locale);
    window.history.replaceState(window.history.state, "", url);
  } catch {
    // Non-fatal — URL sync is best-effort.
  }
}

/**
 * Pick a localized content value. `zh` is the authored/primary value; `en` is
 * the optional English override. Falls back to the other language when the
 * requested one is missing, so partially-translated content never renders blank.
 */
export function pickLocalized(
  zh: string | null | undefined,
  en: string | null | undefined,
  locale: Locale,
): string {
  if (locale === "en") return en != null && en !== "" ? en : (zh ?? "");
  return zh != null && zh !== "" ? zh : (en ?? "");
}

export function persistLocale(locale: Locale): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, locale);
  } catch {
    // Ignore — persistence is best-effort.
  }
}
