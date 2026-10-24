"""Programmatic flight research — Skyscanner by default, explicit Google alternative.

Any agent or script can call this without browser automation:

    from travel_planner.sources.flights import FlightSearchClient, SearchParams

    client = FlightSearchClient()
    offers = client.search(SearchParams(
        origin="PIT", destination="HNL",
        date="2026-05-11", passengers=4,
    ))
    for o in offers[:5]:
        print(o)

Carrier exclusion (e.g. no US airlines on international routes):

    US_CARRIERS = frozenset(["delta", "united", "american", "alaska", "hawaiian"])
    offers = client.search(SearchParams(
        origin="HNL", destination="HFE",
        date="2026-05-17", passengers=1,
        exclude_carriers=US_CARRIERS,
    ))

Results are cached as JSON under plans/cache/flights/ with a 4-hour TTL.
Use client.clear_cache(params) or pass bust_cache=True to force a fresh fetch.
"""

from __future__ import annotations

import hashlib
import json
import math
import time as time_mod
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import httpx

from travel_planner.booking_search import BookingQuery, BookingSearchClient
from travel_planner.config import CACHE_DIR, Settings

FLIGHTS_CACHE_DIR = CACHE_DIR / "flights"
_CACHE_TTL = 4 * 60 * 60  # 4 hours

_CABIN_CODES: dict[str, str] = {
    "economy": "1",
    "premium_economy": "2",
    "business": "3",
    "first": "4",
}


# ---------------------------------------------------------------------------
# Public data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SearchParams:
    """Immutable search request.  Pass to FlightSearchClient.search()."""

    origin: str  # IATA code, e.g. "PIT"
    destination: str  # IATA code, e.g. "HNL"
    date: str  # ISO date, e.g. "2026-05-11"
    passengers: int = 1
    cabin: str = "economy"  # economy | premium_economy | business | first
    return_date: str | None = None  # ISO date for round-trip; None = one-way
    exclude_carriers: frozenset[str] = field(default_factory=frozenset)
    # Carrier names/fragments (case-insensitive substrings) to drop from results.
    platform: Literal["skyscanner", "google_flights"] = "skyscanner"


@dataclass(frozen=True)
class FlightSegment:
    """One flight leg in an itinerary."""

    origin: str  # IATA, e.g. "PIT"
    destination: str  # IATA, e.g. "ATL"
    depart_time: str  # "YYYY-MM-DD HH:MM" or ISO-8601
    arrive_time: str
    duration_min: int
    carrier: str  # e.g. "Delta"
    flight_number: str  # e.g. "DL 1504"
    aircraft: str = ""
    travel_class: str = "Economy"


