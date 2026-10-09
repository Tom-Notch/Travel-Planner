"""Location preview lookup for Street View and Google Place photos.

Fallback order:
1. exact Street View at the requested coordinate
2. nearest Street View panorama around the requested coordinate
3. Google Place photo, if the POI has a Google place_id and photos

The result is a single normalized preview object that the UI and PDF exporter
can consume consistently.
"""

from __future__ import annotations

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

import httpx

from travel_planner.config import CACHE_DIR
from travel_planner.models import Place

LocationPreviewKind = Literal[
    "street_view_exact",
    "panorama",
    "place_photo",
    "street_view_nearest",
    "unavailable",
]

_CACHE_PATH = CACHE_DIR / "location_preview.json"
_CACHE_LOCK = threading.Lock()
# In-memory caches keyed by their JSON file, so each resolver honours its cache_path.
_CACHES: dict[Path, dict[str, dict[str, object]]] = {}


@dataclass(frozen=True)
class LocationPoint:
    lat: float
    lng: float


@dataclass(frozen=True)
class LocationPreview:
    requested: LocationPoint
    kind: LocationPreviewKind
    image_url: str | None
    click_url: str | None
    resolved: LocationPoint | None = None
    distance_meters: int | None = None
    message: str | None = None
    attribution: list[str] | None = None
    # always fetched separately; never None just because SV succeeded
    place_photo_url: str | None = None

    @property
    def is_fallback(self) -> bool:
        return self.kind not in ("street_view_exact", "panorama")

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "requested_lat": self.requested.lat,
            "requested_lng": self.requested.lng,
            "resolved_lat": self.resolved.lat if self.resolved else None,
            "resolved_lng": self.resolved.lng if self.resolved else None,
            "distance_meters": self.distance_meters,
            "image_url": self.image_url,
            "click_url": self.click_url,
            "message": self.message,
            "attribution": self.attribution or [],
            "is_fallback": self.is_fallback,
            "place_photo_url": self.place_photo_url,
        }


@dataclass(frozen=True)
class StreetViewCandidate:
    requested: LocationPoint
    resolved: LocationPoint | None
    image_url: str | None
    click_url: str | None
    distance_meters: int | None
    pano_id: str | None = None


