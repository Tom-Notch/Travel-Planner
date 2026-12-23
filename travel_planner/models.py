"""Typed data models for Travel-Planner.

The hierarchy: Trip → Day → Item → (optionally) Place. Reservations are a
parallel track: each pins to one or more days + optionally a place.
"""

from __future__ import annotations

from datetime import date, datetime, time
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, ValidationInfo, model_validator

from travel_planner.planning_models import ExecutionRecord
from travel_planner.planning_models import Luggage as Luggage


class ItemType(StrEnum):
    ACTIVITY = "activity"
    TRANSIT = "transit"  # any in-trip movement: drive, walk, ferry, bus, subway, uber
    MEAL = "meal"
    LODGING_CHECK = "lodging_check"
    FLIGHT = "flight"  # cross-airport transit, may cross time zones
    FREE_TIME = "free_time"
    NOTE = "note"


class TransitMode(StrEnum):
    """Specific mode for ItemType.TRANSIT or ItemType.FLIGHT."""

    DRIVING = "driving"
    WALKING = "walking"
    UBER = "uber"
    TAXI = "taxi"
    BUS = "bus"
    SUBWAY = "subway"
    TRAIN = "train"
    FERRY = "ferry"
    FLIGHT = "flight"
    SHUTTLE = "shuttle"


class BookingStatus(StrEnum):
    UNBOOKED = "unbooked"
    RESERVED = "reserved"
    CONFIRMED = "confirmed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class ReservationType(StrEnum):
    FLIGHT = "flight"
    LODGING = "lodging"
    ACTIVITY = "activity"
    TRANSIT = "transit"
    RENTAL_CAR = "rental_car"
    RESTAURANT = "restaurant"
    OTHER = "other"


class StopForecast(BaseModel):
    """Store a dated point forecast with provenance and localized guidance."""

    place_id: str
    local_date: date
    latitude: float
    longitude: float
    timezone: str
    checked_at: AwareDatetime
    source: str = "Open-Meteo"
    low_c: float
    high_c: float
    rain_pct: int = Field(ge=0, le=100)
    wind_kmh: float
    wear: str
    wear_en: str
    # Lower is better. Missing hourly data must not count as a clear sky.
    penalties: dict[str, float] = Field(default_factory=dict)


class Departure(BaseModel):
    """One directional dated service from the attached leg's endpoints."""

    leaves: AwareDatetime
    arrives: AwareDatetime
    service: str
    source: str = Field(min_length=1)


class Person(BaseModel):
    id: str
    name: str
    age: int | None = None
    interests: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)
    role: Literal["leader", "traveler"] = "traveler"
    preferences: dict[str, Any] = Field(default_factory=dict)


class Place(BaseModel):
    """A location with cached Google Places metadata."""

    id: str  # internal slug, e.g. "pearl-harbor-uss-arizona"
    name: str
    name_en: str | None = None  # optional English display name (geocoding still uses `name`)
    address: str | None = None
    address_en: str | None = None
    lat: float | None = None
    lng: float | None = None
    google_place_id: str | None = None
    rating: float | None = None
    user_ratings_total: int | None = None
    price_level: int | None = None  # 0..4
    photos: list[str] = Field(default_factory=list)  # local cached paths
    place_url: str | None = None  # https://www.google.com/maps/place/?q=place_id:...
    street_view_url: str | None = None
    opening_hours: list[str] = Field(default_factory=list)  # raw weekly text
    timezone: str | None = None
    cached_at: datetime | None = None
    notes: str = ""
    notes_en: str | None = None


class TimeWindow(BaseModel):
    """Open-ended: pin start, pin end, or supply duration."""

    start: time | None = None
    end: time | None = None
    duration_minutes: int | None = None


