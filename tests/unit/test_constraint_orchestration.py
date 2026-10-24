"""Feasible-plan production and independently checked dynamics, not model cleverness."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import polyline
import pytest
import respx
from mcp import Client
from pydantic import ValidationError

from travel_planner.agent_harness import ScriptedModel, ServerPolicy, run_agent
from travel_planner.config import Settings
from travel_planner.execution import check_execution
from travel_planner.mcp_server import build_server
from travel_planner.mcp_workflow import DraftDay, DraftItem, DraftTrip, WorkflowError
from travel_planner.models import (
    BookingStatus,
    Person,
    Place,
    Reservation,
    ReservationType,
    TimeWindow,
    TripMetadata,
)
from travel_planner.orchestration import PlanningRun, PlanOrchestrator
from travel_planner.pipeline import PlanPipeline
from travel_planner.planning_models import (
    DayBoundary,
    MealWindow,
    PlanningProblem,
    Precedence,
    RouteEvidence,
    VisitCandidate,
    VisitWindow,
)
from travel_planner.planning_routes import RouteOracle, RouteQuery, fetch_map_route
from travel_planner.storage import load_trip

ZONE = ZoneInfo("America/New_York")
DAY = date(2026, 11, 3)


def at(hour: int, minute: int = 0) -> datetime:
    """Create a fixture instant in a named local zone.

    Args:
        hour: Local hour.
        minute: Local minute.

    Returns:
        datetime: Aware fixture instant.
    """
    return datetime(2026, 11, 3, hour, minute, tzinfo=ZONE)


def problem() -> PlanningProblem:
    """Supply deliberately disordered candidates without an agent-authored itinerary.

    Returns:
        PlanningProblem: A known-solvable task with two required meals.
    """
    return PlanningProblem(
        days=[
            DayBoundary(
                date=DAY,
                timezone="America/New_York",
                start_place_id="hotel",
                end_place_id="hotel",
                start=at(9),
                end_by=at(20),
                meals=[
                    MealWindow(slot="lunch", start=at(12), end=at(14)),
                    MealWindow(slot="dinner", start=at(18), end=at(20)),
                ],
            )
        ],
        candidates=[
            VisitCandidate(
                id="dinner",
                place_id="dinner",
                title="Dinner",
                meal="dinner",
                duration_seconds=1800,
                windows=[VisitWindow(start=at(18), end=at(19, 30))],
                cost_cents=2000,
            ),
            VisitCandidate(
                id="museum",
                place_id="museum",
                title="Museum",
                required=True,
                duration_seconds=3600,
                windows=[VisitWindow(start=at(9), end=at(11))],
                cost_cents=1500,
            ),
            VisitCandidate(
                id="lunch",
                place_id="lunch",
                title="Lunch",
                meal="lunch",
                duration_seconds=1800,
                windows=[VisitWindow(start=at(12), end=at(14))],
                cost_cents=1000,
            ),
        ],
        budget_cents=5000,
    )


def route(query: RouteQuery, settings: Settings) -> RouteEvidence:
    """Return an explicitly synthetic supplier double; never a live-routing claim.

    Args:
        query: Actual context requested by the scheduler.
        settings: Fixture-only workspace settings.

    Returns:
        RouteEvidence: Deterministic route fixture.
    """
    return RouteEvidence(
        id=query.cache_key(),
        supplier=query.supplier,
        from_place_id=query.from_place_id,
        to_place_id=query.to_place_id,
        origin=query.origin,
        destination=query.destination,
        mode=query.mode,
        requested_departure=query.departure,
        fetched_at=datetime.now(UTC),
        duration_seconds=600,
        distance_meters=750,
        polyline=polyline.encode([query.origin, query.destination]),
        response_sha256=hashlib.sha256(b"SYNTHETIC ROUTE FIXTURE").hexdigest(),
        time_model="static" if query.mode == "walking" else "departure_specific",
    )


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[PlanPipeline, PlanOrchestrator, str]:
    """Create an isolated workspace; production trip data is never touched.

    Args:
        tmp_path: Isolated pytest directory.
        monkeypatch: Environment isolation.

    Returns:
        tuple: Pipeline, fixture-backed orchestrator and initial revision.
    """
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("AMAP_SERVICE_KEY", raising=False)
    (tmp_path / ".env").write_text("GOOGLE_MAPS_API_KEY=fixture-only\n")
    pipeline = PlanPipeline(tmp_path, allow_network=True, max_provider_calls=50)
    metadata = TripMetadata(
        id="trip",
        title="Synthetic fixture",
        start_date=DAY,
        end_date=DAY,
        primary_destination="Pittsburgh",
        timezone_default="America/New_York",
    )
    created = pipeline.store.create(metadata)
    draft = created.draft.model_copy(deep=True)
    draft.places = {
        name: Place(id=name, name=name, lat=40.44 + index * 0.001, lng=-79.95)
        for index, name in enumerate(["hotel", "museum", "lunch", "dinner", "far"])
    }
    draft = DraftTrip.model_validate(draft.model_dump())
    written = pipeline.store.replace("trip", created.revision, draft)
    return pipeline, PlanOrchestrator(pipeline, route_fetcher=route), written.revision


def test_disordered_weak_host_input_produces_feasible_plan(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Application code supplies the full valid trajectory from unordered suggestions."""
    pipeline, orchestrator, revision = app
    outcome = orchestrator.orchestrate("trip", revision, problem())
    assert outcome.status == "feasible", outcome.issues
    assert outcome.render_ready
    assert outcome.check is not None
    assert outcome.check.status == "feasible"
    assert outcome.provider_calls == 4
    assert outcome.check.total_cost_cents == 4500
    current = pipeline.store.get("trip")
    assert current.validation.render_ready
    assert current.validation.execution_status == "feasible"
    assert current.draft.execution is not None
    visits = [
        action.candidate_id
        for day in current.draft.execution.schedule
        for action in day.actions
        if action.kind == "visit"
    ]
    assert visits == ["museum", "lunch", "dinner"]
    artifact = pipeline.plan_build("trip", outcome.revision)
    reloaded = load_trip(Path(artifact.snapshot_directory))
    assert check_execution(reloaded).status == "feasible"
    exported: dict[str, Any] = json.loads(Path(artifact.trip_json).read_text())
    assert all(leg["duration_seconds"] == 600 for leg in exported["legs"][str(DAY)])


