"""Offline, revision-checked draft authoring shared by the MCP transport.

MCP drafts are atomic aggregate documents in ``plans/drafts/<id>.json``.
Existing multi-file snapshots are read as starting points, never overwritten.
There is deliberately no active-plan global, fetch, booking, or payment path.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import polyline
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from travel_planner.connections import Connection, compute_needed_connections
from travel_planner.execution import check_execution
from travel_planner.models import (
    Base,
    BookingStatus,
    Day,
    Item,
    ItemType,
    Place,
    Reservation,
    TimeWindow,
    TransitMode,
    Trip,
    TripMetadata,
)
from travel_planner.storage import load_trip
from travel_planner.tickets import luggage_issues, ticket_issues
from travel_planner.weather import day_weather, stops

_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z")
_TELEPORT: frozenset[TransitMode] = frozenset(
    {TransitMode.TRAIN, TransitMode.SUBWAY, TransitMode.FLIGHT}
)
_ENDPOINT_TOLERANCE: float = 0.05
# Server-owned item geometry: only routes refresh/backfill may write these.
_ROUTE_FIELDS: tuple[str, ...] = ("polyline", "waypoints", "distance_meters", "duration_seconds")
# An endpoint place that moves farther than this between revisions invalidates the
# geometry of every leg and implicit connection that starts or ends there; smaller
# moves (re-geocoding jitter) keep it.
MOVED_PLACE_METERS: float = 25.0


class WorkflowError(ValueError):
    """A recoverable precondition failure with a stable prefix in MCP errors."""


class DraftItem(Item):
    """The domain Item schema, allowing route geometry to be pending."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _validate_route(self, info: ValidationInfo) -> DraftItem:
        # Domain render validation stays strict; drafts report readiness separately.
        return self


class DraftDay(Day):
    model_config = ConfigDict(extra="forbid")
    # Pydantic rebuilds the field schema with the authoring subtype.
    items: list[DraftItem] = Field(default_factory=list)  # type: ignore[assignment]


class CachedRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    polyline: str
    distance_meters: int | None = None
    duration_seconds: int | None = None


class DraftTrip(Trip):
    """Trip aggregate plus offline cached implicit connections."""

    model_config = ConfigDict(extra="forbid")
    days: list[DraftDay] = Field(default_factory=list)  # type: ignore[assignment]
    route_cache: dict[str, CachedRoute] = Field(default_factory=dict)


class ValidationReport(BaseModel):
    structure_valid: bool
    render_ready: bool
    structural_issues: list[str]
    forecast_gaps: list[str] = Field(default_factory=list)
    readiness_issues: list[str]
    execution_status: Literal["not_configured", "feasible", "invalid"] = "not_configured"
    scope: str = "offline structure and route geometry; not live availability or feasibility"


class PlanView(BaseModel):
    plan_id: str
    revision: str
    source: Literal["draft", "snapshot"]
    draft: DraftTrip
    validation: ValidationReport


class PlanSummary(BaseModel):
    plan_id: str
    title: str | None = None
    revision: str | None = None
    source: Literal["draft", "snapshot"]
    structure_valid: bool = False
    render_ready: bool = False
    error: str | None = None


class PlanList(BaseModel):
    plans: list[PlanSummary]


class AnchorResult(BaseModel):
    """Outcome of anchoring every day to its lodging.

    Attributes:
        plan (PlanView): The plan after anchoring (unchanged when nothing was missing).
        inserted (list[str]): Ids of the transit legs that were added.
    """

    plan: PlanView
    inserted: list[str]


class ProviderStatus(BaseModel):
    credentials_present: dict[str, bool]
    verified: bool = False
    network_access: bool = False
    note: str = "Presence only; credentials are not disclosed or authenticated."


def require_id(value: str) -> str:
    if not _ID.fullmatch(value):
        raise WorkflowError("invalid_id: use 1-96 ASCII letters, digits, underscores or hyphens")
    return value


def _timezone_issue(value: str, label: str, issues: list[str]) -> None:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        issues.append(f"{label}: invalid IANA timezone {value!r}")


def _check_ids(values: list[str], label: str, issues: list[str]) -> None:
    seen: set[str] = set()
    value: str
    for value in values:
        if not _ID.fullmatch(value):
            issues.append(f"{label}: invalid id {value!r}")
        if value in seen:
            issues.append(f"{label}: duplicate id {value!r}")
        seen.add(value)


