"""PDF downloads read prebuilt artifacts, never start or enqueue compilation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.plan_fixtures import PlanWorkspace
from travel_planner import pdf_artifacts
from travel_planner.config import Settings
from travel_planner.live_updates import ActivePlan, PlanRevisionTracker
from travel_planner.pdf_artifacts import pdf_directory, prepare_pdf_exports, read_pdf_status
from travel_planner.server import create_app
from travel_planner.storage import _dump_json
from travel_planner.street_view import _CACHES


def prepare(workspace: PlanWorkspace, *, allow_network: bool = True) -> str:
    """Run the same preparation service as final activation on an isolated source.

    Args:
        workspace: Temporary active trip.
        allow_network: Server-owned policy.

    Returns:
        Browser revision used by the guidebooks.
    """
    result = prepare_pdf_exports(
        ActivePlan(workspace.snapshot("alpha"), "alpha"),
        plans_root=workspace.plans,
        settings=Settings(_env_file=None),
        web_root=workspace.root / "web",
        allow_network=allow_network,
    )
    return result.revision


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_download_reads_prebuilt_files_without_rendering(
    plan_workspace: PlanWorkspace,
    pdf_renderer: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    locale: str,
) -> None:
    """Repeated and concurrent downloads reuse persistent revision/locale artifacts.

    Args:
        plan_workspace: Isolated active trip.
        pdf_renderer: Stub render call paths.
        monkeypatch: Forbid rendering once preparation has finished.
        locale: Requested browser language.
    """
    revision = prepare(plan_workspace)
    assert len(pdf_renderer) == 2
    assert all(not root.exists() for root in pdf_renderer)
    assert all(
        root.parent / "cache" / "location_preview.json" not in _CACHES for root in pdf_renderer
    )

    def forbidden(*args: Any, **kwargs: Any) -> None:
        """Reject any click-time render or scheduled preparation.

        Args:
            *args: Unexpected positional arguments.
            **kwargs: Unexpected keyword arguments.
        """
        pytest.fail("Download must not compile or enqueue")

    monkeypatch.setattr(pdf_artifacts, "export_pdf", forbidden)
    monkeypatch.setattr(pdf_artifacts, "prepare_pdf_exports", forbidden)
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        for _ in range(2):
            response = client.get(f"/api/export/pdf?locale={locale}&revision={revision}")
            assert response.status_code == 200
            assert f"\n{locale}\n".encode() in response.content
            assert response.headers["content-language"] == locale
            assert f"fixture-trip-guide-{locale}.pdf" in response.headers["content-disposition"]
            assert response.headers["x-trip-revision"] == revision
            assert response.headers["cache-control"] == "private, no-store"
        assert client.get("/api/trip/revision").json()["revision"] == revision
    assert (pdf_directory(plan_workspace.plans, revision) / f"{locale}.pdf").is_file()


def test_missing_stale_invalid_and_unauthorized_requests_never_render(
    plan_workspace: PlanWorkspace,
    pdf_renderer: list[Path],
) -> None:
    """A missing artifact remains missing after GETs; enforce revision and identity.

    Args:
        plan_workspace: Isolated active trip.
        pdf_renderer: Record unintended rendering.
    """
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        status = client.get("/api/export/pdf/status")
        assert status.json()["locales"] == {"zh": "missing", "en": "missing"}
        response = client.get("/api/export/pdf?locale=zh")
        assert response.status_code == 503
        assert "PDF 尚未就绪" in response.text
        assert client.get(f"/api/export/pdf?locale=en&revision={'0' * 64}").status_code == 409
        changed = client.get(f"/api/export/pdf?locale=zh&revision={'0' * 64}")
        assert "行程已更新" in changed.text
        assert client.get(f"/api/export/pdf/status?revision={'0' * 64}").status_code == 409
        assert client.get("/api/export/pdf?locale=fr").status_code == 422
    with TestClient(create_app(allowed_logins=frozenset({"owner@example.com"}))) as client:
        assert client.get("/api/export/pdf?locale=en").status_code == 403
        assert client.get("/api/export/pdf/status").status_code == 403
    assert pdf_renderer == []
    assert not (plan_workspace.plans / "exports").exists()


def test_changed_source_cannot_download_old_pdf(
    plan_workspace: PlanWorkspace,
    pdf_renderer: list[Path],
) -> None:
    """A new plan revision disables download until workflow preparation completes.

    Args:
        plan_workspace: Mutable source fixture.
        pdf_renderer: Lightweight renderer double.
    """
    old = prepare(plan_workspace)
    source = plan_workspace.snapshot("alpha") / "trip.yaml"
    source.write_text(source.read_text().replace("Fixture trip", "Updated trip"))
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        assert client.get(f"/api/export/pdf?locale=en&revision={old}").status_code == 409
        assert client.get("/api/export/pdf?locale=en").status_code == 503
        assert client.get("/api/export/pdf/status").json()["locales"]["en"] == "missing"
    assert len(pdf_renderer) == 2
    current = prepare(plan_workspace)
    assert current != old
    assert read_pdf_status(plan_workspace.plans, current).locales["en"] == "ready"


def test_preparation_is_idempotent_offline_and_concurrency_safe(
    plan_workspace: PlanWorkspace,
    pdf_renderer: list[Path],
) -> None:
    """Offline mode skips providers; duplicate workflow calls render each locale once.

    Args:
        plan_workspace: Isolated source and artifact store.
        pdf_renderer: Actual calls made by preparation.
    """
    revision = prepare(plan_workspace, allow_network=False)
    assert read_pdf_status(plan_workspace.plans, revision).locales["en"] == "ready"
    assert len(pdf_renderer) == 2
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: prepare(plan_workspace), range(2))) == [revision] * 2
    assert len(pdf_renderer) == 2
    prepare(plan_workspace)
    assert len(pdf_renderer) == 2
    (pdf_directory(plan_workspace.plans, revision) / "en.pdf").unlink()
    assert read_pdf_status(plan_workspace.plans, revision).locales["en"] == "missing"
    prepare(plan_workspace)
    assert len(pdf_renderer) == 3


def test_failure_is_visible_private_and_retryable_per_language(
    plan_workspace: PlanWorkspace,
    pdf_renderer: list[Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed language stays disabled; successful language is reused during recovery.

    Args:
        plan_workspace: Isolated source.
        pdf_renderer: Record original renderer calls.
        monkeypatch: Inject a provider failure in one locale.
    """
    original = pdf_artifacts.export_pdf

    def fail_english(snapshot: Path, **kwargs: Any) -> Any:
        """Observe in-progress state before failing one language.

        Args:
            snapshot: Frozen source.
            **kwargs: Render options.

        Returns:
            Synthetic PDF result for Chinese.

        Raises:
            RuntimeError: Sensitive synthetic failure which must never reach status.
        """
        revision = PlanRevisionTracker().revision(
            ActivePlan(plan_workspace.snapshot("alpha"), "alpha")
        )
        assert read_pdf_status(plan_workspace.plans, revision.revision).locales["en"] == "preparing"
        if kwargs["locale"] == "en":
            raise RuntimeError("synthetic-secret-not-for-client")
        return original(snapshot, **kwargs)

    monkeypatch.setattr(pdf_artifacts, "export_pdf", fail_english)
    revision = prepare(plan_workspace)
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        status = client.get("/api/export/pdf/status")
        assert status.json()["locales"] == {"zh": "ready", "en": "failed"}
        assert "synthetic-secret" not in status.text
        assert client.get("/api/export/pdf?locale=en").status_code == 503
        assert client.get("/api/export/pdf?locale=zh").status_code == 200
    monkeypatch.setattr(pdf_artifacts, "export_pdf", original)
    prepare(plan_workspace)
    assert len(pdf_renderer) == 2
    assert read_pdf_status(plan_workspace.plans, revision).locales == {"zh": "ready", "en": "ready"}


