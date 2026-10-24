"""Web downloads pin the displayed trip and isolate concurrent export artifacts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.plan_fixtures import PlanWorkspace
from travel_planner import web_pdf
from travel_planner.exporters.pdf import PdfExportResult
from travel_planner.server import create_app
from travel_planner.storage import load_trip
from travel_planner.street_view import _CACHES


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_download_pins_source_localizes_and_cleans_files(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    """Return native PDF headers and remove only the request's temporary files.

    Args:
        plan_workspace: Isolated active trip.
        monkeypatch: Patch expensive rendering, not request handling.
        locale: Requested browser language.
    """
    roots: list[Path] = []

    def render(snapshot: Path, **kwargs: Any) -> PdfExportResult:
        """Capture a frozen source while imitating an exporter-produced PDF.

        Args:
            snapshot: Per-request source copy.
            **kwargs: Exporter settings.

        Returns:
            Paths to the isolated PDF and its assets.
        """
        assert snapshot != plan_workspace.snapshot("alpha")
        assert load_trip(snapshot).metadata.id == "fixture-trip"
        assert kwargs["locale"] == locale
        root = kwargs["export_root"]
        roots.append(root.parent)
        _CACHES[kwargs["cache_root"] / "location_preview.json"] = {}
        root.mkdir()
        pdf = root / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.7\nfixture\n%%EOF")
        return PdfExportResult(pdf, root / "guide.html", root / "assets")

    monkeypatch.setattr(web_pdf, "export_pdf", render)
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        revision = client.get("/api/trip/revision").json()["revision"]
        for _ in range(2):
            response = client.get(f"/api/export/pdf?locale={locale}&revision={revision}")
            assert response.status_code == 200
            assert response.content.startswith(b"%PDF-")
            assert response.headers["content-language"] == locale
            assert f"fixture-trip-guide-{locale}.pdf" in response.headers["content-disposition"]
            assert response.headers["x-trip-revision"] == revision
            assert response.headers["cache-control"] == "private, no-store"
        assert client.get("/api/trip/revision").json()["revision"] == revision
    assert roots[0] != roots[1]
    assert all(not root.exists() for root in roots)
    assert all(root / "cache" / "location_preview.json" not in _CACHES for root in roots)
    assert plan_workspace.snapshot("alpha").is_dir()


def test_download_rejects_stale_invalid_and_unauthorized_requests(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject wrong revision/locale and enforce the existing tailnet gate before export.

    Args:
        plan_workspace: Isolated active trip.
        monkeypatch: Detect unintended renderer execution.
    """

    def forbidden(*args: Any, **kwargs: Any) -> None:
        """Fail if an invalid request reaches the renderer.

        Args:
            *args: Unexpected positional arguments.
            **kwargs: Unexpected keyword arguments.
        """
        pytest.fail("Invalid request reached renderer")

    monkeypatch.setattr(web_pdf, "export_pdf", forbidden)
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        assert client.get(f"/api/export/pdf?locale=en&revision={'0' * 64}").status_code == 409
        changed = client.get(f"/api/export/pdf?locale=zh&revision={'0' * 64}")
        assert changed.status_code == 409
        assert "行程已更新" in changed.text
        assert changed.headers["content-type"].startswith("text/html")
        assert client.get("/api/export/pdf?locale=fr").status_code == 422
    with TestClient(create_app(allowed_logins=frozenset({"owner@example.com"}))) as client:
        assert client.get("/api/export/pdf?locale=en").status_code == 403


def test_renderer_failure_is_localized_and_private(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep error output retryable and prevent credential-bearing exception disclosure.

    Args:
        plan_workspace: Isolated active trip.
        monkeypatch: Inject a renderer error.
    """
    roots: list[Path] = []

    def fail(snapshot: Path, **kwargs: Any) -> None:
        """Record the disposable source, then imitate a secret-bearing provider failure.

        Args:
            snapshot: Source copy to clean up.
            **kwargs: Renderer options.

        Raises:
            RuntimeError: Deliberately sensitive synthetic error.
        """
        roots.append(snapshot.parent)
        _CACHES[kwargs["cache_root"] / "location_preview.json"] = {}
        raise RuntimeError("synthetic-secret-not-for-client")

    monkeypatch.setattr(web_pdf, "export_pdf", fail)
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        response = client.get("/api/export/pdf?locale=zh")
    assert response.status_code == 503
    assert "暂时无法导出 PDF" in response.text
    assert "synthetic-secret" not in response.text
    assert all(not root.exists() for root in roots)
    assert all(root / "cache" / "location_preview.json" not in _CACHES for root in roots)


def test_missing_source_is_a_localized_retry_page(plan_workspace: PlanWorkspace) -> None:
    """Handle a deleted source without replacing the planner tab with an unstyled error.

    Args:
        plan_workspace: Isolated trip whose pointer can refer to an absent snapshot.
    """
    plan_workspace.activate("absent")
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        response = client.get("/api/export/pdf?locale=zh")
    assert response.status_code == 503
    assert "暂时无法导出 PDF" in response.text


@pytest.mark.parametrize("target", ["pointer", "trip"])
def test_malformed_yaml_is_a_localized_retry_page(
    plan_workspace: PlanWorkspace, target: str
) -> None:
    """Handle parse errors as well as deleted files through the localized export page.

    Args:
        plan_workspace: Isolated source tree.
        target: Active pointer or snapshot metadata to corrupt.
    """
    path = (
        plan_workspace.plans / "current.yaml"
        if target == "pointer"
        else plan_workspace.snapshot("alpha") / "trip.yaml"
    )
    path.write_text("broken: [")
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        response = client.get("/api/export/pdf?locale=zh")
    assert response.status_code == 503
    assert "暂时无法导出 PDF" in response.text