def _geometry_issue(
    encoded: str | None,
    start: Place | None,
    end: Place | None,
) -> str | None:
    # Surface-leg waypoints may be straight-line guesses: only a real routed
    # polyline can satisfy the readiness guarantee. Teleport modes are exempt.
    if not encoded:
        return "missing real route polyline"
    points: list[tuple[float, float]]
    try:
        points = polyline.decode(encoded)
    except (ValueError, IndexError, TypeError):
        return "invalid route polyline"
    if len(points) < 2:
        return "missing real route geometry"
    lat: float
    lng: float
    for lat, lng in points:
        if not math.isfinite(lat) or not math.isfinite(lng) or not (-90 <= lat <= 90):
            return "invalid route coordinates"
        if not -180 <= lng <= 180:
            return "invalid route coordinates"
    place: Place | None
    point: tuple[float, float]
    for place, point in ((start, points[0]), (end, points[-1])):
        if place is None or place.lat is None or place.lng is None:
            return "route endpoints need known place coordinates"
        if (
            abs(place.lat - point[0]) > _ENDPOINT_TOLERANCE
            or abs(place.lng - point[1]) > _ENDPOINT_TOLERANCE
        ):
            return "stale route endpoints"
    return None


def _check_explicit_bridges(
    days: list[tuple[str, list[dict[str, Any]]]], readiness: list[str]
) -> None:
    """Exclude unrelated transit from the domain's implicit-connection walk.

    A sequence of explicit legs must actually connect the stops straddling it.
    The domain walker treats any transit as a bridge; authoring must establish
    its endpoints first, rather than let an unrelated leg mask a missing route.
    Mutates only the temporary payload used for connection computation.
    """
    previous: str | None = None
    movements: list[dict[str, Any]] = []
    items: list[dict[str, Any]]
    item: dict[str, Any]
    for _, items in days:
        for item in items:
            if item["type"] in (ItemType.TRANSIT.value, ItemType.FLIGHT.value):
                movements.append(item)
                continue
            stop: str | None = item.get("place_id")
            if not stop:
                continue
            if previous is not None and movements:
                expected: str | None = previous
                valid: bool = True
                movement: dict[str, Any]
                for movement in movements:
                    if movement.get("from_place_id") != expected:
                        valid = False
                    expected = movement.get("to_place_id")
                if expected != stop:
                    valid = False
                if not valid:
                    readiness.append(f"connection {previous}->{stop}: unrelated transit endpoints")
                    for movement in movements:
                        movement["type"] = ItemType.NOTE.value
                        movement["place_id"] = None
            previous = stop
            movements = []


# Straight-line distance up to which an inserted lodging leg defaults to walking.
DEFAULT_WALK_MAX_METERS: int = 1200


def _haversine_meters(a: Place, b: Place) -> float | None:
    """Great-circle distance between two located places.

    Args:
        a (Place): First place.
        b (Place): Second place.

    Returns:
        float | None: Distance in meters, or None when either place lacks coordinates.
    """
    if a.lat is None or a.lng is None or b.lat is None or b.lng is None:
        return None
    lat1: float = math.radians(a.lat)
    lat2: float = math.radians(b.lat)
    d_lat: float = lat2 - lat1
    d_lng: float = math.radians(b.lng - a.lng)
    h: float = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2
    return 2 * 6_371_000.0 * math.asin(math.sqrt(h))


def trip_nights(metadata: TripMetadata) -> list[date]:
    """List the nights of a trip: every date from start up to, not including, end.

    Args:
        metadata (TripMetadata): Trip metadata with start and end dates.

    Returns:
        list[date]: Night dates; empty for single-day trips.
    """
    span: int = (metadata.end_date - metadata.start_date).days
    return [metadata.start_date + timedelta(days=offset) for offset in range(max(span, 0))]


def lodging_by_night(trip: Trip) -> tuple[dict[date, str], list[str], list[str]]:
    """Map each night to the place where it is spent, from the trip's bases.

    A base names its nights and, through ``place_ref``, the lodging place.

    Args:
        trip (Trip): Trip whose ``bases`` assign nights to lodging.

    Returns:
        tuple[dict[date, str], list[str], list[str]]: Night → lodging place id;
        structural issues (a night claimed by two bases); readiness issues (a
        base night without a lodging place).
    """
    lodging: dict[date, str] = {}
    claimed: set[date] = set()
    issues: list[str] = []
    readiness: list[str] = []
    base: Base
    night: date
    for base in trip.bases:
        for night in base.nights:
            if night in claimed:
                issues.append(f"night {night}: assigned to more than one base")
                continue
            claimed.add(night)
            if base.place_ref is None:
                readiness.append(f"night {night}: base {base.name!r} has no lodging place_ref")
                continue
            lodging[night] = base.place_ref
    return lodging, issues, readiness


def day_endpoints(day: Day) -> tuple[str | None, str | None]:
    """Return where a day begins and ends: its first and last located place.

    Stops contribute their ``place_id``; transit and flight legs contribute
    ``from_place_id`` when they come first and ``to_place_id`` when they come last.

    Args:
        day (Day): An itinerary day.

    Returns:
        tuple[str | None, str | None]: First and last place ids; None when the
        day has no located item.
    """
    first: str | None = None
    last: str | None = None
    item: Item
    for item in day.items:
        start: str | None
        end: str | None
        if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
            start, end = item.from_place_id, item.to_place_id
        else:
            start = end = item.place_id
        if start is None and end is None:
            continue
        if first is None:
            first = start if start is not None else end
        last = end if end is not None else start
    return first, last


