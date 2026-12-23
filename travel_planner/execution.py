"""Independent checking and rendering of travel-state execution witnesses."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from travel_planner.models import (
    Day,
    Item,
    ItemType,
    ReservationType,
    TimeWindow,
    TransitMode,
    Trip,
)
from travel_planner.planning_contract import contract_issues
from travel_planner.planning_models import (
    DayBoundary,
    ExecutionCheck,
    ExecutionRecord,
    Luggage,
    RouteEvidence,
    ScheduledAction,
    VisitCandidate,
)
from travel_planner.planning_routes import RouteOracle, RouteQuery


def render_schedule(record: ExecutionRecord) -> list[Day]:
    """Render explicit state transitions into the existing itinerary/UI model.

    Args:
        record: Server-built execution witness with route evidence.

    Returns:
        list[Day]: Existing domain days with exact instants and local clock fields.
    """
    candidates = {candidate.id: candidate for candidate in record.problem.candidates}
    boundaries = {day.date: day for day in record.problem.days}
    days: list[Day] = []
    bags: Luggage | None = None
    for scheduled in record.schedule:
        boundary: DayBoundary = boundaries[scheduled.date]
        zone: ZoneInfo = ZoneInfo(boundary.timezone)
        items: list[Item] = []
        bags = boundary.luggage or bags
        for action in scheduled.actions:
            candidate: VisitCandidate | None = candidates.get(action.candidate_id or "")
            route: RouteEvidence | None = record.routes.get(action.route_id or "")
            kind: ItemType = (
                ItemType.TRANSIT
                if action.kind == "travel"
                else ItemType.MEAL
                if candidate is not None and candidate.meal is not None
                else ItemType.ACTIVITY
                if action.kind == "visit"
                else ItemType.FREE_TIME
            )
            if candidate and candidate.luggage_after:
                bags = candidate.luggage_after
            items.append(
                Item(
                    id=action.id,
                    luggage=bags,
                    type=kind,
                    title=candidate.title if candidate else "Travel" if route else "Wait / rest",
                    place_id=action.to_place_id,
                    from_place_id=action.from_place_id if route else None,
                    to_place_id=action.to_place_id if route else None,
                    mode=TransitMode(action.mode) if action.mode else None,
                    polyline=route.polyline if route else None,
                    distance_meters=route.distance_meters if route else None,
                    duration_seconds=int(action.end.timestamp() - action.start.timestamp()),
                    scheduled_start=action.start,
                    scheduled_end=action.end,
                    route_evidence_id=action.route_id,
                    cost_total=action.cost_cents / 100 if action.cost_cents is not None else None,
                    time_window=TimeWindow(
                        start=action.start.astimezone(zone).time().replace(tzinfo=None),
                        end=action.end.astimezone(zone).time().replace(tzinfo=None),
                    ),
                    notes=(
                        candidate.source
                        if candidate
                        else f"Supplier: {route.supplier}"
                        if route
                        else ""
                    ),
                    tags=[f"meal:{candidate.meal}"] if candidate and candidate.meal else [],
                )
            )
        days.append(Day(date=scheduled.date, primary_timezone=boundary.timezone, items=items))
    return days


def _same_instant(first: datetime | None, second: datetime) -> bool:
    """Compare absolute instants, refusing naive datetimes.

    Args:
        first: Editable itinerary timestamp.
        second: Witness timestamp.

    Returns:
        bool: Whether both represent the same aware instant.
    """
    return (
        first is not None and first.tzinfo is not None and first.timestamp() == second.timestamp()
    )


def check_execution(trip: Trip) -> ExecutionCheck:
    """Recheck the current editable trip against its server-owned execution contract.

    This checker does not call the search implementation or a network service.

    Args:
        trip: Current draft or reloaded snapshot, not only a saved solver result.

    Returns:
        ExecutionCheck: Exact modeled-constraint findings for this trip content.
    """
    record: ExecutionRecord | None = trip.execution
    if record is None:
        return ExecutionCheck(status="not_configured")
    issues: list[str] = contract_issues(trip, record.problem, execution_phase=True)
    candidates = {candidate.id: candidate for candidate in record.problem.candidates}
    boundaries = {day.date: day for day in record.problem.days}
    if set(boundaries) != {day.date for day in trip.days}:
        issues.append("execution day set differs from itinerary")
    if set(boundaries) != {day.date for day in record.schedule}:
        issues.append("execution day set differs from witness")
    if any(not trip.metadata.start_date <= day <= trip.metadata.end_date for day in boundaries):
        issues.append("execution boundary lies outside trip dates")
    actual = {day.date: day for day in trip.days}
    visited: dict[str, tuple[float, float]] = {}
    total: int = record.problem.fixed_cost_cents
    costs_complete: bool = True
    fixed_minimum = 0
    for reservation in trip.reservations:
        if reservation.type in {ReservationType.ACTIVITY, ReservationType.RESTAURANT}:
            continue
        price = reservation.cost_total
        if price is None and reservation.cost_per_person is not None:
            price = reservation.cost_per_person * max(1, len(trip.people))
        if price is None:
            costs_complete = False
            if record.problem.budget_cents is not None:
                issues.append(f"reservation {reservation.id}: total-budget cost unknown")
        else:
            fixed_minimum += round(price * 100)
    if record.problem.fixed_cost_cents < fixed_minimum:
        issues.append("fixed costs omit recorded reservation prices")
    vehicle: str | None = record.problem.days[0].vehicle_place_id
    previous_end: str | None = None
    custody: Luggage | None = None
    for scheduled in record.schedule:
        boundary: DayBoundary | None = boundaries.get(scheduled.date)
        if boundary is None:
            continue
        if previous_end is not None and previous_end != boundary.start_place_id:
            issues.append(f"day {scheduled.date}: overnight teleport")
        if boundary.vehicle_place_id is not None and boundary.vehicle_place_id != vehicle:
            issues.append(f"day {scheduled.date}: parked vehicle teleports overnight")
        position: str = boundary.start_place_id
        if boundary.luggage and custody and not custody.can_change(boundary.luggage, position):
            issues.append(f"day {scheduled.date}: collect stored luggage before moving it")
        custody = boundary.luggage or custody
        clock: float = boundary.start.timestamp()
        meal_slots: set[str] = set()
        actual_day: Day | None = actual.get(scheduled.date)
        items: dict[str, Item] = {item.id: item for item in actual_day.items} if actual_day else {}
        if actual_day is None or [item.id for item in actual_day.items] != [
            action.id for action in scheduled.actions
        ]:
            issues.append(f"day {scheduled.date}: itinerary/witness item order differs")
        if len({action.id for action in scheduled.actions}) != len(scheduled.actions):
            issues.append(f"day {scheduled.date}: duplicate witness item identifiers")
        for action in scheduled.actions:
            label: str = f"action {action.id}"
            begin: float = action.start.timestamp()
            end: float = action.end.timestamp()
            if action.from_place_id != position or begin != clock or end <= begin:
                issues.append(f"{label}: discontinuous physical position or time")
            if end > boundary.end_by.timestamp():
                issues.append(f"{label}: daily deadline exceeded")
            item: Item | None = items.get(action.id)
            if item is None:
                issues.append(f"{label}: missing itinerary item")
            else:
                _check_item(item, action, boundary, record, issues, max(1, len(trip.people)))
                visit: VisitCandidate | None = candidates.get(action.candidate_id or "")
                if visit and not visit.bags_allowed and custody and custody.carried:
                    issues.append(f"{label}: store luggage first")
                if visit and visit.luggage_after:
                    if not (custody or Luggage(pieces=0)).can_change(visit.luggage_after, position):
                        issues.append(f"{label}: impossible change of luggage custody")
                    custody = visit.luggage_after
                if custody and item.luggage != custody:
                    issues.append(f"{label}: luggage differs from execution contract")
                if (
                    custody
                    and custody.walk_limit is not None
                    and item.mode == "walking"
                    and (item.distance_meters is None or item.distance_meters > custody.walk_limit)
                ):
                    issues.append(f"{label}: walking exceeds luggage limit")
            if action.kind == "travel":
                route: RouteEvidence | None = record.routes.get(action.route_id or "")
                if route is None:
                    issues.append(f"{label}: no actual supplier route evidence")
                else:
                    _check_travel(action, route, trip, issues)
                if action.mode not in boundary.modes:
                    issues.append(f"{label}: transport mode unavailable")
                if action.mode == "driving":
                    if vehicle != action.from_place_id:
                        issues.append(f"{label}: private vehicle is elsewhere")
                    vehicle = action.to_place_id
                cost: int | None = None
                if action.mode is not None:
                    cost = boundary.transport_cost_cents.get(action.mode)
                    if action.mode == "walking" and cost is None:
                        cost = 0
                if record.problem.budget_cents is not None and cost is None:
                    issues.append(f"{label}: transport cost is unknown")
                if cost is not None and action.cost_cents != cost:
                    issues.append(f"{label}: transport cost differs from recorded cost")
            elif action.kind == "visit":
                candidate: VisitCandidate | None = candidates.get(action.candidate_id or "")
                if candidate is None:
                    issues.append(f"{label}: unknown candidate")
                else:
                    _check_visit(action, candidate, record, visited, issues)
                    if candidate.meal is not None:
                        requirement = next(
                            (meal for meal in boundary.meals if meal.slot == candidate.meal), None
                        )
                        if requirement is not None:
                            if (
                                begin < requirement.start.timestamp()
                                or end > requirement.end.timestamp()
                            ):
                                issues.append(f"{label}: meal outside required time window")
                            else:
                                meal_slots.add(candidate.meal)
                    visited[candidate.id] = (begin, end)
            elif action.from_place_id != action.to_place_id or action.cost_cents:
                issues.append(f"{label}: waiting cannot move or invent a cost")
            if action.cost_cents is None:
                costs_complete = False
            total += action.cost_cents or 0
            position, clock = action.to_place_id, end
        if position != boundary.end_place_id or clock > boundary.end_by.timestamp():
            issues.append(f"day {scheduled.date}: terminal boundary not reached")
        if boundary.vehicle_end_place_id is not None and vehicle != boundary.vehicle_end_place_id:
            issues.append(f"day {scheduled.date}: vehicle terminal boundary not reached")
        for meal in boundary.meals:
            if meal.slot not in meal_slots:
                issues.append(f"day {scheduled.date}: missing {meal.slot}")
        previous_end = position
    for candidate in record.problem.candidates:
        if candidate.required and candidate.id not in visited:
            issues.append(f"candidate {candidate.id}: required visit omitted")
    omitted: set[str] = set(candidates) - set(visited)
    if omitted != set(record.omitted_candidates):
        issues.append("omitted candidate list is inconsistent")
    if record.problem.budget_cents is not None and total > record.problem.budget_cents:
        issues.append("recorded total exceeds budget")
    if trip.budget.total_ceiling_usd is not None and total > round(
        trip.budget.total_ceiling_usd * 100
    ):
        issues.append("recorded total exceeds trip budget")
    return ExecutionCheck(
        status="invalid" if issues else "feasible",
        issues=sorted(set(issues)),
        visited_candidates=sorted(visited),
        total_cost_cents=total if costs_complete else None,
        known_cost_cents=total,
    )


def _check_item(
    item: Item,
    action: ScheduledAction,
    boundary: DayBoundary,
    record: ExecutionRecord,
    issues: list[str],
    party_size: int,
) -> None:
    """Compare editable/rendered fields with the immutable witness.

    Args:
        item: Current editable item.
        action: Recorded transition.
        boundary: Day's local timezone.
        record: Server-owned evidence and contract.
        issues: Finding accumulator.
        party_size: Current number of travelers for per-person source prices.
    """
    label: str = f"item {item.id}"
    if not _same_instant(item.scheduled_start, action.start) or not _same_instant(
        item.scheduled_end, action.end
    ):
        issues.append(f"{label}: exact timestamps differ from execution witness")
    zone: ZoneInfo = ZoneInfo(boundary.timezone)
    if (
        item.time_window is None
        or item.time_window.start != action.start.astimezone(zone).time().replace(tzinfo=None)
        or item.time_window.end != action.end.astimezone(zone).time().replace(tzinfo=None)
    ):
        issues.append(f"{label}: displayed local times differ from execution witness")
    if item.place_id != action.to_place_id or item.duration_seconds != int(
        action.end.timestamp() - action.start.timestamp()
    ):
        issues.append(f"{label}: place/duration differs from execution witness")
    price = item.cost_total
    if price is None and item.cost_estimate_per_person is not None:
        price = item.cost_estimate_per_person * party_size
    displayed_cost = round(price * 100) if price is not None else None
    if displayed_cost != action.cost_cents:
        issues.append(f"{label}: displayed cost differs from execution witness")
    if action.kind == "travel":
        route: RouteEvidence | None = record.routes.get(action.route_id or "")
        if (
            item.type != ItemType.TRANSIT
            or item.from_place_id != action.from_place_id
            or item.to_place_id != action.to_place_id
            or item.mode != action.mode
            or item.route_evidence_id != action.route_id
        ):
            issues.append(f"{label}: transport differs from execution witness")
        if route is not None and (
            item.polyline != route.polyline or item.distance_meters != route.distance_meters
        ):
            issues.append(f"{label}: displayed geometry differs from supplier evidence")
    else:
        candidate = next(
            (
                candidate
                for candidate in record.problem.candidates
                if candidate.id == action.candidate_id
            ),
            None,
        )
        expected = (
            ItemType.FREE_TIME
            if action.kind == "wait"
            else ItemType.MEAL
            if candidate and candidate.meal
            else ItemType.ACTIVITY
        )
        if item.type != expected:
            issues.append(f"{label}: item type differs from execution witness")


def _check_travel(
    action: ScheduledAction, route: RouteEvidence, trip: Trip, issues: list[str]
) -> None:
    """Check route identity, coordinates, mode, departure and measured duration.

    Args:
        action: Recorded movement.
        route: Supplier evidence.
        trip: Current place coordinates.
        issues: Finding accumulator.
    """
    label: str = f"action {action.id}"
    start = trip.places.get(action.from_place_id)
    end = trip.places.get(action.to_place_id)
    if (
        action.route_id != route.id
        or route.from_place_id != action.from_place_id
        or route.to_place_id != action.to_place_id
        or route.mode != action.mode
    ):
        issues.append(f"{label}: supplier request belongs to another movement")
    if (
        start is None
        or end is None
        or (start.lat, start.lng) != route.origin
        or (end.lat, end.lng) != route.destination
    ):
        issues.append(f"{label}: supplier coordinates are stale")
    elif not RouteOracle._matches(
        RouteQuery(
            supplier=route.supplier,
            from_place_id=action.from_place_id,
            to_place_id=action.to_place_id,
            origin=route.origin,
            destination=route.destination,
            mode=route.mode,
            departure=action.start,
        ),
        route,
    ):
        issues.append(f"{label}: invalid supplier evidence identity or geometry")
    if route.time_model != "static" or action.mode != "walking":
        if route.requested_departure.timestamp() != action.start.timestamp():
            issues.append(f"{label}: supplier departure is stale")
    if action.mode != "walking" and route.time_model == "static":
        issues.append(f"{label}: moving departure must retain its exact request context")
    if int(action.end.timestamp() - action.start.timestamp()) != route.duration_seconds:
        issues.append(f"{label}: travel duration differs from actual supplier response")


def _check_visit(
    action: ScheduledAction,
    candidate: VisitCandidate,
    record: ExecutionRecord,
    visited: dict[str, tuple[float, float]],
    issues: list[str],
) -> None:
    """Check duration, availability, precedence, uniqueness and recorded visit cost.

    Args:
        action: Recorded visit.
        candidate: Source candidate.
        record: Execution contract.
        visited: Visits already completed in trajectory order.
        issues: Finding accumulator.
    """
    label: str = f"candidate {candidate.id}"
    if candidate.id in visited:
        issues.append(f"{label}: visited more than once")
    if (
        action.from_place_id != candidate.place_id
        or action.to_place_id != candidate.place_id
        or action.end.timestamp() - action.start.timestamp() != candidate.duration_seconds
    ):
        issues.append(f"{label}: visit place/duration differs from contract")
    if not any(
        window.start.timestamp() <= action.start.timestamp()
        and action.end.timestamp() <= window.end.timestamp()
        for window in candidate.windows
    ):
        issues.append(f"{label}: outside recorded availability")
    for edge in record.problem.precedence:
        if edge.after == candidate.id and (
            edge.before not in visited or visited[edge.before][1] > action.start.timestamp()
        ):
            issues.append(f"{label}: predecessor {edge.before} not complete")
    if record.problem.budget_cents is not None and candidate.cost_cents is None:
        issues.append(f"{label}: visit cost is unknown")
    if action.cost_cents != candidate.cost_cents:
        issues.append(f"{label}: cost differs from recorded price")
