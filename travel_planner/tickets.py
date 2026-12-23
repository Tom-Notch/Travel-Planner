"""Check booked movement on the leg, never by guessing from nearby prose."""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from travel_planner.models import (
    BookingStatus,
    Day,
    Item,
    ItemType,
    Luggage,
    TimeWindow,
    TransitMode,
)


def ticket_issues(day: Day, item: Item) -> list[str]:
    """Check ticket clocks and dated directional departures before publication.

    Args:
        day: Departure day.
        item: One movement, optionally with researched departures.

    Returns:
        Blocking findings, including the next service when known.
    """
    if item.type not in (ItemType.FLIGHT, ItemType.TRANSIT):
        return []
    fixed: bool = item.booking_status in {
        BookingStatus.CONFIRMED,
        BookingStatus.RESERVED,
        BookingStatus.COMPLETED,
    } or bool(item.confirmation_code)
    prefix: str = f"item {item.id}: "
    a: datetime | None = item.scheduled_start
    b: datetime | None = item.scheduled_end
    window: TimeWindow | None = item.time_window
    if not a and not b and not fixed and not item.services:
        return []
    if not a or not b or a.tzinfo is None or b.tzinfo is None:
        return [prefix + "supply offset-aware scheduled_start and scheduled_end on this leg"]
    if b.timestamp() <= a.timestamp():
        return [prefix + "arrival must follow departure in absolute time"]
    try:
        origin: ZoneInfo = ZoneInfo(item.dep_timezone or day.primary_timezone)
        destination: ZoneInfo = ZoneInfo(item.arr_timezone) if item.arr_timezone else origin
    except (ValueError, ZoneInfoNotFoundError):
        return [prefix + "invalid timezone"]
    if a.astimezone(origin).date() != day.date:
        return [prefix + "departure is not on this local day"]
    if item.dep_timezone and a.utcoffset() != a.astimezone(origin).utcoffset():
        return [prefix + "departure offset conflicts with station timezone"]
    if item.arr_timezone and b.utcoffset() != b.astimezone(destination).utcoffset():
        return [prefix + "arrival offset conflicts with station timezone"]
    if window and (
        window.start != a.astimezone(origin).time()
        or window.end != b.astimezone(destination).time()
    ):
        return [prefix + "clock view disagrees with ticket instants"]
    if not item.services:
        return []
    if any(s.arrives.timestamp() <= s.leaves.timestamp() for s in item.services):
        return [prefix + "invalid service interval"]
    if any(
        s.leaves.timestamp() == a.timestamp()
        and s.arrives.timestamp() == b.timestamp()
        and (not item.vehicle_id or item.vehicle_id == s.service)
        for s in item.services
    ):
        return []
    upcoming: list[datetime] = [
        s.leaves for s in item.services if s.leaves.timestamp() > a.timestamp()
    ]
    hint: str = "no later supplied service"
    if upcoming:
        nxt: datetime = min(upcoming, key=datetime.timestamp)
        hint = f"next {nxt:%Y-%m-%d %H:%M} (+{int((nxt.timestamp() - a.timestamp()) // 60)} min)"
    return [prefix + f"no matching service at {a:%H:%M}; {hint}"]


def luggage_issues(day: Day, places: set[str]) -> list[str]:
    """Check carried walks and require real drop-off and collection locations.

    Args:
        day: Ordered visits with optional luggage transitions.
        places: Known IDs.

    Returns:
        Unresolved custody or walking-limit findings.
    """
    issues: list[str] = []
    stored: str | None = None
    state: Luggage | None = None
    item: Item
    for item in day.items:
        state = item.luggage or state
        if not state:
            continue
        location: str | None = item.from_place_id or item.place_id
        new: str | None = state.stored_at
        if new and new not in places:
            issues.append(f"{item.id}: unknown luggage storage")
        if stored and stored != new and location != stored:
            issues.append(f"{item.id}: collect luggage at {stored} first")
        if new and stored != new and location != new and not item.done:
            issues.append(f"{item.id}: luggage drop-off is not at {new}")
        stored = new
        limit: int | None = state.walk_limit
        if (
            item.mode == TransitMode.WALKING
            and limit is not None
            and (item.distance_meters is None or item.distance_meters > limit)
        ):
            issues.append(f"{item.id}: verify walking limit of {limit} m")
    return issues
