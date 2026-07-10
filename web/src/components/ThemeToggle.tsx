import { Monitor, Moon, Sun } from "lucide-react";

import { cn } from "@/lib/utils";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { THEMES, type Theme } from "@/lib/theme";
import { useUIStore } from "@/stores/ui";

const META: Record<Theme, { Icon: typeof Sun; labelKey: MessageKey }> = {
  light: { Icon: Sun, labelKey: "theme.light" },
  system: { Icon: Monitor, labelKey: "theme.system" },
  dark: { Icon: Moon, labelKey: "theme.dark" },
};

/** Segmented light / system / dark switch. Shares the control-dock styling. */
export function ThemeToggle() {
  const theme = useUIStore((s) => s.theme);
  const setTheme = useUIStore((s) => s.setTheme);
  const { t } = useI18n();

  return (
    <div
      role="group"
      aria-label={t("control.theme")}
      className="inline-flex shrink-0 rounded-md border border-zinc-200 bg-white/90 p-0.5 shadow-sm backdrop-blur-md dark:border-zinc-800 dark:bg-zinc-950/90"
    >
      {THEMES.map((value) => {
        const { Icon, labelKey } = META[value];
        const active = theme === value;
        const label = t(labelKey);
        return (
          <button
            key={value}
            type="button"
            onClick={() => setTheme(value)}
            aria-pressed={active}
            aria-label={label}
            title={label}
            className={cn(
              "inline-flex h-8 w-8 items-center justify-center transition-colors",
              active
                ? "rounded bg-zinc-950 text-white dark:bg-zinc-100 dark:text-zinc-950"
                : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-zinc-50",
            )}
          >
            <Icon aria-hidden size={15} strokeWidth={2} />
          </button>
        );
      })}
    </div>
  );
}
