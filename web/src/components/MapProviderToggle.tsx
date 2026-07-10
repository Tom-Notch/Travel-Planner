import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n";
import type { MapProvider } from "@/lib/types";

const LABELS: Record<MapProvider, string> = {
  amap: "高德",
  google: "Google",
};

interface Props {
  providers: MapProvider[];
  current: MapProvider;
  onSelect: (provider: MapProvider) => void;
}

/** Segmented 高德 / Google switch. Shares the control-dock styling. */
export function MapProviderToggle({ providers, current, onSelect }: Props) {
  const { t } = useI18n();
  return (
    <div
      role="group"
      aria-label={t("control.mapProvider")}
      className="inline-flex shrink-0 rounded-md border border-zinc-200 bg-white/90 p-0.5 shadow-sm backdrop-blur-md dark:border-zinc-800 dark:bg-zinc-950/90"
    >
      {providers.map((provider) => {
        const active = current === provider;
        return (
          <button
            key={provider}
            type="button"
            onClick={() => onSelect(provider)}
            aria-pressed={active}
            className={cn(
              "h-8 px-3 text-xs font-medium transition-colors",
              active
                ? "rounded bg-zinc-950 text-white dark:bg-zinc-100 dark:text-zinc-950"
                : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-zinc-50",
            )}
          >
            {LABELS[provider]}
          </button>
        );
      })}
    </div>
  );
}
