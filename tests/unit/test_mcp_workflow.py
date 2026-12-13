"""Offline domain and real SDK stdio trajectory tests (no live providers)."""

from __future__ import annotations

import json
import os
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import polyline
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import CallToolResult, ListToolsResult, ReadResourceResult

from travel_planner.mcp_workflow import (
    DraftStore,
    DraftTrip,
    PlanView,
    ValidationReport,
    WorkflowError,
    validate_draft,
)
from travel_planner.models import TripMetadata
from travel_planner.storage import write_trip


def metadata(plan_id: str = "offline-trip") -> TripMetadata:
    return TripMetadata(
        id=plan_id,
        title="Offline test trip",
        start_date=date(2026, 10, 10),
        end_date=date(2026, 10, 11),
        primary_destination="Pittsburgh",
        timezone_default="America/New_York",
    )


def draft_payload(plan_id: str = "offline-trip") -> dict[str, Any]:
    return {
        "metadata": metadata(plan_id).model_dump(mode="json"),
        "places": {
            "museum": {"id": "museum", "name": "Museum", "lat": 40.44, "lng": -79.95},
            "park": {"id": "park", "name": "Park", "lat": 40.45, "lng": -79.96},
        },
        # The one trip night is spent at the park lodge, where the day ends.
        "bases": [{"name": "Park lodge", "nights": ["2026-10-10"], "place_ref": "park"}],
        "days": [
            {
                "date": "2026-10-10",
                "primary_timezone": "America/New_York",
                "items": [
                    {"id": "first", "title": "Museum", "place_id": "museum"},
                    {
                        "id": "walk",
                        "title": "Walk",
                        "type": "transit",
                        "mode": "walking",
                        "from_place_id": "museum",
                        "to_place_id": "park",
                        "place_id": "park",
                    },
                    {"id": "second", "title": "Park", "place_id": "park"},
                ],
            }
        ],
    }


def result_data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def test_snapshot_draft_reads_and_independent_atomic_edits(tmp_path: Path) -> None:
    snapshot: Path = tmp_path / "plans" / "snapshots" / "offline-trip"
    draft: DraftTrip = DraftTrip.model_validate(draft_payload())
    write_trip(draft, snapshot)
    before: dict[Path, bytes] = {
        path: path.read_bytes() for path in snapshot.rglob("*") if path.is_file()
    }
    store: DraftStore = DraftStore(tmp_path)
    view: PlanView = store.get("offline-trip")
    assert view.source == "snapshot"
    assert view.validation.structure_valid
    assert not view.validation.render_ready
    assert "missing real route" in view.validation.readiness_issues[0]
    assert store.list().plans[0].revision == view.revision
    assert not (tmp_path / "plans" / "drafts").exists()
    assert not (tmp_path / "plans" / ".mcp-locks").exists()

    draft.notes = "Revised offline"
    replaced: PlanView = store.replace("offline-trip", view.revision, draft)
    assert replaced.source == "draft"
    assert replaced.draft.notes == "Revised offline"
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert not (tmp_path / "plans" / "current.yaml").exists()
    with pytest.raises(WorkflowError, match="revision_conflict"):
        store.replace("offline-trip", view.revision, draft)
    assert store.get("offline-trip").revision == replaced.revision


def test_writer_conflict_and_failed_publication_leave_state_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: DraftStore = DraftStore(tmp_path)
    initial: PlanView = store.create(metadata())

    def replace_once(note: str) -> str:
        draft: DraftTrip = initial.draft.model_copy(deep=True)
        draft.notes = note
        try:
            return store.replace("offline-trip", initial.revision, draft).revision
        except WorkflowError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures: list[Future[str]] = [pool.submit(replace_once, note) for note in ("a", "b")]
        results: list[str] = [future.result() for future in futures]
    assert sum(result.startswith("draft:") for result in results) == 1
    assert sum(result.startswith("revision_conflict:") for result in results) == 1
    current: PlanView = store.get("offline-trip")

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("injected publication failure")

    monkeypatch.setattr("travel_planner.mcp_workflow.os.replace", fail_replace)
    changed: DraftTrip = current.draft.model_copy(deep=True)
    changed.notes = "must not be published"
    with pytest.raises(OSError, match="injected"):
        store.replace("offline-trip", current.revision, changed)
    assert store.get("offline-trip").revision == current.revision
    assert not list((tmp_path / "plans" / "drafts").glob(".draft-*"))