def lodging_anchor_issues(trip: Trip, lodging: dict[date, str]) -> list[str]:
    """Report nights without lodging and days that do not start/end at lodging.

    Every night needs a lodging place. Each day must begin where the previous
    night was spent and end where the coming night is spent. The first day's
    start (home/origin) and the last day's end (home/destination) are free.

    Args:
        trip (Trip): Trip to check.
        lodging (dict[date, str]): Night → lodging place id (see :func:`lodging_by_night`).

    Returns:
        list[str]: Readiness issues, empty when every day is anchored.
    """
    readiness: list[str] = []
    night: date
    for night in trip_nights(trip.metadata):
        if night not in lodging:
            readiness.append(f"night {night}: no lodging (add a base with place_ref)")
    day: Day
    for day in sorted(trip.days, key=lambda value: value.date):
        before: str | None = lodging.get(day.date - timedelta(days=1))
        tonight: str | None = lodging.get(day.date)
        first: str | None
        last: str | None
        first, last = day_endpoints(day)
        if first is None:
            if before is not None and tonight is not None and before != tonight:
                readiness.append(
                    f"day {day.date}: moves lodging from {before!r} to {tonight!r} without any leg"
                )
            continue
        if before is not None and first != before:
            readiness.append(
                f"day {day.date}: starts at {first!r}, not last night's lodging {before!r}"
            )
        if tonight is not None and last != tonight:
            readiness.append(f"day {day.date}: ends at {last!r}, not tonight's lodging {tonight!r}")
    return readiness


# Reservation types that are purchase decisions and need a recorded comparison.
DEFAULT_OPTION_TYPES: tuple[str, ...] = ("lodging", "rental_car", "flight")


def _is_booked(reservation: Reservation) -> bool:
    """Tell whether a reservation is already booked.

    Args:
        reservation (Reservation): Reservation to inspect.

    Returns:
        bool: True with a confirmation code or ``metadata.booking_state == "booked"``.
    """
    return (
        bool(reservation.confirmation_code) or reservation.metadata.get("booking_state") == "booked"
    )


def priced_option_count(reservation: Reservation) -> int:
    """Count the distinct priced options recorded on a reservation.

    Options live in ``metadata.options`` as objects with an ``id`` and a numeric
    ``price_total``; duplicates by id count once.

    Args:
        reservation (Reservation): Reservation to inspect.

    Returns:
        int: Number of distinct options with a finite price.
    """
    options: Any = reservation.metadata.get("options")
    if not isinstance(options, list):
        return 0
    ids: set[str] = set()
    option: Any
    for option in options:
        if not isinstance(option, dict):
            continue
        if option.get("comparable") is False:
            continue
        option_id: Any = option.get("id")
        price: Any = option.get("price_total")
        if option_id is None or isinstance(price, bool) or not isinstance(price, int | float):
            continue
        if math.isfinite(float(price)):
            ids.add(str(option_id))
    return len(ids)


def booking_option_issues(trip: Trip) -> list[str]:
    """Report unbooked reservations decided on too few compared options.

    Active only when ``trip.preferences["min_options_per_booking"]`` is a
    positive integer: every unbooked reservation of a purchase type must then
    carry at least that many distinct priced options in ``metadata.options``.
    Purchase types default to lodging, rental cars and flights; a trip may
    override them with ``preferences["min_options_types"]`` (list of type values).

    Args:
        trip (Trip): Trip to check.

    Returns:
        list[str]: Readiness issues; empty when the preference is unset or met.
    """
    minimum: Any = trip.preferences.get("min_options_per_booking") if trip.preferences else None
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum <= 0:
        return []
    configured: Any = trip.preferences.get("min_options_types")
    types: set[str] = (
        {str(value) for value in configured}
        if isinstance(configured, list)
        else set(DEFAULT_OPTION_TYPES)
    )
    issues: list[str] = []
    reservation: Reservation
    for reservation in trip.reservations:
        if _is_booked(reservation) or reservation.type.value not in types:
            continue
        count: int = priced_option_count(reservation)
        if count < minimum:
            issues.append(
                f"reservation {reservation.id}: compared {count} priced options; "
                f"need at least {minimum} before recommending"
            )
    return issues


def _unique_item_id(base_id: str, taken: set[str]) -> str:
    """Return ``base_id`` or the first free ``base_id-N`` variant.

    Args:
        base_id (str): Preferred identifier.
        taken (set[str]): Identifiers already in use; the result is added to it.

    Returns:
        str: An identifier not previously in ``taken``.
    """
    candidate: str = base_id
    suffix: int = 2
    while candidate in taken:
        candidate = f"{base_id}-{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


