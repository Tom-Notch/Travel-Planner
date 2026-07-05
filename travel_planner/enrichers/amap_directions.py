"""Amap (高德地图) Directions client for China trips.

WGS-84 place coordinates are converted to GCJ-02 (Mars coordinates) before
sending to Amap, because Amap's API requires GCJ-02 input. Returned route
points are converted back to WGS-84 before being re-encoded with the Google
polyline format so the storage layer stays format-agnostic.

The returned polyline is converted back to WGS-84 before storage, so the same
snapshot can still render on Google Maps. Amap renderers shift points to GCJ-02
at draw time.
"""

from __future__ import annotations

import math
import sys
from typing import Any

import httpx

_AMAP_DRIVING_URL = "https://restapi.amap.com/v3/direction/driving"
_AMAP_WALKING_URL = "https://restapi.amap.com/v3/direction/walking"

# ---------------------------------------------------------------------------
# WGS-84 → GCJ-02 (Mars coordinates) conversion
# ---------------------------------------------------------------------------

_A = 6378245.0
_EE = 0.00669342162296594323


def _out_of_china(lat: float, lng: float) -> bool:
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lng(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lng: float) -> tuple[float, float]:
    """Convert WGS-84 coordinates to GCJ-02 (Mars coordinates)."""
    if _out_of_china(lat, lng):
        return lat, lng
    d_lat = _transform_lat(lng - 105.0, lat - 35.0)
    d_lng = _transform_lng(lng - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1.0 - _EE * magic * magic
    sqrt_magic = math.sqrt(magic)
    d_lat = d_lat * 180.0 / (_A * (1.0 - _EE) / (magic * sqrt_magic) * math.pi)
    d_lng = d_lng * 180.0 / (_A / sqrt_magic * math.cos(rad_lat) * math.pi)
    return lat + d_lat, lng + d_lng


def gcj02_to_wgs84(lat: float, lng: float) -> tuple[float, float]:
    """Approximately convert GCJ-02 coordinates back to WGS-84."""
    if _out_of_china(lat, lng):
        return lat, lng
    wgs_lat, wgs_lng = lat, lng
    for _ in range(2):
        shifted_lat, shifted_lng = wgs84_to_gcj02(wgs_lat, wgs_lng)
        wgs_lat += lat - shifted_lat
        wgs_lng += lng - shifted_lng
    return wgs_lat, wgs_lng


# ---------------------------------------------------------------------------
# Route fetching
# ---------------------------------------------------------------------------


def _parse_amap_polyline(steps: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """Convert Amap step polylines ("lng,lat;lng,lat;...") to WGS-84 tuples."""
    coords: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    for step in steps:
        raw = (step.get("polyline") or "").strip()
        for pair in raw.split(";"):
            parts = pair.strip().split(",")
            if len(parts) != 2:
                continue
            try:
                lng, lat = float(parts[0]), float(parts[1])
            except ValueError:
                continue
            pt = gcj02_to_wgs84(lat, lng)  # polyline lib wants (lat, lng)
            if pt not in seen:
                seen.add(pt)
                coords.append(pt)
    return coords


def fetch_amap_route(
    service_key: str,
    origin_wgs84: tuple[float, float],  # (lat, lng) in WGS-84
    destination_wgs84: tuple[float, float],
    mode: str = "driving",
) -> dict[str, Any] | None:
    """Fetch a route from Amap and return {polyline, distance_meters, duration_seconds}.

    The polyline is encoded in Google polyline format and converted back to
    WGS-84 before storage. Amap renderers convert it to GCJ-02 at draw time.
    """
    gcj_origin = wgs84_to_gcj02(*origin_wgs84)
    gcj_dest = wgs84_to_gcj02(*destination_wgs84)
    origin_str = f"{gcj_origin[1]},{gcj_origin[0]}"  # lng,lat
    dest_str = f"{gcj_dest[1]},{gcj_dest[0]}"

    url = _AMAP_WALKING_URL if mode == "walking" else _AMAP_DRIVING_URL
    params: dict[str, str | int] = {
        "origin": origin_str,
        "destination": dest_str,
        "key": service_key,
        "output": "json",
        "extensions": "base",
    }

    try:
        resp = httpx.get(url, params=params, timeout=15.0)
        resp.raise_for_status()
    except httpx.HTTPError as e:
        print(f"  ! Amap HTTP error: {e}", file=sys.stderr)
        return None

    data = resp.json()
    if data.get("status") != "1":
        print(f"  ! Amap error: {data.get('info')} ({data.get('infocode')})", file=sys.stderr)
        return None

    route = data.get("route") or {}
    paths = route.get("paths") or []
    if not paths:
        return None

    path = paths[0]
    distance_m = int(path.get("distance") or 0)
    duration_s = int(path.get("duration") or 0)

    coords = _parse_amap_polyline(path.get("steps") or [])
    if len(coords) < 2:
        return None

    try:
        import polyline as _polyline_lib  # type: ignore[import-not-found]

        encoded = _polyline_lib.encode(coords)
    except ImportError:
        print(
            "  ! polyline library not installed; install with: uv pip install polyline",
            file=sys.stderr,
        )
        return None

    return {
        "polyline": encoded,
        "distance_meters": distance_m,
        "duration_seconds": duration_s,
    }