class LocationPreviewResolver:
    """Resolve a preview image/link for a POI coordinate."""

    _EXACT_THRESHOLD_M = 25.0
    _SEARCH_RADII_M = (50, 100, 200, 400, 800, 1600, 3200, 6400, 12800)
    _SEARCH_ANGLES_DEG = tuple(range(0, 360, 45))
    _PLACE_PHOTO_TTL = timedelta(days=7)
    _STREET_VIEW_TTL = timedelta(days=365)
    _PROBE_WORKERS = 20

    def __init__(
        self,
        api_key: str,
        *,
        cache_path: Path = _CACHE_PATH,
        timeout_s: float = 12.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.cache_path = cache_path
        self.timeout_s = timeout_s
        self._client = client

    def resolve(self, place: Place) -> LocationPreview | None:
        if not self.api_key or place.lat is None or place.lng is None:
            return None

        requested = LocationPoint(lat=place.lat, lng=place.lng)
        cache_key = _cache_key(place, requested)
        cached = _cache_get(self.cache_path, cache_key)
        if cached is not None:
            preview = _preview_from_cache(cached)
            if preview is not None and not _is_cache_stale(cached, preview.kind):
                return preview

        preview = self._resolve_uncached(place, requested)
        _cache_set(self.cache_path, cache_key, preview.to_dict())
        return preview

    def _resolve_uncached(self, place: Place, requested: LocationPoint) -> LocationPreview:
        if self._client is not None:
            return self._resolve_with_client(place, requested, self._client)
        with httpx.Client(timeout=self.timeout_s, follow_redirects=True) as client:
            return self._resolve_with_client(place, requested, client)

    def _resolve_with_client(
        self,
        place: Place,
        requested: LocationPoint,
        client: httpx.Client,
    ) -> LocationPreview:
        # Fetch place photo independently — not as a fallback, always alongside SV
        photo_url = self._fetch_place_photo_url(client, place)

        exact = self._street_view_probe(client, requested)
        if (
            exact is not None
            and exact.distance_meters is not None
            and exact.distance_meters <= self._EXACT_THRESHOLD_M
        ):
            return LocationPreview(
                requested=requested,
                kind="street_view_exact",
                resolved=exact.resolved,
                image_url=exact.image_url,
                click_url=exact.click_url,
                distance_meters=exact.distance_meters,
                place_photo_url=photo_url,
            )

        nearest = self._nearest_street_view(client, requested)
        if nearest is not None:
            return LocationPreview(
                requested=requested,
                kind="street_view_nearest",
                resolved=nearest.resolved,
                image_url=nearest.image_url,
                click_url=nearest.click_url,
                distance_meters=nearest.distance_meters,
                message=_nearest_message(nearest.distance_meters),
                place_photo_url=photo_url,
            )

        if exact is not None and exact.resolved is not None:
            return LocationPreview(
                requested=requested,
                kind="street_view_nearest",
                resolved=exact.resolved,
                image_url=exact.image_url,
                click_url=exact.click_url,
                distance_meters=exact.distance_meters,
                message=_nearest_message(exact.distance_meters),
                place_photo_url=photo_url,
            )

        if photo_url is not None:
            return LocationPreview(
                requested=requested,
                kind="place_photo",
                image_url=photo_url,
                click_url=place.place_url or _fallback_click_url(place, requested),
                message="Street View unavailable at the exact spot; using a Google Place photo.",
                place_photo_url=photo_url,
            )

        return LocationPreview(
            requested=requested,
            kind="unavailable",
            image_url=None,
            click_url=nearest.click_url
            if nearest is not None
            else _fallback_click_url(place, requested),
            message="Street View and Google Place photos are unavailable near this location.",
        )

    def _fetch_place_photo_url(self, client: httpx.Client, place: Place) -> str | None:
        """Fetch a Google Place photo URL, using text search when google_place_id is absent."""
        place_id = place.google_place_id

        if not place_id:
            if not place.name or place.lat is None or place.lng is None:
                return None
            try:
                resp = client.get(
                    "https://maps.googleapis.com/maps/api/place/findplacefromtext/json",
                    params={
                        "input": place.name,
                        "inputtype": "textquery",
                        "fields": "place_id",
                        "locationbias": f"point:{place.lat},{place.lng}",
                        "key": self.api_key,
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
            except (httpx.HTTPError, ValueError):
                return None
            if payload.get("status") != "OK":
                return None
            candidates = payload.get("candidates") or []
            if not candidates:
                return None
            place_id = candidates[0].get("place_id") if candidates[0] else None
            if not isinstance(place_id, str) or not place_id:
                return None

        try:
            resp = client.get(
                "https://maps.googleapis.com/maps/api/place/details/json",
                params={"place_id": place_id, "fields": "photos", "key": self.api_key},
            )
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        if payload.get("status") != "OK":
            return None
        photos = (payload.get("result") or {}).get("photos") or []
        if not isinstance(photos, list) or not photos:
            return None
        photo_ref = (photos[0] or {}).get("photo_reference")
        if not isinstance(photo_ref, str) or not photo_ref:
            return None
        return place_photo_url(photo_ref, self.api_key)

    def _street_view_probe(
        self,
        client: httpx.Client,
        requested: LocationPoint,
        radius_m: int = 50,
    ) -> StreetViewCandidate | None:
        try:
            resp = client.get(
                "https://maps.googleapis.com/maps/api/streetview/metadata",
                params={
                    "location": f"{requested.lat},{requested.lng}",
                    "radius": str(radius_m),
                    "key": self.api_key,
                },
            )
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        if payload.get("status") != "OK":
            return None

        location = payload.get("location") or {}
        resolved_lat = location.get("lat")
        resolved_lng = location.get("lng")
        if not isinstance(resolved_lat, (int, float)) or not isinstance(resolved_lng, (int, float)):
            return None

        resolved = LocationPoint(lat=float(resolved_lat), lng=float(resolved_lng))
        distance = int(
            round(_haversine_meters((requested.lat, requested.lng), (resolved.lat, resolved.lng)))
        )
        return StreetViewCandidate(
            requested=requested,
            resolved=resolved,
            image_url=street_view_static_url(
                resolved.lat,
                resolved.lng,
                self.api_key,
                pano_id=payload.get("pano_id") if isinstance(payload.get("pano_id"), str) else None,
            ),
            click_url=street_view_click_url(resolved.lat, resolved.lng),
            distance_meters=distance,
            pano_id=payload.get("pano_id") if isinstance(payload.get("pano_id"), str) else None,
        )

    def _nearest_street_view(
        self,
        client: httpx.Client,
        requested: LocationPoint,
    ) -> StreetViewCandidate | None:
        # Each probe uses a search radius = half the ring radius so overlapping rings
        # guarantee full coverage without pulling in panos more than 2× the ring distance.
        probe_tasks: list[tuple[LocationPoint, int]] = [
            (LocationPoint(lat=lat, lng=lng), max(50, radius_m // 2))
            for radius_m in self._SEARCH_RADII_M
            for lat, lng in _ring_points(requested.lat, requested.lng, radius_m)
        ]

        timeout = self.timeout_s

        def probe(args: tuple[LocationPoint, int]) -> StreetViewCandidate | None:
            point, radius_m = args
            with httpx.Client(timeout=timeout, follow_redirects=True) as c:
                return self._street_view_probe(c, point, radius_m=radius_m)

        best: StreetViewCandidate | None = None
        with ThreadPoolExecutor(max_workers=self._PROBE_WORKERS) as ex:
            for candidate in ex.map(probe, probe_tasks):
                if candidate is None or candidate.resolved is None:
                    continue
                # Distance must be from the original target, not the probe point
                true_dist = int(
                    round(
                        _haversine_meters(
                            (requested.lat, requested.lng),
                            (candidate.resolved.lat, candidate.resolved.lng),
                        )
                    )
                )
                candidate = StreetViewCandidate(
                    requested=requested,
                    resolved=candidate.resolved,
                    image_url=candidate.image_url,
                    click_url=candidate.click_url,
                    distance_meters=true_dist,
                    pano_id=candidate.pano_id,
                )
                if best is None or true_dist < (best.distance_meters or 999_999):
                    best = candidate
        return best

    def _place_photo_preview(self, client: httpx.Client, place: Place) -> LocationPreview | None:
        if not place.google_place_id:
            return None
        try:
            details = client.get(
                "https://maps.googleapis.com/maps/api/place/details/json",
                params={
                    "place_id": place.google_place_id,
                    "fields": "photos,url,name",
                    "key": self.api_key,
                },
            )
            details.raise_for_status()
            payload = details.json()
        except (httpx.HTTPError, ValueError):
            return None

        if payload.get("status") != "OK":
            return None

        result = payload.get("result") or {}
        photos = result.get("photos") or []
        if not isinstance(photos, list) or not photos:
            return None

        first = photos[0] or {}
        photo_reference = first.get("photo_reference")
        if not isinstance(photo_reference, str) or not photo_reference:
            return None

        image_url = place_photo_url(photo_reference, self.api_key)
        click_url = (
            result.get("url") if isinstance(result.get("url"), str) and result.get("url") else None
        )
        if click_url is None:
            click_url = place.place_url or _fallback_click_url(
                place, LocationPoint(lat=place.lat, lng=place.lng)
            )
        attribution = _photo_attributions(first.get("html_attributions"))

        return LocationPreview(
            requested=LocationPoint(lat=place.lat, lng=place.lng),
            kind="place_photo",
            image_url=image_url,
            click_url=click_url,
            message="Street View unavailable at the exact spot; using a Google Place photo.",
            attribution=attribution,
        )


def street_view_click_url(lat: float, lng: float) -> str:
    return "https://www.google.com/maps?" + urlencode({"layer": "c", "cbll": f"{lat},{lng}"})


def street_view_static_url(
    lat: float,
    lng: float,
    api_key: str,
    size: str = "640x360",
    pano_id: str | None = None,
) -> str:
    return _street_view_static_url(lat, lng, api_key, size=size, pano_id=pano_id)


def _street_view_static_url(
    lat: float,
    lng: float,
    api_key: str,
    size: str = "640x360",
    pano_id: str | None = None,
) -> str:
    params: dict[str, str] = {
        "size": size,
        "fov": "90",
        "source": "outdoor",
        "key": api_key,
    }
    if pano_id:
        params["pano"] = pano_id
    else:
        params["location"] = f"{lat},{lng}"
    return "https://maps.googleapis.com/maps/api/streetview?" + urlencode(params)


def place_photo_url(photo_reference: str, api_key: str, maxwidth: int = 1280) -> str:
    return "https://maps.googleapis.com/maps/api/place/photo?" + urlencode(
        {
            "maxwidth": str(maxwidth),
            "photo_reference": photo_reference,
            "key": api_key,
        }
    )


def _fallback_click_url(place: Place, requested: LocationPoint) -> str:
    if place.place_url:
        return place.place_url
    if place.google_place_id:
        return "https://www.google.com/maps/place/?" + urlencode(
            {"q": f"place_id:{place.google_place_id}"}
        )
    return "https://www.google.com/maps/search/?" + urlencode(
        {"api": "1", "query": f"{requested.lat},{requested.lng}"}
    )


def _photo_attributions(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    attrs = [str(v) for v in value if isinstance(v, str) and v.strip()]
    return attrs or None


def _preview_from_cache(payload: dict[str, object]) -> LocationPreview | None:
    kind = payload.get("kind")
    if kind not in (
        "street_view_exact",
        "panorama",
        "place_photo",
        "street_view_nearest",
        "unavailable",
    ):
        return None

    requested_lat = payload.get("requested_lat")
    requested_lng = payload.get("requested_lng")
    if not isinstance(requested_lat, (int, float)) or not isinstance(requested_lng, (int, float)):
        return None

    resolved_lat = payload.get("resolved_lat")
    resolved_lng = payload.get("resolved_lng")
    resolved = None
    if isinstance(resolved_lat, (int, float)) and isinstance(resolved_lng, (int, float)):
        resolved = LocationPoint(lat=float(resolved_lat), lng=float(resolved_lng))

    attribution = payload.get("attribution")
    attrs = [str(v) for v in attribution] if isinstance(attribution, list) else None
    place_photo = payload.get("place_photo_url")
    return LocationPreview(
        requested=LocationPoint(lat=float(requested_lat), lng=float(requested_lng)),
        kind=kind,
        image_url=payload.get("image_url") if isinstance(payload.get("image_url"), str) else None,
        click_url=payload.get("click_url") if isinstance(payload.get("click_url"), str) else None,
        resolved=resolved,
        distance_meters=(
            int(payload["distance_meters"])
            if isinstance(payload.get("distance_meters"), (int, float))
            else None
        ),
        message=payload.get("message") if isinstance(payload.get("message"), str) else None,
        attribution=attrs,
        place_photo_url=place_photo if isinstance(place_photo, str) else None,
    )


def _is_cache_stale(payload: dict[str, object], kind: LocationPreviewKind) -> bool:
    fetched_at = payload.get("fetched_at")
    if not isinstance(fetched_at, str):
        return True
    try:
        fetched = datetime.fromisoformat(fetched_at)
    except ValueError:
        return True
    age = datetime.now(UTC) - fetched
    ttl = (
        LocationPreviewResolver._STREET_VIEW_TTL
        if kind == "panorama" or kind.startswith("street_view")
        else LocationPreviewResolver._PLACE_PHOTO_TTL
    )
    return age > ttl


def _cache_key(place: Place, requested: LocationPoint) -> str:
    return f"{place.id}:{requested.lat:.6f},{requested.lng:.6f}"


def forget_preview_cache(path: Path) -> None:
    """Drop the in-memory copy of the preview cache at ``path`` after a reset.

    Args:
        path (Path): Cache JSON file whose on-disk copy was removed.
    """
    with _CACHE_LOCK:
        _CACHES.pop(path, None)


def _cache_get(path: Path, key: str) -> dict[str, object] | None:
    """Read one preview entry from the cache stored at ``path``.

    Args:
        path (Path): Cache JSON file.
        key (str): Preview cache key.

    Returns:
        dict[str, object] | None: The cached payload, if any.
    """
    with _CACHE_LOCK:
        cache: dict[str, dict[str, object]] = _load_cache(path)
        value: object = cache.get(key)
        return value if isinstance(value, dict) else None


def _cache_set(path: Path, key: str, value: dict[str, object]) -> None:
    """Store one preview entry and persist the cache at ``path``.

    Args:
        path (Path): Cache JSON file.
        key (str): Preview cache key.
        value (dict[str, object]): Preview payload.
    """
    with _CACHE_LOCK:
        cache: dict[str, dict[str, object]] = _load_cache(path)
        payload: dict[str, object] = dict(value)
        payload["fetched_at"] = datetime.now(UTC).isoformat()
        cache[key] = payload
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def _load_cache(path: Path) -> dict[str, dict[str, object]]:
    """Load (once per process) the preview cache stored at ``path``.

    Args:
        path (Path): Cache JSON file.

    Returns:
        dict[str, dict[str, object]]: The mutable in-memory cache for ``path``.
    """
    if path in _CACHES:
        return _CACHES[path]
    loaded: dict[str, dict[str, object]] = {}
    if path.exists():
        payload: object
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}
        if isinstance(payload, dict):
            loaded = {
                str(key): value
                for key, value in payload.items()
                if isinstance(key, str) and isinstance(value, dict)
            }
    _CACHES[path] = loaded
    return loaded


def _ring_points(lat: float, lng: float, radius_m: int) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for angle_deg in LocationPreviewResolver._SEARCH_ANGLES_DEG:
        angle = math.radians(angle_deg)
        north = radius_m * math.cos(angle)
        east = radius_m * math.sin(angle)
        points.append(_offset_point(lat, lng, north, east))
    return points


def _offset_point(lat: float, lng: float, north_m: float, east_m: float) -> tuple[float, float]:
    earth_radius_m = 6_371_000.0
    d_lat = (north_m / earth_radius_m) * (180.0 / math.pi)
    d_lng = (east_m / (earth_radius_m * math.cos(math.radians(lat)))) * (180.0 / math.pi)
    return lat + d_lat, lng + d_lng


def _haversine_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6_371_000.0
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _nearest_message(distance_meters: int | None) -> str:
    if distance_meters is None:
        return "Street View unavailable at the exact spot; using the nearest available panorama."
    return (
        "Street View unavailable at the exact spot; "
        f"using the nearest available panorama {distance_meters} m away."
    )


# ---------------------------------------------------------------------------
# Baidu Panorama + Amap POI fallback for China trips
# ---------------------------------------------------------------------------

_BAIDU_PANORAMA_URL = "https://api.map.baidu.com/panorama/v2"
_AMAP_PLACE_SEARCH_URL = "https://restapi.amap.com/v3/place/text"


class BaiduPanoramaPreviewResolver:
    """Resolve a domestic street-level panorama via Baidu Panorama Static API."""

    def __init__(
        self,
        ak: str,
        *,
        cache_path: Path = _CACHE_PATH,
        timeout_s: float = 12.0,
    ) -> None:
        self.ak = ak
        self.cache_path = cache_path
        self.timeout_s = timeout_s

    def resolve(self, place: Place) -> LocationPreview | None:
        if not self.ak or place.lat is None or place.lng is None:
            return None

        requested = LocationPoint(lat=place.lat, lng=place.lng)
        cache_key = _cache_key(place, requested) + ":baidu-pano"
        cached = _cache_get(self.cache_path, cache_key)
        if cached is not None:
            preview = _preview_from_cache(cached)
            if preview is not None and not _is_cache_stale(cached, preview.kind):
                return preview

        preview = self._resolve_uncached(place, requested)
        _cache_set(self.cache_path, cache_key, preview.to_dict())
        return preview

    def _resolve_uncached(self, place: Place, requested: LocationPoint) -> LocationPreview:
        image_url = baidu_panorama_static_url(requested.lat, requested.lng, self.ak)
        with httpx.Client(timeout=self.timeout_s, follow_redirects=True) as client:
            try:
                resp = client.get(image_url)
                content_type = resp.headers.get("content-type", "")
            except httpx.HTTPError:
                resp = None
                content_type = ""

        click_url = baidu_panorama_click_url(requested.lat, requested.lng, self.ak)
        if resp is not None and resp.status_code == 200 and content_type.startswith("image/"):
            return LocationPreview(
                requested=requested,
                kind="panorama",
                image_url=image_url,
                click_url=click_url,
                message="百度全景 / Baidu Panorama",
                place_photo_url=image_url,
            )

        return LocationPreview(
            requested=requested,
            kind="unavailable",
            image_url=None,
            click_url=click_url,
            message="该地点没有可用百度全景 / No Baidu panorama at this location.",
        )


def baidu_panorama_static_url(lat: float, lng: float, ak: str) -> str:
    return (
        _BAIDU_PANORAMA_URL
        + "?"
        + urlencode(
            {
                "ak": ak,
                "width": "640",
                "height": "360",
                "location": f"{lng},{lat}",
                "coordtype": "wgs84ll",
                "fov": "90",
            }
        )
    )


def baidu_panorama_click_url(lat: float, lng: float, ak: str) -> str:
    return (
        _BAIDU_PANORAMA_URL
        + "?"
        + urlencode(
            {
                "ak": ak,
                "width": "1024",
                "height": "512",
                "location": f"{lng},{lat}",
                "coordtype": "wgs84ll",
                "fov": "180",
            }
        )
    )


class AmapLocationPreviewResolver:
    """Resolve a preview image for a POI via Amap POI text search.

    Amap has no Street View API.  For China trips we fall back to the first
    photo returned by Amap POI text search, plus a default amap:// map link
    as the click_url.
    """

    _PHOTO_TTL = timedelta(days=7)

    def __init__(
        self,
        service_key: str,
        *,
        cache_path: Path = _CACHE_PATH,
        timeout_s: float = 12.0,
    ) -> None:
        self.service_key = service_key
        self.cache_path = cache_path
        self.timeout_s = timeout_s

    def resolve(self, place: Place) -> LocationPreview | None:
        if not self.service_key or place.lat is None or place.lng is None:
            return None

        requested = LocationPoint(lat=place.lat, lng=place.lng)
        cache_key = _cache_key(place, requested) + ":amap"
        cached = _cache_get(self.cache_path, cache_key)
        if cached is not None:
            preview = _preview_from_cache(cached)
            if preview is not None and not _is_cache_stale(cached, preview.kind):
                return preview

        preview = self._resolve_uncached(place, requested)
        _cache_set(self.cache_path, cache_key, preview.to_dict())
        return preview

    def _resolve_uncached(self, place: Place, requested: LocationPoint) -> LocationPreview:
        with httpx.Client(timeout=self.timeout_s, follow_redirects=True) as client:
            photo_url = self._fetch_amap_poi_photo(client, place)
            click_url = _amap_click_url(place, requested)
            if photo_url:
                return LocationPreview(
                    requested=requested,
                    kind="place_photo",
                    image_url=photo_url,
                    click_url=click_url,
                    message="高德 POI 照片 / Amap POI photo (Street View unavailable in China).",
                    place_photo_url=photo_url,
                )
            return LocationPreview(
                requested=requested,
                kind="unavailable",
                image_url=None,
                click_url=click_url,
                message="该地点没有高德 POI 照片 / No Amap POI photo for this location.",
            )

    def _fetch_amap_poi_photo(self, client: httpx.Client, place: Place) -> str | None:
        """Search Amap POI text API for the first photo URL."""
        keywords = place.name or ""
        if not keywords.strip():
            return None

        params: dict[str, str] = {
            "key": self.service_key,
            "keywords": keywords.strip(),
            "offset": "1",
            "page": "1",
            "extensions": "all",  # needed for photos
            "output": "json",
        }

        try:
            resp = client.get(_AMAP_PLACE_SEARCH_URL, params=params, timeout=self.timeout_s)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        if data.get("status") != "1":
            return None

        pois = data.get("pois") or []
        if not pois:
            return None

        first_poi = pois[0]
        photos = first_poi.get("photos") or []
        if not isinstance(photos, list) or not photos:
            return None

        first_photo = photos[0] or {}
        img_url = first_photo.get("url")
        if isinstance(img_url, str) and img_url.strip():
            return img_url.strip()

        return None


def _amap_click_url(place: Place, requested: LocationPoint) -> str:
    """Return a clickable amap:// URL for the POI."""
    if place.place_url and "google" not in place.place_url:
        return place.place_url
    return "https://uri.amap.com/marker?" + urlencode(
        {"position": f"{requested.lng},{requested.lat}", "name": place.name or "POI"}
    )
