"""Google GeoProvider adapter — wraps DirectionsClient, emits Route."""

from __future__ import annotations

from typing import TYPE_CHECKING

from travel_planner.providers.base import Capabilities, ProviderKind
from travel_planner.providers.registry import register
from travel_planner.providers.schemas import Route

if TYPE_CHECKING:
    from travel_planner.config import Settings


class GoogleGeoProvider:
    id = "google"
    kind: ProviderKind = "geo"

    def capabilities(self) -> Capabilities:
        return Capabilities(regions=frozenset({"INTL"}), notes="Google Directions")

    def is_available(self, settings: Settings) -> bool:
        return settings.has_maps_key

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
        from travel_planner.enrichers.directions import DirectionsClient

        client = DirectionsClient(Settings().GOOGLE_MAPS_API_KEY)  # type: ignore[call-arg]
        try:
            result = client.get(from_id, to_id, from_lat, from_lng, to_lat, to_lng, mode)
        finally:
            client.close()
        if result is None:
            return None
        return Route(
            provider_id="google",
            from_id=from_id,
            to_id=to_id,
            mode=mode,
            polyline=result.polyline,
            distance_m=result.distance_meters,
            duration_s=result.duration_seconds,
            coord_system="wgs84",
        )


register(GoogleGeoProvider())
