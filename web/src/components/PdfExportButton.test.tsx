import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { useTripStore } from "@/stores/trip";
import { useUIStore } from "@/stores/ui";

import { PdfExportButton } from "./PdfExportButton";

describe("PDF download", () => {
  beforeEach(() => {
    useUIStore.setState({ locale: "en" });
    useTripStore.setState({ revision: "a".repeat(64) });
  });

  it("follows language and live revision changes without a stale click closure", () => {
    render(<PdfExportButton />);
    const link = screen.getByRole("link", { name: "Export English PDF" });
    expect(link).toHaveAttribute(
      "href",
      `/api/export/pdf?locale=en&revision=${"a".repeat(64)}`,
    );
    act(() => {
      useUIStore.setState({ locale: "zh" });
      useTripStore.setState({ revision: "b".repeat(64) });
    });
    expect(screen.getByRole("link", { name: "导出中文 PDF" })).toHaveAttribute(
      "href",
      `/api/export/pdf?locale=zh&revision=${"b".repeat(64)}`,
    );
  });

  it("uses native same-origin navigation, retaining the planner on mobile browsers", () => {
    render(<PdfExportButton />);
    const link = screen.getByRole("link", { name: "Export English PDF" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).not.toHaveAttribute("download");
  });
});
