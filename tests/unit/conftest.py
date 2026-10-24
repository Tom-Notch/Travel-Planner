"""Shared fixtures for unit tests that need an isolated plans/ tree."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.unit.plan_fixtures import ISOLATED_VARIABLES, PlanWorkspace, write_plan
from travel_planner import pdf_artifacts
from travel_planner.exporters.pdf import PdfExportResult
from travel_planner.street_view import _CACHES


@pytest.fixture
def pdf_renderer(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Replace only expensive map/Chromium rendering with locale-tagged PDF bytes.

    Args:
        monkeypatch: Patch provider rendering without bypassing workflow/cache code.

    Returns:
        Recorded per-language output directories, for cache and cleanup assertions.
    """
    roots: list[Path] = []

    def render(snapshot: Path, **kwargs: Any) -> PdfExportResult:
        """Write a tiny PDF double in the requested private output directory.

        Args:
            snapshot: Frozen source snapshot.
            **kwargs: Export settings including output/cache directory and locale.

        Returns:
            Export paths with a synthetic PDF, without network or browser work.
        """
        assert (snapshot / "trip.yaml").is_file()
        root: Path = kwargs["export_root"]
        roots.append(root)
        root.mkdir(parents=True)
        _CACHES[kwargs["cache_root"] / "location_preview.json"] = {}
        pdf = root / "guide.pdf"
        pdf.write_bytes(f"%PDF-1.7\n{kwargs['locale']}\n%%EOF".encode())
        return PdfExportResult(pdf, root / "guide.html", root / "assets")

    monkeypatch.setattr(pdf_artifacts, "export_pdf", render)
    return roots


@pytest.fixture
def plan_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PlanWorkspace:
    """Run the test from a temp directory whose ``plans/`` has snapshot ``alpha`` active.

    Provider keys and server variables are cleared so nothing reaches the
    network, and the repository's real ``plans/`` and ``.env`` are never read.

    Args:
        tmp_path (Path): Pytest temporary directory.
        monkeypatch (pytest.MonkeyPatch): Fixture for the working directory and env.

    Returns:
        PlanWorkspace: Handle to the temporary plans tree.
    """
    monkeypatch.chdir(tmp_path)
    variable: str
    for variable in ISOLATED_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    workspace: PlanWorkspace = PlanWorkspace(root=tmp_path, plans=tmp_path / "plans")
    write_plan(workspace.snapshot("alpha"))
    workspace.activate("alpha")
    return workspace