def _lodging_leg(
    item_id: str,
    origin: str,
    destination: str,
    places: dict[str, Place],
    mode: TransitMode,
    walk_max_meters: int,
    *,
    departing: bool,
) -> DraftItem:
    """Build a transit leg leaving from, or returning to, the night's lodging.

    Args:
        item_id (str): Identifier for the new item.
        origin (str): Place the leg starts at.
        destination (str): Place the leg ends at.
        places (dict[str, Place]): Trip places, for names and coordinates.
        mode (TransitMode): Mode used beyond walking distance.
        walk_max_meters (int): Straight-line distance up to which the leg walks.
        departing (bool): True for "leave lodging", False for "back to lodging".

    Returns:
        DraftItem: A transit item without route geometry (routes_refresh adds it).
    """
    lodging: Place = places[origin] if departing else places[destination]
    name: str = lodging.name
    name_en: str = lodging.name_en or lodging.name
    distance: float | None = _haversine_meters(places[origin], places[destination])
    chosen: TransitMode = (
        TransitMode.WALKING if distance is not None and distance <= walk_max_meters else mode
    )
    return DraftItem(
        id=item_id,
        type=ItemType.TRANSIT,
        mode=chosen,
        title=f"从{name}出发" if departing else f"回到{name}",
        title_en=f"Leave {name_en}" if departing else f"Back to {name_en}",
        place_id=destination,
        from_place_id=origin,
        to_place_id=destination,
    )


def anchor_days_to_lodging(
    draft: DraftTrip,
    mode: TransitMode = TransitMode.UBER,
    walk_max_meters: int = DEFAULT_WALK_MAX_METERS,
) -> tuple[DraftTrip, list[str]]:
    """Insert the legs that make every day start and end at its lodging.

    For a day that begins somewhere other than last night's lodging, a leg from
    that lodging to the day's first place is prepended; for a day that ends away
    from tonight's lodging, a leg back is appended. Legs within
    ``walk_max_meters`` (straight line) walk; longer ones use ``mode``. Inserted
    legs carry no geometry; call ``routes_refresh`` afterwards.

    Args:
        draft (DraftTrip): Draft to anchor; not mutated.
        mode (TransitMode, optional): Mode for legs beyond walking distance.
            Defaults to ``TransitMode.UBER``.
        walk_max_meters (int, optional): Walking threshold in meters. Defaults to
            :data:`DEFAULT_WALK_MAX_METERS`.

    Returns:
        tuple[DraftTrip, list[str]]: The anchored copy and the ids of inserted items.
    """
    anchored: DraftTrip = draft.model_copy(deep=True)
    lodging: dict[date, str]
    lodging, _, _ = lodging_by_night(anchored)
    taken: set[str] = {item.id for day in anchored.days for item in day.items}
    inserted: list[str] = []
    day: DraftDay
    for day in sorted(anchored.days, key=lambda value: value.date):
        before: str | None = lodging.get(day.date - timedelta(days=1))
        tonight: str | None = lodging.get(day.date)
        first: str | None
        last: str | None
        first, last = day_endpoints(day)
        stamp: str = day.date.strftime("%Y%m%d")
        if first is None:
            if before is not None and tonight is not None and before != tonight:
                leg_id: str = _unique_item_id(f"lodging-move-{stamp}", taken)
                day.items.append(
                    _lodging_leg(
                        leg_id,
                        before,
                        tonight,
                        anchored.places,
                        mode,
                        walk_max_meters,
                        departing=True,
                    )
                )
                inserted.append(leg_id)
            continue
        if before is not None and first != before:
            leg_id = _unique_item_id(f"lodging-depart-{stamp}", taken)
            day.items.insert(
                0,
                _lodging_leg(
                    leg_id,
                    before,
                    first,
                    anchored.places,
                    mode,
                    walk_max_meters,
                    departing=True,
                ),
            )
            inserted.append(leg_id)
        if tonight is not None and last != tonight:
            leg_id = _unique_item_id(f"lodging-return-{stamp}", taken)
            day.items.append(
                _lodging_leg(
                    leg_id,
                    last,
                    tonight,
                    anchored.places,
                    mode,
                    walk_max_meters,
                    departing=False,
                )
            )
            inserted.append(leg_id)
    return anchored, inserted


