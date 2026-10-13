import { useEffect, useState } from "react";

import { useI18n, type MessageKey } from "@/lib/i18n";
import type { LiveStatus } from "@/lib/live-updates";
import { cn } from "@/lib/utils";
import { useTripStore } from "@/stores/trip";

/** How long the "Updated hh:mm:ss" highlight stays after a live refresh. */
const FRESH_MS = 6000;

const META: Record<LiveStatus, { dot: string; labelKey: MessageKey }> = {
  live: { dot: "bg-emerald-500", labelKey: "live.live" },
  connecting: { dot: "bg-zinc-400", labelKey: "live.connecting" },
  polling: { dot: "bg-amber-500", labelKey: "live.polling" },
  offline: { dot: "bg-red-500", labelKey: "live.offline" },
};

/**
 * Small pill in the control dock: whether backend plan changes stream in live,
 * and a brief "Updated hh:mm:ss" highlight right after a refresh landed.
 */
export function LiveStatusBadge() {
  const status = useTripStore((s) => s.liveStatus);
  const lastUpdatedAt = useTripStore((s) => s.lastUpdatedAt);
  const { t, locale } = useI18n();
  const [fresh, setFresh] = useState(false);

  useEffect(() => {
    if (lastUpdatedAt === null) return;
    setFresh(true);
    const id = window.setTimeout(() => setFresh(false), FRESH_MS);
    return () => window.clearTimeout(id);
  }, [lastUpdatedAt]);

  const { dot, labelKey } = META[status];
  const label =
    fresh && lastUpdatedAt !== null
      ? t("live.updated", {
          time: new Date(lastUpdatedAt).toLocaleTimeString(
            locale === "zh" ? "zh-CN" : "en-US",
            { hour: "2-digit", minute: "2-digit", second: "2-digit" },
          ),
        })
      : t(labelKey);

  return (
    <div
      role="status"
      aria-live="polite"
      title={t("live.tooltip")}
      className={cn(
        "inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium shadow-sm backdrop-blur-md transition-colors",
        fresh
          ? "border-emerald-300 bg-emerald-50/95 text-emerald-800 dark:border-emerald-700 dark:bg-emerald-950/90 dark:text-emerald-200"
          : "border-zinc-200 bg-white/90 text-zinc-700 dark:border-zinc-800 dark:bg-zinc-950/90 dark:text-zinc-300",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "h-2 w-2 rounded-full",
          dot,
          status === "live" && "animate-pulse motion-reduce:animate-none",
        )}
      />
      <span className="whitespace-nowrap">{label}</span>
    </div>
  );
}