@pytest.mark.parametrize("target", ["absent", "pointer", "trip"])
def test_invalid_source_is_localized(plan_workspace: PlanWorkspace, target: str) -> None:
    """Missing or malformed source returns an availability page without compilation.

    Args:
        plan_workspace: Temporary source tree.
        target: Missing snapshot, malformed pointer or malformed trip.
    """
    if target == "absent":
        plan_workspace.activate("absent")
    else:
        path = (
            plan_workspace.plans / "current.yaml"
            if target == "pointer"
            else plan_workspace.snapshot("alpha") / "trip.yaml"
        )
        path.write_text("broken: [")
    with TestClient(create_app(allowed_logins=frozenset())) as client:
        response = client.get("/api/export/pdf?locale=zh")
        assert response.status_code == 503
        assert "PDF 尚未就绪" in response.text


def test_abandoned_preparation_is_not_reported_as_running(plan_workspace: PlanWorkspace) -> None:
    """A producer that exited cannot leave the download spinning forever.

    Args:
        plan_workspace: Temporary source and export storage.
    """
    revision = prepare(plan_workspace, allow_network=False)
    directory = pdf_directory(plan_workspace.plans, revision)
    _dump_json(
        directory / "status.json",
        {
            "revision": revision,
            "locales": {"zh": "preparing", "en": "preparing"},
        },
    )
    assert read_pdf_status(plan_workspace.plans, revision).locales == {
        "zh": "failed",
        "en": "failed",
    }


@pytest.mark.parametrize("online", [True, False])
def test_activation_pdf_prefers_static_basemap_only_when_online(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch, online: bool
) -> None:
    """Use the static provider when allowed; never leak provider keys offline."""
    seen = []

    def fake_export(snapshot: Path, **kwargs: Any) -> Any:
        from types import SimpleNamespace

        seen.append((kwargs["map_provider"], kwargs["settings"].AMAP_SERVICE_KEY))
        output = kwargs["export_root"]
        output.mkdir(parents=True)
        pdf = output / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        return SimpleNamespace(pdf_path=pdf)

    monkeypatch.setattr(pdf_artifacts, "export_pdf", fake_export)
    result = prepare_pdf_exports(
        ActivePlan(plan_workspace.snapshot("alpha"), "alpha"),
        plans_root=plan_workspace.plans,
        settings=Settings(_env_file=None, AMAP_SERVICE_KEY="fixture"),
        web_root=plan_workspace.root / "web",
        allow_network=online,
    )
    assert result.locales == {"zh": "ready", "en": "ready"}
    assert len(seen) == 2
    assert (
        all(pair == ("amap", "fixture") for pair in seen)
        if online
        else all(not key for _, key in seen)
    )
