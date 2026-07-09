/**
 * React binding for the i18n layer. `useI18n()` reads the active locale from
 * the UI store, so any component that calls it re-renders on toggle and gets
 * translators + formatters already bound to the current language.
 */

import { formatCurrency, formatDate, formatDuration } from "@/lib/utils";
import { useUIStore } from "@/stores/ui";

import { pickLocalized, type Locale } from "./locale";
import { translate, translateCount, type MessageKey } from "./messages";

export * from "./locale";
export { translate, translateCount, type MessageKey } from "./messages";

export function useI18n() {
  const locale = useUIStore((s) => s.locale);
  const setLocale = useUIStore((s) => s.setLocale);

  return {
    locale,
    setLocale,
    /** Translate a UI string key, with optional `{placeholder}` params. */
    t: (key: MessageKey, params?: Record<string, string | number>) =>
      translate(locale, key, params),
    /** Translate a count-sensitive string ("item" → "3 items" / "3项"). */
    tCount: (
      base: "traveler" | "item",
      n: number,
      params?: Record<string, string | number>,
    ) => translateCount(locale, base, n, params),
    fmtDate: (iso: string) => formatDate(iso, locale),
    fmtDuration: (seconds: number | null | undefined) =>
      formatDuration(seconds, locale),
    fmtCurrency: (amount: number | null | undefined, ccy?: string) =>
      formatCurrency(amount, ccy, locale),
    /** Pick localized authored content: loc(zh, en). */
    loc: (zh: string | null | undefined, en: string | null | undefined) =>
      pickLocalized(zh, en, locale),
  };
}

export type { Locale };
