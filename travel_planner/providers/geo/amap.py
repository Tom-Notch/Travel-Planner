"""Amap GeoProvider adapter (China) — wraps fetch_amap_route, emits Route."""

from __future__ import annotations

from typing import TYPE_CHECKING

from travel_planner.providers.base import Capabilities, ProviderKind
from travel_planner.providers.registry import register
from travel_planner.providers.schemas import Route

if TYPE_CHECKING:
    from travel_planner.config import Settings


class AmapGeoProvider:
    id = "amap"
    kind: ProviderKind = "geo"

    def capabilities(self) -> Capabilities:
        return Capabilities(regions=frozenset({"CN"}), notes="Amap Directions (China)")

    def is_available(self, settings: Settings) -> bool:
        return settings.has_amap_key

    def route(
        self,
        from_id: str,
        to_id: str,
        from_lat: float,
        from_lng: float,
        to_lat: float,
        to_lng: float,
        mode: str = "driving",
    ) -> Route | None:
        from travel_planner.config import Settings
        from travel_planner.enrichers.amap_directions import fetch_amap_route

        key = Settings().AMAP_SERVICE_KEY  # type: ignore[call-arg]
        data = fetch_amap_route(key, (from_lat, from_lng), (to_lat, to_lng), mode)
        if not data:
            return None
        return Route(
            provider_id="amap",
            from_id=from_id,
            to_id=to_id,
            mode=mode,
            polyline=str(data["polyline"]),
            distance_m=int(data["distance_meters"]),
            duration_s=int(data["duration_seconds"]),
            coord_system="wgs84",
        )


register(AmapGeoProvider())