class Item(BaseModel):
    id: str
    type: ItemType = ItemType.ACTIVITY
    title: str
    title_en: str | None = None  # optional English display title
    notes: str = ""
    notes_en: str | None = None

    # Activity items: place_id is where you are.
    # Transit / flight items: from_place_id → to_place_id; place_id mirrors to_place_id.
    place_id: str | None = None
    from_place_id: str | None = None  # transit/flight only
    to_place_id: str | None = None  # transit/flight only

    # Mode for transit/flight items (None for activities).
    mode: TransitMode | None = None

    # Cached route geometry for transit/flight (encoded polyline or great-circle waypoints).
    polyline: str | None = None  # Google encoded polyline (driving / walking)
    waypoints: list[tuple[float, float]] = Field(default_factory=list)  # (lat, lng) for flights

    time_window: TimeWindow | None = None

    # For flight items: dep + arr in their own time zones (IANA) so the UI can render
    # "Depart 06:00 EDT → Arrive 13:42 HST (same day)". When None, fall back to
    # from_place.timezone / to_place.timezone.
    dep_timezone: str | None = None
    arr_timezone: str | None = None

    # Distance + duration metadata (Distance Matrix or Directions).
    distance_meters: int | None = None
    duration_seconds: int | None = None

    # Exact instants and supplier evidence for constraint-scheduled itineraries.
    scheduled_start: datetime | None = None
    scheduled_end: datetime | None = None
    route_evidence_id: str | None = None
    services: list[Departure] = Field(default_factory=list)
    done: bool = False
    luggage: Luggage | None = None

    @model_validator(mode="after")
    def _transport_clock(self) -> Item:
        """Project ticket-local instants onto the legacy clock view, never parse titles."""
        if self.type not in (ItemType.TRANSIT, ItemType.FLIGHT):
            return self
        start: datetime | None = self.scheduled_start
        end: datetime | None = self.scheduled_end
        if start and end and start.tzinfo and end.tzinfo and self.time_window is None:
            self.time_window = TimeWindow(start=start.time(), end=end.time())
        if (
            start
            and end
            and start.tzinfo
            and end.tzinfo
            and (
                self.type == ItemType.FLIGHT or self.mode in (TransitMode.TRAIN, TransitMode.FLIGHT)
            )
            and self.duration_seconds is None
            and end.timestamp() > start.timestamp()
        ):
            self.duration_seconds = int(end.timestamp() - start.timestamp())
        return self

    # Carrier / flight number / line / etc. — free-form per mode.
    carrier: str | None = None  # "United Airlines", "Uber", "Bus #20"
    vehicle_id: str | None = None  # flight number, license plate

    cost_estimate_per_person: float | None = None  # USD
    cost_total: float | None = None  # USD (overrides per_person × headcount)
    booking_url: str | None = None
    reservation_id: str | None = None  # Explicit link; never inferred from titles.
    booking_status: BookingStatus = BookingStatus.UNBOOKED
    confirmation_code: str | None = None
    tags: list[str] = Field(default_factory=list)

    # Optional emoji override for the left-panel itinerary list. When unset, the
    # frontend falls back to a generic glyph picked by item.type (🍽️ / ✈️ / ◇).
    # Useful for differentiating named anchors (🤿 snorkel, 🏄 surf, ⛵ catamaran,
    # 🥾 hike, 👑 palace, 🌺 luau, etc).
    icon: str | None = None

    @model_validator(mode="after")
    def _validate_route(self, info: ValidationInfo) -> Item:
        """Enforce real route geometry for road transit (no straight lines).

        Exempt: train, plane, subway (teleport modes render as honest straight
        lines). Everything else (drive/walk/bus/ferry/taxi/uber/shuttle) MUST
        carry a routed polyline or great-circle waypoints. The server
        auto-backfills (Amap for China, Google elsewhere) before loading, so a
        leg only reaches this hard failure if it genuinely has no route and the
        backfill could not fetch one — at which point failing loud is correct:
        it is the guarantee that a plan never renders a faked straight road.
        The frontend (`transitPath`) and `route_guarantee.verify_snapshot_routes`
        enforce the same rule; keep all three in sync.
        """
        # Authoring writes transit items before `route backfill` fills their
        # polylines; callers pass context={"skip_route_check": True} then, and
        # `verify` / load-time (no context) still enforce the guarantee.
        if info.context and info.context.get("skip_route_check"):
            return self
        # Trains, planes, and subways legitimately render as straight lines;
        # every other transit mode MUST carry a real routed polyline.
        if self.type == ItemType.FLIGHT:
            return self
        if self.type != ItemType.TRANSIT:
            return self
        if self.mode in (TransitMode.TRAIN, TransitMode.SUBWAY, TransitMode.FLIGHT):
            return self
        if self.polyline:
            return self
        if self.waypoints and len(self.waypoints) >= 2:
            return self
        if self.from_place_id and self.to_place_id and self.from_place_id == self.to_place_id:
            return self
        raise ValueError(
            f"transit item {self.id!r} (mode={self.mode}) {self.from_place_id} -> "
            f"{self.to_place_id} has no real route polyline. Straight lines are only "
            "allowed for train / plane / subway. Run "
            "`python -m travel_planner.polyline_backfill <snapshot> --provider amap` first."
        )


