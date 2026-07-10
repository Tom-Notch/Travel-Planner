"""Geocoding — turn a place name into WGS-84 coordinates + a clean address.

Authoring plans by hand is where wrong coordinates (and therefore "flying"
routes) creep in. This module makes the tool do it correctly, once:

  * China trips → Amap geocoder (returns GCJ-02, converted back to WGS-84).
  * Elsewhere   → Google geocoder (WGS-84).

Everything downstream stores WGS-84; the frontend/route layers convert to GCJ
only when talking to Amap. Credential-gated: with no usable key, ``geocode``
returns ``None`` and the caller decides how to degrade.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

from travel_planner.config import Settings, detect_map_provider
from travel_planner.enrichers.amap_directions import gcj02_to_wgs84

_AMAP_GEOCODE_URL = "https://restapi.amap.com/v3/geocode/geo"
_GOOGLE_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

Provider = Literal["amap", "google"]


@dataclass(frozen=True)
class GeocodeResult:
    """A resolved location in WGS-84."""

    lat: float
    lng: float
    address: str
    provider: Provider


def _geocode_amap(query: str, key: str) -> GeocodeResult | None:
    params = {"address": query, "key": key, "output": "JSON"}
    try:
        resp = httpx.get(_AMAP_GEOCODE_URL, params=params, timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return None
    if data.get("status") != "1":
        return None
    geocodes = data.get("geocodes") or []
    if not geocodes:
        return None
    top = geocodes[0]
    location = (top.get("location") or "").strip()  # "lng,lat" in GCJ-02
    if "," not in location:
        return None
    lng_str, lat_str = location.split(",", 1)
    try:
        gcj_lat, gcj_lng = float(lat_str), float(lng_str)
    except ValueError:
        return None
    wgs_lat, wgs_lng = gcj02_to_wgs84(gcj_lat, gcj_lng)
    address = str(top.get("formatted_address") or query)
    return GeocodeResult(lat=wgs_lat, lng=wgs_lng, address=address, provider="amap")


def _geocode_google(query: str, key: str) -> GeocodeResult | None:
    params = {"address": query, "key": key}
    try:
        resp = httpx.get(_GOOGLE_GEOCODE_URL, params=params, timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return None
    if data.get("status") != "OK":
        return None
    results = data.get("results") or []
    if not results:
        return None
    top = results[0]
    loc = (top.get("geometry") or {}).get("location") or {}
    lat, lng = loc.get("lat"), loc.get("lng")
    if lat is None or lng is None:
        return None
    address = str(top.get("formatted_address") or query)
    return GeocodeResult(lat=float(lat), lng=float(lng), address=address, provider="google")


def geocode(
    query: str,
    *,
    region_hint: str = "",
    settings: Settings | None = None,
) -> GeocodeResult | None:
    """Resolve ``query`` to WGS-84 coords, picking the region-appropriate provider.

    ``region_hint`` (e.g. the trip's ``primary_destination``) steers CN vs
    international provider choice. Returns ``None`` when no usable key exists or
    the location cannot be resolved.
    """
    s = settings or Settings()  # type: ignore[call-arg]
    prefer: Provider = detect_map_provider(region_hint or query)

    order: list[Provider] = ["amap", "google"] if prefer == "amap" else ["google", "amap"]
    for provider in order:
        if provider == "amap" and s.has_amap_key:
            result = _geocode_amap(query, s.AMAP_SERVICE_KEY)
            if result:
                return result
        elif provider == "google" and s.has_maps_key:
            result = _geocode_google(query, s.GOOGLE_MAPS_API_KEY)
            if result:
                return result
    return None
