/**
 * Option comparisons recorded on a reservation.
 *
 * Before recommending a booking the planner records every priced alternative
 * it compared in `reservation.metadata.options` (one object per option), an
 * optional column spec in `metadata.option_columns`, and the pick in
 * `metadata.chosen_option_id`. This module turns that free-form metadata into
 * typed rows and columns the bookings panel can render and sort.
 */

import type { Reservation } from "./types";

/** How a column's values are compared and displayed. */
export type ColumnKind = "money" | "minutes" | "number" | "bool" | "text";

export interface OptionColumn {
  key: string;
  label: string;
  label_en?: string | null;
  kind: ColumnKind;
}

export type OptionRow = Record<string, unknown> & { id: string };

export interface OptionTable {
  columns: OptionColumn[];
  rows: OptionRow[];
  chosenId: string | null;
}

/** Columns used when the plan did not specify any, keyed by option kind. */
const DEFAULT_COLUMNS: Record<string, OptionColumn[]> = {
  lodging: [
    { key: "name", label: "名称", label_en: "Name", kind: "text" },
    { key: "price_total", label: "总价", label_en: "Total", kind: "money" },
    { key: "per_night", label: "每晚", label_en: "Per night", kind: "money" },
    { key: "walk_min", label: "步行", label_en: "Walk", kind: "minutes" },
    { key: "rating", label: "评分", label_en: "Rating", kind: "number" },
    { key: "refundable", label: "可退", label_en: "Refundable", kind: "bool" },
  ],
  car: [
    { key: "name", label: "车/门店", label_en: "Car / location", kind: "text" },
    { key: "scenario", label: "方案", label_en: "Plan", kind: "text" },
    { key: "price_total", label: "租金", label_en: "Rental", kind: "money" },
    {
      key: "total_trip_cost",
      label: "全程成本",
      label_en: "All-in",
      kind: "money",
    },
  ],
  flight: [
    { key: "name", label: "航班", label_en: "Flight", kind: "text" },
    { key: "stops", label: "经停", label_en: "Stops", kind: "number" },
    {
      key: "duration_min",
      label: "时长",
      label_en: "Duration",
      kind: "minutes",
    },
    { key: "price_total", label: "价格", label_en: "Price", kind: "money" },
    { key: "carry_on", label: "登机箱", label_en: "Carry-on", kind: "bool" },
  ],
};

const KINDS: ColumnKind[] = ["money", "minutes", "number", "bool", "text"];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Guess the option family from its `kind` field. */
function familyOf(row: Record<string, unknown>): string {
  const kind = String(row.kind ?? "");
  if (kind === "car") return "car";
  if (kind === "flight") return "flight";
  return "lodging";
}

/**
 * Read a reservation's recorded option comparison.
 *
 * @param reservation Reservation whose metadata may carry options.
 * @returns Columns, rows (only objects with a string or numeric `id`, deduped
 *   by id) and the chosen option id; null when nothing was recorded.
 */
export function optionTable(reservation: Reservation): OptionTable | null {
  const raw = reservation.metadata?.options;
  if (!Array.isArray(raw)) return null;
  const seen = new Set<string>();
  const rows: OptionRow[] = [];
  for (const entry of raw) {
    if (!isRecord(entry)) continue;
    const id = entry.id;
    if (typeof id !== "string" && typeof id !== "number") continue;
    const key = String(id);
    if (seen.has(key)) continue;
    seen.add(key);
    rows.push({ ...entry, id: key });
  }
  if (rows.length === 0) return null;
  const spec = reservation.metadata?.option_columns;
  const columns: OptionColumn[] = Array.isArray(spec)
    ? spec
        .filter(isRecord)
        .filter((c) => typeof c.key === "string" && typeof c.label === "string")
        .map((c) => ({
          key: c.key as string,
          label: c.label as string,
          label_en: typeof c.label_en === "string" ? c.label_en : null,
          kind: KINDS.includes(c.kind as ColumnKind)
            ? (c.kind as ColumnKind)
            : "text",
        }))
    : DEFAULT_COLUMNS[familyOf(rows[0])];
  const chosen = reservation.metadata?.chosen_option_id;
  return {
    columns,
    rows,
    chosenId:
      typeof chosen === "string" || typeof chosen === "number"
        ? String(chosen)
        : null,
  };
}

/** Sort key for a cell: numbers compare numerically, missing values sort last. */
function sortValue(value: unknown, kind: ColumnKind): number | string | null {
  if (value === null || value === undefined || value === "") return null;
  if (kind === "bool") return value === true ? 0 : value === false ? 1 : null;
  if (kind === "text") return String(value).toLowerCase();
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

/**
 * Sort rows by one column without mutating the input.
 *
 * @param rows Option rows.
 * @param column Column to sort by.
 * @param direction "asc" or "desc"; missing values always go last.
 * @returns A new, sorted array.
 */
export function sortOptions(
  rows: OptionRow[],
  column: OptionColumn,
  direction: "asc" | "desc",
): OptionRow[] {
  const factor = direction === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const va = sortValue(a[column.key], column.kind);
    const vb = sortValue(b[column.key], column.kind);
    if (va === null && vb === null) return 0;
    if (va === null) return 1;
    if (vb === null) return -1;
    if (va < vb) return -1 * factor;
    if (va > vb) return 1 * factor;
    return 0;
  });
}

/**
 * Format one cell for display.
 *
 * @param value Raw value.
 * @param kind Column kind.
 * @param money Currency formatter from the i18n layer.
 * @param yes Localized "yes".
 * @param no Localized "no".
 * @returns Display text ("—" for missing values).
 */
export function formatOptionCell(
  value: unknown,
  kind: ColumnKind,
  money: (n: number) => string,
  yes: string,
  no: string,
): string {
  if (value === null || value === undefined || value === "") return "—";
  switch (kind) {
    case "money":
      return typeof value === "number" ? money(value) : String(value);
    case "minutes": {
      const n = Number(value);
      if (!Number.isFinite(n)) return String(value);
      return n >= 60
        ? `${Math.floor(n / 60)}h${n % 60 ? ` ${n % 60}m` : ""}`
        : `${n}m`;
    }
    case "bool":
      return value === true ? yes : value === false ? no : "—";
    case "number":
      return typeof value === "number" ? String(value) : String(value);
    default:
      return String(value);
  }
}
