import { useEffect, useState } from "react";
import { FileDown, LoaderCircle } from "lucide-react";

import { useI18n } from "@/lib/i18n";
import { useTripStore } from "@/stores/trip";
import { cn } from "@/lib/utils";

interface Props {
  className?: string;
}

type ExportState =
  | "missing"
  | "preparing"
  | "ready"
  | "failed"
  | "network_disabled"
  | "unavailable";
interface ExportStatus {
  revision: string;
  locales: Record<"zh" | "en", ExportState>;
}

/** Read workflow readiness; clicks only download prebuilt files, including on iOS. */
export function PdfExportButton({ className }: Props) {
  const { locale, t } = useI18n();
  const revision = useTripStore((state) => state.revision);
  const [status, setStatus] = useState<ExportStatus | null>(null);
  useEffect(() => {
    const requestedRevision = revision ?? "";
    if (!requestedRevision) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch(
          `/api/export/pdf/status?revision=${requestedRevision}`,
          { signal: controller.signal, cache: "no-store" },
        );
        if (!response.ok) throw new Error("PDF status unavailable");
        const result: ExportStatus = await response.json();
        if (!controller.signal.aborted) setStatus(result);
        if (
          result.revision === requestedRevision &&
          result.locales.zh === "ready" &&
          result.locales.en === "ready"
        )
          return;
      } catch {
        if (!controller.signal.aborted)
          setStatus({
            revision: requestedRevision,
            locales: { zh: "unavailable", en: "unavailable" },
          });
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 3000);
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [revision]);
  const state =
    status?.revision === revision ? status?.locales[locale] : undefined;
  const ready = state === "ready";
  const preparing = state === "preparing" || !state;
  const label = ready
    ? t("export.pdf")
    : preparing
      ? t("export.preparing")
      : state === "failed"
        ? t("export.failed")
        : state === "unavailable"
          ? t("export.unavailable")
          : t("export.missing");
  const query = new URLSearchParams({ locale });
  if (revision) query.set("revision", revision);
  const classes = cn(
    "inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-md border border-zinc-200 bg-white/90 px-2.5 text-xs font-medium text-zinc-700 shadow-sm transition-colors hover:bg-zinc-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 disabled:cursor-default disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-900/90 dark:text-zinc-100 dark:hover:bg-zinc-800",
    className,
  );

  if (!ready)
    return (
      <button
        type="button"
        disabled
        aria-label={label}
        title={label}
        aria-busy={preparing}
        className={classes}
      >
        {preparing ? (
          <LoaderCircle aria-hidden size={16} className="animate-spin" />
        ) : (
          <FileDown aria-hidden size={16} />
        )}
        <span>{label}</span>
      </button>
    );

  return (
    <a
      href={`/api/export/pdf?${query.toString()}`}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={t("export.pdf")}
      title={t("export.hint")}
      className={classes}
    >
      <FileDown aria-hidden size={16} />
      <span>PDF</span>
    </a>
  );
}
