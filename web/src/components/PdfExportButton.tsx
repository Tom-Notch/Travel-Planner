import { FileDown } from "lucide-react";

import { useI18n } from "@/lib/i18n";
import { useTripStore } from "@/stores/trip";
import { cn } from "@/lib/utils";

interface Props {
  className?: string;
}

/** Use a native, same-origin download so mobile Safari can save or preview the PDF. */
export function PdfExportButton({ className }: Props) {
  const { locale, t } = useI18n();
  const revision = useTripStore((state) => state.revision);
  const query = new URLSearchParams({ locale });
  if (revision) query.set("revision", revision);

  return (
    <a
      href={`/api/export/pdf?${query.toString()}`}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={t("export.pdf")}
      title={t("export.hint")}
      className={cn(
        "inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-md border border-zinc-200 bg-white/90 px-2.5 text-xs font-medium text-zinc-700 shadow-sm transition-colors hover:bg-zinc-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 dark:border-zinc-700 dark:bg-zinc-900/90 dark:text-zinc-100 dark:hover:bg-zinc-800",
        className,
      )}
    >
      <FileDown aria-hidden size={16} />
      <span>PDF</span>
    </a>
  );
}