def test_same_request_resumes_without_replaying_write(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A lost result can be reconciled with the committed checkpoint."""
    pipeline, orchestrator, revision = app
    first = orchestrator.orchestrate("trip", revision, problem())
    second = orchestrator.orchestrate("trip", revision, problem())
    assert second.status == "feasible"
    assert first.revision == second.revision
    assert first.run_id == second.run_id
    assert pipeline.store.get("trip").revision == first.revision


def test_lost_commit_acknowledgement_is_reconciled(
    app: tuple[PlanPipeline, PlanOrchestrator, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The persisted pre-commit intent recovers a write whose acknowledgement was lost."""
    pipeline, orchestrator, revision = app
    original = PlanningRun.save_outcome

    def lost(self: PlanningRun, outcome: Any) -> None:
        """Simulate interruption after the actual draft write."""
        raise RuntimeError("lost acknowledgement")

    monkeypatch.setattr(PlanningRun, "save_outcome", lost)
    with pytest.raises(RuntimeError, match="lost acknowledgement"):
        orchestrator.orchestrate("trip", revision, problem())
    committed = pipeline.store.get("trip").revision
    assert committed != revision
    monkeypatch.setattr(PlanningRun, "save_outcome", original)
    recovered = orchestrator.orchestrate("trip", revision, problem())
    assert recovered.status == "feasible"
    assert recovered.revision == committed
    assert recovered.provider_calls == 0


def test_concurrent_correction_survives_provider_work(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Slow supplier work cannot overwrite a newer human/draft correction."""
    pipeline, _, revision = app
    touched = False

    def racing(query: RouteQuery, settings: Settings) -> RouteEvidence:
        """Inject a concurrent ordinary edit during route acquisition."""
        nonlocal touched
        if not touched:
            touched = True
            current = pipeline.store.get("trip")
            edited = current.draft.model_copy(deep=True)
            edited.notes = "Concurrent correction"
            pipeline.store.replace("trip", current.revision, edited)
        return route(query, settings)

    result = PlanOrchestrator(pipeline, route_fetcher=racing).orchestrate(
        "trip", revision, problem()
    )
    assert result.status == "revision_conflict"
    assert pipeline.store.get("trip").draft.notes == "Concurrent correction"
    assert pipeline.store.get("trip").draft.execution is None


@pytest.mark.anyio
async def test_real_mcp_sdk_constructs_and_checks_trajectory(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A minimal MCP client needs no reasoning about schedule order or route arithmetic."""
    pipeline, _, revision = app
    server = build_server(
        pipeline.store.workspace,
        allow_network=True,
        max_provider_calls=50,
        planning_route_fetcher=route,
    )
    async with Client(server) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert {"plan_orchestrate", "plan_check_execution", "plan_score_candidates"} <= tools
        result = await client.call_tool(
            "plan_orchestrate",
            {
                "plan_id": "trip",
                "expected_revision": revision,
                "problem": problem().model_dump(mode="json"),
            },
        )
        assert not result.is_error, result.content
        assert result.structured_content["status"] == "feasible"
        checked = await client.call_tool("plan_check_execution", {"plan_id": "trip"})
        assert not checked.is_error
        assert checked.structured_content["status"] == "feasible"


@pytest.mark.anyio
async def test_scripted_host_completes_unscheduled_problem_over_real_stdio(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
    tmp_path: Path,
) -> None:
    """A reasoning-free host produces a valid itinerary from cached fixture evidence."""
    pipeline, orchestrator, revision = app
    seeded = orchestrator.orchestrate("trip", revision, problem())
    current = pipeline.store.get("trip")
    unscheduled = current.draft.model_copy(deep=True)
    unscheduled.days = []
    assert unscheduled.execution is not None
    unscheduled.execution.schedule = []
    unscheduled.execution.omitted_candidates = [candidate.id for candidate in problem().candidates]
    starting = pipeline.store.replace("trip", seeded.revision, unscheduled, trusted_routes=True)
    guard = tmp_path / "offline-network-guard"
    guard.mkdir()
    source_proof = tmp_path / "stdio-server-source.txt"
    (guard / "sitecustomize.py").write_text(
        "import socket\nimport importlib.util\nfrom pathlib import Path\n"
        f"Path({str(source_proof)!r}).write_text(importlib.util.find_spec('travel_planner.mcp_server').origin)\n"
        "def deny(*args, **kwargs):\n"
        "    raise RuntimeError('offline fixture: network forbidden')\n"
        "socket.socket.connect=deny\n"
        "socket.create_connection=deny\n"
    )
    script = ScriptedModel(
        [
            {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "schedule",
                        "name": "plan_orchestrate",
                        "input": {
                            "plan_id": "trip",
                            "expected_revision": starting.revision,
                            "problem": problem().model_dump(mode="json"),
                        },
                    }
                ]
            },
            {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "check",
                        "name": "plan_check_execution",
                        "input": {"plan_id": "trip"},
                    }
                ]
            },
            {"content": [{"type": "text", "text": "Synthetic offline orchestration complete."}]},
        ]
    )
    result = await run_agent(
        "Construct the candidate problem; synthetic evidence only",
        script,
        pipeline.store.workspace,
        policy=ServerPolicy(allow_network=True),
        server_environment={
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": os.pathsep.join((str(guard), str(Path(__file__).resolve().parents[2]))),
            "GOOGLE_MAPS_API_KEY": "fixture-only",
        },
    )
    assert result.status == "final", result.answer
    assert source_proof.read_text() == str(
        Path(__file__).resolve().parents[2] / "travel_planner" / "mcp_server.py"
    )
    assert result.evidence["trip"]["execution_check"]["status"] == "feasible"
    assert result.evidence["trip"]["execution_revision"] == pipeline.store.get("trip").revision
    assert pipeline.store.get("trip").validation.render_ready


