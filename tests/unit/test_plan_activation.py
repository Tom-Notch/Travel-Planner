"""Activation of built revisions into the live UI, shuttle routing and atomic writes."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import polyline
import pytest
import respx
import yaml
from click.testing import Result
from typer.testing import CliRunner

from travel_planner import pdf_artifacts
from travel_planner.cli import app
from travel_planner.config import Settings
from travel_planner.mcp_workflow import CachedRoute, DraftTrip, PlanView, WorkflowError
from travel_planner.models import TransitMode, TripMetadata
from travel_planner.pipeline import (
    ACTIVATION_MARKER,
    ActivationResult,
    PlanPipeline,
    Provider,
    RefreshResult,
)
from travel_planner.storage import _dump_yaml, current_snapshot_name, load_trip, write_trip


def trip_metadata(title: str = "Fixture trip") -> TripMetadata:
    """Build fixture trip metadata.

    Args:
        title (str, optional): Trip title. Defaults to "Fixture trip".

    Returns:
        TripMetadata: One-day Pittsburgh trip metadata with id ``trip``.
    """
    return TripMetadata(
        id="trip",
        title=title,
        start_date=date(2026, 10, 10),
        end_date=date(2026, 10, 10),
        primary_destination="Pittsburgh",
        timezone_default="America/New_York",
    )


def two_stop_draft(mode: str = "walking", title: str = "Fixture trip") -> DraftTrip:
    """Build a draft with one explicit leg between two located stops.

    Args:
        mode (str, optional): Transit mode of the explicit leg. Defaults to "walking".
        title (str, optional): Trip title. Defaults to "Fixture trip".

    Returns:
        DraftTrip: Draft whose only route is the ``a -> b`` leg.
    """
    return DraftTrip.model_validate(
        {
            "metadata": trip_metadata(title).model_dump(mode="json"),
            "places": {
                "a": {"id": "a", "name": "A", "lat": 40.44, "lng": -79.95},
                "b": {"id": "b", "name": "B", "lat": 40.45, "lng": -79.96},
            },
            "days": [
                {
                    "date": "2026-10-10",
                    "primary_timezone": "America/New_York",
                    "items": [
                        {"id": "first", "title": "A", "place_id": "a"},
                        {
                            "id": "leg",
                            "title": "A to B",
                            "type": "transit",
                            "mode": mode,
                            "from_place_id": "a",
                            "to_place_id": "b",
                        },
                        {"id": "second", "title": "B", "place_id": "b"},
                    ],
                }
            ],
        }
    )


def straight_route(
    provider: Provider,
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: TransitMode,
    settings: Settings,
) -> CachedRoute:
    """Return provider-double geometry between the requested endpoints.

    Args:
        provider (Provider): Selected provider.
        origin (tuple[float, float]): Origin ``(lat, lng)``.
        destination (tuple[float, float]): Destination ``(lat, lng)``.
        mode (TransitMode): Requested transit mode.
        settings (Settings): Provider settings (unused).

    Returns:
        CachedRoute: Two-point polyline with fixed distance and duration.
    """
    return CachedRoute(
        polyline=polyline.encode([origin, destination]), distance_meters=1200, duration_seconds=900
    )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pdf_renderer: list[Path]) -> Path:
    """Create an explicit workspace with fixture credentials and a stub UI build.

    Args:
        tmp_path (Path): Per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Environment patcher.
        pdf_renderer: Network-free guidebook renderer double.

    Returns:
        Path: Absolute workspace root.
    """
    root: Path = tmp_path / "workspace"
    root.mkdir()
    (root / ".env").write_text("GOOGLE_MAPS_API_KEY=fixture-key\n", encoding="utf-8")
    dist: Path = root / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<h1>UI</h1>", encoding="utf-8")
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("AMAP_SERVICE_KEY", raising=False)
    return root


def routed_revision(pipeline: PlanPipeline, draft: DraftTrip) -> str:
    """Create or replace the ``trip`` draft and refresh its routes.

    Args:
        pipeline (PlanPipeline): Network-enabled pipeline with a provider double.
        draft (DraftTrip): Draft to store.

    Returns:
        str: Render-ready revision after the routes refresh.
    """
    current: PlanView = (
        pipeline.store.get("trip")
        if (pipeline.store.workspace / "plans" / "drafts" / "trip.json").exists()
        else pipeline.store.create(trip_metadata())
    )
    stored: PlanView = pipeline.store.replace("trip", current.revision, draft)
    refreshed: RefreshResult = pipeline.routes_refresh("trip", stored.revision, "google")
    assert refreshed.validation.render_ready
    return refreshed.revision


def test_activate_copies_artifact_and_switches_pointer(workspace: Path) -> None:
    """Activation copies the built snapshot, marks it, and repoints current.yaml.

    Args:
        workspace (Path): Fixture workspace.
    """
    legacy: Path = workspace / "plans" / "snapshots" / "older"
    write_trip(two_stop_draft(), legacy)
    (workspace / "plans" / "current.yaml").write_text("snapshot: older\n", encoding="utf-8")
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=straight_route
    )
    revision: str = routed_revision(pipeline, two_stop_draft())

    result: ActivationResult = pipeline.plan_activate("trip", revision)

    target: Path = workspace / "plans" / "snapshots" / "trip"
    assert result.snapshot_directory == str(target)
    assert result.previous_active == "older"
    assert result.active_plan_changed
    assert result.network_access
    assert result.pdf_exports is not None
    assert result.pdf_exports.locales == {"zh": "ready", "en": "ready"}
    assert current_snapshot_name(workspace / "plans") == "trip"
    marker: dict[str, Any] = json.loads((target / ACTIVATION_MARKER).read_text(encoding="utf-8"))
    assert marker["revision"] == revision
    assert load_trip(target).metadata.id == "trip"
    artifact_snapshot: Path = Path(result.artifact_directory) / "snapshot"
    assert not (artifact_snapshot / ACTIVATION_MARKER).exists()
    assert list((workspace / "plans" / ".activation").iterdir()) == []


def test_reactivation_replaces_only_activation_owned_snapshot(workspace: Path) -> None:
    """A later revision replaces the previously activated copy in place.

    Args:
        workspace (Path): Fixture workspace.
    """
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=straight_route
    )
    first: str = routed_revision(pipeline, two_stop_draft())
    pipeline.plan_activate("trip", first)
    assert pipeline.plan_activate("trip", first).revision == first

    second: str = routed_revision(pipeline, two_stop_draft(title="Renamed trip"))
    result: ActivationResult = pipeline.plan_activate("trip", second)

    target: Path = workspace / "plans" / "snapshots" / "trip"
    assert result.previous_active == "trip"
    assert load_trip(target).metadata.title == "Renamed trip"
    marker: dict[str, Any] = json.loads((target / ACTIVATION_MARKER).read_text(encoding="utf-8"))
    assert marker["revision"] == second


def test_final_activation_prepares_after_publication_and_reports_failure(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, pdf_renderer: list[Path]
) -> None:
    """The workflow tail sees the final active source, not an intermediate draft.

    Args:
        workspace: Routed draft workspace.
        monkeypatch: Wrap only the expensive renderer.
        pdf_renderer: Synthetic renderer call paths.
    """
    original = pdf_artifacts.export_pdf
    pipeline = PlanPipeline(workspace, allow_network=True, route_fetcher=straight_route)
    revision = routed_revision(pipeline, two_stop_draft())

    def render(source: Path, **kwargs: Any) -> Any:
        """Assert publication precedes rendering and fail English explicitly.

        Args:
            source: Frozen source of the published final revision.
            **kwargs: Existing exporter options.

        Returns:
            Synthetic Chinese guidebook.

        Raises:
            RuntimeError: Simulated English render failure.
        """
        assert current_snapshot_name(workspace / "plans") == "trip"
        assert load_trip(source).metadata.title == "Fixture trip"
        if kwargs["locale"] == "en":
            raise RuntimeError("private-provider-error")
        return original(source, **kwargs)

    monkeypatch.setattr(pdf_artifacts, "export_pdf", render)
    result = pipeline.plan_activate("trip", revision)
    assert result.pdf_exports is not None
    assert result.pdf_exports.locales == {"zh": "ready", "en": "failed"}
    assert current_snapshot_name(workspace / "plans") == "trip"
    assert "private-provider-error" not in result.model_dump_json()
    monkeypatch.setattr(pdf_artifacts, "export_pdf", original)
    recovered = pipeline.plan_activate("trip", revision)
    assert recovered.pdf_exports is not None
    assert recovered.pdf_exports.locales == {"zh": "ready", "en": "ready"}
    assert len(pdf_renderer) == 2


def test_activation_refuses_hand_maintained_snapshot(workspace: Path) -> None:
    """A snapshot without the activation marker is never overwritten.

    Args:
        workspace (Path): Fixture workspace.
    """
    hand_made: Path = workspace / "plans" / "snapshots" / "trip"
    write_trip(two_stop_draft(title="Hand edited"), hand_made)
    before: dict[Path, bytes] = {p: p.read_bytes() for p in hand_made.rglob("*") if p.is_file()}
    (workspace / "plans" / "current.yaml").write_text("snapshot: trip\n", encoding="utf-8")
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=straight_route
    )
    view: PlanView = pipeline.store.get("trip")
    stored: PlanView = pipeline.store.replace("trip", view.revision, two_stop_draft())
    revision: str = pipeline.routes_refresh("trip", stored.revision, "google").revision

    with pytest.raises(WorkflowError, match="activation_conflict"):
        pipeline.plan_activate("trip", revision)

    assert {p: p.read_bytes() for p in hand_made.rglob("*") if p.is_file()} == before
    assert current_snapshot_name(workspace / "plans") == "trip"
    alternate: ActivationResult = pipeline.plan_activate("trip", revision, "trip-live")
    assert alternate.snapshot_name == "trip-live"
    assert current_snapshot_name(workspace / "plans") == "trip-live"


def test_activation_requires_current_render_ready_revision(workspace: Path) -> None:
    """Unready drafts, stale revisions and unsafe names never touch the UI.

    Args:
        workspace (Path): Fixture workspace.
    """
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=False)
    created: PlanView = pipeline.store.create(trip_metadata())
    stored: PlanView = pipeline.store.replace("trip", created.revision, two_stop_draft())

    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_activate("trip", stored.revision)
    with pytest.raises(WorkflowError, match="revision_conflict"):
        pipeline.plan_activate("trip", created.revision)
    with pytest.raises(WorkflowError):
        pipeline.plan_activate("trip", stored.revision, "../escape")
    assert not (workspace / "plans" / "snapshots").exists()
    assert not (workspace / "plans" / "current.yaml").exists()


@respx.mock
def test_shuttle_uses_driving_geometry(workspace: Path) -> None:
    """Shuttle legs are refreshed with a Google driving route and keep their mode.

    Args:
        workspace (Path): Fixture workspace.
    """
    geometry: str = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    request: respx.Route = respx.get("https://maps.googleapis.com/maps/api/directions/json").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "routes": [
                    {
                        "overview_polyline": {"points": geometry},
                        "legs": [{"distance": {"value": 1500}, "duration": {"value": 600}}],
                    }
                ],
            },
        )
    )
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=True)
    created: PlanView = pipeline.store.create(trip_metadata())
    stored: PlanView = pipeline.store.replace("trip", created.revision, two_stop_draft("shuttle"))

    result: RefreshResult = pipeline.routes_refresh("trip", stored.revision, "google")

    assert result.validation.render_ready
    assert request.calls[0].request.url.params["mode"] == "driving"
    leg = pipeline.store.get("trip").draft.days[0].items[1]
    assert leg.mode == TransitMode.SHUTTLE
    assert leg.polyline == geometry


def test_yaml_writes_are_atomic_and_leave_no_temporaries(tmp_path: Path) -> None:
    """The pointer/snapshot writer renames a complete file into place.

    Args:
        tmp_path (Path): Per-test temporary directory.
    """
    target: Path = tmp_path / "plans" / "current.yaml"
    _dump_yaml(target, {"snapshot": "first"})
    _dump_yaml(target, {"snapshot": "second", "note": "统一"})

    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {
        "snapshot": "second",
        "note": "统一",
    }
    assert [path.name for path in target.parent.iterdir()] == ["current.yaml"]


def test_cli_activate_reports_success_and_refuses_unready_drafts(workspace: Path) -> None:
    """The ``activate`` command activates a routed draft and fails closed otherwise.

    Args:
        workspace (Path): Fixture workspace.
    """
    runner: CliRunner = CliRunner()
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=False)
    created: PlanView = pipeline.store.create(trip_metadata())
    pipeline.store.replace("trip", created.revision, two_stop_draft())

    refused: Result = runner.invoke(
        app, ["activate", "--plan", "trip", "--workspace", str(workspace)]
    )
    assert refused.exit_code == 1
    assert "not_render_ready" in refused.output
    assert not (workspace / "plans" / "current.yaml").exists()

    routed: PlanPipeline = PlanPipeline(workspace, allow_network=True, route_fetcher=straight_route)
    routed.routes_refresh("trip", routed.store.get("trip").revision, "google")
    accepted: Result = runner.invoke(
        app, ["activate", "--plan", "trip", "--workspace", str(workspace)]
    )
    assert accepted.exit_code == 0, accepted.output
    assert current_snapshot_name(workspace / "plans") == "trip"
