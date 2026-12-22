"""Replay a fictional six-day Taiwan loop. No order, pin, or date from a private plan."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import polyline
import pytest
import respx
from mcp import Client

from travel_planner.config import Settings
from travel_planner.field_workflow import field_operation
from travel_planner.mcp_server import build_server
from travel_planner.mcp_workflow import DraftTrip, PlanView, WorkflowError, validate_draft
from travel_planner.models import (
    BookingStatus,
    Day,
    Item,
    ItemType,
    Luggage,
    TimeWindow,
    TransitMode,
    Trip,
)
from travel_planner.pipeline import ActivationResult, PlanPipeline
from travel_planner.planning_models import PlanningOutcome, PlanningProblem, RouteEvidence
from travel_planner.planning_routes import RouteOracle, RouteQuery
from travel_planner.replanning import ReplanRequest
from travel_planner.scheduler import TrajectorySearch
from travel_planner.storage import load_trip
from travel_planner.tickets import ticket_issues
from travel_planner.time_engine import compute_gaps_for_day
from travel_planner.weather import WeatherRequest, day_weather, refresh_weather

ZONE: ZoneInfo = ZoneInfo("Asia/Taipei")
START: date = date(2032, 3, 1)
POINTS: dict[str, tuple[float, float]] = {
    key: (23.50 + i * 0.01, 120.50 + i * 0.01)
    for i, key in enumerate(
        ("home", "gateway", "rail", "ridge", "forest", "trail", "inn", "food", "gallery")
    )
}


def at(n: int, clock: str) -> datetime:
    """Return one local timestamp in the fictional journey."""
    return datetime.fromisoformat(f"{START + timedelta(days=n)}T{clock}").replace(tzinfo=ZONE)


def loop() -> DraftTrip:
    """Build a synthetic open-jaw flight, rail, mountain bus, trail and city journey."""
    orders: list[dict[str, Any]] = []

    def leg(i: int, key: str, mode: str, a: str, b: str, t: str, u: str) -> dict[str, Any]:
        """Supply explicit timetable evidence or an offline test polyline."""
        obj: dict[str, Any] = dict(
            id=key,
            title=key,
            type="flight" if mode == "flight" else "transit",
            mode=mode,
            from_place_id=a,
            to_place_id=b,
            place_id=b,
            scheduled_start=at(i, t),
            scheduled_end=at(i, u),
        )
        if mode in ("train", "flight"):
            orders.append(
                dict(id=key, type=obj["type"], title=key, metadata={"booking_state": "booked"})
            )
            obj.update(booking_status="confirmed", reservation_id=key, vehicle_id="SIM-" + key)
        else:
            obj["polyline"] = polyline.encode([POINTS[a], POINTS[b]])
        return obj

    def stop(key: str, pid: str) -> dict[str, Any]:
        """Return a named anchor."""
        return dict(id=key, title=key, place_id=pid)

    rows: list[list[dict[str, Any]]] = [
        [
            stop("start", "home"),
            leg(0, "inbound", "flight", "home", "gateway", "08:00", "09:30"),
            leg(0, "express", "train", "gateway", "rail", "11:00", "12:00"),
            stop("rail-night", "rail"),
        ],
        [leg(1, "ascent", "bus", "rail", "ridge", "07:00", "10:00"), stop("ridge-night", "ridge")],
        [
            leg(2, "branch", "train", "ridge", "forest", "09:00", "09:07"),
            leg(2, "out", "walking", "forest", "trail", "09:12", "10:30"),
            stop("bridge", "trail"),
            leg(2, "back", "walking", "trail", "forest", "11:30", "12:05"),
            leg(2, "return", "train", "forest", "ridge", "13:30", "13:37"),
            stop("sleep", "ridge"),
        ],
        [
            stop("breakfast", "ridge"),
            stop("swap", "ridge"),
            stop("leave-bags", "ridge"),
            dict(**stop("dinner", "ridge"), time_window={"start": "18:00"}),
        ],
        [
            leg(4, "descent", "bus", "ridge", "inn", "08:00", "11:30"),
            dict(**stop("arrived", "inn"), done=True),
            stop("old-stop", "inn"),
            dict(**stop("meet", "inn"), time_window={"start": "15:00"}, booking_status="reserved"),
        ],
        [
            leg(5, "airport-link", "train", "inn", "gateway", "08:00", "09:00"),
            leg(5, "outbound", "flight", "gateway", "home", "11:00", "12:30"),
            stop("end", "home"),
        ],
    ]
    return DraftTrip.model_validate(
        dict(
            metadata=dict(
                id="island",
                title="Island replay",
                start_date=START,
                end_date=START + timedelta(days=5),
                primary_destination="Taiwan",
                timezone_default=ZONE.key,
            ),
            people=[dict(id=k, name=k, interests=[k]) for k in ("food", "art")],
            places={k: dict(id=k, name=k, lat=v[0], lng=v[1]) for k, v in POINTS.items()},
            reservations=orders,
            bases=[
                dict(name=p, place_ref=p, nights=[START + timedelta(days=i)])
                for i, p in enumerate(("rail", "ridge", "ridge", "ridge", "inn"))
            ],
            days=[
                dict(
                    date=START + timedelta(days=i),
                    primary_timezone=ZONE.key,
                    title=f"Island day {i + 1}",
                    items=items,
                )
                for i, items in enumerate(rows)
            ],
        )
    )


def route(q: RouteQuery, settings: Settings) -> RouteEvidence:
    """Return a deterministic test response without contacting a supplier."""
    return RouteEvidence(
        id=q.cache_key(),
        supplier=q.supplier,
        from_place_id=q.from_place_id,
        to_place_id=q.to_place_id,
        origin=q.origin,
        destination=q.destination,
        mode=q.mode,
        requested_departure=q.departure,
        fetched_at=q.departure,
        duration_seconds=900 if q.mode == "walking" else 300,
        distance_meters=1000,
        polyline=polyline.encode([q.origin, q.destination]),
        response_sha256="a" * 64,
        time_model="static" if q.mode == "walking" else "departure_specific",
    )


def seed(tmp_path: Path) -> tuple[PlanPipeline, PlanView]:
    """Create a private workspace with synthetic routes; no live user data."""
    (tmp_path / ".env").write_text("GOOGLE_MAPS_API_KEY=fixture-only\n")
    pipe: PlanPipeline = PlanPipeline(tmp_path, allow_network=True, max_provider_calls=20)
    trip: DraftTrip = loop()
    base: PlanView = pipe.store.create(trip.metadata)
    view: PlanView = pipe.store.replace("island", base.revision, trip, trusted_routes=True)
    assert view.validation.render_ready, view.validation
    return pipe, view


def report() -> ReplanRequest:
    """Report an early arrival with 120 minutes before the next commitment."""
    return ReplanRequest.model_validate(
        dict(
            operation="replan",
            now=at(4, "12:45"),
            place_id="inn",
            after_id="arrived",
            before_id="meet",
            buffer_minutes=15,
            skip_ids=["old-stop"],
            travelers=["art"],
            modes=["walking", "taxi"],
            luggage={"pieces": 2, "stored_at": "inn"},
            candidates=[
                dict(
                    id=k,
                    place_id=p,
                    title=p,
                    tags=[k],
                    duration_seconds=1800,
                    windows=[{"start": at(4, "12:00"), "end": at(4, "15:00")}],
                )
                for k, p in (("food", "food"), ("art", "gallery"))
            ],
        )
    )


@pytest.mark.anyio
async def test_mcp_six_day_replay(tmp_path: Path, pdf_renderer: list[Path]) -> None:
    """Exercise preview, actual build, activation, both PDF jobs and undo via MCP."""
    pipe: PlanPipeline
    view: PlanView
    pipe, view = seed(tmp_path)
    async with Client(
        build_server(
            tmp_path, allow_network=True, max_provider_calls=20, planning_route_fetcher=route
        )
    ) as client:
        args: dict[str, Any] = dict(plan_id="island", expected_revision=view.revision)
        reply = await client.call_tool(
            "plan_orchestrate", dict(**args, problem=report().model_dump(mode="json"))
        )
        assert not reply.is_error, reply.content
        preview: PlanningOutcome = PlanningOutcome.model_validate(reply.structured_content)
        assert preview.status == "preview", preview
        assert preview.available_minutes == 120
        assert preview.spare_minutes == 60
        assert preview.suggestions[0].startswith("gallery")
        assert pipe.store.get("island").revision == view.revision
        assert not (tmp_path / "plans/current.yaml").exists()
        result = await client.call_tool("plan_activate", dict(**args, change_id=preview.run_id))
        assert not result.is_error, result.content
        live: ActivationResult = ActivationResult.model_validate(result.structured_content)
        assert live.undo_id
        assert live.pdf_exports
        assert live.pdf_exports.locales == {"zh": "ready", "en": "ready"}
        assert len(pdf_renderer) == 2
        read: Trip = load_trip(Path(live.snapshot_directory))
        assert len(read.days) == 6
        assert read.reservations == view.draft.reservations
        assert read.days[4].items[-1].id == "meet"
        assert read.days[4].completed_through == "arrived"
        assert read.days[4].changes == preview.changes
        bundle: dict[str, Any] = json.loads(
            (Path(live.artifact_directory) / "output/data/trip.json").read_text()
        )
        items: list[dict[str, Any]] = bundle["trip"]["days"][4]["items"]
        assert "old-stop" not in {i["id"] for i in items}
        assert [i["to_place_id"] for i in items if i["mode"] == "walking" and i["polyline"]] == [
            "gallery",
            "inn",
        ]
        assert items[2]["luggage"]["stored_at"] == "inn"
        assert pipe.store.get("island").draft.days[:4] == view.draft.days[:4]
        stale = await client.call_tool("plan_activate", dict(**args, change_id=preview.run_id))
        assert stale.is_error
        undone = await client.call_tool(
            "plan_activate",
            dict(plan_id="island", expected_revision=live.revision, change_id=live.undo_id),
        )
        assert not undone.is_error, undone.content
        assert pipe.store.get("island").draft == view.draft
        assert len(pdf_renderer) == 4


def test_bags_preferences_and_conflicts(tmp_path: Path) -> None:
    """Switch participants and custody; reject stale changes and wrong branches."""
    pipe: PlanPipeline
    view: PlanView
    pipe, view = seed(tmp_path)
    req: ReplanRequest = report()
    req.travelers = ["food"]
    req.luggage = Luggage(pieces=2)
    preview: PlanningOutcome = field_operation(pipe, "island", view.revision, req, fetcher=route)
    assert preview.suggestions[0].startswith("food")
    assert preview.spare_minutes == 80
    req.modes = ["walking"]
    blocked: PlanningOutcome = field_operation(pipe, "island", view.revision, req, fetcher=route)
    assert blocked.status == "not_found"
    assert "luggage" in blocked.issues[0]
    req.luggage = Luggage(pieces=0)
    assert field_operation(pipe, "island", view.revision, req, fetcher=route).spare_minutes == 60
    req.place_id = "food"
    with pytest.raises(WorkflowError, match="exact current place"):
        field_operation(pipe, "island", view.revision, req, fetcher=route)
    view.draft.notes = "newer correction"
    changed: PlanView = pipe.store.replace("island", view.revision, view.draft)
    with pytest.raises(WorkflowError, match="revision_conflict"):
        pipe.plan_activate("island", changed.revision, change_id=preview.run_id)
    assert pipe.store.get("island").draft.notes == "newer correction"


def test_hotel_change_and_protection(tmp_path: Path, pdf_renderer: list[Path]) -> None:
    """Remove a redundant room change, never a completed or reserved stop."""
    pipe: PlanPipeline
    view: PlanView
    pipe, view = seed(tmp_path)
    req: ReplanRequest = ReplanRequest(
        operation="replan",
        now=at(3, "10:00"),
        after_id="breakfast",
        before_id="dinner",
        place_id="ridge",
        skip_ids=["swap", "leave-bags"],
    )
    preview: PlanningOutcome = field_operation(pipe, "island", view.revision, req)
    assert preview.status == "preview"
    live: ActivationResult = pipe.plan_activate("island", view.revision, change_id=preview.run_id)
    assert len(pdf_renderer) == 2
    assert [
        i.id for i in pipe.store.get("island").draft.days[3].items if i.type != "free_time"
    ] == ["breakfast", "dinner"]
    for protection in ("done", "confirmed"):
        current: PlanView = pipe.store.get("island")
        if protection == "done":
            current.draft.days[3].items[1].done = True
        else:
            current.draft.days[3].items[1].done = False
            current.draft.days[3].items[1].booking_status = BookingStatus.CONFIRMED
        current = pipe.store.replace("island", current.revision, current.draft)
        req.skip_ids = []
        with pytest.raises(WorkflowError, match="protected"):
            field_operation(pipe, "island", current.revision, req)
    assert live.undo_id


def test_no_phantom_branch_service() -> None:
    """Flag six missing clocks and the noon break instead of assuming a train."""
    draft: DraftTrip = loop()
    missing: DraftTrip = draft.model_copy(deep=True)
    for day in missing.days:
        for item in day.items:
            if item.booking_status == BookingStatus.CONFIRMED:
                item.scheduled_start = item.scheduled_end = None
    assert sum("scheduled_start" in s for s in validate_draft(missing).readiness_issues) == 6
    leg = draft.days[2].items[-2]
    assert leg.mode == TransitMode.TRAIN
    fields: dict[str, Any] = leg.model_dump(exclude={"time_window"})
    fields.update(
        scheduled_start=at(2, "12:30"),
        scheduled_end=at(2, "12:37"),
        services=[
            dict(leaves=at(2, t), arrives=at(2, u), service=leg.vehicle_id, source="Fixture rail")
            for t, u in (("12:00", "12:07"), ("13:30", "13:37"))
        ],
    )
    draft.days[2].items[-2] = type(leg).model_validate(fields)
    assert any("13:30 (+60 min)" in s for s in validate_draft(draft).readiness_issues)


def forecast(cold: bool) -> dict[str, Any]:
    """Supply local daylight and a distinctly better second mountain morning."""
    days: list[str] = [(START + timedelta(days=n)).isoformat() for n in range(6)]
    return dict(
        daily=dict(
            time=days,
            temperature_2m_min=[2 if cold else 23] * 6,
            temperature_2m_max=[12 if cold else 30] * 6,
            precipitation_probability_max=[50] * 6,
            wind_speed_10m_max=[35] * 6,
            sunrise=[d + "T06:00" for d in days],
            sunset=[d + "T18:00" for d in days],
        ),
        hourly=dict(
            time=[d + "T06:00" for d in days],
            cloud_cover=[90, 80, 5, 90, 90, 90],
            cloud_cover_low=[90] * 6,
            cloud_cover_mid=[10] * 6,
            cloud_cover_high=[10] * 6,
            precipitation_probability=[5] * 6,
            wind_speed_10m=[10] * 6,
        ),
    )


def test_preflight_per_stop_and_missing_data() -> None:
    """Compare the mountain days, keep city clothing separate and stay honest offline."""
    trip: DraftTrip = loop()
    now: datetime = at(0, "00:00").astimezone(UTC)
    request: WeatherRequest = WeatherRequest.model_validate(
        dict(
            operation="weather",
            targets=[
                dict(
                    place_id="ridge", dates=[at(i, "00:00").date() for i in (1, 2)], goal="sunrise"
                )
            ],
        )
    )

    def respond(req: httpx.Request) -> httpx.Response:
        """Return only synthetic point data using requested latitude order."""
        coords: list[str] = req.url.params["latitude"].split(",")
        return httpx.Response(200, json=[forecast(float(k) == POINTS["ridge"][0]) for k in coords])

    with respx.mock as mock:
        mock.get("https://api.open-meteo.com/v1/forecast").mock(side_effect=respond)
        calls: int
        issues: list[str]
        advice: list[str]
        calls, issues, advice = refresh_weather(trip, request, max_calls=1, now=now)
        assert calls == 1
        assert not issues
        assert "2032-03-03 > 2032-03-02" in advice[0]
        assert not validate_draft(trip).forecast_gaps
        assert "down jacket" in day_weather(trip.days[1], trip)[-1].wear_en
        assert "Sun hat" in day_weather(trip.days[1], trip)[0].wear_en
        assert refresh_weather(trip, request, max_calls=0, now=now)[0] == 0
        assert refresh_weather(trip, request, max_calls=1, now=now - timedelta(days=40))[1]
        assert len(mock.calls) == 1


def test_overnight_ticket_and_transfer() -> None:
    """Keep real elapsed time for a late arrival and flag a missed connection."""
    flight: Item = Item(
        id="red-eye",
        title="Overnight",
        type=ItemType.FLIGHT,
        scheduled_start=at(1, "23:15"),
        scheduled_end=at(2, "01:15"),
        booking_status=BookingStatus.CONFIRMED,
    )
    day: Day = Day(
        date=at(1, "00:00").date(),
        primary_timezone=ZONE.key,
        items=[
            flight,
            Item(
                id="clash", title="Too early", time_window=TimeWindow(start=at(1, "23:30").time())
            ),
        ],
    )
    assert not ticket_issues(day, flight)
    assert flight.duration_seconds == 7200
    assert compute_gaps_for_day(day)[0].gap_seconds == -6300


def test_storage_changes_search_feasibility() -> None:
    """Require a real deposit visit before a long walk and pickup at the same pin."""
    draft: DraftTrip = loop()
    oracle: RouteOracle = RouteOracle(
        draft.places,
        Settings(_env_file=None),
        "google",
        allow_network=True,
        max_calls=10,
        fetcher=route,
    )

    def visit(key: str, place: str) -> dict[str, Any]:
        """Create a short required stop with the same opening window."""
        return dict(
            id=key,
            place_id=place,
            title=key,
            required=True,
            duration_seconds=300,
            windows=[dict(start=at(0, "08:00"), end=at(0, "11:00"))],
        )

    problem: PlanningProblem = PlanningProblem.model_validate(
        dict(
            days=[
                dict(
                    date=START,
                    timezone=ZONE.key,
                    start_place_id="inn",
                    end_place_id="inn",
                    start=at(0, "08:00"),
                    end_by=at(0, "11:00"),
                    modes=["walking"],
                    meals=[],
                    luggage={"pieces": 2},
                )
            ],
            candidates=[
                dict(**visit("deposit", "inn"), luggage_after={"pieces": 2, "stored_at": "inn"}),
                dict(**visit("gallery", "gallery"), bags_allowed=False),
                dict(**visit("pickup", "inn"), luggage_after={"pieces": 2}),
            ],
            precedence=[
                dict(before="deposit", after="gallery"),
                dict(before="gallery", after="pickup"),
            ],
        )
    )
    assert TrajectorySearch(problem, oracle).solve() is not None
    assert not Luggage(pieces=2, stored_at="inn").can_change(Luggage(pieces=2), "gallery")
    assert (
        TrajectorySearch(
            problem.model_copy(update={"candidates": [problem.candidates[1]], "precedence": []}),
            oracle,
        ).solve()
        is None
    )


def test_late_report_and_failed_activation_are_non_destructive(tmp_path: Path) -> None:
    """Reject late detours and restore the prior draft after an activation collision."""
    pipe: PlanPipeline
    view: PlanView
    pipe, view = seed(tmp_path)
    req: ReplanRequest = report()
    req.now = at(4, "14:30")
    assert field_operation(pipe, "island", view.revision, req, fetcher=route).status == "not_found"
    preview: PlanningOutcome = field_operation(
        pipe, "island", view.revision, report(), fetcher=route
    )
    (tmp_path / "plans/snapshots/manual").mkdir(parents=True)
    with pytest.raises(WorkflowError, match="hand-maintained"):
        pipe.plan_activate("island", view.revision, "manual", change_id=preview.run_id)
    assert pipe.store.get("island").revision == view.revision
    assert not (tmp_path / "plans/current.yaml").exists()
