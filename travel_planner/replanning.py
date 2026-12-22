"""Splice a bounded, user-confirmed local change between immutable anchors."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field

from travel_planner.mcp_workflow import (
    DraftDay,
    DraftItem,
    DraftTrip,
    WorkflowError,
    validate_draft,
)
from travel_planner.models import (
    BookingStatus,
    ItemType,
    Luggage,
    Person,
    StopForecast,
    TimeWindow,
    TransitMode,
)
from travel_planner.planning_models import (
    ExecutionRecord,
    PlanningModel,
    RouteEvidence,
    ScheduledAction,
    TravelMode,
    VisitCandidate,
    utc_seconds,
)
from travel_planner.planning_routes import RouteOracle
from travel_planner.weather import Goal, available


class Idea(VisitCandidate):
    """A researched, optional nearby stop, never a synthetic opening time."""

    goal: Goal | None = None
    title_en: str | None = None


def walk_only() -> list[Literal["walking", "taxi", "uber"]]:
    """Default to walking unless another mode was explicitly allowed."""
    return ["walking"]


class ReplanRequest(PlanningModel):
    """Replace only dispensable rows between a reached stop and a deadline."""

    operation: Literal["replan"]
    now: AwareDatetime
    place_id: str
    after_id: str
    before_id: str
    skip_ids: list[str] = Field(default_factory=list)
    luggage: Luggage | None = None
    buffer_minutes: int = Field(default=0, ge=0)
    modes: list[Literal["walking", "taxi", "uber"]] = Field(default_factory=walk_only, min_length=1)
    travelers: list[str] = Field(default_factory=list)
    candidates: list[Idea] = Field(default_factory=list)
    choose: str | None = None


class Alternative(PlanningModel):
    """A feasible insertion plus the free time after returning to the anchor."""

    score: float
    spare: int
    title: str
    draft: DraftTrip


def _locked(it: DraftItem) -> bool:
    """Protect completed rows and any link to a booking, including pending links."""
    return bool(
        it.done
        or it.reservation_id
        or it.confirmation_code
        or it.booking_status != BookingStatus.UNBOOKED
        or it.services
        or it.type == ItemType.FLIGHT
        or "fixed" in it.tags
    )


def _stamp(item: DraftItem, zone: ZoneInfo, *, end: bool = False) -> int:
    """Read a precise instant or a documented same-day local clock.

    Args:
        item: Immutable anchor.
        zone: Itinerary timezone.
        end: Select arrival rather than departure.

    Returns:
        Absolute seconds. Unknown is not guessed.
    """
    stamp: datetime | None = item.scheduled_end if end else item.scheduled_start
    if stamp and stamp.tzinfo:
        return utc_seconds(stamp)
    raise WorkflowError(f"missing_time: {item.id} needs an absolute boundary in {zone}")


def _leg(
    oracle: RouteOracle,
    origin: str,
    dest: str,
    clock: datetime,
    modes: list[Literal["walking", "taxi", "uber"]],
    bags: Luggage | None,
) -> RouteEvidence:
    """Route a real leg, switching modes when the carried walking limit is exceeded.

    Args:
        oracle: Shared provider budget and cache.
        origin: Confirmed departure pin.
        dest: Next pin.
        clock: Actual departure.
        modes: Explicitly permitted modes, in order.
        bags: Current custody.

    Returns:
        Supplier evidence for the selected movement.
    """
    limit: int | None = bags.walk_limit if bags else None
    reason: str = "no verified route"
    for mode in modes:
        route: RouteEvidence | None = oracle.get(origin, dest, mode, clock)
        if not route:
            continue
        if mode == "walking" and limit is not None and route.distance_meters > limit:
            reason = f"{route.distance_meters} m exceeds luggage limit {limit} m"
            continue
        return route
    raise WorkflowError(f"{origin} → {dest}: {reason}")


def _splice(
    record: ExecutionRecord,
    day: DraftDay,
    left: int,
    right: int,
    actions: list[ScheduledAction],
    oracle: RouteOracle,
    idea: Idea | None,
) -> None:
    """Update the same slice of a solver witness without discarding its contract.

    Args:
        record: Copy of the full execution record.
        day: Edited day.
        left: Reached anchor index.
        right: Original following anchor index.
        actions: New movements, waits and optional visit.
        oracle: Provider results for new legs only.
        idea: Proposed optional stop.
    """
    scheduled = next(s for s in record.schedule if s.date == day.date)
    existing: set[str] = {c.id for c in record.problem.candidates}
    removed: set[str] = {
        a.candidate_id for a in scheduled.actions[left + 1 : right] if a.candidate_id is not None
    }
    if idea:
        candidate: VisitCandidate = VisitCandidate.model_validate(
            idea.model_dump(include=set(VisitCandidate.model_fields))
        )
        if candidate.id in existing:
            if candidate not in record.problem.candidates:
                raise WorkflowError("existing candidate changed")
        else:
            record.problem.candidates.append(candidate)
    scheduled.actions[left + 1 : right] = actions
    record.omitted_candidates = sorted(
        (set(record.omitted_candidates) | removed) - ({idea.id} if idea else set())
    )
    for action in actions:
        if action.route_id:
            record.routes[action.route_id] = oracle.routes[action.route_id]
    record.problem = type(record.problem).model_validate(record.problem.model_dump())


def _try(
    draft: DraftTrip,
    request: ReplanRequest,
    day_index: int,
    left: int,
    right: int,
    deadline: int,
    bags: Luggage | None,
    idea: Idea | None,
    party: list[Person],
    oracle: RouteOracle,
) -> Alternative:
    """Construct one proposal with supplier-backed travel both ways and a hard deadline.

    Args:
        draft: Unchanged source.
        request: Observation and mutable interval.
        day_index: Day being revised.
        left: Reached anchor.
        right: First preserved upcoming commitment.
        deadline: Latest arrival including transfer buffer.
        bags: Luggage carried or stored.
        idea: One optional visit, or direct reconnection.
        party: Participating travelers only.
        oracle: Shared, bounded routing evidence.

    Returns:
        A validated alternative; failures cannot mutate the input plan.
    """
    proposed: DraftTrip = draft.model_copy(deep=True)
    day: DraftDay = proposed.days[day_index]
    zone: ZoneInfo = ZoneInfo(day.primary_timezone)
    anchor: DraftItem = day.items[right]
    target: str | None = anchor.from_place_id or anchor.place_id
    if not target:
        raise WorkflowError("missing next location")
    position: str = request.place_id
    clock: int = utc_seconds(request.now)
    rows: list[DraftItem] = []
    actions: list[ScheduledAction] = []
    score: float = 0.0
    costs: dict[TravelMode, int] = {"walking": 0}
    record: ExecutionRecord | None = proposed.execution
    if record:
        costs.update(
            next(d.transport_cost_cents for d in record.problem.days if d.date == day.date)
        )
        clock = _stamp(day.items[left], zone, end=True)
        if clock > utc_seconds(request.now):
            raise WorkflowError("reconcile observed arrival with execution record first")

    def add(until: int, route: RouteEvidence | None = None, visit: Idea | None = None) -> None:
        """Append a physically continuous, timed action and matching display row."""
        nonlocal position, clock
        if until <= clock:
            return
        a: datetime = datetime.fromtimestamp(clock, zone)
        b: datetime = datetime.fromtimestamp(until, zone)
        dest: str = route.to_place_id if route else position
        cost: int | None = costs.get(route.mode) if route else visit.cost_cents if visit else 0
        uid: str = f"live-{day.date}-{clock}-{len(rows)}"
        actions.append(
            ScheduledAction(
                id=uid,
                kind="travel" if route else "visit" if visit else "wait",
                from_place_id=position,
                to_place_id=dest,
                start=a,
                end=b,
                candidate_id=visit.id if visit else None,
                route_id=route.id if route else None,
                mode=route.mode if route else None,
                cost_cents=cost,
            )
        )
        rows.append(
            DraftItem(
                id=uid,
                type=ItemType.TRANSIT
                if route
                else ItemType.MEAL
                if visit and visit.meal
                else ItemType.ACTIVITY
                if visit
                else ItemType.FREE_TIME,
                title=visit.title if visit else "前往下一站" if route else "休息 / 等候",
                title_en=visit.title_en or visit.title
                if visit
                else "Travel"
                if route
                else "Rest / wait",
                place_id=dest,
                from_place_id=position if route else None,
                to_place_id=dest if route else None,
                mode=TransitMode(route.mode) if route else None,
                polyline=route.polyline if route else None,
                distance_meters=route.distance_meters if route else None,
                route_evidence_id=route.id if route else None,
                time_window=TimeWindow(start=a.time(), end=b.time()),
                scheduled_start=a,
                scheduled_end=b,
                duration_seconds=until - clock,
                luggage=bags,
                cost_total=cost / 100 if cost is not None else None,
                tags=visit.tags if visit else [],
                notes=visit.source
                if visit
                else f"{route.supplier} · {route.distance_meters} m"
                if route
                else "",
            )
        )
        clock, position = until, dest

    def travel(dest: str) -> None:
        """Respect the mode list, actual custody and departure context."""
        nonlocal score
        if position == dest:
            return
        route: RouteEvidence = _leg(
            oracle, position, dest, datetime.fromtimestamp(clock, zone), request.modes, bags
        )
        score -= route.duration_seconds / 3600
        add(clock + route.duration_seconds, route=route)

    add(utc_seconds(request.now))
    if idea:
        if idea.required or idea.reservation_id or idea.source_item_id:
            raise WorkflowError("expected an optional new stop, not a booking")
        if bags and bags.carried and not idea.bags_allowed:
            raise WorkflowError("store luggage before visiting")
        if idea.place_id not in draft.places:
            raise WorkflowError("unresolved candidate location")
        tags: set[str] = set(idea.tags)
        if any(tags.intersection(p.avoid) for p in party):
            raise WorkflowError("conflicts with a participant's exclusions")
        score += idea.utility + sum(bool(tags.intersection(p.interests)) for p in party) / max(
            1, len(party)
        )
        if idea.goal:
            f: StopForecast | None = next(
                (
                    f
                    for f in available(day, draft, datetime.now(UTC))
                    if f.place_id == idea.place_id
                    and f.local_date == day.date
                    and idea.goal in f.penalties
                ),
                None,
            )
            if not f:
                raise WorkflowError("refresh hourly forecast for weather-dependent stop")
            score -= f.penalties[idea.goal] / 100
        travel(idea.place_id)
        starts: list[int] = [
            max(clock, utc_seconds(w.start))
            for w in idea.windows
            if max(clock, utc_seconds(w.start)) + idea.duration_seconds
            <= min(utc_seconds(w.end), deadline)
        ]
        if not starts:
            raise WorkflowError("does not fit opening hours or available time")
        add(min(starts))
        if idea.luggage_after:
            if not (bags or Luggage(pieces=0)).can_change(idea.luggage_after, position):
                raise WorkflowError("return to storage before changing luggage custody")
            bags = idea.luggage_after
        add(clock + idea.duration_seconds, visit=idea)
    travel(target)
    if bags and bags.stored_at and anchor.type in (ItemType.FLIGHT, ItemType.TRANSIT):
        if bags.stored_at != target and anchor.mode in ("flight", "train", "ferry"):
            raise WorkflowError(f"collect luggage at {bags.stored_at} before departure")
    spare: int = deadline - clock
    if spare < 0:
        raise WorkflowError(f"would miss return deadline by {(-spare + 59) // 60} min")
    add(deadline)
    if request.buffer_minutes:
        add(deadline + request.buffer_minutes * 60)
        rows[-1].title = "预留缓冲"
        rows[-1].title_en = "Transfer buffer"
    if record:
        _splice(record, day, left, right, actions, oracle, idea)
    removed: list[DraftItem] = day.items[left + 1 : right]
    day.items[left + 1 : right] = rows
    day.completed_through = request.after_id
    day.observed_at = request.now

    def summary(english: bool) -> list[str]:
        """Describe the exact proposal using localized display names."""

        def name(pid: str) -> str:
            """Return the selected name of a confirmed place."""
            place = draft.places[pid]
            return (place.name_en or place.name) if english else place.name

        lines: list[str] = [f"✓ {name(request.place_id)} · {request.now.astimezone(zone):%H:%M}"]
        for old in removed:
            lines.append("− " + ((old.title_en or old.title) if english else old.title))
        for row in rows:
            label: str = (row.title_en or row.title) if english else row.title
            if row.from_place_id and row.to_place_id:
                label = f"{name(row.from_place_id)} → {name(row.to_place_id)}"
            if row.scheduled_start and row.scheduled_end:
                lines.append(f"+ {row.scheduled_start:%H:%M}–{row.scheduled_end:%H:%M} {label}")
        free: str = f"{spare // 60} min free" if english else f"可用 {spare // 60} 分钟"
        lines.append(f"≤ {datetime.fromtimestamp(deadline, zone):%H:%M} · {name(target)} · {free}")
        return lines

    day.changes = summary(False)
    day.changes_en = summary(True)
    report = validate_draft(proposed)
    if not report.render_ready:
        raise WorkflowError("; ".join(report.structural_issues + report.readiness_issues))
    return Alternative(
        score=score, spare=spare // 60, title=idea.title if idea else target, draft=proposed
    )


def propose(
    draft: DraftTrip, request: ReplanRequest, oracle: RouteOracle
) -> tuple[list[Alternative], int, list[str]]:
    """Rank only feasible local edits, protecting the rest of the trip.

    Args:
        draft: Current revision.
        request: Confirmed observation, anchors and researched options.
        oracle: Bounded supply of real route evidence.

    Returns:
        Ranked options, usable minutes before movement, and rejected reasons.
    """
    ix: int = next(
        (j for j, d in enumerate(draft.days) if any(i.id == request.after_id for i in d.items)), -1
    )
    if ix < 0:
        raise WorkflowError("missing reached anchor")
    day: DraftDay = draft.days[ix]
    zone: ZoneInfo = ZoneInfo(day.primary_timezone)
    ids: list[str] = [it.id for it in day.items]
    left: int = ids.index(request.after_id)
    if request.before_id not in ids[left + 1 :] or request.now.astimezone(zone).date() != day.date:
        raise WorkflowError("anchors must be ordered on the observed local day")
    right: int = ids.index(request.before_id)
    if day.completed_through and (
        day.completed_through not in ids[: left + 1]
        or (day.observed_at and request.now.timestamp() < day.observed_at.timestamp())
    ):
        raise WorkflowError("cannot rewrite recorded progress")
    reached: DraftItem = day.items[left]
    if (
        request.place_id not in draft.places
        or (reached.to_place_id or reached.place_id) != request.place_id
    ):
        raise WorkflowError("confirm the exact current place; no branch-name inference")
    block: list[DraftItem] = day.items[left + 1 : right]
    if not set(request.skip_ids) <= {it.id for it in block}:
        raise WorkflowError("cannot skip outside the mutable interval")
    for it in block:
        if _locked(it):
            raise WorkflowError(f"protected: {it.id}")
        connector: bool = it.type == ItemType.TRANSIT and it.mode in ("walking", "taxi", "uber")
        if not connector and it.type != ItemType.FREE_TIME and it.id not in request.skip_ids:
            raise WorkflowError(f"explicit skip required: {it.id}")
    anchor: DraftItem = day.items[right]
    if anchor.done or anchor.booking_status == BookingStatus.COMPLETED:
        raise WorkflowError("completed item cannot be a future anchor")
    if anchor.scheduled_start:
        deadline: int = _stamp(anchor, zone)
    elif anchor.time_window and anchor.time_window.start:
        deadline = int(datetime.combine(day.date, anchor.time_window.start, zone).timestamp())
    else:
        raise WorkflowError("missing next commitment time")
    deadline -= request.buffer_minutes * 60
    minutes: int = (deadline - utc_seconds(request.now)) // 60
    if minutes < 0:
        raise WorkflowError("deadline already missed; reconcile the next commitment")
    bags: Luggage | None = request.luggage or next(
        (i.luggage for i in reversed(day.items[: left + 1]) if i.luggage), None
    )
    party: list[Person] = [
        p for p in draft.people if not request.travelers or p.id in request.travelers
    ]
    if set(request.travelers) - {p.id for p in party}:
        raise WorkflowError("unknown traveler")
    ideas: list[Idea | None] = [
        c for c in request.candidates if not request.choose or request.choose == c.id
    ]
    if len({c.id for c in request.candidates}) != len(request.candidates):
        raise WorkflowError("ambiguous candidate IDs")
    if request.choose and not ideas:
        raise WorkflowError("unknown choice")
    if not request.candidates:
        ideas = [None]
    options: list[Alternative] = []
    reasons: list[str] = []
    for idea in ideas:
        try:
            options.append(
                _try(draft, request, ix, left, right, deadline, bags, idea, party, oracle)
            )
        except WorkflowError as exc:
            reasons.append(f"{idea.id if idea else 'direct'}: {exc}")
    options.sort(key=lambda v: (-v.score, -v.spare, v.title))
    return options, minutes, reasons
