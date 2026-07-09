import { cn } from "@/lib/utils";
import { LOCALES, useI18n, type Locale } from "@/lib/i18n";

const LABELS: Record<Locale, string> = {
  zh: "中",
  en: "EN",
};

interface Props {
  /**
   * `bare` drops the bordered/blurred chrome so the control can nest inside an
   * existing bar (e.g. the mobile header). `solid` is the standalone floating
   * control used over the map on desktop.
   */
  variant?: "solid" | "bare";
  className?: string;
}

/**
 * Segmented 中 / EN switch. Mirrors the map-provider toggle so the two controls
 * read as one control family.
 */
export function LanguageToggle({ variant = "solid", className }: Props) {
  const { locale, setLocale, t } = useI18n();
  const bare = variant === "bare";

  return (
    <div
      role="group"
      aria-label={t("control.language")}
      className={cn(
        "inline-flex shrink-0 rounded-md p-0.5",
        !bare &&
          "border border-zinc-200 bg-white/90 shadow-sm backdrop-blur-md dark:border-zinc-800 dark:bg-zinc-950/90",
        bare && "bg-zinc-100/80 dark:bg-zinc-800/70",
        className,
      )}
    >
      {LOCALES.map((code) => {
        const active = locale === code;
        return (
          <button
            key={code}
            type="button"
            onClick={() => setLocale(code)}
            aria-pressed={active}
            className={cn(
              "font-medium transition-colors",
              bare
                ? "h-6 min-w-7 px-2 text-[11px]"
                : "h-8 min-w-9 px-2.5 text-xs",
              active
                ? "rounded bg-zinc-950 text-white dark:bg-zinc-100 dark:text-zinc-950"
                : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-zinc-50",
            )}
          >
            {LABELS[code]}
          </button>
        );
      })}
    </div>
  );
}