def test_scenario_snapshot_name_is_not_trip_identity(tmp_path: Path) -> None:
    snapshot: Path = tmp_path / "plans" / "snapshots" / "scenario-b"
    draft: DraftTrip = DraftTrip.model_validate(draft_payload())
    write_trip(draft, snapshot)
    store: DraftStore = DraftStore(tmp_path)
    view: PlanView = store.get("scenario-b")
    assert view.plan_id == "scenario-b"
    assert view.draft.metadata.id == "offline-trip"
    draft.notes = "scenario-specific revision"
    assert store.replace("scenario-b", view.revision, draft).draft.notes == draft.notes


@pytest.mark.parametrize("bad_id", ["../escape", "/escape", "x/y", "x\\y", ".", ""])
def test_ids_cannot_select_paths(tmp_path: Path, bad_id: str) -> None:
    store: DraftStore = DraftStore(tmp_path)
    with pytest.raises(WorkflowError, match="invalid_id"):
        store.get(bad_id)


def test_workspace_and_symlink_containment(tmp_path: Path) -> None:
    with pytest.raises(WorkflowError, match="absolute"):
        DraftStore(Path("relative"))
    workspace: Path = tmp_path / "workspace"
    workspace.mkdir()
    outside: Path = tmp_path / "outside"
    outside.mkdir()
    (workspace / "plans").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkflowError, match="unsafe_path"):
        DraftStore(workspace).create(metadata())
    assert not list(outside.iterdir())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("reference", "dangling place"),
        ("duplicate", "duplicate id"),
        ("timezone", "invalid IANA timezone"),
        ("date", "outside trip date range"),
        ("time", "end time must follow"),
        ("place_key", "dictionary key"),
    ],
)
def test_semantic_rejections_do_not_mutate(tmp_path: Path, change: str, message: str) -> None:
    store: DraftStore = DraftStore(tmp_path)
    initial: PlanView = store.create(metadata())
    payload: dict[str, Any] = draft_payload()
    if change == "reference":
        payload["days"][0]["items"][0]["place_id"] = "unknown"
    elif change == "duplicate":
        payload["days"][0]["items"][1]["id"] = "first"
    elif change == "timezone":
        payload["days"][0]["primary_timezone"] = "Mars/Olympus"
    elif change == "date":
        payload["days"][0]["date"] = "2026-10-12"
    elif change == "time":
        payload["days"][0]["items"][0]["time_window"] = {"start": "14:00", "end": "13:00"}
    else:
        payload["places"]["museum"]["id"] = "not-museum"
    draft: DraftTrip = DraftTrip.model_validate(payload)
    with pytest.raises(WorkflowError, match=message):
        store.replace("offline-trip", initial.revision, draft)
    assert store.get("offline-trip").revision == initial.revision


def test_implicit_route_cache_and_stale_geometry() -> None:
    payload: dict[str, Any] = draft_payload()
    payload["days"][0]["items"].pop(1)
    draft: DraftTrip = DraftTrip.model_validate(payload)
    assert "connection museum->park" in validate_draft(draft).readiness_issues[0]
    payload["route_cache"] = {
        "museum->park": {"polyline": polyline.encode([(40.44, -79.95), (40.45, -79.96)])}
    }
    assert validate_draft(DraftTrip.model_validate(payload)).render_ready
    payload["places"]["park"]["lat"] = 41.0
    assert (
        "stale route endpoints"
        in validate_draft(DraftTrip.model_validate(payload)).readiness_issues[0]
    )