class DayPacing(StrEnum):
    CHILL = "chill"  # 1-3 anchor items + lots of slack
    BALANCED = "balanced"  # 4-6 anchor items, mom-friendly default
    PACKED = "packed"  # 6+ anchor items, sunrise-to-sunset


class Day(BaseModel):
    date: date
    title: str | None = None  # e.g., "Old town + harbor"
    title_en: str | None = None
    base: str | None = None  # e.g., "Old town", "Airport hotel"
    base_en: str | None = None
    primary_timezone: str = "Pacific/Honolulu"  # the day's dominant TZ
    pacing: DayPacing | None = None  # None = inherit trip default
    forecasts: list[StopForecast] = Field(default_factory=list)
    completed_through: str | None = None
    observed_at: AwareDatetime | None = None
    changes: list[str] = Field(default_factory=list)
    changes_en: list[str] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list)
    # Synthetic driving legs auto-generated between consecutive stops that no
    # explicit transit item bridges. Populated at load time from the route
    # cache (see travel_planner.connections); never written to the day yaml and
    # never shown in the itinerary list — the map renders them like any routed
    # leg so every adjacent pair of stops is connected by a real route.
    connections: list[Item] = Field(default_factory=list)
    notes: str = ""
    notes_en: str | None = None


class Reservation(BaseModel):
    id: str
    type: ReservationType
    title: str
    title_en: str | None = None
    confirmation_code: str | None = None
    booking_url: str | None = None
    cost_total: float | None = None  # USD total
    cost_per_person: float | None = None  # USD per person
    related_day_dates: list[date] = Field(default_factory=list)
    place_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""
    notes_en: str | None = None


class Base(BaseModel):
    name: str
    name_en: str | None = None
    nights: list[date]
    place_ref: str | None = None


class Budget(BaseModel):
    total_ceiling_usd: float | None = None
    total_confirmed_usd: float | None = None  # actual confirmed/paid so far
    buffer_pct: float = 0.10
    by_category_caps: dict[str, float] = Field(default_factory=dict)
    currency: str = "USD"


class TripMetadata(BaseModel):
    id: str
    title: str
    title_en: str | None = None
    start_date: date
    end_date: date
    primary_destination: str
    primary_destination_en: str | None = None
    timezone_default: str = "UTC"
    currency: str = "USD"


class Trip(BaseModel):
    """Top-level trip aggregate. Constructed by the storage layer from
    ``trip.yaml`` + ``days/*.yaml`` + ``reservations/*.yaml`` + ``places/*.json``.
    """

    metadata: TripMetadata
    people: list[Person] = Field(default_factory=list)
    bases: list[Base] = Field(default_factory=list)
    days: list[Day] = Field(default_factory=list)
    reservations: list[Reservation] = Field(default_factory=list)
    places: dict[str, Place] = Field(default_factory=dict)  # keyed by Place.id
    budget: Budget = Field(default_factory=Budget)
    preferences: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""
    notes_en: str | None = None

    execution: ExecutionRecord | None = None

    def day_for(self, target: date) -> Day | None:
        return next((d for d in self.days if d.date == target), None)

    def place_for(self, place_id: str) -> Place | None:
        return self.places.get(place_id)


class Leg(BaseModel):
    """Computed travel between two consecutive items in a day."""

    from_item_id: str
    to_item_id: str
    from_place_id: str | None = None
    to_place_id: str | None = None
    distance_meters: int | None = None
    duration_seconds: int | None = None
    mode: Literal["driving", "walking", "transit", "bicycling"] = "driving"
    polyline: str | None = None  # encoded polyline


class GapWarning(BaseModel):
    day_date: date
    after_item_id: str | None = None
    before_item_id: str | None = None
    gap_seconds: int
    severity: Literal["info", "warn", "error"] = "info"
    message: str
