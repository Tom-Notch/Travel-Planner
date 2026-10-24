"""Unified provider output schemas (the "统一格式" contract).

Every provider adapter normalizes its raw third-party response into one of these
Pydantic models, so the rest of the app depends on a stable shape regardless of
which provider produced it. This is the anti-corruption layer.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GuideNote(BaseModel):
    """A travel note / guide result (Xiaohongshu, Mafengwo, …)."""

    provider_id: str
    source_id: str  # provider-native id (e.g. note_id)
    title: str
    url: str
    summary: str = ""
    author: str = ""
    images: list[str] = Field(default_factory=list)
    likes: int | None = None
    keyword: str = ""


class FlightLeg(BaseModel):
    origin: str  # IATA
    destination: str  # IATA
    depart_time: str
    arrive_time: str
    duration_min: int
    carrier: str = ""
    flight_number: str = ""


class Offer(BaseModel):
    """A supplier-listed candidate; final terms/checkout may still be unverified."""

    provider_id: str
    source: str = ""
    kind: str  # "flight" | "hotel" | "transport"
    price: float
    currency: str = "USD"
    passengers: int = 1
    legs: list[FlightLeg] = Field(default_factory=list)  # flights
    nights: int | None = None  # hotels
    deep_link: str = ""
    token: str = ""  # opaque booking token from the search provider

    @property
    def price_per_person(self) -> float:
        return self.price / max(self.passengers, 1)


class Route(BaseModel):
    """A real routed leg between two places."""

    provider_id: str
    from_id: str
    to_id: str
    mode: str
    polyline: str
    distance_m: int
    duration_s: int
    coord_system: str = "wgs84"  # "wgs84" | "gcj02"