def test_replace_ignores_forged_route_geometry(tmp_path: Path) -> None:
    """Ignore client-written polylines and route caches on draft replacement.

    Args:
        tmp_path (Path): Pytest temporary workspace.
    """
    store: DraftStore = DraftStore(tmp_path)
    initial: PlanView = store.create(metadata())
    straight: str = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    forged: dict[str, Any] = draft_payload()
    forged["days"][0]["items"][1]["polyline"] = straight
    forged["days"][0]["items"][1]["waypoints"] = [(40.44, -79.95), (40.45, -79.96)]
    forged["days"][0]["items"][1]["distance_meters"] = 1
    forged["days"][0]["items"][1]["duration_seconds"] = 1
    forged["route_cache"] = {"museum->park": {"polyline": straight}}
    replaced: PlanView = store.replace(
        "offline-trip", initial.revision, DraftTrip.model_validate(forged)
    )
    leg: Any = replaced.draft.days[0].items[1]
    assert leg.polyline is None
    assert leg.waypoints == []
    assert leg.distance_meters is None
    assert leg.duration_seconds is None
    assert replaced.draft.route_cache == {}
    assert not replaced.validation.render_ready
    assert any("missing real route" in issue for issue in replaced.validation.readiness_issues)


def test_replace_carries_server_routes_and_drops_them_for_changed_legs(tmp_path: Path) -> None:
    """Keep backfilled geometry across edits that omit it; drop it for a re-pointed leg.

    Args:
        tmp_path (Path): Pytest temporary workspace.
    """
    routed: str = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    seeded: dict[str, Any] = draft_payload()
    seeded["days"][0]["items"][1]["polyline"] = routed
    seeded["days"][0]["items"].append({"id": "third", "title": "Museum", "place_id": "museum"})
    seeded["bases"][0]["place_ref"] = "museum"  # the day now ends at the museum
    snapshot: Path = tmp_path / "plans" / "snapshots" / "offline-trip"
    write_trip(DraftTrip.model_validate(seeded), snapshot)
    cache: dict[str, dict[str, str]] = {
        "park->museum": {"polyline": polyline.encode([(40.45, -79.96), (40.44, -79.95)])}
    }
    (snapshot / "route_cache.json").write_text(json.dumps(cache), encoding="utf-8")
    store: DraftStore = DraftStore(tmp_path)
    view: PlanView = store.get("offline-trip")
    assert view.validation.render_ready
    edit: dict[str, Any] = view.draft.model_dump(mode="json")
    edit["notes"] = "Edited without geometry"
    edit["days"][0]["items"][1]["polyline"] = None
    edit.pop("route_cache")
    kept: PlanView = store.replace("offline-trip", view.revision, DraftTrip.model_validate(edit))
    assert kept.draft.notes == "Edited without geometry"
    assert kept.draft.days[0].items[1].polyline == routed
    assert set(kept.draft.route_cache) == {"park->museum"}
    assert kept.validation.render_ready
    repointed: dict[str, Any] = kept.draft.model_dump(mode="json")
    repointed["days"][0]["items"][1]["mode"] = "driving"
    moved: PlanView = store.replace(
        "offline-trip", kept.revision, DraftTrip.model_validate(repointed)
    )
    assert moved.draft.days[0].items[1].polyline is None
    assert not moved.validation.render_ready


