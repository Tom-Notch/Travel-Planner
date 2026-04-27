"""Typed data models for Travel-Planner.

The hierarchy: Trip → Day → Item → (optionally) Place. Reservations are a
parallel track: each pins to one or more days + optionally a place.
"""

from __future__ import annotations

from datetime import date, datetime, time
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ItemType(StrEnum):
    ACTIVITY = "activity"
    TRANSIT = "transit"
    MEAL = "meal"
    LODGING_CHECK = "lodging_check"
    FLIGHT = "flight"
    FREE_TIME = "free_time"
    NOTE = "note"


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


class Person(BaseModel):
    id: str
    name: str
    age: int | None = None
    role: Literal["leader", "traveler"] = "traveler"
    preferences: dict[str, Any] = Field(default_factory=dict)


class Place(BaseModel):
    """A location with cached Google Places metadata."""

    id: str  # internal slug, e.g. "pearl-harbor-uss-arizona"
    name: str
    address: str | None = None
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


class TimeWindow(BaseModel):
    """Open-ended: pin start, pin end, or supply duration."""

    start: time | None = None
    end: time | None = None
    duration_minutes: int | None = None


class Item(BaseModel):
    id: str
    type: ItemType = ItemType.ACTIVITY
    title: str
    notes: str = ""
    place_id: str | None = None  # FK → Place
    time_window: TimeWindow | None = None
    cost_estimate_per_person: float | None = None  # USD
    cost_total: float | None = None  # USD (overrides per_person × headcount)
    booking_url: str | None = None
    booking_status: BookingStatus = BookingStatus.UNBOOKED
    confirmation_code: str | None = None
    tags: list[str] = Field(default_factory=list)


class Day(BaseModel):
    date: date
    title: str | None = None  # e.g., "Pearl Harbor + Luau"
    base: str | None = None  # e.g., "Waikiki", "Kona"
    timezone: str = "Pacific/Honolulu"
    items: list[Item] = Field(default_factory=list)
    notes: str = ""


class Reservation(BaseModel):
    id: str
    type: ReservationType
    title: str
    confirmation_code: str | None = None
    booking_url: str | None = None
    cost_total: float | None = None  # USD total
    cost_per_person: float | None = None  # USD per person
    related_day_dates: list[date] = Field(default_factory=list)
    place_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class Base(BaseModel):
    name: str
    nights: list[date]
    place_ref: str | None = None


class Budget(BaseModel):
    total_ceiling_usd: float | None = None
    buffer_pct: float = 0.10
    by_category_caps: dict[str, float] = Field(default_factory=dict)
    currency: str = "USD"


class TripMetadata(BaseModel):
    id: str
    title: str
    start_date: date
    end_date: date
    primary_destination: str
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
