import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useTripStore } from "@/stores/trip";
import { useUIStore } from "@/stores/ui";

import { PdfExportButton } from "./PdfExportButton";

function statusResponse(revision: string, state = "ready") {
  return {
    ok: true,
    json: async () => ({ revision, locales: { zh: state, en: state } }),
  };
}

describe("Prebuilt PDF download", () => {
  beforeEach(() => {
    useUIStore.setState({ locale: "en" });
    useTripStore.setState({ revision: "a".repeat(64) });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(statusResponse("a".repeat(64))),
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it("downloads the selected language only after its displayed revision is ready", async () => {
    render(<PdfExportButton />);
    expect(
      screen.getByRole("button", { name: "Preparing PDF" }),
    ).toBeDisabled();
    const link = await screen.findByRole("link", {
      name: "Export English PDF",
    });
    expect(link).toHaveAttribute(
      "href",
      `/api/export/pdf?locale=en&revision=${"a".repeat(64)}`,
    );
    act(() => useUIStore.setState({ locale: "zh" }));
    expect(screen.getByRole("link", { name: "导出中文 PDF" })).toHaveAttribute(
      "href",
      `/api/export/pdf?locale=zh&revision=${"a".repeat(64)}`,
    );
    vi.mocked(fetch).mockResolvedValue(
      statusResponse("b".repeat(64)) as Response,
    );
    act(() => useTripStore.setState({ revision: "b".repeat(64) }));
    expect(screen.getByRole("button", { name: "PDF 准备中" })).toBeDisabled();
    await waitFor(() =>
      expect(
        screen.getByRole("link", { name: "导出中文 PDF" }),
      ).toHaveAttribute(
        "href",
        `/api/export/pdf?locale=zh&revision=${"b".repeat(64)}`,
      ),
    );
  });

  it("keeps native navigation on desktop/mobile without making a compile request", async () => {
    render(<PdfExportButton />);
    const link = await screen.findByRole("link", {
      name: "Export English PDF",
    });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).not.toHaveAttribute("download");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetch).mock.calls[0][0]).toContain(
      "/api/export/pdf/status?",
    );
  });

  it.each([
    ["preparing", "Preparing PDF"],
    ["missing", "PDF not ready"],
    ["failed", "PDF preparation failed"],
    ["network_disabled", "PDF not ready"],
  ])(
    "disables the download when %s; no click starts preparation",
    async (state, label) => {
      vi.mocked(fetch).mockResolvedValue(
        statusResponse("a".repeat(64), state) as Response,
      );
      render(<PdfExportButton />);
      await waitFor(() =>
        expect(screen.getByRole("button", { name: label })).toBeDisabled(),
      );
      fireEvent.click(screen.getByRole("button", { name: label }));
      expect(screen.queryByRole("link")).not.toBeInTheDocument();
      expect(fetch).toHaveBeenCalledTimes(1);
    },
  );

  it("ignores a delayed status for another revision", async () => {
    vi.mocked(fetch).mockResolvedValue(
      statusResponse("b".repeat(64)) as Response,
    );
    render(<PdfExportButton />);
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("shows a status error instead of claiming preparation is still running", async () => {
    vi.mocked(fetch).mockRejectedValue(new Error("backend unavailable"));
    render(<PdfExportButton />);
    const button = await screen.findByRole("button", {
      name: "PDF status unavailable",
    });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "false");
  });
});