def test_replace_drops_geometry_when_an_endpoint_place_moves(tmp_path: Path) -> None:
    """Re-route legs and connections whose endpoint place moved (e.g. a pin refined after booking).

    Args:
        tmp_path (Path): Pytest temporary workspace.
    """
    routed: str = polyline.encode([(40.44, -79.95), (40.45, -79.96)])
    seeded: dict[str, Any] = draft_payload()
    seeded["days"][0]["items"][1]["polyline"] = routed
    seeded["days"][0]["items"].append({"id": "third", "title": "Museum", "place_id": "museum"})
    seeded["bases"][0]["place_ref"] = "museum"
    snapshot: Path = tmp_path / "plans" / "snapshots" / "offline-trip"
    write_trip(DraftTrip.model_validate(seeded), snapshot)
    cache: dict[str, dict[str, str]] = {
        "park->museum": {"polyline": polyline.encode([(40.45, -79.96), (40.44, -79.95)])}
    }
    (snapshot / "route_cache.json").write_text(json.dumps(cache), encoding="utf-8")
    store: DraftStore = DraftStore(tmp_path)
    view: PlanView = store.get("offline-trip")
    nudged: dict[str, Any] = view.draft.model_dump(mode="json")
    nudged["places"]["park"]["lat"] = 40.4501  # about 11 m: same place, geometry kept
    kept: PlanView = store.replace("offline-trip", view.revision, DraftTrip.model_validate(nudged))
    assert kept.draft.days[0].items[1].polyline == routed
    assert set(kept.draft.route_cache) == {"park->museum"}
    moved: dict[str, Any] = kept.draft.model_dump(mode="json")
    moved["places"]["park"]["lat"] = 40.4515  # about 170 m: the leg and connection are stale
    replaced: PlanView = store.replace(
        "offline-trip", kept.revision, DraftTrip.model_validate(moved)
    )
    assert replaced.draft.days[0].items[1].polyline is None
    assert replaced.draft.days[0].items[1].distance_meters is None
    assert replaced.draft.route_cache == {}
    assert not replaced.validation.render_ready


def test_waypoint_only_and_unrelated_transit_do_not_claim_readiness() -> None:
    payload: dict[str, Any] = draft_payload()
    payload["days"][0]["items"][1]["waypoints"] = [(40.44, -79.95), (40.45, -79.96)]
    assert not validate_draft(DraftTrip.model_validate(payload)).render_ready
    payload["days"][0]["items"][1]["from_place_id"] = "park"
    payload["days"][0]["items"][1]["to_place_id"] = "museum"
    payload["days"][0]["items"][1]["polyline"] = polyline.encode([(40.45, -79.96), (40.44, -79.95)])
    report: ValidationReport = validate_draft(DraftTrip.model_validate(payload))
    assert not report.render_ready
    assert any("unrelated transit endpoints" in issue for issue in report.readiness_issues)
    assert any("missing real route" in issue for issue in report.readiness_issues)


def test_missing_coordinates_and_duplicate_snapshot_places(tmp_path: Path) -> None:
    payload: dict[str, Any] = draft_payload()
    payload["days"][0]["items"][1]["mode"] = "train"
    payload["places"]["museum"].pop("lat")
    payload["places"]["museum"].pop("lng")
    draft: DraftTrip = DraftTrip.model_validate(payload)
    report: ValidationReport = validate_draft(draft)
    assert report.structure_valid
    assert not report.render_ready
    assert any("needs coordinates" in issue for issue in report.readiness_issues)
    snapshot: Path = tmp_path / "plans" / "snapshots" / "offline-trip"
    write_trip(draft, snapshot)
    duplicate: Path = snapshot / "places" / "duplicate.json"
    duplicate.write_bytes((snapshot / "places" / "museum.json").read_bytes())
    with pytest.raises(ValueError, match="duplicate place id"):
        DraftStore(tmp_path).get("offline-trip")


