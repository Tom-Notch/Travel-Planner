import { describe, expect, it } from "vitest";

import { formatOptionCell, optionTable, sortOptions } from "./options";
import type { Reservation } from "./types";

function reservation(metadata: Record<string, unknown>): Reservation {
  return {
    id: "r",
    type: "lodging",
    title: "Hotel",
    related_day_dates: [],
    metadata,
    notes: "",
  } as Reservation;
}

describe("optionTable", () => {
  it("returns null without recorded options", () => {
    expect(optionTable(reservation({}))).toBeNull();
    expect(optionTable(reservation({ options: [] }))).toBeNull();
    expect(
      optionTable(reservation({ options: [{ name: "no id" }] })),
    ).toBeNull();
  });

  it("dedupes by id, keeps the chosen id and picks default columns by kind", () => {
    const table = optionTable(
      reservation({
        options: [
          { id: "a", kind: "flight", name: "DL 1", price_total: 281 },
          { id: "a", kind: "flight", name: "duplicate" },
          { id: 7, kind: "flight", name: "AA 2", price_total: 251 },
        ],
        chosen_option_id: "a",
      }),
    );
    expect(table?.rows.map((r) => r.id)).toEqual(["a", "7"]);
    expect(table?.chosenId).toBe("a");
    expect(table?.columns.map((c) => c.key)).toContain("carry_on");
  });

  it("uses the recorded column spec and falls back to text for unknown kinds", () => {
    const table = optionTable(
      reservation({
        options: [{ id: "x", name: "X", score: 3 }],
        option_columns: [
          { key: "name", label: "名称" },
          { key: "score", label: "分", kind: "weird" },
        ],
      }),
    );
    expect(table?.columns).toEqual([
      { key: "name", label: "名称", label_en: null, kind: "text" },
      { key: "score", label: "分", label_en: null, kind: "text" },
    ]);
  });
});

describe("sortOptions", () => {
  const rows = [
    { id: "a", price_total: 300, walk_min: 15, refundable: true },
    { id: "b", price_total: null, walk_min: 5, refundable: false },
    { id: "c", price_total: 120, walk_min: null, refundable: null },
  ];

  it("sorts numbers both ways and keeps missing values last", () => {
    const money = { key: "price_total", label: "", kind: "money" as const };
    expect(sortOptions(rows, money, "asc").map((r) => r.id)).toEqual([
      "c",
      "a",
      "b",
    ]);
    expect(sortOptions(rows, money, "desc").map((r) => r.id)).toEqual([
      "a",
      "c",
      "b",
    ]);
    expect(rows[0].id).toBe("a");
  });

  it("puts true before false for booleans in ascending order", () => {
    const refundable = { key: "refundable", label: "", kind: "bool" as const };
    expect(sortOptions(rows, refundable, "asc").map((r) => r.id)).toEqual([
      "a",
      "b",
      "c",
    ]);
  });
});

describe("formatOptionCell", () => {
  const money = (n: number) => `$${n}`;
  it("formats each kind", () => {
    expect(formatOptionCell(281, "money", money, "是", "否")).toBe("$281");
    expect(formatOptionCell(185, "minutes", money, "是", "否")).toBe("3h 5m");
    expect(formatOptionCell(12, "minutes", money, "是", "否")).toBe("12m");
    expect(formatOptionCell(true, "bool", money, "是", "否")).toBe("是");
    expect(formatOptionCell(null, "text", money, "是", "否")).toBe("—");
  });
});
