"""Offline provider fixtures and real stdio end-to-end draft/build trajectories."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import polyline
import pytest
import respx
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult
from typer.testing import CliRunner

from travel_planner.cli import app
from travel_planner.config import Settings
from travel_planner.exporters.pdf import PdfExportResult
from travel_planner.mcp_workflow import CachedRoute, DraftTrip, PlanView, WorkflowError
from travel_planner.models import TransitMode, TripMetadata
from travel_planner.pipeline import BuildArtifact, PlanPipeline, Provider, RefreshResult
from travel_planner.storage import write_trip


def metadata() -> TripMetadata:
    return TripMetadata(
        id="trip",
        title="Fixture trip",
        start_date=date(2026, 10, 10),
        end_date=date(2026, 10, 10),
        primary_destination="Pittsburgh",
        timezone_default="America/New_York",
    )


def draft(mode: str = "walking") -> DraftTrip:
    return DraftTrip.model_validate(
        {
            "metadata": metadata().model_dump(mode="json"),
            "places": {
                "a": {"id": "a", "name": "A", "lat": 40.44, "lng": -79.95},
                "b": {"id": "b", "name": "B", "lat": 40.45, "lng": -79.96},
                "c": {"id": "c", "name": "C", "lat": 40.46, "lng": -79.97},
            },
            "days": [
                {
                    "date": "2026-10-10",
                    "primary_timezone": "America/New_York",
                    "items": [
                        {"id": "first", "title": "A", "place_id": "a"},
                        {
                            "id": "explicit",
                            "title": "A to B",
                            "type": "transit",
                            "mode": mode,
                            "from_place_id": "a",
                            "to_place_id": "b",
                        },
                        {"id": "second", "title": "B", "place_id": "b"},
                        {"id": "third", "title": "C", "place_id": "c"},
                    ],
                }
            ],
        }
    )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root: Path = tmp_path / "workspace"
    root.mkdir()
    (root / ".env").write_text(
        "GOOGLE_MAPS_API_KEY=fixture-key\nAMAP_SERVICE_KEY=amap-fixture\n", encoding="utf-8"
    )
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("AMAP_SERVICE_KEY", raising=False)
    monkeypatch.delenv("AMAP_JS_KEY", raising=False)
    return root


def publish(pipeline: PlanPipeline, value: DraftTrip | None = None) -> PlanView:
    created: PlanView = pipeline.store.create(metadata())
    return pipeline.store.replace("trip", created.revision, value or draft())


def fixture_route(
    provider: Provider,
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: TransitMode,
    settings: Settings,
) -> CachedRoute:
    assert provider in ("google", "amap")
    assert mode in (TransitMode.WALKING, TransitMode.DRIVING, TransitMode.BUS)
    # Fixture geometry is supplied by the provider double, not fabricated by production.
    return CachedRoute(
        polyline=polyline.encode([origin, destination]), distance_meters=1500, duration_seconds=1000
    )


def data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def test_create_refresh_validate_build_and_immutable_snapshot(
    workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    source: Path = workspace / "plans" / "snapshots" / "trip"
    write_trip(draft(), source)
    before: dict[Path, bytes] = {
        path: path.read_bytes() for path in source.rglob("*") if path.is_file()
    }
    current_pointer: Path = workspace / "plans" / "current.yaml"
    current_pointer.write_text("snapshot: untouched\n", encoding="utf-8")
    web: Path = workspace / "web" / "dist"
    (web / "data").mkdir(parents=True)
    (web / "data" / "trip.json").write_text('{"stale":true}', encoding="utf-8")
    (web / "index.html").write_text("<h1>Explicit workspace UI</h1>", encoding="utf-8")
    unrelated: Path = tmp_path / "other"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    view: PlanView = pipeline.store.get("trip")
    assert not view.validation.render_ready
    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_build("trip", view.revision)
    refreshed: RefreshResult = pipeline.routes_refresh("trip", view.revision, "google")
    assert refreshed.provider_calls == 2
    assert refreshed.changed
    assert refreshed.validation.render_ready
    assert [outcome.status for outcome in refreshed.outcomes] == ["refreshed", "refreshed"]
    artifact: BuildArtifact = pipeline.plan_build("trip", refreshed.revision)
    built: dict[str, Any] = json.loads(Path(artifact.trip_json).read_text(encoding="utf-8"))
    assert built["trip"]["metadata"]["id"] == "trip"
    assert built["trip"]["days"][0]["connections"][0]["polyline"]
    assert Path(artifact.index_html).read_text(encoding="utf-8") == "<h1>Explicit workspace UI</h1>"
    assert pipeline.plan_build("trip", refreshed.revision) == artifact
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert current_pointer.read_text(encoding="utf-8") == "snapshot: untouched\n"
    assert not (unrelated / "plans").exists()
    assert not artifact.network_access
    assert not artifact.active_plan_changed


def test_network_disabled_never_calls_provider_and_build_remains_gated(workspace: Path) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("offline operation attempted provider access")

    pipeline: PlanPipeline = PlanPipeline(
        workspace, route_fetcher=forbidden, place_resolver=forbidden
    )
    view: PlanView = publish(pipeline)
    result: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    assert result.provider_calls == 0
    assert all(outcome.reason == "network_disabled" for outcome in result.outcomes)
    assert result.revision == view.revision
    assert not result.changed
    resolution = pipeline.place_resolve("Ambiguous museum")
    assert resolution.reason == "network_disabled"
    assert not resolution.mutated
    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_build("trip", view.revision)
    assert not (workspace / "plans" / "artifacts" / "trip").exists()


def test_bounds_stale_route_repair_and_idempotent_refresh(workspace: Path) -> None:
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, max_provider_calls=1, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline)
    first: RefreshResult = pipeline.routes_refresh("trip", view.revision, "google")
    assert first.provider_calls == 1
    assert first.outcomes[1].reason == "provider_call_limit"
    assert not first.validation.render_ready
    second: RefreshResult = pipeline.routes_refresh("trip", first.revision, "google")
    assert second.provider_calls == 1
    assert second.outcomes[0].status == "ready"
    assert second.validation.render_ready
    again: RefreshResult = pipeline.routes_refresh("trip", second.revision, "google")
    assert again.provider_calls == 0
    assert again.revision == second.revision
    moved: DraftTrip = pipeline.store.get("trip").draft.model_copy(deep=True)
    moved.places["c"].lat = 41.0
    changed: PlanView = pipeline.store.replace("trip", second.revision, moved)
    assert not changed.validation.render_ready
    repaired: RefreshResult = pipeline.routes_refresh("trip", changed.revision, "google")
    assert repaired.provider_calls == 1
    assert repaired.validation.render_ready


def test_provider_revision_conflict_preserves_concurrent_edit(workspace: Path) -> None:
    pipeline: PlanPipeline
    calls: int = 0

    def racing_provider(
        provider: Provider,
        origin: tuple[float, float],
        destination: tuple[float, float],
        mode: TransitMode,
        settings: Settings,
    ) -> CachedRoute:
        nonlocal calls
        calls += 1
        if calls == 1:
            current: PlanView = pipeline.store.get("trip")
            concurrent: DraftTrip = current.draft.model_copy(deep=True)
            concurrent.notes = "Concurrent user correction must survive"
            pipeline.store.replace("trip", current.revision, concurrent)
        return fixture_route(provider, origin, destination, mode, settings)

    pipeline = PlanPipeline(workspace, allow_network=True, route_fetcher=racing_provider)
    view: PlanView = publish(pipeline)
    with pytest.raises(WorkflowError, match="revision_conflict"):
        pipeline.routes_refresh("trip", view.revision, "google")
    current: PlanView = pipeline.store.get("trip")
    assert current.draft.notes == "Concurrent user correction must survive"
    assert current.draft.days[0].items[1].polyline is None
    before: int = calls
    with pytest.raises(WorkflowError, match="revision_conflict"):
        pipeline.routes_refresh("trip", view.revision, "google")
    assert calls == before
    with pytest.raises(WorkflowError, match="revision_conflict"):
        pipeline.plan_build("trip", view.revision)


@pytest.mark.parametrize(("mode", "provider"), [("ferry", "google"), ("bus", "amap")])
def test_unsupported_modes_are_not_rewritten(
    workspace: Path,
    mode: str,
    provider: Provider,
) -> None:
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline, draft(mode))
    result: RefreshResult = pipeline.routes_refresh("trip", view.revision, provider)
    assert result.outcomes[0].reason == "unsupported_mode"
    assert not result.validation.render_ready
    item = pipeline.store.get("trip").draft.days[0].items[1]
    assert item.mode == mode
    assert item.polyline is None


def test_missing_keys_and_invalid_provider_geometry_remain_unresolved(workspace: Path) -> None:
    (workspace / ".env").write_text("", encoding="utf-8")
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline)
    result: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    assert result.provider_calls == 0
    assert all(outcome.reason == "credentials_missing" for outcome in result.outcomes)
    (workspace / ".env").write_text("GOOGLE_MAPS_API_KEY=secret-fixture\n", encoding="utf-8")

    def bad_provider(*args: Any, **kwargs: Any) -> CachedRoute:
        return CachedRoute(polyline=polyline.encode([(0.0, 0.0), (1.0, 1.0)]))

    pipeline = PlanPipeline(workspace, allow_network=True, route_fetcher=bad_provider)
    result = pipeline.routes_refresh("trip", view.revision)
    assert all(outcome.reason == "invalid_provider_geometry" for outcome in result.outcomes)
    assert result.revision == view.revision
    assert not result.changed
    assert not result.validation.render_ready


@respx.mock
def test_place_resolve_is_single_call_unconfirmed_evidence_from_explicit_settings(
    workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unrelated: Path = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / ".env").write_text("GOOGLE_MAPS_API_KEY=wrong-cwd\n", encoding="utf-8")
    monkeypatch.chdir(unrelated)
    request = respx.get("https://maps.googleapis.com/maps/api/geocode/json").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [
                    {
                        "formatted_address": "Candidate A",
                        "geometry": {"location": {"lat": 40.4, "lng": -79.9}},
                    },
                    {
                        "formatted_address": "Candidate B",
                        "geometry": {"location": {"lat": 41.0, "lng": -80.0}},
                    },
                ],
            },
        )
    )
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=True)
    resolution = pipeline.place_resolve("museum", "Pittsburgh", "google")
    assert resolution.status == "candidate"
    assert resolution.candidate is not None
    assert resolution.candidate.requires_confirmation
    assert "ambiguity not evaluated" in resolution.candidate.evidence
    assert resolution.provider_calls == 1
    assert request.call_count == 1
    assert request.calls[0].request.url.params["key"] == "fixture-key"
    assert not resolution.mutated
    assert not (workspace / "plans").exists()
    assert "fixture-key" not in resolution.model_dump_json()


@respx.mock
def test_service_only_amap_geocoding_needs_no_js_key(workspace: Path) -> None:
    request = respx.get("https://restapi.amap.com/v3/geocode/geo").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "1",
                "geocodes": [{"formatted_address": "北京", "location": "116.397,39.909"}],
            },
        )
    )
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=True)
    resolution = pipeline.place_resolve("北京", provider="amap")
    assert resolution.status == "candidate"
    assert resolution.candidate is not None
    assert resolution.candidate.coordinate_system == "WGS-84"
    assert request.call_count == 1
    assert request.calls[0].request.url.params["key"] == "amap-fixture"


@respx.mock
def test_google_bus_request_preserves_bus_not_fake_driving(workspace: Path) -> None:
    bus_geometry: str = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    drive_geometry: str = polyline.encode([(40.45, -79.96), (40.46, -79.97)])
    request = respx.get("https://maps.googleapis.com/maps/api/directions/json").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "status": "OK",
                    "routes": [
                        {
                            "overview_polyline": {"points": bus_geometry},
                            "legs": [
                                {
                                    "steps": [
                                        {"transit_details": {"line": {"vehicle": {"type": "BUS"}}}}
                                    ],
                                    "distance": {"value": 1500},
                                    "duration": {"value": 1000},
                                }
                            ],
                        }
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "status": "OK",
                    "routes": [
                        {
                            "overview_polyline": {"points": drive_geometry},
                            "legs": [{"distance": {"value": 1500}, "duration": {"value": 1000}}],
                        }
                    ],
                },
            ),
        ]
    )
    pipeline: PlanPipeline = PlanPipeline(workspace, allow_network=True)
    view: PlanView = publish(pipeline, draft("bus"))
    result: RefreshResult = pipeline.routes_refresh("trip", view.revision, "google")
    assert result.validation.render_ready
    assert request.calls[0].request.url.params["mode"] == "transit"
    assert request.calls[0].request.url.params["transit_mode"] == "bus"
    assert pipeline.store.get("trip").draft.days[0].items[1].mode == TransitMode.BUS
    assert not (workspace / "plans" / "cache").exists()


def test_provider_error_is_sanitized_and_budget_is_consumed(workspace: Path) -> None:
    def failing_provider(*args: Any, **kwargs: Any) -> CachedRoute:
        raise httpx.HTTPError("https://provider.invalid/?key=must-never-leak")

    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, max_provider_calls=1, route_fetcher=failing_provider
    )
    view: PlanView = publish(pipeline)
    result: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    assert result.provider_calls == 1
    assert result.outcomes[0].reason == "provider_unavailable"
    assert result.outcomes[1].reason == "provider_call_limit"
    assert "must-never-leak" not in result.model_dump_json()
    assert result.revision == view.revision


def test_artifact_and_dotenv_symlinks_cannot_escape_workspace(
    workspace: Path,
    tmp_path: Path,
) -> None:
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline)
    refreshed: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    outside: Path = tmp_path / "outside"
    outside.mkdir()
    (workspace / "plans" / "artifacts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkflowError, match="unsafe_path"):
        pipeline.plan_build("trip", refreshed.revision)
    assert not list(outside.iterdir())
    (workspace / ".env").unlink()
    outside_env: Path = outside / "env"
    outside_env.write_text("GOOGLE_MAPS_API_KEY=outside\n", encoding="utf-8")
    (workspace / ".env").symlink_to(outside_env)
    with pytest.raises(WorkflowError, match="unsafe_path"):
        pipeline.settings()


def test_cli_explicit_build_and_export_gate(
    workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner: CliRunner = CliRunner()
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline)
    unrelated: Path = tmp_path / "cli-cwd"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    blocked = runner.invoke(app, ["build", "--plan", "trip", "--workspace", str(workspace)])
    assert blocked.exit_code == 1
    assert "not_render_ready" in blocked.output
    blocked_pdf = runner.invoke(
        app, ["export", "pdf", "--plan", "trip", "--workspace", str(workspace), "--no-poi-images"]
    )
    assert blocked_pdf.exit_code == 1
    assert "not_render_ready" in blocked_pdf.output
    refreshed: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    built = runner.invoke(app, ["build", "--plan", "trip", "--workspace", str(workspace)])
    assert built.exit_code == 0, built.output
    assert not (unrelated / "plans").exists()
    assert "Built" in built.output
    assert pipeline.store.get("trip").revision == refreshed.revision

    def export_fixture(snapshot_dir: Path, **kwargs: Any) -> PdfExportResult:
        assert snapshot_dir.is_relative_to(workspace / "plans" / "artifacts")
        assert kwargs["settings"].GOOGLE_MAPS_API_KEY == "fixture-key"
        assert kwargs["web_root"] == workspace / "web"
        assert kwargs["export_root"].is_relative_to(workspace / "plans" / "artifacts")
        assert kwargs["cache_root"].is_relative_to(workspace / "plans" / "artifacts")
        return PdfExportResult(
            pdf_path=kwargs["export_root"] / "fixture.pdf",
            html_path=kwargs["export_root"] / "fixture.html",
            assets_dir=kwargs["export_root"] / "assets",
        )

    monkeypatch.setattr("travel_planner.exporters.pdf.export_pdf", export_fixture)
    exported = runner.invoke(
        app, ["export", "pdf", "--plan", "trip", "--workspace", str(workspace), "--no-poi-images"]
    )
    assert exported.exit_code == 0, exported.output
    assert not (unrelated / "plans").exists()


@pytest.mark.asyncio
async def test_real_stdio_pipeline_offline_policy_and_isolated_build(tmp_path: Path) -> None:
    workspace: Path = tmp_path / "workspace"
    workspace.mkdir()
    guard: Path = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import socket\n"
        "def offline(*args, **kwargs):\n"
        "    raise AssertionError('network forbidden in offline pipeline')\n"
        "socket.socket.connect = offline\nsocket.socket.connect_ex = offline\n"
        "socket.create_connection = offline\n",
        encoding="utf-8",
    )
    cwd: Path = tmp_path / "cwd"
    cwd.mkdir()
    # Legacy snapshot files written by a backfill are the trusted geometry source.
    routed: DraftTrip = draft().model_copy(
        update={"metadata": metadata().model_copy(update={"id": "routed"})}, deep=True
    )
    routed.days[0].items[1].polyline = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    routed_snapshot: Path = workspace / "plans" / "snapshots" / "routed"
    write_trip(routed, routed_snapshot)
    (routed_snapshot / "route_cache.json").write_text(
        json.dumps({"b->c": {"polyline": polyline.encode([(40.45, -79.96), (40.46, -79.97)])}}),
        encoding="utf-8",
    )
    parameters: StdioServerParameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "travel_planner.mcp_server", "--workspace", str(workspace)],
        cwd=cwd,
        env={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(guard),
            "GOOGLE_MAPS_API_KEY": "",
            "AMAP_SERVICE_KEY": "",
        },
    )
    async with Client(parameters) as client:
        tools: dict[str, Any] = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert {"place_resolve", "routes_refresh", "plan_build", "plan_activate"}.issubset(tools)
        assert tools["plan_activate"].annotations.idempotent_hint
        assert not tools["plan_activate"].annotations.open_world_hint
        assert tools["place_resolve"].annotations.open_world_hint
        assert tools["place_resolve"].annotations.read_only_hint
        assert tools["plan_build"].annotations.idempotent_hint
        assert not tools["plan_build"].annotations.open_world_hint
        for name in ("place_resolve", "routes_refresh", "plan_build"):
            assert "allow_network" not in tools[name].input_schema["properties"]
            assert tools[name].output_schema
        providers = data(await client.call_tool("provider_status"))
        assert not providers["network_access"]
        created = data(
            await client.call_tool("plan_create", {"metadata": metadata().model_dump(mode="json")})
        )
        edited = data(
            await client.call_tool(
                "plan_replace_draft",
                {
                    "plan_id": "trip",
                    "expected_revision": created["revision"],
                    "draft": draft().model_dump(mode="json"),
                },
            )
        )
        assert not edited["validation"]["render_ready"]
        resolution = data(await client.call_tool("place_resolve", {"query": "Museum"}))
        assert resolution["reason"] == "network_disabled"
        refresh = data(
            await client.call_tool(
                "routes_refresh", {"plan_id": "trip", "expected_revision": edited["revision"]}
            )
        )
        assert refresh["provider_calls"] == 0
        blocked: CallToolResult = await client.call_tool(
            "plan_build", {"plan_id": "trip", "expected_revision": edited["revision"]}
        )
        assert blocked.is_error
        assert "not_render_ready" in str(blocked.content)
        forged: DraftTrip = draft()
        forged.notes = "Forged geometry is ignored"
        forged.days[0].items[1].polyline = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
        forged.route_cache["b->c"] = CachedRoute(
            polyline=polyline.encode([(40.45, -79.96), (40.46, -79.97)])
        )
        rejected = data(
            await client.call_tool(
                "plan_replace_draft",
                {
                    "plan_id": "trip",
                    "expected_revision": edited["revision"],
                    "draft": forged.model_dump(mode="json"),
                },
            )
        )
        assert rejected["draft"]["notes"] == "Forged geometry is ignored"
        assert rejected["draft"]["route_cache"] == {}
        assert not rejected["validation"]["render_ready"]
        source = data(await client.call_tool("plan_get", {"plan_id": "routed"}))
        assert source["validation"]["render_ready"]
        edit: dict[str, Any] = source["draft"]
        edit["notes"] = "Edited; server keeps backfilled geometry"
        edit["route_cache"] = {}
        updated = data(
            await client.call_tool(
                "plan_replace_draft",
                {
                    "plan_id": "routed",
                    "expected_revision": source["revision"],
                    "draft": edit,
                },
            )
        )
        assert updated["validation"]["render_ready"]
        assert set(updated["draft"]["route_cache"]) == {"b->c"}
        artifact = data(
            await client.call_tool(
                "plan_build", {"plan_id": "routed", "expected_revision": updated["revision"]}
            )
        )
        assert Path(artifact["index_html"]).is_file()
        assert Path(artifact["trip_json"]).is_file()
        assert not artifact["network_access"]
        assert not (workspace / "plans" / "current.yaml").exists()
        assert not (cwd / "plans").exists()


def test_legacy_export_pdf_is_not_gated_on_uncached_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Export the legacy active snapshot even when implicit connections are uncached.

    Args:
        tmp_path (Path): Pytest temporary directory.
        monkeypatch (pytest.MonkeyPatch): Fixture for stubbing the snapshot and renderer.
    """
    legacy: DraftTrip = draft()
    stops_only: DraftTrip = legacy.model_copy(
        update={
            "days": [
                legacy.days[0].model_copy(
                    update={"items": [legacy.days[0].items[0], legacy.days[0].items[2]]}
                )
            ]
        },
        deep=True,
    )
    snapshot: Path = tmp_path / "plans" / "snapshots" / "legacy"
    write_trip(stops_only, snapshot)
    exported: list[Path] = []

    def export_fixture(snapshot_dir: Path, **kwargs: Any) -> PdfExportResult:
        """Record the export instead of rendering.

        Args:
            snapshot_dir (Path): Snapshot handed to the exporter.
            **kwargs (Any): Exporter options.

        Returns:
            PdfExportResult: Placeholder result paths.
        """
        exported.append(snapshot_dir)
        return PdfExportResult(
            pdf_path=tmp_path / "guide.pdf",
            html_path=tmp_path / "guide.html",
            assets_dir=tmp_path / "assets",
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("travel_planner.cli.active_snapshot_dir", lambda: snapshot)
    monkeypatch.setattr("travel_planner.exporters.pdf.export_pdf", export_fixture)
    result = CliRunner().invoke(app, ["export", "pdf", "--no-poi-images"])
    assert result.exit_code == 0, result.output
    assert exported == [snapshot]


def test_legacy_commands_load_dotenv_but_workspace_runs_do_not(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Load the repository dotenv for legacy CLI paths only, as main did.

    Args:
        workspace (Path): Explicit workspace fixture.
        tmp_path (Path): Pytest temporary directory.
        monkeypatch (pytest.MonkeyPatch): Fixture for stubbing dotenv and export.
    """
    loads: list[str] = []
    monkeypatch.setattr("travel_planner.cli.load_dotenv", lambda: loads.append("loaded"))
    monkeypatch.chdir(tmp_path)
    runner: CliRunner = CliRunner()
    pipeline: PlanPipeline = PlanPipeline(workspace)
    publish(pipeline)
    scoped = runner.invoke(
        app, ["export", "pdf", "--plan", "trip", "--workspace", str(workspace), "--no-poi-images"]
    )
    assert scoped.exit_code == 1
    built = runner.invoke(app, ["build", "--plan", "trip", "--workspace", str(workspace)])
    assert built.exit_code == 1
    assert loads == []
    snapshot: Path = tmp_path / "plans" / "snapshots" / "legacy"
    write_trip(DraftTrip(metadata=metadata()), snapshot)

    def export_fixture(snapshot_dir: Path, **kwargs: Any) -> PdfExportResult:
        """Record the export instead of rendering.

        Args:
            snapshot_dir (Path): Snapshot handed to the exporter.
            **kwargs (Any): Exporter options.

        Returns:
            PdfExportResult: Placeholder result paths.
        """
        return PdfExportResult(
            pdf_path=tmp_path / "guide.pdf",
            html_path=tmp_path / "guide.html",
            assets_dir=tmp_path / "assets",
        )

    monkeypatch.setattr("travel_planner.cli.active_snapshot_dir", lambda: snapshot)
    monkeypatch.setattr("travel_planner.exporters.pdf.export_pdf", export_fixture)
    legacy = runner.invoke(app, ["export", "pdf", "--no-poi-images"])
    assert legacy.exit_code == 0, legacy.output
    assert loads == ["loaded"]
    providers = runner.invoke(app, ["providers"])
    assert providers.exit_code == 0, providers.output
    assert loads == ["loaded", "loaded"]


def test_export_pdf_plan_keeps_preview_cache_in_the_workspace_artifact(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Write the location-preview cache under the artifact, never the CWD.

    Only the provider fetch and the Node renderer are stubbed; the real
    export_pdf -> resolver -> cache-path plumbing runs.

    Args:
        workspace (Path): Explicit workspace fixture.
        tmp_path (Path): Pytest temporary directory.
        monkeypatch (pytest.MonkeyPatch): Fixture for stubbing network and renderer.
    """
    from travel_planner.street_view import LocationPoint, LocationPreview, LocationPreviewResolver

    fetched: list[str] = []

    def offline_preview(
        self: LocationPreviewResolver, place: Any, requested: LocationPoint
    ) -> LocationPreview:
        """Return a fallback preview instead of calling Google.

        Args:
            self (LocationPreviewResolver): Resolver under test.
            place (Any): Place being previewed.
            requested (LocationPoint): Requested coordinate.

        Returns:
            LocationPreview: An offline placeholder preview.
        """
        fetched.append(place.id)
        return LocationPreview(
            requested=requested, kind="unavailable", image_url=None, click_url=None
        )

    def no_renderer(*args: Any, **kwargs: Any) -> None:
        """Skip the Node/Playwright renderer subprocess.

        Args:
            *args (Any): Ignored positional arguments.
            **kwargs (Any): Ignored keyword arguments.
        """

    monkeypatch.setattr(LocationPreviewResolver, "_resolve_uncached", offline_preview)
    monkeypatch.setattr("travel_planner.exporters.pdf._run_pdf_renderer", no_renderer)
    pipeline: PlanPipeline = PlanPipeline(
        workspace, allow_network=True, route_fetcher=fixture_route
    )
    view: PlanView = publish(pipeline)
    refreshed: RefreshResult = pipeline.routes_refresh("trip", view.revision)
    assert refreshed.validation.render_ready
    unrelated: Path = tmp_path / "anywhere"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    exported = CliRunner().invoke(
        app, ["export", "pdf", "--plan", "trip", "--workspace", str(workspace), "--no-poi-images"]
    )
    assert exported.exit_code == 0, exported.output
    assert fetched
    assert not (unrelated / "plans").exists()
    caches: list[Path] = list((workspace / "plans" / "artifacts").rglob("location_preview.json"))
    assert len(caches) == 1
    assert caches[0].parent.name == "cache"
    cached: dict[str, Any] = json.loads(caches[0].read_text(encoding="utf-8"))
    assert {key.split(":", 1)[0] for key in cached} == set(fetched)


def test_auto_metro_retries_other_provider(workspace: Path) -> None:
    attempts: list[Provider] = []

    def fetch(
        provider: Provider,
        start: tuple[float, float],
        end: tuple[float, float],
        mode: TransitMode,
        settings: Settings,
    ) -> CachedRoute | None:
        if mode == TransitMode.SUBWAY:
            attempts.append(provider)
            if len(attempts) == 1:
                return None
            return CachedRoute(polyline=polyline.encode([start, end]))
        return fixture_route(provider, start, end, mode, settings)

    pipeline = PlanPipeline(workspace, allow_network=True, route_fetcher=fetch)
    empty = pipeline.store.create(metadata())
    view = pipeline.store.replace("trip", empty.revision, draft("subway"))
    result = pipeline.routes_refresh(view.draft.metadata.id, view.revision)
    assert attempts == ["google", "amap"]
    assert any(o.mode == "subway" and o.status == "refreshed" for o in result.outcomes)