def validate_draft(draft: DraftTrip) -> ValidationReport:
    """Check semantic invariants and readiness without enriching or mutating."""
    issues: list[str] = []
    readiness: list[str] = []
    metadata: TripMetadata = draft.metadata
    if not _ID.fullmatch(metadata.id):
        issues.append("trip: invalid id")
    if metadata.end_date < metadata.start_date:
        issues.append("trip: end_date precedes start_date")
    _timezone_issue(metadata.timezone_default, "trip", issues)
    _check_ids([person.id for person in draft.people], "people", issues)
    _check_ids([place.id for place in draft.places.values()], "places", issues)
    _check_ids([item.id for day in draft.days for item in day.items], "items", issues)
    _check_ids([reservation.id for reservation in draft.reservations], "reservations", issues)
    reservations_by_id = {reservation.id: reservation for reservation in draft.reservations}
    dates: set[date] = set()
    day: DraftDay
    item: DraftItem
    pid: str
    place: Place
    for pid, place in draft.places.items():
        if pid != place.id:
            issues.append(f"place {pid}: dictionary key does not match id {place.id!r}")
        if not _ID.fullmatch(pid):
            issues.append(f"place {pid}: invalid dictionary key")
        if place.timezone:
            _timezone_issue(place.timezone, f"place {pid}", issues)
        if (place.lat is None) != (place.lng is None):
            issues.append(f"place {pid}: latitude and longitude must be supplied together")
        if place.lat is not None and (not math.isfinite(place.lat) or not -90 <= place.lat <= 90):
            issues.append(f"place {pid}: invalid latitude")
        if place.lng is not None and (not math.isfinite(place.lng) or not -180 <= place.lng <= 180):
            issues.append(f"place {pid}: invalid longitude")
    for day in draft.days:
        if day.date in dates:
            issues.append(f"day {day.date}: duplicate date")
        dates.add(day.date)
        if not metadata.start_date <= day.date <= metadata.end_date:
            issues.append(f"day {day.date}: outside trip date range")
        _timezone_issue(day.primary_timezone, f"day {day.date}", issues)
        if day.connections:
            issues.append(f"day {day.date}: connections are derived; use route_cache instead")
        if bool(day.completed_through) != bool(day.observed_at) or (
            day.completed_through and not any(it.id == day.completed_through for it in day.items)
        ):
            issues.append(f"day {day.date}: invalid progress anchor")
        readiness.extend(luggage_issues(day, set(draft.places)))
        for item in day.items:
            readiness.extend(ticket_issues(day, item))
            label: str = f"item {item.id}"
            if item.reservation_id is not None:
                reservation = reservations_by_id.get(item.reservation_id)
                if reservation is None:
                    issues.append(
                        f"{label}: dangling reservation reference {item.reservation_id!r}"
                    )
                else:
                    item_booked = item.booking_status in {
                        BookingStatus.CONFIRMED,
                        BookingStatus.COMPLETED,
                    }
                    if item_booked != _is_booked(reservation):
                        readiness.append(
                            f"{label}: booking status disagrees with reservation {reservation.id!r}"
                        )
            ref: str | None
            for ref in (item.place_id, item.from_place_id, item.to_place_id):
                if ref is not None and ref not in draft.places:
                    issues.append(f"{label}: dangling place reference {ref!r}")
            timezone: str | None
            for timezone in (item.dep_timezone, item.arr_timezone):
                if timezone:
                    _timezone_issue(timezone, label, issues)
            window: TimeWindow | None = item.time_window
            if window:
                moment: time | None
                for moment in (window.start, window.end):
                    if moment and moment.tzinfo is not None:
                        issues.append(
                            f"{label}: use local clock times with separate IANA timezones"
                        )
                if window.duration_minutes is not None and window.duration_minutes <= 0:
                    issues.append(f"{label}: duration_minutes must be positive")
                if (
                    item.type != ItemType.FLIGHT
                    and not (
                        item.type == ItemType.TRANSIT
                        and item.scheduled_start
                        and item.scheduled_end
                    )
                    and window.start is not None
                    and window.end is not None
                    and window.start.tzinfo is None
                    and window.end.tzinfo is None
                    and window.end <= window.start
                ):
                    issues.append(f"{label}: end time must follow start within the day")
            if item.duration_seconds is not None and item.duration_seconds < 0:
                issues.append(f"{label}: duration_seconds must be nonnegative")
            if item.distance_meters is not None and item.distance_meters < 0:
                issues.append(f"{label}: distance_meters must be nonnegative")
            if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
                if not item.from_place_id or not item.to_place_id:
                    readiness.append(f"{label}: transit endpoints are unresolved")
                elif item.type != ItemType.FLIGHT and item.mode not in _TELEPORT:
                    if item.from_place_id != item.to_place_id:
                        route_issue: str | None = _geometry_issue(
                            item.polyline,
                            draft.places.get(item.from_place_id),
                            draft.places.get(item.to_place_id),
                        )
                        if route_issue:
                            readiness.append(f"{label}: {route_issue}")
            for ref in (item.place_id, item.from_place_id, item.to_place_id):
                if ref in draft.places and draft.places[ref].lat is None:
                    readiness.append(f"{label}: place {ref!r} needs coordinates")
    reservation: Reservation
    for reservation in draft.reservations:
        if reservation.place_id is not None and reservation.place_id not in draft.places:
            issues.append(f"reservation {reservation.id}: dangling place reference")
        related_date: date
        for related_date in reservation.related_day_dates:
            if related_date not in dates:
                issues.append(
                    f"reservation {reservation.id}: dangling day reference {related_date}"
                )
    base: Base
    for base in draft.bases:
        if base.place_ref is not None and base.place_ref not in draft.places:
            issues.append(f"base {base.name}: dangling place reference")
        night: date
        for night in base.nights:
            if not metadata.start_date <= night < metadata.end_date:
                issues.append(f"base {base.name}: night {night} outside trip night range")
    lodging: dict[date, str]
    lodging_issues: list[str]
    lodging_readiness: list[str]
    lodging, lodging_issues, lodging_readiness = lodging_by_night(draft)
    issues.extend(lodging_issues)
    readiness.extend(lodging_readiness)
    readiness.extend(lodging_anchor_issues(draft, lodging))
    readiness.extend(booking_option_issues(draft))
    if not draft.days:
        readiness.append("itinerary has no days yet")
    days_payload: list[tuple[str, list[dict[str, Any]]]] = [
        (day.date.isoformat(), [item.model_dump(mode="json") for item in day.items])
        for day in sorted(draft.days, key=lambda day: day.date)
    ]
    places_payload: dict[str, dict[str, Any]] = {
        pid: place.model_dump(mode="json") for pid, place in draft.places.items()
    }
    _check_explicit_bridges(days_payload, readiness)
    connection: Connection
    for connection in compute_needed_connections(days_payload, places_payload):
        cached: CachedRoute | None = draft.route_cache.get(connection.key)
        reason: str | None = _geometry_issue(
            cached.polyline if cached else None,
            draft.places.get(connection.from_id),
            draft.places.get(connection.to_id),
        )
        if reason:
            readiness.append(f"connection {connection.key}: {reason}")
    gaps: list[str] = []
    if not issues:
        for day in draft.days:
            covered: set[tuple[str, date]] = {
                (f.place_id, f.local_date) for f in day_weather(day, draft)
            }
            gaps.extend(
                f"{local} {pid}" for pid, local in stops(day, draft) if (pid, local) not in covered
            )
    execution = check_execution(draft)
    if execution.status == "invalid":
        readiness.extend(f"execution: {issue}" for issue in execution.issues)
    return ValidationReport(
        forecast_gaps=gaps,
        structure_valid=not issues,
        render_ready=not issues and not readiness,
        structural_issues=issues,
        readiness_issues=list(dict.fromkeys(readiness)),
        execution_status=execution.status,
    )