@dataclass(frozen=True)
class FlightOffer:
    """A complete flight itinerary returned by the search client."""

    segments: tuple[FlightSegment, ...]
    total_duration_min: int
    price_usd: float  # total price for all passengers
    cabin: str
    passengers: int
    source: str  # "skyscanner" | "serpapi"
    booking_token: str = ""  # opaque token from the search provider

    @property
    def num_stops(self) -> int:
        return max(0, len(self.segments) - 1)

    @property
    def price_per_person(self) -> float:
        return self.price_usd / max(self.passengers, 1)

    @property
    def carriers(self) -> list[str]:
        seen: list[str] = []
        for s in self.segments:
            if s.carrier and s.carrier not in seen:
                seen.append(s.carrier)
        return seen

    @property
    def via_airports(self) -> list[str]:
        return [s.destination for s in self.segments[:-1]]

    def __str__(self) -> str:
        stops = "nonstop" if self.num_stops == 0 else f"{self.num_stops}-stop"
        h, m = divmod(self.total_duration_min, 60)
        via = " + ".join(self.carriers)
        first, last = self.segments[0], self.segments[-1]
        return (
            f"{first.origin}→{last.destination}  "
            f"${self.price_usd:.0f} total (${self.price_per_person:.0f}/pax)  "
            f"{via}  {stops}  {h}h{m:02d}m  "
            f"dep {_hhmm(first.depart_time)} arr {_hhmm(last.arrive_time)}"
        )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class FlightSearchClient:
    """Search flights programmatically.

    Skyscanner is the default named source. Google Flights requires an explicit
    platform choice; failures never silently substitute another source. Prefer
    booking_search over MCP for richer candidate terms, provenance and pending state.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or Settings()
        FLIGHTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def search(self, params: SearchParams, *, bust_cache: bool = False) -> list[FlightOffer]:
        """Return flight offers sorted by price.

        Results are cached for 4 hours.  Pass bust_cache=True (or call
        clear_cache first) to force a fresh API call.
        """
        if bust_cache:
            self.clear_cache(params)

        cached = self._load_cache(params)
        if cached is not None:
            return cached

        if params.platform == "skyscanner":
            offers = self._search_skyscanner(params, refresh=bust_cache)
        elif params.platform == "google_flights":
            if not self._settings.SERPAPI_API_KEY:
                raise RuntimeError("SERPAPI_API_KEY required for explicit Google Flights search")
            offers = self._search_serpapi(params)
        else:
            raise ValueError("Unsupported flight platform; no automatic substitution")

        offers = _apply_exclusions(offers, params.exclude_carriers)
        offers.sort(key=lambda o: o.price_usd)
        self._save_cache(params, offers)
        return offers

    def clear_cache(self, params: SearchParams) -> None:
        path = self._cache_path(params)
        if path.exists():
            path.unlink()

    # ------------------------------------------------------------------
    # SerpAPI backend
    # ------------------------------------------------------------------

    def _search_serpapi(self, params: SearchParams) -> list[FlightOffer]:
        """Read one-way party totals; never label outbound-only round trips complete.

        Args:
            params: Explicit Google source, route, party size and cabin request.

        Returns:
            Whole-party, one-way source-listed offers, not final checkout quotes.

        Raises:
            RuntimeError: Round-trip selection or independently echoed context is absent.
        """
        if params.return_date is not None:
            # Google returns outbound choices with a round-trip price first.
            # A departure_token lookup is needed to choose a real return leg;
            # this legacy total-only contract cannot represent that pending state.
            raise RuntimeError(
                "google_round_trip_requires_return_selection: "
                "legacy Google client supports one-way research only"
            )
        api_params: dict[str, Any] = {
            "engine": "google_flights",
            "departure_id": params.origin.upper(),
            "arrival_id": params.destination.upper(),
            "outbound_date": params.date,
            "currency": "USD",
            "hl": "en",
            "type": "1" if params.return_date else "2",
            "adults": str(params.passengers),
            "travel_class": _CABIN_CODES.get(params.cabin, "1"),
            "api_key": self._settings.SERPAPI_API_KEY,
        }
        if params.return_date:
            api_params["return_date"] = params.return_date

        resp = httpx.get("https://serpapi.com/search", params=api_params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        echoed = data.get("search_parameters") or {}
        expected = {
            "engine": "google_flights",
            "departure_id": params.origin.upper(),
            "arrival_id": params.destination.upper(),
            "outbound_date": params.date,
            "type": "2",
            "adults": str(params.passengers),
            "currency": "USD",
            "travel_class": _CABIN_CODES.get(params.cabin, "1"),
        }
        if any(str(echoed.get(key)) != value for key, value in expected.items()):
            raise RuntimeError("google_search_conditions_not_echoed: no verified party-total basis")

        offers: list[FlightOffer] = []
        for group in ("best_flights", "other_flights"):
            for item in data.get(group, []):
                offer = self._parse_serpapi_item(item, params)
                if offer:
                    offers.append(offer)
        return offers

    def _parse_serpapi_item(self, item: dict[str, Any], params: SearchParams) -> FlightOffer | None:
        """Keep the source whole-party amount unchanged, rejecting invalid prices.

        Args:
            item: One-way result after response-level request-context verification.
            params: Requested party size used to derive per-person display only.

        Returns:
            Whole-party candidate, or no usable price/segment structure.
        """
        try:
            if params.return_date is not None or item.get("type") != "One way":
                return None
            segs = item.get("flights", [])
            if not segs:
                return None
            segments = tuple(
                FlightSegment(
                    origin=seg["departure_airport"]["id"],
                    destination=seg["arrival_airport"]["id"],
                    depart_time=seg["departure_airport"]["time"],
                    arrive_time=seg["arrival_airport"]["time"],
                    duration_min=int(seg.get("duration", 0)),
                    carrier=seg.get("airline", ""),
                    flight_number=seg.get("flight_number", ""),
                    aircraft=seg.get("airplane", ""),
                    travel_class=seg.get("travel_class", "Economy"),
                )
                for seg in segs
            )
            price_raw = item.get("price")
            if isinstance(price_raw, bool) or not isinstance(price_raw, int | float | str):
                return None
            price = float(price_raw)
            if not math.isfinite(price) or price <= 0:
                return None
            # Google/SerpAPI already returns the requested whole-party amount.
            # Live one/two-adult evidence: the same flights cost USD 260 / 519.
            return FlightOffer(
                segments=segments,
                total_duration_min=int(item.get("total_duration", 0)),
                price_usd=price,
                cabin=params.cabin,
                passengers=params.passengers,
                source="serpapi",
                booking_token=item.get("booking_token", ""),
            )
        except (KeyError, TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Maintained Apify / Skyscanner backend
    # ------------------------------------------------------------------

    def _search_skyscanner(
        self, params: SearchParams, *, refresh: bool = False
    ) -> list[FlightOffer]:
        """Reuse typed source research; pending/unknown totals are never empty inventory.

        Args:
            params: Explicit route, dates, passenger count and cabin.
            refresh: Request fresh terminal research instead of cached results.

        Returns:
            Supplier-listed flight candidates, not checkout-verified bookings.
        """
        query = BookingQuery(
            kind="flight",
            platform="skyscanner",
            origin=params.origin.upper(),
            destination=params.destination.upper(),
            start_date=date.fromisoformat(params.date),
            end_date=date.fromisoformat(params.return_date) if params.return_date else None,
            adults=params.passengers,
            cabin=params.cabin,
        )
        result = BookingSearchClient(self._settings, CACHE_DIR / "booking-search").search(
            query, refresh=refresh
        )
        if result.status != "ready":
            raise RuntimeError(
                f"skyscanner_{result.status}: {result.reason or 'repeat same query to resume'}"
            )
        if any(row.price_total is None for row in result.quotes):
            raise RuntimeError(
                "skyscanner_price_basis_unverified: use structured booking_search results"
            )
        offers: list[FlightOffer] = []
        for row in result.quotes:
            item = {"price": {"raw": row.price_total}, "legs": row.details["legs"]}
            offer = self._parse_skyscanner_item(item, params)
            if offer:
                offers.append(offer)
        return offers

    def _parse_skyscanner_item(
        self, item: dict[str, Any], params: SearchParams
    ) -> FlightOffer | None:
        """Adapt already checked single-party candidate legs to the legacy API.

        Args:
            item: Normalized price and original Skyscanner legs.
            params: Exact search request, not a checkout guarantee.

        Returns:
            Candidate itinerary, or no usable segment structure.
        """
        try:
            price = float(item["price"]["raw"])
            legs = item.get("legs", [])
            if not legs:
                return None
            segments: list[FlightSegment] = []
            for leg in legs:
                for seg in leg.get("segments", []):
                    op = seg.get("operatingCarrier", {})
                    segments.append(
                        FlightSegment(
                            origin=seg["origin"]["displayCode"],
                            destination=seg["destination"]["displayCode"],
                            depart_time=seg["departure"],
                            arrive_time=seg["arrival"],
                            duration_min=int(seg.get("durationInMinutes", 0)),
                            carrier=op.get("name", ""),
                            flight_number=str(seg.get("flightNumber", "")),
                            aircraft="",
                            travel_class=params.cabin,
                        )
                    )
            if not segments:
                return None
            total_duration = sum(int(leg.get("durationInMinutes", 0)) for leg in legs)
            return FlightOffer(
                segments=tuple(segments),
                total_duration_min=total_duration,
                price_usd=price,
                cabin=params.cabin,
                passengers=params.passengers,
                source="skyscanner",
            )
        except (KeyError, TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Cache helpers
    # ------------------------------------------------------------------

    def _cache_key(self, params: SearchParams) -> str:
        raw = json.dumps(
            {
                "origin": params.origin.upper(),
                "destination": params.destination.upper(),
                "date": params.date,
                "passengers": params.passengers,
                "cabin": params.cabin,
                "return_date": params.return_date,
                "platform": params.platform,
                "exclude_carriers": sorted(params.exclude_carriers),
                **(
                    {"serpapi_contract": "whole-party-one-way-v2"}
                    if params.platform == "google_flights"
                    else {}
                ),
            },
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    def _cache_path(self, params: SearchParams) -> Path:
        tag = f"{params.origin.upper()}_{params.destination.upper()}_{params.date}"
        return FLIGHTS_CACHE_DIR / f"{tag}_{self._cache_key(params)}.json"

    def _load_cache(self, params: SearchParams) -> list[FlightOffer] | None:
        path = self._cache_path(params)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text())
            if time_mod.time() - data["cached_at"] > _CACHE_TTL:
                return None
            return [_offer_from_dict(o) for o in data["offers"]]
        except (KeyError, ValueError, json.JSONDecodeError):
            return None

    def _save_cache(self, params: SearchParams, offers: list[FlightOffer]) -> None:
        data = {
            "cached_at": time_mod.time(),
            "params": {
                "origin": params.origin,
                "destination": params.destination,
                "date": params.date,
                "passengers": params.passengers,
                "cabin": params.cabin,
            },
            "offers": [_offer_to_dict(o) for o in offers],
        }
        self._cache_path(params).write_text(json.dumps(data, indent=2))


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _hhmm(time_str: str) -> str:
    """Extract HH:MM from 'YYYY-MM-DD HH:MM' or ISO-8601 strings."""
    if not time_str:
        return ""
    # "2026-05-11 05:40"  →  split by space
    # "2026-05-11T05:40:00"  →  split by T
    part = time_str.replace("T", " ").split(" ")[-1]
    return part[:5]


def _apply_exclusions(offers: list[FlightOffer], exclude: frozenset[str]) -> list[FlightOffer]:
    if not exclude:
        return offers
    excluded_lower = {e.lower() for e in exclude}
    return [
        o
        for o in offers
        if not any(
            any(excl in carrier.lower() for excl in excluded_lower) for carrier in o.carriers
        )
    ]


def _offer_to_dict(o: FlightOffer) -> dict[str, Any]:
    return {
        "segments": [
            {
                "origin": s.origin,
                "destination": s.destination,
                "depart_time": s.depart_time,
                "arrive_time": s.arrive_time,
                "duration_min": s.duration_min,
                "carrier": s.carrier,
                "flight_number": s.flight_number,
                "aircraft": s.aircraft,
                "travel_class": s.travel_class,
            }
            for s in o.segments
        ],
        "total_duration_min": o.total_duration_min,
        "price_usd": o.price_usd,
        "cabin": o.cabin,
        "passengers": o.passengers,
        "source": o.source,
        "booking_token": o.booking_token,
    }


def _offer_from_dict(d: dict[str, Any]) -> FlightOffer:
    return FlightOffer(
        segments=tuple(
            FlightSegment(
                origin=s["origin"],
                destination=s["destination"],
                depart_time=s["depart_time"],
                arrive_time=s["arrive_time"],
                duration_min=s["duration_min"],
                carrier=s["carrier"],
                flight_number=s["flight_number"],
                aircraft=s.get("aircraft", ""),
                travel_class=s.get("travel_class", "Economy"),
            )
            for s in d["segments"]
        ),
        total_duration_min=d["total_duration_min"],
        price_usd=d["price_usd"],
        cabin=d["cabin"],
        passengers=d["passengers"],
        source=d["source"],
        booking_token=d.get("booking_token", ""),
    )
