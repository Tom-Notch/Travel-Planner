import { useMemo, useState } from "react";

import { useI18n } from "@/lib/i18n";
import {
  formatOptionCell,
  type OptionColumn,
  type OptionTable,
  sortOptions,
} from "@/lib/options";
import { cn } from "@/lib/utils";

interface Props {
  table: OptionTable;
}

/** Rows shown before "show all". */
const PREVIEW_ROWS = 10;

/**
 * Sortable comparison of every option the planner priced for one booking.
 * The recommended option is pinned to the top and marked.
 */
export function OptionsTable({ table }: Props) {
  const { t, locale, fmtCurrency } = useI18n();
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [direction, setDirection] = useState<"asc" | "desc">("asc");
  const [showAll, setShowAll] = useState(false);

  const rows = useMemo(() => {
    const column = table.columns.find((c) => c.key === sortKey);
    const sorted = column
      ? sortOptions(table.rows, column, direction)
      : table.rows;
    const chosen = sorted.filter((r) => r.id === table.chosenId);
    return [...chosen, ...sorted.filter((r) => r.id !== table.chosenId)];
  }, [table, sortKey, direction]);

  const visible = showAll ? rows : rows.slice(0, PREVIEW_ROWS);
  const label = (c: OptionColumn) =>
    locale === "zh" ? c.label : (c.label_en ?? c.label);
  const onSort = (key: string) => {
    if (key === sortKey) setDirection(direction === "asc" ? "desc" : "asc");
    else {
      setSortKey(key);
      setDirection("asc");
    }
  };

  return (
    <details className="mt-1.5">
      <summary className="cursor-pointer text-[11px] font-medium text-zinc-700 select-none dark:text-zinc-300">
        {t("options.compared", { n: table.rows.length })}
      </summary>
      <div className="mt-1 overflow-x-auto">
        <table className="w-full text-left text-[10.5px] tabular-nums">
          <thead>
            <tr className="border-b border-zinc-200 dark:border-zinc-700">
              {table.columns.map((c) => (
                <th
                  key={c.key}
                  scope="col"
                  className="px-1 py-1 font-medium whitespace-nowrap text-zinc-500"
                >
                  <button
                    type="button"
                    onClick={() => onSort(c.key)}
                    className="hover:text-zinc-900 dark:hover:text-zinc-100"
                    aria-label={t("options.sortBy", { column: label(c) })}
                  >
                    {label(c)}
                    {sortKey === c.key
                      ? direction === "asc"
                        ? " ↑"
                        : " ↓"
                      : ""}
                  </button>
                </th>
              ))}
              <th scope="col" className="px-1 py-1" />
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => {
              const chosen = row.id === table.chosenId;
              const url = typeof row.url === "string" ? row.url : null;
              return (
                <tr
                  key={row.id}
                  className={cn(
                    "border-b border-zinc-100 align-top dark:border-zinc-800",
                    chosen && "bg-emerald-50 dark:bg-emerald-950/40",
                  )}
                  title={
                    typeof row.details === "string" ? row.details : undefined
                  }
                >
                  {table.columns.map((c, i) => (
                    <td
                      key={c.key}
                      className={cn(
                        "px-1 py-1 text-zinc-700 dark:text-zinc-300",
                        i === 0 && "max-w-[11rem] truncate font-medium",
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
                  <td className="px-1 py-1">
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
      </div>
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
    </details>
  );
}