@pytest.mark.parametrize(
    "mutation", ["clock", "place", "duration", "remove", "contract", "reorder"]
)
def test_ordinary_edit_cannot_forge_execution_success(
    app: tuple[PlanPipeline, PlanOrchestrator, str], mutation: str
) -> None:
    """Source edits are checked against server-owned physical evidence."""
    pipeline, orchestrator, revision = app
    first = orchestrator.orchestrate("trip", revision, problem())
    current = pipeline.store.get("trip")
    draft = current.draft.model_copy(deep=True)
    if mutation == "clock":
        draft.days[0].items[0].scheduled_start += timedelta(minutes=1)
    elif mutation == "place":
        draft.places["museum"].lat += 0.01
    elif mutation == "duration":
        draft.days[0].items[1].duration_seconds += 1
    elif mutation == "remove":
        draft.days[0].items.pop(1)
    elif mutation == "reorder":
        draft.days[0].items[0], draft.days[0].items[1] = (
            draft.days[0].items[1],
            draft.days[0].items[0],
        )
    else:
        draft.execution = None
        draft.days[0].items.pop(1)
    changed = pipeline.store.replace("trip", first.revision, draft)
    assert changed.draft.execution is not None
    if mutation == "duration":
        assert (
            changed.draft.days[0].items[1].duration_seconds
            == current.draft.days[0].items[1].duration_seconds
        )
        assert changed.validation.execution_status == "feasible"
        return
    assert changed.validation.execution_status == "invalid"
    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_build("trip", changed.revision)


