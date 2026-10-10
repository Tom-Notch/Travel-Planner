import { Maximize2, X } from "lucide-react";
import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";

import { useI18n } from "@/lib/i18n";
import {
  formatOptionCell,
  type OptionColumn,
  type OptionRow,
  type OptionTable,
  sortOptions,
} from "@/lib/options";
import { cn } from "@/lib/utils";

interface Props {
  table: OptionTable;
  /** Booking name, used as the full-screen dialog's heading. */
  title: string;
}

/** Rows shown before "show all". */
const PREVIEW_ROWS = 10;

type Direction = "asc" | "desc";

interface GridProps {
  table: OptionTable;
  rows: OptionRow[];
  sortKey: string | null;
  direction: Direction;
  onSort: (key: string) => void;
  /** Full-screen layout: larger text, sticky header, wider name column. */
  wide?: boolean;
}

/** The comparison grid itself, shared by the inline and full-screen views. */
function ComparisonGrid({
  table,
  rows,
  sortKey,
  direction,
  onSort,
  wide = false,
}: GridProps) {
  const { t, locale, fmtCurrency } = useI18n();
  const label = (c: OptionColumn) =>
    locale === "zh" ? c.label : (c.label_en ?? c.label);

  return (
    <table
      className={cn(
        "w-full text-left tabular-nums",
        wide ? "text-xs" : "text-[10.5px]",
      )}
    >
      <thead>
        <tr className="border-b border-zinc-200 dark:border-zinc-700">
          {table.columns.map((c) => (
            <th
              key={c.key}
              scope="col"
              className={cn(
                "px-1 py-1 font-medium whitespace-nowrap text-zinc-500",
                wide && "sticky top-0 bg-white px-2 dark:bg-zinc-900",
              )}
            >
              <button
                type="button"
                onClick={() => onSort(c.key)}
                className="hover:text-zinc-900 dark:hover:text-zinc-100"
                aria-label={t("options.sortBy", { column: label(c) })}
              >
                {label(c)}
                {sortKey === c.key ? (direction === "asc" ? " ↑" : " ↓") : ""}
              </button>
            </th>
          ))}
          <th
            scope="col"
            className={cn(
              "px-1 py-1",
              wide && "sticky top-0 bg-white dark:bg-zinc-900",
            )}
          />
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const chosen = row.id === table.chosenId;
          const url = typeof row.url === "string" ? row.url : null;
          return (
            <tr
              key={row.id}
              className={cn(
                "border-b border-zinc-100 align-top dark:border-zinc-800",
                chosen && "bg-emerald-50 dark:bg-emerald-950/40",
              )}
              title={typeof row.details === "string" ? row.details : undefined}
            >
              {table.columns.map((c, i) => (
                <td
                  key={c.key}
                  className={cn(
                    "py-1 text-zinc-700 dark:text-zinc-300",
                    wide ? "px-2" : "px-1",
                    i === 0
                      ? wide
                        ? "max-w-[24rem] font-medium"
                        : "max-w-[11rem] truncate font-medium"
                      : "whitespace-nowrap",
                  )}
                >
                  {i === 0 && chosen ? "✓ " : ""}
                  {formatOptionCell(
                    row[c.key],
                    c.kind,
                    (n) => fmtCurrency(n),
                    t("options.yes"),
                    t("options.no"),
                  )}
                </td>
              ))}
              <td className={cn("py-1", wide ? "px-2" : "px-1")}>
                {url && (
                  <a
                    href={url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-blue-700 hover:underline dark:text-blue-300"
                  >
                    ↗
                  </a>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

interface DialogProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
}

/**
 * Modal overlay rendered into <body> so the narrow, scrolling sidebar does not
 * clip it. Escape, the close button and a backdrop click all close it.
 */
function ComparisonDialog({ title, onClose, children }: DialogProps) {
  const { t } = useI18n();
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previousOverflow;
    };
  }, [onClose]);

  return createPortal(
    <div
      className="fixed inset-0 z-[1000] flex items-center justify-center bg-zinc-950/50 p-3 sm:p-6"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(event) => event.stopPropagation()}
        className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden rounded-xl border border-zinc-200 bg-white shadow-2xl dark:border-zinc-800 dark:bg-zinc-900"
      >
        <div className="flex items-start justify-between gap-3 border-b border-zinc-200 px-4 py-3 dark:border-zinc-800">
          <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
            {title}
          </h2>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label={t("options.close")}
            className="rounded-md p-1 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:outline-none dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
        <div className="overflow-auto px-2 pb-3">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

/**
 * Sortable comparison of every option the planner priced for one booking.
 * The recommended option is pinned to the top and marked. The full list can
 * also be opened in a full-screen dialog that shares the same sort.
 */
export function OptionsTable({ table, title }: Props) {
  const { t } = useI18n();
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [direction, setDirection] = useState<Direction>("asc");
  const [showAll, setShowAll] = useState(false);
  const [fullScreen, setFullScreen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const rows = useMemo(() => {
    const column = table.columns.find((c) => c.key === sortKey);
    const sorted = column
      ? sortOptions(table.rows, column, direction)
      : table.rows;
    const chosen = sorted.filter((r) => r.id === table.chosenId);
    return [...chosen, ...sorted.filter((r) => r.id !== table.chosenId)];
  }, [table, sortKey, direction]);

  const visible = showAll ? rows : rows.slice(0, PREVIEW_ROWS);
  const onSort = (key: string) => {
    if (key === sortKey) setDirection(direction === "asc" ? "desc" : "asc");
    else {
      setSortKey(key);
      setDirection("asc");
    }
  };
  const closeFullScreen = useCallback(() => {
    setFullScreen(false);
    triggerRef.current?.focus();
  }, []);
  const grid = (gridRows: OptionRow[], wide: boolean) => (
    <ComparisonGrid
      table={table}
      rows={gridRows}
      sortKey={sortKey}
      direction={direction}
      onSort={onSort}
      wide={wide}
    />
  );

  return (
    <details className="mt-1.5">
      <summary className="cursor-pointer text-[11px] font-medium text-zinc-700 select-none dark:text-zinc-300">
        {t("options.compared", { n: table.rows.length })}
      </summary>
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setFullScreen(true)}
        className="mt-1 inline-flex items-center gap-1 text-[11px] font-medium text-blue-700 hover:underline dark:text-blue-300"
      >
        <Maximize2 className="size-3" aria-hidden="true" />
        {t("options.fullScreen")}
      </button>
      <div className="mt-1 overflow-x-auto">{grid(visible, false)}</div>
      {rows.length > PREVIEW_ROWS && (
        <button
          type="button"
          onClick={() => setShowAll(!showAll)}
          className="mt-1 text-[11px] font-medium text-blue-700 hover:underline dark:text-blue-300"
        >
          {showAll
            ? t("options.showFewer")
            : t("options.showAll", { n: rows.length })}
        </button>
      )}
      {fullScreen && (
        <ComparisonDialog title={title} onClose={closeFullScreen}>
          {grid(rows, true)}
        </ComparisonDialog>
      )}
    </details>
  );
}
