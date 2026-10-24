"""Actual map-supplier routing as the dynamics oracle; no distance/speed fallback."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable
from contextlib import redirect_stderr
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
import polyline

from travel_planner.config import Settings
from travel_planner.enrichers.amap_directions import fetch_amap_route
from travel_planner.models import Place
from travel_planner.planning_models import PlanningModel, RouteEvidence, TravelMode


class RouteQuery(PlanningModel):
    """Complete server-built request, with coordinates resolved from the trip."""

    supplier: Literal["google", "amap"]
    from_place_id: str
    to_place_id: str
    origin: tuple[float, float]
    destination: tuple[float, float]
    mode: TravelMode
    departure: datetime

    def cache_key(self) -> str:
        """Identify an exact routing context; only walking is departure-independent.

        Returns:
            str: A stable, credential-free request fingerprint.
        """
        payload: dict[str, Any] = self.model_dump(mode="json")
        payload["departure"] = None if self.mode == "walking" else int(self.departure.timestamp())
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


RouteFetcher = Callable[[RouteQuery, Settings], RouteEvidence | None]


def fetch_map_route(query: RouteQuery, settings: Settings) -> RouteEvidence | None:
    """Request actual supplier geometry and duration, preserving provenance.

    Args:
        query: Server-built origin, destination, transport and departure.
        settings: Explicit workspace credentials, never included in evidence.

    Returns:
        RouteEvidence | None: Actual provider evidence, or no supported route.
    """
    raw: dict[str, Any]
    geometry: str
    duration: int
    distance: int
    transit: bool = query.mode in {"bus", "subway", "train"}
    request_mode: str = "walking" if query.mode == "walking" else "driving"
    if query.supplier == "amap":
        if transit or not settings.AMAP_SERVICE_KEY:
            return None
        with redirect_stderr(io.StringIO()):
            result: dict[str, Any] | None = fetch_amap_route(
                settings.AMAP_SERVICE_KEY, query.origin, query.destination, request_mode
            )
        if result is None:
            return None
        raw = result
        geometry = str(raw.get("polyline") or "")
        duration = int(raw.get("duration_seconds") or 0)
        distance = int(raw.get("distance_meters") or 0)
    else:
        if not settings.GOOGLE_MAPS_API_KEY:
            return None
        params: dict[str, str | int] = {
            "origin": f"{query.origin[0]},{query.origin[1]}",
            "destination": f"{query.destination[0]},{query.destination[1]}",
            "mode": "transit" if transit else request_mode,
            "key": settings.GOOGLE_MAPS_API_KEY,
        }
        if query.mode != "walking":
            params["departure_time"] = int(query.departure.timestamp())
        if transit:
            params["transit_mode"] = "rail" if query.mode == "train" else query.mode
        elif query.mode != "walking":
            params["traffic_model"] = "best_guess"
        response: httpx.Response = httpx.get(
            "https://maps.googleapis.com/maps/api/directions/json", params=params, timeout=12.0
        )
        response.raise_for_status()
        raw = response.json()
        if raw.get("status") != "OK" or not raw.get("routes"):
            return None
        route: dict[str, Any] = raw["routes"][0]
        legs: list[dict[str, Any]] = route.get("legs") or []
        if not legs or any("duration" not in leg or "distance" not in leg for leg in legs):
            return None
        if transit:
            expected: set[str] = {
                "bus": {"BUS", "INTERCITY_BUS", "TROLLEYBUS"},
                "subway": {"SUBWAY", "METRO_RAIL"},
                "train": {
                    "RAIL",
                    "HEAVY_RAIL",
                    "COMMUTER_TRAIN",
                    "HIGH_SPEED_TRAIN",
                    "TRAIN",
                    "LONG_DISTANCE_TRAIN",
                    "TRAM",
                    "MONORAIL",
                },
            }[query.mode]
            vehicles: set[str] = {
                str(step.get("transit_details", {}).get("line", {}).get("vehicle", {}).get("type"))
                for leg in legs
                for step in leg.get("steps", [])
                if step.get("travel_mode") == "TRANSIT"
            }
            if not vehicles or not vehicles <= expected:
                return None
        geometry = str(route.get("overview_polyline", {}).get("points") or "")
        duration = sum(
            int(leg.get("duration_in_traffic", leg["duration"])["value"]) for leg in legs
        )
        distance = sum(int(leg["distance"]["value"]) for leg in legs)
        if transit:
            # Include waiting for the first scheduled service, not just in-vehicle time.
            arrival: int | None = legs[-1].get("arrival_time", {}).get("value")
            if arrival is None:
                return None
            duration = int(arrival) - int(query.departure.timestamp())
    if duration <= 0 or distance < 0 or not geometry:
        return None
    return RouteEvidence(
        id=query.cache_key(),
        supplier=query.supplier,
        from_place_id=query.from_place_id,
        to_place_id=query.to_place_id,
        origin=query.origin,
        destination=query.destination,
        mode=query.mode,
        requested_departure=query.departure,
        fetched_at=datetime.now(UTC),
        duration_seconds=duration,
        distance_meters=distance,
        polyline=geometry,
        response_sha256=hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest(),
        time_model=(
            "static"
            if query.mode == "walking"
            else "current_estimate"
            if query.supplier == "amap"
            else "departure_specific"
        ),
    )


class RouteOracle:
    """Lazy, bounded acquisition with exact-context caching and honest failure reasons."""

    def __init__(
        self,
        places: dict[str, Place],
        settings: Settings,
        supplier: Literal["google", "amap"] | None,
        *,
        allow_network: bool,
        max_calls: int,
        fetcher: RouteFetcher = fetch_map_route,
        routes: dict[str, RouteEvidence] | None = None,
        on_evidence: Callable[[], None] | None = None,
        failed_queries: set[str] | None = None,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        """Bind provider policy and private evidence to one planning run.

        Args:
            places: Current draft's server-read locations.
            settings: Explicit workspace settings.
            supplier: Selected provider, or missing credentials.
            allow_network: Existing server-owner network authorization.
            max_calls: Existing per-operation provider-call budget.
            fetcher: Actual provider adapter or explicitly injected test double.
            routes: Previously checkpointed evidence for this same run.
            on_evidence: Save completed provider work immediately when available.
            failed_queries: Negative results from earlier bounded requests of this run.
            on_failure: Checkpoint supplier failures as well as successes.
        """
        self.places = places
        self.settings = settings
        self.supplier = supplier
        self.allow_network = allow_network
        self.max_calls = max_calls
        self.fetcher = fetcher
        self.routes = dict(routes or {})
        self.on_evidence = on_evidence
        self.on_failure = on_failure
        self.calls = 0
        self.cache_hits = 0
        self.failures: set[str] = set()
        self.failed_queries: set[str] = set(failed_queries or ())

    def get(
        self, origin: str, destination: str, mode: TravelMode, departure: datetime
    ) -> RouteEvidence | None:
        """Obtain actual dynamics at the current state's departure instant.

        Args:
            origin: Current place ID.
            destination: Next place ID.
            mode: Explicit transport mode.
            departure: Current absolute time.

        Returns:
            RouteEvidence | None: Matching validated evidence, never estimated travel.
        """
        start: Place | None = self.places.get(origin)
        end: Place | None = self.places.get(destination)
        if (
            start is None
            or end is None
            or any(coordinate is None for coordinate in (start.lat, start.lng, end.lat, end.lng))
        ):
            self.failures.add("coordinates_missing")
            return None
        if self.supplier is None:
            self.failures.add("credentials_missing")
            return None
        assert start.lat is not None
        assert start.lng is not None
        assert end.lat is not None
        assert end.lng is not None
        query = RouteQuery(
            supplier=self.supplier,
            from_place_id=origin,
            to_place_id=destination,
            origin=(start.lat, start.lng),
            destination=(end.lat, end.lng),
            mode=mode,
            departure=departure,
        )
        key: str = query.cache_key()
        if key in self.routes:
            cached: RouteEvidence = self.routes[key]
            if self._matches(query, cached):
                self.cache_hits += 1
                return cached
        if key in self.failed_queries:
            self.cache_hits += 1
            self.failures.add("route_unavailable_cached")
            return None
        if not self.allow_network:
            self.failures.add("network_disabled")
            return None
        if self.calls >= self.max_calls:
            self.failures.add("provider_call_limit")
            return None
        self.calls += 1
        try:
            evidence: RouteEvidence | None = self.fetcher(query, self.settings)
        except Exception:  # noqa: BLE001 - never expose credential-bearing provider errors
            evidence = None
        if evidence is None or not self._matches(query, evidence):
            self.failures.add("route_unavailable")
            self.failed_queries.add(key)
            if self.on_failure is not None:
                self.on_failure()
            return None
        self.routes[key] = evidence
        if self.on_evidence is not None:
            self.on_evidence()
        return evidence

    @staticmethod
    def _matches(query: RouteQuery, evidence: RouteEvidence) -> bool:
        """Reject evidence for another supplier, location, mode or departure.

        Args:
            query: Actual requested context.
            evidence: Response proposed by the adapter/cache.

        Returns:
            bool: Whether the evidence exactly belongs to this request.
        """
        try:
            points = polyline.decode(evidence.polyline)
        except (ValueError, IndexError, TypeError):
            return False
        if len(points) < 2 or any(
            abs(point[0] - expected[0]) > 0.05 or abs(point[1] - expected[1]) > 0.05
            for point, expected in ((points[0], query.origin), (points[-1], query.destination))
        ):
            return False
        return (
            evidence.id == query.cache_key()
            and evidence.supplier == query.supplier
            and evidence.from_place_id == query.from_place_id
            and evidence.to_place_id == query.to_place_id
            and evidence.origin == query.origin
            and evidence.destination == query.destination
            and evidence.mode == query.mode
            and (
                query.mode == "walking"
                or evidence.requested_departure.timestamp() == query.departure.timestamp()
            )
            and (
                evidence.time_model in {"departure_specific", "current_estimate"}
                or query.mode == "walking"
            )
        )