def test_optional_impossible_detour_is_omitted(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A locally attractive stop must not prevent required meals or the endpoint."""
    _, orchestrator, revision = app
    value = problem()
    value.candidates.insert(
        0,
        VisitCandidate(
            id="too-long",
            place_id="far",
            title="Impossible detour",
            duration_seconds=7200,
            windows=[VisitWindow(start=at(9), end=at(10))],
            utility=100,
            cost_cents=0,
        ),
    )
    result = orchestrator.orchestrate("trip", revision, value)
    assert result.status == "feasible"
    assert result.omitted_candidates == ["too-long"]


def test_unknown_prices_remain_unknown_without_a_budget(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """An executable trajectory is not permission to invent zero-dollar offers."""
    pipeline, orchestrator, revision = app
    value = problem()
    value.budget_cents = None
    for candidate in value.candidates:
        candidate.cost_cents = None
    result = orchestrator.orchestrate("trip", revision, value)
    assert result.status == "feasible"
    assert result.check is not None
    assert result.check.total_cost_cents is None
    visits = [
        item
        for item in pipeline.store.get("trip").draft.days[0].items
        if item.type.value in {"activity", "meal"}
    ]
    assert all(item.cost_total is None for item in visits)


def test_execution_feasibility_does_not_hide_missing_booking_comparisons(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Report physical feasibility separately from publication/research completeness."""
    pipeline, orchestrator, revision = app
    current = pipeline.store.get("trip")
    draft = current.draft.model_copy(deep=True)
    draft.preferences["min_options_per_booking"] = 2
    draft.days = [DraftDay(date=DAY, primary_timezone="America/New_York")]
    draft.reservations = [
        Reservation(
            id="lodging",
            type=ReservationType.LODGING,
            title="Synthetic booking fixture",
            cost_total=0,
            place_id="hotel",
            related_day_dates=[DAY],
        )
    ]
    changed = pipeline.store.replace("trip", revision, draft)
    outcome = orchestrator.orchestrate("trip", changed.revision, problem())
    assert outcome.status == "feasible"
    assert not outcome.render_ready
    assert outcome.readiness_issues
    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_build("trip", outcome.revision)


def test_vehicle_cannot_appear_after_a_walking_leg(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Search backtracks to bring the car instead of teleporting it to the museum."""
    pipeline, _, revision = app
    value = problem()
    value.days[0].modes = ["walking", "driving"]
    value.days[0].vehicle_place_id = "hotel"
    value.days[0].vehicle_end_place_id = "hotel"
    value.days[0].transport_cost_cents = {"driving": 0}

    def constrained(query: RouteQuery, settings: Settings) -> RouteEvidence:
        """Make a particular pedestrian connection miss the required lunch."""
        result = route(query, settings)
        if (
            query.from_place_id == "museum"
            and query.to_place_id == "lunch"
            and query.mode == "walking"
        ):
            result.duration_seconds = 24 * 3600
        return result

    result = PlanOrchestrator(pipeline, route_fetcher=constrained).orchestrate(
        "trip", revision, value
    )
    assert result.status == "feasible", result.issues
    execution = pipeline.store.get("trip").draft.execution
    assert execution is not None
    first = next(action for action in execution.schedule[0].actions if action.kind == "travel")
    assert first.mode == "driving"
    assert check_execution(pipeline.store.get("trip").draft).status == "feasible"


def test_multi_day_boundaries_create_consistent_lodging(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Each day's actual final place becomes the next morning's initial place."""
    pipeline, orchestrator, revision = app
    current = pipeline.store.get("trip")
    draft = current.draft.model_copy(deep=True)
    draft.metadata.end_date += timedelta(days=1)
    updated = pipeline.store.replace("trip", revision, draft)
    value = problem()
    value.budget_cents = 10000
    value.lodging_by_night = {DAY: "hotel"}
    second = value.days[0].model_copy(deep=True)
    second.date += timedelta(days=1)
    second.start += timedelta(days=1)
    second.end_by += timedelta(days=1)
    for meal in second.meals:
        meal.start += timedelta(days=1)
        meal.end += timedelta(days=1)
    value.days.append(second)
    for candidate in list(value.candidates):
        duplicate = candidate.model_copy(deep=True)
        duplicate.id += "-next-day"
        for window in duplicate.windows:
            window.start += timedelta(days=1)
            window.end += timedelta(days=1)
        value.candidates.append(duplicate)
    result = orchestrator.orchestrate("trip", updated.revision, value)
    assert result.status == "feasible", result.issues
    written = pipeline.store.get("trip")
    assert written.validation.render_ready
    assert written.draft.bases[0].place_ref == "hotel"
    assert len(written.draft.days) == 2
    moved = written.draft.model_copy(deep=True)
    moved.bases[0].place_ref = "far"
    edited = pipeline.store.replace("trip", written.revision, moved)
    assert edited.validation.execution_status == "invalid"
    assert not edited.validation.render_ready


def test_replanning_preserves_booked_identity_metadata_and_locks(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Confirmed bookings survive repeated commits and cannot become optional."""
    pipeline, orchestrator, revision = app
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    draft.days = [
        DraftDay(
            date=DAY,
            primary_timezone="America/New_York",
            items=[
                DraftItem(
                    id="museum-booking",
                    title="Booked museum",
                    place_id="museum",
                    booking_status=BookingStatus.CONFIRMED,
                    confirmation_code="FIXTURE-123",
                    booking_url="https://example.test/booking",
                    notes="Keep reservation details",
                    cost_total=15,
                    time_window=TimeWindow(
                        start=at(9, 10).time().replace(tzinfo=None), duration_minutes=60
                    ),
                )
            ],
        )
    ]
    changed = pipeline.store.replace("trip", revision, draft)
    value = problem()
    value.candidates[1].source_item_id = "museum-booking"
    value.candidates[1].windows = [VisitWindow(start=at(9, 10), end=at(10, 10))]
    for _ in range(2):
        outcome = orchestrator.orchestrate("trip", changed.revision, value)
        assert outcome.status == "feasible", outcome.issues
        changed = pipeline.store.get("trip")
        item = next(item for item in changed.draft.days[0].items if item.id == "museum-booking")
        assert item.booking_status == BookingStatus.CONFIRMED
        assert item.confirmation_code == "FIXTURE-123"
        assert item.booking_url == "https://example.test/booking"
        assert item.notes == "Keep reservation details"
    value.candidates[1].required = False
    with pytest.raises(WorkflowError, match="preserve required status"):
        orchestrator.orchestrate("trip", changed.revision, value)


@pytest.mark.parametrize("mutation", ["restaurant", "flight", "booking", "timezone", "dates"])
def test_edit_recheck_reconciles_live_trip_constraints(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
    mutation: str,
) -> None:
    """Later edits cannot retain certification by leaving the witness untouched."""
    pipeline, orchestrator, revision = app
    result = orchestrator.orchestrate("trip", revision, problem())
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    if mutation in {"restaurant", "flight"}:
        draft.reservations.append(
            Reservation(
                id="new-booking",
                type=ReservationType(mutation),
                title="Synthetic reservation",
                cost_total=400,
                place_id="lunch",
                related_day_dates=[DAY],
            )
        )
    elif mutation == "booking":
        next(
            item for item in draft.days[0].items if item.id == "visit-museum"
        ).booking_status = BookingStatus.CONFIRMED
    elif mutation == "timezone":
        draft.days[0].primary_timezone = "Asia/Tokyo"
    else:
        draft.metadata.end_date += timedelta(days=3)
    edited = pipeline.store.replace("trip", result.revision, draft)
    checked = orchestrator.check("trip")
    assert checked.status == "invalid", checked
    assert checked.revision == edited.revision
    assert not edited.validation.render_ready
    with pytest.raises(WorkflowError, match="not_render_ready"):
        pipeline.plan_build("trip", edited.revision)


def test_reservation_cost_must_match_whole_party_candidate(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A required restaurant cannot hide its recorded price behind a cheaper candidate."""
    pipeline, orchestrator, revision = app
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    draft.days = [DraftDay(date=DAY, primary_timezone="America/New_York")]
    draft.reservations.append(
        Reservation(
            id="meal-booking",
            type=ReservationType.RESTAURANT,
            title="Booked lunch",
            cost_total=400,
            place_id="lunch",
            related_day_dates=[DAY],
        )
    )
    edited = pipeline.store.replace("trip", revision, draft)
    value = problem()
    value.candidates[2].required = True
    value.candidates[2].reservation_id = "meal-booking"
    with pytest.raises(WorkflowError, match="candidate price differs"):
        orchestrator.orchestrate("trip", edited.revision, value)


def test_per_person_booking_remains_sensitive_to_party_size_after_replan(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Rendering never turns a per-person booking into a frozen party-total override."""
    pipeline, orchestrator, revision = app
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    draft.people = [Person(id=str(i), name=f"Fixture {i}") for i in range(2)]
    draft.days = [
        DraftDay(
            date=DAY,
            primary_timezone="America/New_York",
            items=[
                DraftItem(
                    id="booked-museum",
                    title="Museum",
                    place_id="museum",
                    booking_status=BookingStatus.CONFIRMED,
                    cost_estimate_per_person=7.5,
                    time_window=TimeWindow(
                        start=at(9, 10).time().replace(tzinfo=None), duration_minutes=60
                    ),
                )
            ],
        )
    ]
    changed = pipeline.store.replace("trip", revision, draft)
    value = problem()
    value.candidates[1].source_item_id = "booked-museum"
    value.candidates[1].windows = [VisitWindow(start=at(9, 10), end=at(10, 10))]
    result = orchestrator.orchestrate("trip", changed.revision, value)
    assert result.status == "feasible", result.issues
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    assert (
        next(item for item in draft.days[0].items if item.id == "booked-museum").cost_total is None
    )
    draft.people.append(Person(id="third", name="Third fixture"))
    edited = pipeline.store.replace("trip", result.revision, draft)
    assert orchestrator.check("trip").status == "invalid"
    assert not edited.validation.render_ready
    with pytest.raises(WorkflowError, match="candidate price differs"):
        orchestrator.orchestrate("trip", edited.revision, value)


def test_lodging_booking_matches_occupied_nights_on_admission_and_edit(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A declared hotel cannot contradict an existing lodging reservation."""
    pipeline, orchestrator, revision = app
    next_day = DAY + timedelta(days=1)
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    draft.metadata.end_date = next_day
    draft.days = [
        DraftDay(date=day, primary_timezone="America/New_York") for day in (DAY, next_day)
    ]
    draft.reservations = [
        Reservation(
            id="stay",
            type=ReservationType.LODGING,
            title="Booked stay",
            place_id="far",
            related_day_dates=[DAY],
            cost_total=0,
        )
    ]
    changed = pipeline.store.replace("trip", revision, draft)
    value = PlanningProblem(
        days=[
            DayBoundary(
                date=day,
                timezone="America/New_York",
                start_place_id="hotel",
                end_place_id="hotel",
                start=at(9) + timedelta(days=offset),
                end_by=at(10) + timedelta(days=offset),
                meals=[],
            )
            for offset, day in enumerate((DAY, next_day))
        ],
        candidates=[],
        lodging_by_night={DAY: "hotel"},
    )
    with pytest.raises(WorkflowError, match="booked lodging differs"):
        orchestrator.orchestrate("trip", changed.revision, value)
    draft.reservations[0].place_id = "hotel"
    changed = pipeline.store.replace("trip", changed.revision, draft)
    result = orchestrator.orchestrate("trip", changed.revision, value)
    assert result.status == "feasible", result.issues
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    draft.reservations[0].place_id = "far"
    edited = pipeline.store.replace("trip", result.revision, draft)
    assert orchestrator.check("trip").status == "invalid"
    assert not edited.validation.render_ready


@pytest.mark.parametrize("reverse", [False, True])
def test_source_alias_collisions_are_admission_errors_in_both_orders(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
    reverse: bool,
) -> None:
    """Source IDs may not shadow another candidate or its rendered item ID."""
    _, orchestrator, revision = app
    value = problem()
    extra = value.candidates[1].model_copy(update={"id": "extra", "source_item_id": "museum"})
    value.candidates.append(extra)
    if reverse:
        value.candidates.reverse()
    with pytest.raises(ValidationError, match="unambiguous"):
        PlanningProblem.model_validate(value.model_dump())
    with pytest.raises(WorkflowError, match="ambiguous source item alias"):
        orchestrator.orchestrate("trip", revision, value)


@pytest.mark.parametrize("mutation", ["currency", "categories", "ceiling", "buffer"])
def test_budget_contract_does_not_ignore_changed_units_or_limits(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
    mutation: str,
) -> None:
    """Unsupported currencies/categories and tighter spendable budgets fail explicitly."""
    pipeline, orchestrator, revision = app
    draft = pipeline.store.get("trip").draft.model_copy(deep=True)
    if mutation == "currency":
        draft.metadata.currency = "CNY"
    elif mutation == "categories":
        draft.budget.by_category_caps = {"food": 5}
    else:
        draft.budget.total_ceiling_usd = 50
        draft.budget.buffer_pct = 0.1 if mutation == "buffer" else 0
    edited = pipeline.store.replace("trip", revision, draft)
    value = problem()
    if mutation == "ceiling":
        value.budget_cents = None
    with pytest.raises(WorkflowError, match="currency|category|ceiling"):
        orchestrator.orchestrate("trip", edited.revision, value)


def test_bounded_resume_checkpoints_negative_routes_and_makes_progress(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Failed bus queries are not repeatedly charged before reaching usable walking routes."""
    pipeline, _, revision = app
    pipeline.max_provider_calls = 3
    calls: list[str] = []

    def some_modes_fail(query: RouteQuery, settings: Settings) -> RouteEvidence | None:
        """Expose unavailable bus routes and usable walking routes."""
        calls.append(query.cache_key())
        return None if query.mode == "bus" else route(query, settings)

    orchestrator = PlanOrchestrator(pipeline, route_fetcher=some_modes_fail)
    value = problem()
    value.days[0].modes = ["bus", "walking"]
    value.days[0].transport_cost_cents = {"bus": 0}
    for _ in range(8):
        result = orchestrator.orchestrate("trip", revision, value)
        if result.status == "feasible":
            break
        assert result.status == "evidence_incomplete"
        assert pipeline.store.get("trip").revision == revision
    assert result.status == "feasible", result.issues
    assert len(calls) == len(set(calls))
    assert result.render_ready


def test_negative_routes_refresh_only_when_explicitly_requested(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Transient supplier failures can be refreshed without discarding successful evidence."""
    pipeline, _, revision = app
    available = False

    def transient(query: RouteQuery, settings: Settings) -> RouteEvidence | None:
        """Simulate a supplier becoming available again."""
        return route(query, settings) if available else None

    orchestrator = PlanOrchestrator(pipeline, route_fetcher=transient)
    assert orchestrator.orchestrate("trip", revision, problem()).status == "evidence_incomplete"
    available = True
    cached = orchestrator.orchestrate("trip", revision, problem())
    assert cached.status == "evidence_incomplete"
    assert cached.provider_calls == 0
    refreshed = orchestrator.orchestrate("trip", revision, problem(), retry_failed_routes=True)
    assert refreshed.status == "feasible", refreshed.issues


def test_search_budget_exhaustion_is_not_claimed_resumable(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """A non-checkpointed search frontier has a distinct actionable outcome."""
    pipeline, _, revision = app
    result = PlanOrchestrator(pipeline, route_fetcher=route, max_search_nodes=1).orchestrate(
        "trip",
        revision,
        problem(),
    )
    assert result.status == "search_exhausted"
    assert "search_node_limit" in result.issues


def test_required_infeasible_visit_does_not_mutate_draft(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Failure to construct a witness is reported without publishing a broken plan."""
    pipeline, orchestrator, revision = app
    value = problem()
    value.candidates[1].duration_seconds = 10 * 3600
    result = orchestrator.orchestrate("trip", revision, value)
    assert result.status == "not_found"
    assert pipeline.store.get("trip").revision == revision


def test_precedence_is_enforced_not_only_list_order(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """An impossible explicit ordering cannot be ignored by a weak host."""
    pipeline, orchestrator, revision = app
    value = problem()
    value.precedence = [Precedence(before="dinner", after="museum")]
    result = orchestrator.orchestrate("trip", revision, value)
    assert result.status == "not_found"
    assert pipeline.store.get("trip").revision == revision


def test_missing_meal_contract_is_rejected(app: tuple[PlanPipeline, PlanOrchestrator, str]) -> None:
    """Forgetting meal requirements is not a route to an unearned feasible label."""
    _, orchestrator, revision = app
    value = problem()
    value.days[0].meals = []
    with pytest.raises(WorkflowError, match="missing lunch"):
        orchestrator.orchestrate("trip", revision, value)


def test_missing_cost_is_evidence_incomplete(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Unknown prices cannot be treated as zero under a total budget."""
    _, orchestrator, revision = app
    value = problem()
    value.candidates[1].cost_cents = None
    result = orchestrator.orchestrate("trip", revision, value)
    assert result.status == "evidence_incomplete"
    assert any("cost" in issue for issue in result.issues)


def test_offline_and_budget_exhaustion_do_not_prove_infeasibility(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Operational limits remain distinct from a mathematical lack of a solution."""
    pipeline, orchestrator, revision = app
    pipeline.allow_network = False
    result = orchestrator.orchestrate("trip", revision, problem())
    assert result.status == "evidence_incomplete"
    assert result.provider_calls == 0
    assert "network_disabled" in result.issues
    pipeline.allow_network = True
    pipeline.max_provider_calls = 1
    partial = orchestrator.orchestrate("trip", revision, problem())
    assert partial.status == "evidence_incomplete"
    assert partial.provider_calls == 1
    pipeline.max_provider_calls = 50
    resumed = orchestrator.orchestrate("trip", revision, problem())
    assert resumed.status == "feasible"
    assert resumed.cache_hits > 0


def test_daily_teleport_and_naive_time_are_schema_errors() -> None:
    """Boundary states require absolute time and physical overnight continuity."""
    value = problem().model_dump(mode="json")
    value["days"][0]["start"] = "2026-11-03T09:00:00"
    with pytest.raises(ValidationError):
        PlanningProblem.model_validate(value)


def test_departure_specific_cache_does_not_reuse_another_time(
    app: tuple[PlanPipeline, PlanOrchestrator, str],
) -> None:
    """Time-dependent dynamics are keyed by actual departure, not only endpoints."""
    pipeline, _, _ = app
    places = pipeline.store.get("trip").draft.places
    oracle = RouteOracle(
        places, pipeline.settings(), "google", allow_network=True, max_calls=10, fetcher=route
    )
    assert oracle.get("hotel", "museum", "driving", at(9)) is not None
    assert oracle.get("hotel", "museum", "driving", at(10)) is not None
    assert oracle.calls == 2
    assert oracle.get("hotel", "museum", "walking", at(9)) is not None
    assert oracle.get("hotel", "museum", "walking", at(10)) is not None
    assert oracle.calls == 3
    assert oracle.cache_hits == 1


@respx.mock
def test_google_actual_response_controls_duration_and_preserves_hash() -> None:
    """Parse supplier duration rather than calculating from supplied coordinates."""
    query = RouteQuery(
        supplier="google",
        from_place_id="a",
        to_place_id="b",
        origin=(40.44, -79.95),
        destination=(40.45, -79.95),
        mode="driving",
        departure=at(9),
    )
    raw = {
        "status": "OK",
        "routes": [
            {
                "overview_polyline": {"points": "encoded"},
                "legs": [
                    {
                        "duration": {"value": 999},
                        "duration_in_traffic": {"value": 1234},
                        "distance": {"value": 100},
                    }
                ],
            }
        ],
    }
    request = respx.get("https://maps.googleapis.com/maps/api/directions/json").mock(
        return_value=httpx.Response(200, json=raw)
    )
    evidence = fetch_map_route(query, Settings(GOOGLE_MAPS_API_KEY="fixture-only", _env_file=None))
    assert evidence is not None
    assert evidence.duration_seconds == 1234
    assert (
        evidence.response_sha256
        == hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
    )
    assert request.calls[0].request.url.params["departure_time"] == str(int(at(9).timestamp()))
