"""One shared set of trip/booking invariants for admission and edit re-checking."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from travel_planner.models import BookingStatus, ItemType, ReservationType, Trip
from travel_planner.planning_models import PlanningProblem, VisitCandidate


def contract_issues(trip: Trip, problem: PlanningProblem, *, execution_phase: bool) -> list[str]:
    """Reconcile a planning contract with the current trip, including later edits.

    Args:
        trip: Current source trip, never just a saved witness.
        problem: Persisted/proposed typed requirements.
        execution_phase: Also require the rendered day set/timezones to match.

    Returns:
        list[str]: Concrete violations; no provider access or inferred world facts.
    """
    issues: list[str] = []
    days = {boundary.date: boundary for boundary in problem.days}
    expected = {
        trip.metadata.start_date + timedelta(days=offset)
        for offset in range((trip.metadata.end_date - trip.metadata.start_date).days + 1)
    }
    if set(days) != expected:
        issues.append("daily boundaries must cover every trip date")
    if execution_phase and {day.date for day in trip.days} != expected:
        issues.append("rendered itinerary must cover every trip date")
    refs = {candidate.place_id for candidate in problem.candidates}
    refs.update(problem.lodging_by_night.values())
    for daily in problem.days:
        refs.update((daily.start_place_id, daily.end_place_id))
        refs.update(
            place for place in (daily.vehicle_place_id, daily.vehicle_end_place_id) if place
        )
        for slot, hour in (("lunch", 12), ("dinner", 19)):
            instant = datetime.combine(daily.date, time(hour), ZoneInfo(daily.timezone))
            if (
                daily.start.timestamp() <= instant.timestamp() < daily.end_by.timestamp()
                and slot not in {meal.slot for meal in daily.meals}
            ):
                issues.append(f"day {daily.date}: missing {slot} requirement")
        for meal in daily.meals:
            if (
                meal.start.timestamp() < daily.start.timestamp()
                or meal.end.timestamp() > daily.end_by.timestamp()
            ):
                issues.append(f"day {daily.date}: meal window lies outside daily boundary")
    for ref in sorted(refs):
        place = trip.places.get(ref)
        if place is None:
            issues.append(f"place {ref!r}: not in draft places")
        elif place.lat is None or place.lng is None:
            issues.append(f"place {ref!r}: confirmed coordinates missing")
    nights: dict[date, str] = {}
    for base in trip.bases:
        for night in base.nights:
            if base.place_ref is None:
                issues.append(f"night {night}: lodging place is unknown")
            elif night in nights and nights[night] != base.place_ref:
                issues.append(f"night {night}: conflicting lodging assignments")
            else:
                nights[night] = base.place_ref
    for night in sorted(expected - {trip.metadata.end_date}):
        declared = problem.lodging_by_night.get(night)
        known = nights.get(night)
        if declared is not None and known is not None and declared != known:
            issues.append(f"night {night}: declared lodging differs from current trip")
        lodging = declared or known
        if lodging is None:
            issues.append(f"night {night}: explicit lodging assignment required")
        elif night in days and days[night].end_place_id != lodging:
            issues.append(f"day {night}: must end at tonight's lodging {lodging!r}")
        following = night + timedelta(days=1)
        if lodging is not None and following in days and days[following].start_place_id != lodging:
            issues.append(f"day {following}: must start at last night's lodging {lodging!r}")
        if execution_phase and known != lodging:
            issues.append(f"night {night}: rendered lodging is missing or changed")
    candidates = {candidate.id: candidate for candidate in problem.candidates}
    by_source: dict[str, VisitCandidate] = {}
    for source_candidate in problem.candidates:
        for alias in (
            source_candidate.source_item_id,
            source_candidate.id,
            f"visit-{source_candidate.id}",
        ):
            if alias is None:
                continue
            if alias in by_source and by_source[alias].id != source_candidate.id:
                issues.append(
                    f"candidate {source_candidate.id}: ambiguous source item alias {alias!r}"
                )
            by_source[alias] = source_candidate
    reservations = {
        candidate.reservation_id: candidate
        for candidate in problem.candidates
        if candidate.reservation_id is not None
    }
    party = max(1, len(trip.people))
    for day in trip.days:
        boundary = days.get(day.date)
        if boundary is None:
            issues.append(f"day {day.date}: existing day not covered by contract")
            continue
        if execution_phase and day.primary_timezone != boundary.timezone:
            issues.append(f"day {day.date}: displayed timezone differs from boundary")
        for item in day.items:
            if item.type == ItemType.FLIGHT or item.mode == "flight":
                issues.append(f"flight item {item.id}: explicit transport model required")
                continue
            if item.booking_status not in {
                BookingStatus.RESERVED,
                BookingStatus.CONFIRMED,
                BookingStatus.COMPLETED,
            }:
                continue
            candidate = by_source.get(item.id) or candidates.get(item.id)
            if candidate is None or item.type == ItemType.TRANSIT:
                issues.append(f"locked item {item.id}: explicit candidate/transport model required")
                continue
            if not candidate.required or candidate.place_id != item.place_id:
                issues.append(f"locked item {item.id}: preserve required status and place")
            if day.primary_timezone != boundary.timezone:
                issues.append(f"locked item {item.id}: reconcile day/boundary timezone first")
            start = item.scheduled_start
            if (
                start is None
                and item.time_window is not None
                and item.time_window.start is not None
            ):
                start = datetime.combine(
                    day.date, item.time_window.start, ZoneInfo(day.primary_timezone)
                )
            end = item.scheduled_end
            if end is None and start is not None and item.time_window is not None:
                if item.time_window.end is not None:
                    end = datetime.combine(
                        day.date, item.time_window.end, ZoneInfo(day.primary_timezone)
                    )
                elif item.time_window.duration_minutes is not None:
                    end = start + timedelta(minutes=item.time_window.duration_minutes)
            if start is None or not all(
                window.start.timestamp() == start.timestamp()
                and window.end.timestamp() == start.timestamp() + candidate.duration_seconds
                for window in candidate.windows
            ):
                issues.append(f"locked item {item.id}: preserve the exact booked time window")
            if start is not None and start.tzinfo is None:
                issues.append(f"locked item {item.id}: booked instant must be timezone aware")
            if (
                end is not None
                and start is not None
                and end.timestamp() - start.timestamp() != candidate.duration_seconds
            ):
                issues.append(f"locked item {item.id}: booked duration changed")
            price = item.cost_total
            if price is None and item.cost_estimate_per_person is not None:
                price = item.cost_estimate_per_person * party
            if price is not None and candidate.cost_cents != round(price * 100):
                issues.append(
                    f"locked item {item.id}: candidate price differs from recorded booking"
                )
    fixed = 0
    for reservation in trip.reservations:
        if reservation.type == ReservationType.LODGING:
            occupied = set(reservation.related_day_dates) - {trip.metadata.end_date}
            if trip.metadata.start_date != trip.metadata.end_date and not occupied:
                issues.append(f"reservation {reservation.id}: explicit lodging nights required")
            for night in occupied:
                lodging = problem.lodging_by_night.get(night) or nights.get(night)
                if reservation.place_id is None or reservation.place_id != lodging:
                    issues.append(
                        f"reservation {reservation.id}: booked lodging differs on {night}"
                    )
        price = reservation.cost_total
        if price is None and reservation.cost_per_person is not None:
            price = reservation.cost_per_person * party
        if reservation.type in {ReservationType.ACTIVITY, ReservationType.RESTAURANT}:
            candidate = reservations.get(reservation.id)
            if candidate is None or not candidate.required:
                issues.append(f"reservation {reservation.id}: required candidate missing")
            else:
                if reservation.place_id is not None and candidate.place_id != reservation.place_id:
                    issues.append(f"reservation {reservation.id}: candidate place differs")
                if reservation.related_day_dates and any(
                    window.start.astimezone(ZoneInfo(days[day].timezone)).date()
                    not in reservation.related_day_dates
                    for window in candidate.windows
                    for day in days
                    if window.start.astimezone(ZoneInfo(days[day].timezone)).date() == day
                ):
                    issues.append(f"reservation {reservation.id}: candidate date differs")
                if price is not None and candidate.cost_cents != round(price * 100):
                    issues.append(
                        f"reservation {reservation.id}: candidate price differs from recorded total"
                    )
        elif reservation.type in {ReservationType.FLIGHT, ReservationType.TRANSIT}:
            issues.append(f"reservation {reservation.id}: explicit transport model required")
        elif reservation.type == ReservationType.RENTAL_CAR:
            issues.append(f"reservation {reservation.id}: rental pickup/dropoff model required")
        elif price is None and problem.budget_cents is not None:
            issues.append(f"reservation {reservation.id}: cost missing under total budget")
        elif price is not None:
            fixed += round(price * 100)
    if problem.fixed_cost_cents < fixed:
        issues.append("fixed costs omit recorded lodging/other reservation prices")
    if trip.budget.currency != "USD" or trip.metadata.currency != "USD":
        issues.append("currency_conversion_required: planning costs are whole-party USD cents")
    if trip.budget.by_category_caps:
        issues.append("category_budget_model_required: category caps cannot be silently ignored")
    if trip.budget.total_ceiling_usd is not None:
        ceiling = round(trip.budget.total_ceiling_usd * 100)
        reserve = max(0, trip.budget.buffer_pct)
        spendable = int(ceiling / (1 + reserve))
        if problem.budget_cents is None or problem.budget_cents > spendable:
            issues.append("planning budget must preserve the trip's total ceiling")
    return sorted(set(issues))