@pytest.mark.asyncio
async def test_real_stdio_sdk_offline_planning_trajectory(tmp_path: Path) -> None:
    workspace: Path = tmp_path / "workspace"
    workspace.mkdir()
    cwd: Path = tmp_path / "unrelated-cwd"
    cwd.mkdir()
    (cwd / ".env").write_text("GOOGLE_MAPS_API_KEY=wrong-cwd-secret\n", encoding="utf-8")
    (workspace / ".env").write_text("AMAP_SERVICE_KEY=never-return-this-secret\n", encoding="utf-8")
    # The child cannot open network connections: a passing protocol trajectory
    # therefore proves that reads/writes did not silently enrich via providers.
    guard: Path = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import socket\n"
        "def offline(*args, **kwargs):\n"
        "    raise AssertionError('network access forbidden in MCP workflow')\n"
        "socket.socket.connect = offline\n"
        "socket.socket.connect_ex = offline\n"
        "socket.create_connection = offline\n",
        encoding="utf-8",
    )
    environment: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(guard),
        "GOOGLE_MAPS_API_KEY": "",
        "AMAP_SERVICE_KEY": "",
        "AMAP_JS_KEY": "",
    }
    # Omit the AMAP variable to test explicit-workspace dotenv loading.
    environment.pop("AMAP_SERVICE_KEY")
    parameters: StdioServerParameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "travel_planner.mcp_server", "--workspace", str(workspace)],
        cwd=cwd,
        env=environment,
    )
    async with Client(parameters) as client:
        listed: ListToolsResult = await client.list_tools()
        tools: dict[str, Any] = {tool.name: tool for tool in listed.tools}
        assert set(tools) == {
            "booking_search",
            "plan_orchestrate",
            "plan_check_execution",
            "plan_score_candidates",
            "plan_list",
            "plan_get",
            "plan_create",
            "plan_replace_draft",
            "plan_validate",
            "provider_status",
            "place_resolve",
            "routes_refresh",
            "plan_build",
            "plan_activate",
            "plan_anchor_lodging",
        }
        assert tools["plan_get"].annotations.read_only_hint
        assert not tools["plan_replace_draft"].annotations.open_world_hint
        assert "draft" in tools["plan_replace_draft"].input_schema["properties"]
        assert tools["plan_create"].output_schema
        empty: dict[str, Any] = result_data(await client.call_tool("plan_list"))
        assert empty == {"plans": []}
        providers: dict[str, Any] = result_data(await client.call_tool("provider_status"))
        assert providers["credentials_present"]["AMAP_SERVICE_KEY"]
        assert not providers["credentials_present"]["GOOGLE_MAPS_API_KEY"]
        assert not providers["verified"]
        assert "never-return-this-secret" not in json.dumps(providers)

        created: dict[str, Any] = result_data(
            await client.call_tool("plan_create", {"metadata": metadata().model_dump(mode="json")})
        )
        assert created["validation"]["structure_valid"]
        assert not created["validation"]["render_ready"]
        payload: dict[str, Any] = draft_payload()
        edited: dict[str, Any] = result_data(
            await client.call_tool(
                "plan_replace_draft",
                {
                    "plan_id": "offline-trip",
                    "expected_revision": created["revision"],
                    "draft": payload,
                },
            )
        )
        assert not edited["validation"]["render_ready"]
        assert edited["validation"]["structure_valid"]
        got: dict[str, Any] = result_data(
            await client.call_tool("plan_get", {"plan_id": "offline-trip"})
        )
        assert got["revision"] == edited["revision"]
        # A model-written straight polyline is ignored: geometry is server-owned.
        payload["days"][0]["items"][1]["polyline"] = polyline.encode(
            [(40.44, -79.95), (40.45, -79.96)]
        )
        payload["notes"] = "Forged route attempt"
        ready: dict[str, Any] = result_data(
            await client.call_tool(
                "plan_replace_draft",
                {
                    "plan_id": "offline-trip",
                    "expected_revision": edited["revision"],
                    "draft": payload,
                },
            )
        )
        assert ready["draft"]["notes"] == "Forged route attempt"
        assert ready["draft"]["days"][0]["items"][1]["polyline"] is None
        assert not ready["validation"]["render_ready"]
        report: dict[str, Any] = result_data(
            await client.call_tool("plan_validate", {"plan_id": "offline-trip"})
        )
        assert not report["render_ready"]
        conflict: CallToolResult = await client.call_tool(
            "plan_replace_draft",
            {
                "plan_id": "offline-trip",
                "expected_revision": edited["revision"],
                "draft": payload,
            },
        )
        assert conflict.is_error
        assert "revision_conflict" in str(conflict.content)
        bad_path: CallToolResult = await client.call_tool("plan_get", {"plan_id": "../escape"})
        assert bad_path.is_error
        assert "invalid_id" in str(bad_path.content)
        payload["days"][0]["items"][0]["type"] = "unsupported-item"
        bad_schema: CallToolResult = await client.call_tool(
            "plan_replace_draft",
            {
                "plan_id": "offline-trip",
                "expected_revision": ready["revision"],
                "draft": payload,
            },
        )
        assert bad_schema.is_error
        current: dict[str, Any] = result_data(
            await client.call_tool("plan_get", {"plan_id": "offline-trip"})
        )
        assert current["revision"] == ready["revision"]
        resource: ReadResourceResult = await client.read_resource("travel://plans/offline-trip")
        assert "offline-trip" in str(resource.contents)
        assert "travel://plans" in str((await client.list_resources()).resources)
        prompt: Any = await client.get_prompt("plan_trip_workflow", {"plan_id": "offline-trip"})
        assert "revision_conflict" in str(prompt.messages)
    assert not (cwd / "plans").exists()