def _leg_signature(item: Item) -> tuple[ItemType, TransitMode | None, str | None, str | None]:
    """Identify the leg a cached route was computed for.

    Args:
        item (Item): An itinerary item.

    Returns:
        tuple[ItemType, TransitMode | None, str | None, str | None]: Type, mode
        and endpoint place ids.
    """
    return (item.type, item.mode, item.from_place_id, item.to_place_id)


def moved_places(current: DraftTrip, proposed: DraftTrip) -> set[str]:
    """Ids of places whose coordinates moved more than :data:`MOVED_PLACE_METERS`.

    A place that gains, loses or changes its coordinates by more than the
    threshold (for example an approximate rental pin replaced by the booked
    address) makes every route computed to or from it stale. Places that are
    new or removed are not reported: legs to them are new or re-pointed anyway.

    Args:
        current (DraftTrip): The currently published revision.
        proposed (DraftTrip): The client-supplied replacement.

    Returns:
        set[str]: Place ids whose geometry must be recomputed.
    """
    moved: set[str] = set()
    place_id: str
    place: Place
    for place_id, place in proposed.places.items():
        before: Place | None = current.places.get(place_id)
        if before is None:
            continue
        distance: float | None = _haversine_meters(before, place)
        if distance is None:
            if (before.lat, before.lng) != (place.lat, place.lng):
                moved.add(place_id)
        elif distance > MOVED_PLACE_METERS:
            moved.add(place_id)
    return moved


def carry_server_routes(current: DraftTrip, proposed: DraftTrip) -> DraftTrip:
    """Return ``proposed`` with route geometry copied from ``current``.

    Route geometry is written only by the server's refresh/backfill path. A
    client edit keeps an item's previous geometry while its leg (type, mode,
    endpoints) is unchanged and neither endpoint place moved; a new or
    re-pointed leg, or one whose endpoint place moved more than
    :data:`MOVED_PLACE_METERS`, starts without geometry. The implicit-connection
    ``route_cache`` is the current one minus entries touching a moved place.

    Args:
        current (DraftTrip): The currently published revision.
        proposed (DraftTrip): The client-supplied replacement.

    Returns:
        DraftTrip: A new draft; neither input is mutated.
    """
    previous: dict[str, DraftItem] = {item.id: item for day in current.days for item in day.items}
    moved: set[str] = moved_places(current, proposed)
    days: list[DraftDay] = []
    day: DraftDay
    for day in proposed.days:
        items: list[DraftItem] = []
        item: DraftItem
        for item in day.items:
            prior: DraftItem | None = previous.get(item.id)
            keep: bool = (
                prior is not None
                and _leg_signature(prior) == _leg_signature(item)
                and not {item.from_place_id, item.to_place_id} & moved
            )
            source: DraftItem | None = prior if keep else None
            update: dict[str, Any] = {
                field: (
                    getattr(source, field)
                    if source is not None
                    else Item.model_fields[field].get_default(call_default_factory=True)
                )
                for field in _ROUTE_FIELDS
            }
            items.append(item.model_copy(update=update, deep=True))
        days.append(day.model_copy(update={"items": items}))
    route_cache: dict[str, CachedRoute] = {
        key: value.model_copy()
        for key, value in current.route_cache.items()
        if not set(key.split("->")) & moved
    }
    return proposed.model_copy(
        update={"days": days, "route_cache": route_cache, "execution": current.execution},
        deep=True,
    )


