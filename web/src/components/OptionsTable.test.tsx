import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import type { OptionTable } from "@/lib/options";
import { useUIStore } from "@/stores/ui";

import { OptionsTable } from "./OptionsTable";

const table: OptionTable = {
  columns: [
    { key: "name", label: "名称", label_en: "Name", kind: "text" },
    { key: "price_total", label: "总价", label_en: "Total", kind: "money" },
  ],
  rows: Array.from({ length: 12 }, (_, i) => ({
    id: `o${i}`,
    name: `Option ${i}`,
    price_total: 100 + i,
  })),
  chosenId: "o5",
};

describe("OptionsTable", () => {
  beforeEach(() => {
    useUIStore.setState({ locale: "zh" });
  });

  it("previews ten rows with the chosen option first and can show all", () => {
    render(<OptionsTable table={table} title="Hotel" />);
    const body = screen.getAllByRole("rowgroup")[1];
    expect(within(body).getAllByRole("row")).toHaveLength(10);
    expect(within(body).getAllByRole("row")[0]).toHaveTextContent("✓ Option 5");
    fireEvent.click(screen.getByRole("button", { name: "显示全部 12 个" }));
    expect(within(body).getAllByRole("row")).toHaveLength(12);
  });

  it("opens every option in a full-screen dialog that Escape closes", () => {
    render(<OptionsTable table={table} title="Hotel" />);
    const trigger = screen.getByRole("button", { name: "全屏查看" });
    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "Hotel" });
    const body = within(dialog).getAllByRole("rowgroup")[1];
    expect(within(body).getAllByRole("row")).toHaveLength(12);
    expect(within(dialog).getByRole("button", { name: "关闭" })).toHaveFocus();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it("sorts the dialog and the inline table together", () => {
    render(<OptionsTable table={table} title="Hotel" />);
    fireEvent.click(screen.getByRole("button", { name: "全屏查看" }));
    const dialog = screen.getByRole("dialog", { name: "Hotel" });
    fireEvent.click(within(dialog).getByRole("button", { name: "按总价排序" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "按总价排序" }));
    const rows = within(
      within(dialog).getAllByRole("rowgroup")[1],
    ).getAllByRole("row");
    expect(rows[0]).toHaveTextContent("✓ Option 5");
    expect(rows[1]).toHaveTextContent("Option 11");
    fireEvent.click(within(dialog).getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
