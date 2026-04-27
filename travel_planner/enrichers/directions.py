"""Google Directions client with disk cache.

Caches one JSON file per (from_id, to_id, mode) at
``plans/cache/directions/<from>__<to>__<mode>.json``. Cache never expires
unless deleted manually; the underlying road geometry doesn't change daily.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from travel_planner.models import Trip


@dataclass(frozen=True)
class DirectionsResult:
    distance_meters: int
    duration_seconds: int
    polyline: str  # encoded polyline
    raw: dict[str, object]


CACHE_ROOT = Path("plans/cache/directions")


def _cache_path(from_id: str, to_id: str, mode: str) -> Path:
    safe_from = from_id.replace("/", "_")
    safe_to = to_id.replace("/", "_")
    return CACHE_ROOT / f"{safe_from}__{safe_to}__{mode}.json"


class DirectionsClient:
    """Thin wrapper over Google Directions API. Sync HTTPX, since legs are
    fetched at migration time, not at hot-path render time.
    """

    def __init__(self, api_key: str | None) -> None:
        self.api_key = api_key
        self._client = httpx.Client(timeout=10.0)

    def get(
        self,
        from_id: str,
        to_id: str,
        from_lat: float,
        from_lng: float,
        to_lat: float,
        to_lng: float,
        mode: str = "driving",
    ) -> DirectionsResult | None:
        """Fetch directions; returns None if no key + no cache hit."""
        cache = _cache_path(from_id, to_id, mode)
        if cache.exists():
            data = json.loads(cache.read_text(encoding="utf-8"))
            return DirectionsResult(**data)

        if not self.api_key:
            return None

        params = {
            "origin": f"{from_lat},{from_lng}",
            "destination": f"{to_lat},{to_lng}",
            "mode": mode,
            "key": self.api_key,
        }
        try:
            r = self._client.get(
                "https://maps.googleapis.com/maps/api/directions/json", params=params
            )
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, json.JSONDecodeError):
            return None

        if data.get("status") != "OK" or not data.get("routes"):
            return None

        leg = data["routes"][0]["legs"][0]
        result = DirectionsResult(
            distance_meters=int(leg["distance"]["value"]),
            duration_seconds=int(leg["duration"]["value"]),
            polyline=data["routes"][0]["overview_polyline"]["points"],
            raw={
                "summary": data["routes"][0].get("summary"),
                "warnings": data["routes"][0].get("warnings", []),
                "fetched_via": "google-directions",
            },
        )
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(result.__dict__, indent=2), encoding="utf-8")
        return result

    def close(self) -> None:
        self._client.close()


def enrich_transit_items(
    trip: Trip,
    api_key: str | None,
) -> int:
    """Walk every transit/flight Item that has from_place_id + to_place_id and
    isn't yet enriched, fill in polyline + duration_seconds + distance_meters.

    Returns the number of items mutated.
    """
    from travel_planner.enrichers.airports import flight_path_through
    from travel_planner.models import ItemType, TransitMode

    client = DirectionsClient(api_key)
    mutated = 0
    try:
        for day in trip.days:
            for item in day.items:
                if item.type not in (ItemType.TRANSIT, ItemType.FLIGHT):
                    continue
                if item.polyline or item.waypoints:
                    continue  # already enriched
                if not item.from_place_id or not item.to_place_id:
                    continue
                from_p = trip.places.get(item.from_place_id)
                to_p = trip.places.get(item.to_place_id)
                if not from_p or not to_p:
                    continue
                if from_p.lat is None or to_p.lat is None:
                    continue

                # Flight items: great-circle waypoints. Item.tags can include
                # "via:ORD" / "via:LAX" to control layover routing.
                if item.type == ItemType.FLIGHT or item.mode == TransitMode.FLIGHT:
                    via = [t.split(":", 1)[1] for t in item.tags if t.startswith("via:")]
                    iatas: list[str] = []
                    if "iata" in (from_p.notes or "").lower() or len(from_p.id) <= 4:
                        iatas.append(from_p.id.upper().replace("-AIRPORT", "").split("-")[0])
                    iatas += via
                    iatas.append(to_p.id.upper().replace("-AIRPORT", "").split("-")[0])
                    waypoints = flight_path_through(*iatas)
                    if waypoints:
                        item.waypoints = waypoints
                        mutated += 1
                    continue

                # Driving / walking / transit: Google Directions
                gmode = (
                    "walking"
                    if item.mode == TransitMode.WALKING
                    else "transit"
                    if item.mode in (TransitMode.BUS, TransitMode.SUBWAY, TransitMode.TRAIN)
                    else "driving"
                )
                if from_p.lat is None or from_p.lng is None or to_p.lat is None or to_p.lng is None:
                    continue
                result = client.get(
                    item.from_place_id,
                    item.to_place_id,
                    from_p.lat,
                    from_p.lng,
                    to_p.lat,
                    to_p.lng,
                    mode=gmode,
                )
                if result:
                    item.polyline = result.polyline
                    if not item.duration_seconds:
                        item.duration_seconds = result.duration_seconds
                    if not item.distance_meters:
                        item.distance_meters = result.distance_meters
                    mutated += 1
    finally:
        client.close()
    return mutated