class DraftStore:
    """An explicit workspace; atomic JSON publication and per-plan writer locks."""

    def __init__(self, workspace: Path) -> None:
        if not workspace.is_absolute():
            raise WorkflowError("invalid_workspace: --workspace must be an absolute directory")
        if not workspace.is_dir():
            raise WorkflowError("invalid_workspace: --workspace must already exist")
        self.workspace: Path = workspace.resolve()

    def _contained(self, path: Path) -> Path:
        if not path.resolve().is_relative_to(self.workspace):
            raise WorkflowError("unsafe_path: path or symlink escapes the workspace")
        return path

    def _draft_path(self, plan_id: str) -> Path:
        return self._contained(self.workspace / "plans" / "drafts" / f"{require_id(plan_id)}.json")

    def _snapshot_path(self, plan_id: str) -> Path:
        return self._contained(self.workspace / "plans" / "snapshots" / require_id(plan_id))

    def _snapshot_files(self, snapshot: Path) -> list[Path]:
        paths: list[Path] = [snapshot / "trip.yaml", snapshot / "route_cache.json"]
        directory: str
        suffix: str
        for directory, suffix in (("days", "yaml"), ("places", "json"), ("reservations", "yaml")):
            self._contained(snapshot / directory)
            paths.extend(sorted((snapshot / directory).glob(f"*.{suffix}")))
        return [self._contained(path) for path in paths if path.exists()]

    def _snapshot_revision(self, snapshot: Path) -> str:
        digest: Any = hashlib.sha256()
        path: Path
        for path in self._snapshot_files(snapshot):
            digest.update(str(path.relative_to(snapshot)).encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return "snapshot:" + str(digest.hexdigest())

    def get(self, plan_id: str) -> PlanView:
        draft_path: Path = self._draft_path(plan_id)
        draft: DraftTrip
        revision: str
        source: Literal["draft", "snapshot"]
        if draft_path.exists():
            raw: bytes = draft_path.read_bytes()
            draft = DraftTrip.model_validate_json(raw)
            revision = "draft:" + hashlib.sha256(raw).hexdigest()
            source = "draft"
        else:
            snapshot: Path = self._snapshot_path(plan_id)
            if not (snapshot / "trip.yaml").is_file():
                raise WorkflowError(f"not_found: plan {plan_id!r} does not exist")
            revision = self._snapshot_revision(snapshot)
            trip: Trip = load_trip(snapshot, draft=True)
            payload: dict[str, Any] = trip.model_dump(mode="json")
            route_path: Path = self._contained(snapshot / "route_cache.json")
            if route_path.exists():
                payload["route_cache"] = json.loads(route_path.read_text(encoding="utf-8"))
            draft = DraftTrip.model_validate(payload)
            if revision != self._snapshot_revision(snapshot):
                raise WorkflowError(
                    "revision_conflict: source changed during read; reread the plan"
                )
            source = "snapshot"
        return PlanView(
            plan_id=plan_id,
            revision=revision,
            source=source,
            draft=draft,
            validation=validate_draft(draft),
        )

    def list(self) -> PlanList:
        """List drafts and snapshots, reporting unreadable entries instead of failing.

        Returns:
            PlanList: One summary per plan id; malformed plans carry an
            ``unreadable_plan: <ExceptionClass>`` error.
        """
        ids: set[str] = set()
        directory: Path
        entry: Path
        for directory in (
            self.workspace / "plans" / "snapshots",
            self.workspace / "plans" / "drafts",
        ):
            self._contained(directory)
            if directory.exists():
                for entry in directory.iterdir():
                    name: str = entry.stem if directory.name == "drafts" else entry.name
                    if _ID.fullmatch(name) and (
                        (directory.name == "drafts" and entry.suffix == ".json")
                        or (directory.name == "snapshots" and entry.is_dir())
                    ):
                        ids.add(name)
        summaries: list[PlanSummary] = []
        plan_id: str
        for plan_id in sorted(ids):
            try:
                view: PlanView = self.get(plan_id)
                summaries.append(
                    PlanSummary(
                        plan_id=plan_id,
                        title=view.draft.metadata.title,
                        revision=view.revision,
                        source=view.source,
                        structure_valid=view.validation.structure_valid,
                        render_ready=view.validation.render_ready,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - one bad plan must not break listing
                # Only the exception class is reported; never the document content.
                summaries.append(
                    PlanSummary(
                        plan_id=plan_id,
                        source="draft" if self._draft_path(plan_id).exists() else "snapshot",
                        error=f"unreadable_plan: {type(exc).__name__}",
                    )
                )
        return PlanList(plans=summaries)

    @contextmanager
    def _writer_lock(self, plan_id: str) -> Iterator[None]:
        lock_dir: Path = self._contained(self.workspace / "plans" / ".mcp-locks")
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path: Path = self._contained(lock_dir / f"{require_id(plan_id)}.lock")
        descriptor: int = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _write(self, plan_id: str, draft: DraftTrip) -> PlanView:
        target: Path = self._draft_path(plan_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw: str = draft.model_dump_json(indent=2)
        descriptor: int
        temporary_name: str
        descriptor, temporary_name = tempfile.mkstemp(prefix=".draft-", dir=target.parent)
        temporary: Path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            self._contained(target)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return self.get(plan_id)

    def create(self, metadata: TripMetadata) -> PlanView:
        plan_id: str = require_id(metadata.id)
        draft: DraftTrip = DraftTrip(metadata=metadata)
        report: ValidationReport = validate_draft(draft)
        if not report.structure_valid:
            raise WorkflowError("invalid_draft: " + "; ".join(report.structural_issues))
        with self._writer_lock(plan_id):
            if self._draft_path(plan_id).exists() or self._snapshot_path(plan_id).exists():
                raise WorkflowError(f"already_exists: plan {plan_id!r} already exists")
            return self._write(plan_id, draft)

    def replace(
        self,
        plan_id: str,
        expected_revision: str,
        draft: DraftTrip,
        *,
        trusted_routes: bool = False,
    ) -> PlanView:
        """Atomically replace a draft if its revision still matches.

        Route geometry is server-owned. Unless ``trusted_routes`` is set by the
        routes refresh path, ``route_cache`` and every item's route fields are
        carried over from the current revision and caller-supplied values are
        ignored, so an authoring edit can neither forge nor delete a route.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision the caller last observed.
            draft (DraftTrip): Proposed full draft document.
            trusted_routes (bool): Keep ``draft``'s route geometry verbatim; only
                for server-side route refresh/backfill.

        Returns:
            PlanView: The newly published draft view.

        Raises:
            WorkflowError: On invalid drafts, revision conflicts or id changes.
        """
        require_id(plan_id)
        report: ValidationReport = validate_draft(draft)
        if not report.structure_valid:
            raise WorkflowError("invalid_draft: " + "; ".join(report.structural_issues))
        with self._writer_lock(plan_id):
            current: PlanView = self.get(plan_id)
            if expected_revision != current.revision:
                raise WorkflowError("revision_conflict: reread and reconcile before replacing")
            if draft.metadata.id != current.draft.metadata.id:
                raise WorkflowError("invalid_draft: existing trip metadata id cannot change")
            published: DraftTrip = (
                draft if trusted_routes else carry_server_routes(current.draft, draft)
            )
            return self._write(plan_id, published)

    def anchor_lodging(
        self,
        plan_id: str,
        expected_revision: str,
        mode: TransitMode = TransitMode.UBER,
        walk_max_meters: int = DEFAULT_WALK_MAX_METERS,
    ) -> AnchorResult:
        """Insert the legs that make each day start and end at its lodging.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision the caller last observed.
            mode (TransitMode, optional): Mode for legs beyond walking distance.
                Defaults to ``TransitMode.UBER``.
            walk_max_meters (int, optional): Straight-line distance up to which a
                leg walks. Defaults to :data:`DEFAULT_WALK_MAX_METERS`.

        Returns:
            AnchorResult: The (possibly unchanged) plan and the inserted leg ids.

        Raises:
            WorkflowError: On revision conflicts, invalid distances or drafts.
        """
        if not 0 <= walk_max_meters <= 10_000:
            raise WorkflowError("invalid_policy: walk_max_meters must be between 0 and 10000")
        current: PlanView = self.get(plan_id)
        if current.revision != expected_revision:
            raise WorkflowError("revision_conflict: reread and reconcile before anchoring")
        anchored: DraftTrip
        inserted: list[str]
        anchored, inserted = anchor_days_to_lodging(current.draft, mode, walk_max_meters)
        if not inserted:
            return AnchorResult(plan=current, inserted=[])
        return AnchorResult(
            plan=self.replace(plan_id, expected_revision, anchored), inserted=inserted
        )

    def provider_status(self) -> ProviderStatus:
        env_file: Path = self._contained(self.workspace / ".env")
        configured: dict[str, str | None] = (
            dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        )
        names: tuple[str, ...] = (
            "GOOGLE_MAPS_API_KEY",
            "BAIDU_MAPS_AK",
            "AMAP_JS_KEY",
            "AMAP_SERVICE_KEY",
            "ANTHROPIC_API_KEY",
            "DUFFEL_API_KEY_LIVE",
            "LITEAPI_API_KEY",
            "SERPAPI_API_KEY",
            "RAPIDAPI_KEY",
            "APIFY_TOKEN",
        )
        present: dict[str, bool] = {
            name: bool(os.environ.get(name, configured.get(name)) or "") for name in names
        }
        return ProviderStatus(credentials_present=present)
