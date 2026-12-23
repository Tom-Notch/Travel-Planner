"""Time arithmetic for itineraries.

Two responsibilities for v1:
  1. Compute legs (travel time + distance) between consecutive items in a day,
     using Google Maps Distance Matrix when available, falling back to a
     haversine + average-driving-speed estimate.
  2. Detect gaps + over-stuffed days based on TimeWindows.

The Google Maps client is supplied externally (via the FastAPI server's MCP
proxy or a thin httpx wrapper); this module is pure-data so it stays unit
testable.
"""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from travel_planner.models import Day, GapWarning, Item, ItemType, Leg, Place, Trip


class DistanceProvider(Protocol):
    def driving_seconds_meters(
        self, origin: tuple[float, float], destination: tuple[float, float]
    ) -> tuple[int, int]:  # (seconds, meters)
        ...


class HaversineFallback:
    """Free, no-API estimator. Assumes 35 km/h average urban driving."""

    AVERAGE_KMH = 35.0

    def driving_seconds_meters(
        self, origin: tuple[float, float], destination: tuple[float, float]
    ) -> tuple[int, int]:
        meters = _haversine_meters(origin, destination)
        seconds = int((meters / 1000.0 / self.AVERAGE_KMH) * 3600)
        return seconds, int(meters)


def _haversine_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6_371_000.0  # earth radius m
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def compute_legs_for_day(
    day: Day, places: dict[str, Place], provider: DistanceProvider
) -> list[Leg]:
    """Compute legs between consecutive geocoded items in a day."""
    legs: list[Leg] = []
    # Only include activity items (not transits) when computing legs — transit
    # items are themselves the legs, so chaining them again would double-count.
    activity_items = [i for i in day.items if i.type not in (ItemType.TRANSIT, ItemType.FLIGHT)]
    geocoded: list[tuple[Item, Place]] = []
    for i in activity_items:
        if not i.place_id:
            continue
        p = places.get(i.place_id)
        if p is None or p.lat is None or p.lng is None:
            continue
        geocoded.append((i, p))

    for (a_item, a_place), (b_item, b_place) in zip(geocoded, geocoded[1:], strict=False):
        # lat/lng narrowed above; assert for mypy.
        assert a_place.lat is not None
        assert a_place.lng is not None
        assert b_place.lat is not None
        assert b_place.lng is not None
        seconds, meters = provider.driving_seconds_meters(
            (a_place.lat, a_place.lng),
            (b_place.lat, b_place.lng),
        )
        legs.append(
            Leg(
                from_item_id=a_item.id,
                to_item_id=b_item.id,
                from_place_id=a_place.id,
                to_place_id=b_place.id,
                duration_seconds=seconds,
                distance_meters=meters,
                mode="driving",
            )
        )
    return legs


def compute_gaps_for_day(day: Day) -> list[GapWarning]:
    """Find gaps > 60min and overlaps between TimeWindow-bearing items."""
    out: list[GapWarning] = []
    # Keep the original plan for history, not as future conflicts after an early arrival.
    index: int = next((n + 1 for n, i in enumerate(day.items) if i.id == day.completed_through), 0)
    timed: list[Item] = [i for i in day.items[index:] if i.time_window and i.time_window.start]

    zone: ZoneInfo = ZoneInfo(day.primary_timezone)

    def _start_key(it: Item) -> float:
        # Narrowed by the filter above; assert for mypy.
        assert it.time_window is not None
        assert it.time_window.start is not None
        if it.scheduled_start and it.scheduled_start.tzinfo:
            return it.scheduled_start.timestamp()
        return datetime.combine(day.date, it.time_window.start, zone).timestamp()

    timed.sort(key=_start_key)

    for prev, nxt in zip(timed, timed[1:], strict=False):
        prev_end = _end_of(prev) or _start_of(prev)
        next_start = _start_of(nxt)
        if prev_end is None or next_start is None:
            continue
        prev_dt: datetime = prev.scheduled_end or datetime.combine(day.date, prev_end, zone)
        if prev_dt.tzinfo is None:
            prev_dt = prev_dt.replace(tzinfo=zone)
        delta = _start_key(nxt) - prev_dt.timestamp()
        if delta < 0:
            out.append(
                GapWarning(
                    day_date=day.date,
                    after_item_id=prev.id,
                    before_item_id=nxt.id,
                    gap_seconds=int(delta),
                    severity="error",
                    message=(
                        f"{prev.title} ends at {prev_end.strftime('%H:%M')} but "
                        f"{nxt.title} starts at {next_start.strftime('%H:%M')} — "
                        f"overlap of {int(-delta // 60)} min"
                    ),
                )
            )
        elif delta > 60 * 60:
            out.append(
                GapWarning(
                    day_date=day.date,
                    after_item_id=prev.id,
                    before_item_id=nxt.id,
                    gap_seconds=int(delta),
                    severity="info",
                    message=(
                        f"Free time {prev_end.strftime('%H:%M')}–"
                        f"{next_start.strftime('%H:%M')} "
                        f"({int(delta // 60)} min) between {prev.title} and {nxt.title}"
                    ),
                )
            )
    return out


def _start_of(item: Item) -> time | None:
    if not item.time_window:
        return None
    return item.time_window.start


def _end_of(item: Item) -> time | None:
    if not item.time_window:
        return None
    if item.time_window.end:
        return item.time_window.end
    if item.time_window.start and item.time_window.duration_minutes:
        dt = datetime.combine(datetime.today().date(), item.time_window.start) + timedelta(
            minutes=item.time_window.duration_minutes
        )
        return dt.time()
    return None


def recorded_legs_for_day(day: Day) -> list[Leg]:
    """Read supplier-backed leg metadata; unknown durations remain unknown.

    Args:
        day: A day whose explicit movements/connections contain cached route data.

    Returns:
        list[Leg]: Recorded movements, with no distance/speed approximation.
    """
    movements: list[Item] = [
        item for item in day.items if item.type in (ItemType.TRANSIT, ItemType.FLIGHT)
    ] + day.connections
    legs: list[Leg] = []
    for item in movements:
        if item.from_place_id is None or item.to_place_id is None:
            continue
        legs.append(
            Leg(
                from_item_id=item.id,
                to_item_id=item.id,
                from_place_id=item.from_place_id,
                to_place_id=item.to_place_id,
                duration_seconds=item.duration_seconds,
                distance_meters=item.distance_meters,
                polyline=item.polyline,
                mode="walking"
                if item.mode == "walking"
                else "driving"
                if item.mode in {"driving", "taxi", "uber", "shuttle"}
                else "transit",
            )
        )
    return legs


def all_legs(trip: Trip, provider: DistanceProvider | None = None) -> dict[str, list[Leg]]:
    """Read recorded movements by default; legacy providers are explicit diagnostics.

    Args:
        trip: Current trip with hydrated supplier routes.
        provider: Optional explicitly selected legacy diagnostic provider.

    Returns:
        dict[str, list[Leg]]: Recorded legs per ISO date in production callers.
    """
    return {
        day.date.isoformat(): recorded_legs_for_day(day)
        if provider is None
        else compute_legs_for_day(day, trip.places, provider)
        for day in trip.days
    }


def all_gaps(trip: Trip) -> list[GapWarning]:
    out: list[GapWarning] = []
    for d in trip.days:
        out.extend(compute_gaps_for_day(d))
    return out