def test_plan_list_reports_malformed_snapshots_without_failing(tmp_path: Path) -> None:
    """List every plan, marking malformed legacy snapshots unreadable by class name.

    Args:
        tmp_path (Path): Pytest temporary workspace.
    """
    store: DraftStore = DraftStore(tmp_path)
    store.create(metadata("good"))
    snapshots: Path = tmp_path / "plans" / "snapshots"
    bad_yaml: Path = snapshots / "bad-yaml"
    write_trip(DraftTrip.model_validate(draft_payload("bad-yaml")), bad_yaml)
    (bad_yaml / "trip.yaml").write_text("metadata: [unclosed\nsecret: hidden\n", encoding="utf-8")
    missing_key: Path = snapshots / "missing-key"
    write_trip(DraftTrip.model_validate(draft_payload("missing-key")), missing_key)
    day_file: Path = next((missing_key / "days").glob("*.yaml"))
    day_file.write_text("items: []\n", encoding="utf-8")
    listed: dict[str, Any] = {plan.plan_id: plan for plan in store.list().plans}
    assert set(listed) == {"good", "bad-yaml", "missing-key"}
    assert listed["good"].error is None
    assert listed["bad-yaml"].error == "unreadable_plan: ParserError"
    assert listed["missing-key"].error == "unreadable_plan: KeyError"
    assert "hidden" not in store.list().model_dump_json()


def test_tool_errors_map_malformed_documents_to_sanitized_class_names() -> None:
    """Map YAML and key errors from malformed snapshots to sanitized tool errors."""
    import yaml
    from mcp.server.mcpserver.exceptions import ToolError

    from travel_planner.mcp_server import _expected_errors

    with pytest.raises(ToolError, match=r"^unreadable_plan: KeyError$"):
        with _expected_errors(ToolError):
            raise KeyError("secret-content")
    with pytest.raises(ToolError, match=r"^unreadable_plan: YAMLError$"):
        with _expected_errors(ToolError):
            raise yaml.YAMLError("secret-content")


@pytest.mark.parametrize(
    ("status", "state", "code", "conflict"),
    [
        ("confirmed", None, None, True),
        ("unbooked", "booked", None, True),
        ("confirmed", "booked", None, False),
        ("completed", None, "CONFIRMED", False),
        ("unbooked", None, None, False),
    ],
)
def test_linked_booking_publish_readiness(
    status: str, state: str | None, code: str | None, conflict: bool
) -> None:
    payload = draft_payload()
    payload["days"][0]["items"] = [
        {
            "id": "check-in",
            "title": "Check in",
            "booking_status": status,
            "reservation_id": "lodging",
        }
    ]
    payload["reservations"] = [
        {
            "id": "lodging",
            "type": "lodging",
            "title": "Hotel",
            "metadata": {"booking_state": state},
            "confirmation_code": code,
        }
    ]
    draft = DraftTrip.model_validate(payload)
    result = validate_draft(draft)
    assert result.structure_valid
    assert result.render_ready is not conflict
    if conflict:
        assert "booking status disagrees" in result.readiness_issues[0]

    item = draft.days[0].items[0]
    item.reservation_id = None
    assert validate_draft(draft).render_ready  # Legacy items are not matched by guesswork.
    item.reservation_id = "nonexistent"
    result = validate_draft(draft)
    assert not result.structure_valid
    assert "dangling reservation reference" in result.structural_issues[0]
