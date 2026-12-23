"""PDF guidebook export.

The exporter writes a printable HTML guide, renders Google Maps route
screenshots through the existing frontend Playwright dependency, then asks
Chromium to print the guide as an A4 PDF by default.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import date, time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

import httpx
import polyline
from jinja2 import Environment

from travel_planner.config import CACHE_DIR, OUTPUT_DIR, Settings
from travel_planner.enrichers.amap_directions import wgs84_to_gcj02
from travel_planner.exporters.locale import PdfLocale, label, localize_trip, preview_message
from travel_planner.exporters.option_tables import comparison_context, format_money, option_table
from travel_planner.models import Day, Item, ItemType, Place, Reservation, Trip
from travel_planner.storage import load_trip
from travel_planner.street_view import (
    AmapLocationPreviewResolver,
    BaiduPanoramaPreviewResolver,
    LocationPreviewResolver,
    forget_preview_cache,
)
from travel_planner.weather import day_weather, stops

DAY_COLORS = [
    "#2563eb",
    "#dc2626",
    "#16a34a",
    "#9333ea",
    "#ea580c",
    "#0891b2",
    "#be123c",
    "#4f46e5",
    "#65a30d",
    "#c026d3",
    "#0f766e",
    "#ca8a04",
]

DEFAULT_PAPER_SIZE = "A4"

# Amap static-map (Web service) rendering. Unlike the JS map that a headless
# browser must load, the static-map endpoint returns a ready PNG over plain
# HTTP with no domain whitelist, so it works reliably during export.
_AMAP_STATICMAP_URL = "https://restapi.amap.com/v3/staticmap"
_STATIC_MAP_SIZE = "1000*640"  # max side is 1024; scale=2 doubles the pixels
_STATIC_MAP_SCALE = 2
# Single-character marker labels the Amap static-map API accepts (0-9, A-Z).
_STATIC_MARKER_LABELS = "123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# Keep the whole request inside a safe GET URL length by budgeting polyline
# vertices across every path drawn on one map.
_STATIC_PATH_POINT_BUDGET = 320
_STATIC_PATH_MAX_POINTS = 60
# The Amap static-map endpoint rejects requests with too many elements
# (infocode 20003). Empirically it tolerates ~4 path blocks and ~10 markers,
# so cap both. Maps that exceed the path cap (e.g. the whole-trip overview)
# merge their legs into a single continuous route line.
_STATIC_MAX_PATHS = 4
_STATIC_MAX_MARKERS = 10


def _amap_color(hex_color: str) -> str:
    """Convert ``#2563eb`` to the ``0x2563eb`` form Amap expects."""
    return "0x" + hex_color.lstrip("#")


def _thin(seq: list[Any], max_len: int) -> list[Any]:
    """Evenly sample ``seq`` down to ``max_len`` elements, keeping both ends."""
    if max_len < 1 or len(seq) <= max_len:
        return list(seq)
    if max_len == 1:
        return [seq[0]]
    step = (len(seq) - 1) / (max_len - 1)
    picked = sorted({round(i * step) for i in range(max_len)})
    return [seq[i] for i in picked]


def _amap_path_lnglat(path: MapPathSpec, max_points: int) -> list[tuple[float, float]]:
    """Return GCJ-02 ``(lng, lat)`` vertices for a path, thinned for URL length."""
    import polyline as _polyline_lib

    raw: list[tuple[float, float]] = []  # WGS-84 (lat, lng)
    if path.encoded_polyline:
        try:
            raw = list(_polyline_lib.decode(path.encoded_polyline))
        except (ValueError, IndexError):
            raw = []
    elif path.points:
        raw = [(p["lat"], p["lng"]) for p in path.points]
    if len(raw) < 2:
        return []
    gcj = [wgs84_to_gcj02(lat, lng) for lat, lng in raw]
    lnglat = [(lng, lat) for lat, lng in gcj]
    return _thin(lnglat, max_points)


def _amap_path_params(paths: list[MapPathSpec]) -> list[str]:
    """Render path specs into Amap ``paths=`` blocks, coalescing when too many."""
    drawable = [p for p in paths if (p.encoded_polyline or p.points)]
    if not drawable:
        return []

    # Too many legs for one request: merge them into a single continuous route
    # line (day order is preserved), which is exactly what an overview wants.
    if len(drawable) > _STATIC_MAX_PATHS:
        merged: list[tuple[float, float]] = []
        for p in drawable:
            merged.extend(_amap_path_lnglat(p, _STATIC_PATH_MAX_POINTS))
        merged = _thin(merged, _STATIC_PATH_POINT_BUDGET)
        if len(merged) < 2:
            return []
        coords = ";".join(f"{lng:.6f},{lat:.6f}" for lng, lat in merged)
        return [f"5,{_amap_color(drawable[0].color)},1,,:{coords}"]

    per_path = max(2, min(_STATIC_PATH_MAX_POINTS, _STATIC_PATH_POINT_BUDGET // len(drawable)))
    params: list[str] = []
    for p in drawable:
        pts = _amap_path_lnglat(p, per_path)
        if len(pts) < 2:
            continue
        coords = ";".join(f"{lng:.6f},{lat:.6f}" for lng, lat in pts)
        weight = max(2, min(15, p.weight or 5))
        params.append(f"{weight},{_amap_color(p.color)},1,,:{coords}")
    return params


def _amap_static_url(spec: MapScreenshotSpec, key: str) -> str | None:
    """Build an Amap static-map URL for one map spec, or None if it is empty."""
    from urllib.parse import quote

    path_params = _amap_path_params(spec.paths)

    markers = _thin(list(spec.markers), _STATIC_MAX_MARKERS)
    marker_params: list[str] = []
    for index, m in enumerate(markers):
        lat, lng = wgs84_to_gcj02(m.lat, m.lng)
        label = _STATIC_MARKER_LABELS[index] if index < len(_STATIC_MARKER_LABELS) else ""
        marker_params.append(f"mid,{_amap_color(m.color)},{label}:{lng:.6f},{lat:.6f}")

    if not path_params and not marker_params:
        return None

    query = [
        f"key={key}",
        f"size={_STATIC_MAP_SIZE}",
        f"scale={_STATIC_MAP_SCALE}",
    ]
    if marker_params:
        query.append("markers=" + quote("|".join(marker_params), safe=":;,|"))
    if path_params:
        query.append("paths=" + quote("|".join(path_params), safe=":;,|"))
    return _AMAP_STATICMAP_URL + "?" + "&".join(query)


# The Amap service key has a modest QPS ceiling; pace requests and retry the
# throttled ones so a multi-day trip renders every map instead of dropping the
# ones that happened to land in the same second.
_STATIC_MAP_REQUEST_DELAY = 0.35
_STATIC_MAP_MAX_ATTEMPTS = 4


def _render_amap_static_maps(specs: list[MapScreenshotSpec], key: str) -> set[str]:
    """Download an Amap static-map PNG for each spec. Returns the ids that rendered.

    A single failed map is skipped (logged) so the itinerary PDF still emits,
    mirroring the fault-tolerant behaviour of the JS renderer.
    """
    import time

    rendered: set[str] = set()
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        for spec in specs:
            url = _amap_static_url(spec, key)
            if url is None:
                continue
            last_error = ""
            for attempt in range(_STATIC_MAP_MAX_ATTEMPTS):
                if attempt:
                    time.sleep(_STATIC_MAP_REQUEST_DELAY * (attempt + 1))
                try:
                    resp = client.get(url)
                except httpx.HTTPError as exc:  # pragma: no cover - network dependent
                    last_error = str(exc)
                    continue
                content_type = resp.headers.get("content-type", "")
                if resp.status_code == 200 and content_type.startswith("image"):
                    Path(spec.output_path).write_bytes(resp.content)
                    rendered.add(spec.id)
                    break
                # Non-image response is usually a transient throttle (CUQPS) or
                # engine hiccup (20003); worth another attempt before giving up.
                body = resp.text[:120]
                last_error = f"HTTP {resp.status_code} {content_type or 'no content-type'}: {body}"
            else:
                print(f"[pdf] skipping static map {spec.id!r}: {last_error}")
            time.sleep(_STATIC_MAP_REQUEST_DELAY)
    return rendered


# Browser-rendered route maps are saved as JPEG: Google map tiles cost
# 0.9-1.5 MB per map as PNG but ~200 KB as JPEG at the print size.
MAP_SCREENSHOT_SUFFIX = ".jpg"

# Chromium embeds Apple's system UI fonts (-apple-system, PingFang) as many
# Type 3 fonts, which bloats the PDF; Helvetica Neue and Heiti SC embed as
# compact CID TrueType subsets. Later families cover other platforms.
PDF_FONT_STACK = (
    '"Helvetica Neue", Helvetica, Arial, "Heiti SC", "Microsoft YaHei", '
    '"Noto Sans CJK SC", "Noto Sans SC", sans-serif'
)


@dataclass(frozen=True)
class PdfExportResult:
    pdf_path: Path
    html_path: Path
    assets_dir: Path


@dataclass(frozen=True)
class MapMarkerSpec:
    lat: float
    lng: float
    label: str
    color: str
    title: str
    duration_minutes: int | None = None
    scale: int = 11


@dataclass(frozen=True)
class MapPathSpec:
    color: str
    encoded_polyline: str | None = None
    points: list[dict[str, float]] | None = None
    geodesic: bool = False
    weight: int = 5
    duration_minutes: int | None = None


@dataclass(frozen=True)
class MapScreenshotSpec:
    id: str
    title: str
    output_path: str
    markers: list[MapMarkerSpec]
    paths: list[MapPathSpec]
    locale: PdfLocale = "en"


def export_pdf(
    snapshot_dir: Path,
    output_path: Path | None = None,
    *,
    settings: Settings | None = None,
    include_poi_images: bool = True,
    max_poi_images_per_day: int = 6,
    paper_size: str = DEFAULT_PAPER_SIZE,
    map_provider: Literal["google", "amap"] = "google",
    export_root: Path | None = None,
    cache_root: Path | None = None,
    web_root: Path | None = None,
    locale: PdfLocale = "en",
) -> PdfExportResult:
    """Export the active trip snapshot to a PDF guidebook.

    Google is the default renderer. Use ``map_provider="amap"`` to render the
    same guide with Amap screenshots, Amap POI photos, and uri.amap.com links.

    Args:
        snapshot_dir: Source snapshot directory.
        output_path: Optional destination PDF.
        settings: Provider credentials read only on the server.
        include_poi_images: Include the existing optional place previews.
        max_poi_images_per_day: Maximum existing preview images per day.
        paper_size: Chromium paper format.
        map_provider: Existing map screenshot provider.
        export_root: Request-isolated artifact directory, when supplied.
        cache_root: Request-isolated preview cache, when supplied.
        web_root: Directory containing the existing Node renderer.
        locale: Output language; select authored translations with UI-style fallback.

    Returns:
        Paths to the PDF, printable HTML and image assets.

    Raises:
        ValueError: The output language is unsupported.
        RuntimeError: Node or the Chromium renderer is unavailable.
    """

    if locale not in ("zh", "en"):
        raise ValueError("PDF locale must be zh or en")
    trip = load_trip(snapshot_dir)
    settings = settings or Settings()
    provider = map_provider

    export_root = export_root if export_root is not None else OUTPUT_DIR / "pdf"
    assets_dir = export_root / "assets"
    maps_dir = assets_dir / "maps"
    poi_dir = assets_dir / "poi"
    export_root.mkdir(parents=True, exist_ok=True)
    if maps_dir.exists():
        shutil.rmtree(maps_dir)
    if poi_dir.exists():
        shutil.rmtree(poi_dir)
    preview_cache = (cache_root if cache_root is not None else CACHE_DIR) / "location_preview.json"
    if preview_cache.exists():
        preview_cache.unlink()
    forget_preview_cache(preview_cache)
    maps_dir.mkdir(parents=True, exist_ok=True)
    poi_dir.mkdir(parents=True, exist_ok=True)

    # Pick the right resolver & map key for screenshots.
    preview_resolver: (
        LocationPreviewResolver | AmapLocationPreviewResolver | BaiduPanoramaPreviewResolver | None
    )
    if provider == "amap":
        preview_resolver = (
            BaiduPanoramaPreviewResolver(settings.BAIDU_MAPS_AK, cache_path=preview_cache)
            if settings.has_baidu_panorama_key
            else AmapLocationPreviewResolver(settings.AMAP_SERVICE_KEY, cache_path=preview_cache)
            if settings.has_amap_key
            else None
        )
        map_screenshot_key = settings.AMAP_JS_KEY
    else:
        preview_resolver = (
            LocationPreviewResolver(settings.GOOGLE_MAPS_API_KEY, cache_path=preview_cache)
            if settings.GOOGLE_MAPS_API_KEY
            else None
        )
        map_screenshot_key = settings.GOOGLE_MAPS_API_KEY

    slug = _slugify(trip.metadata.id or trip.metadata.title)
    pdf_path = output_path or export_root / f"{slug}-guide.pdf"
    html_path = export_root / f"{slug}-guide.html"
    render_spec_path = export_root / f"{slug}-render-spec.json"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    # Prefer server-side Amap static maps: they render over plain HTTP with no
    # domain whitelist, so they don't break the way a headless browser loading
    # the domain-locked Amap JS key does. Fall back to the JS/Playwright path
    # (Google, or Amap without a service key).
    use_static_amap = provider == "amap" and bool(settings.AMAP_SERVICE_KEY)
    map_specs = _build_map_specs(
        localize_trip(trip, locale),
        maps_dir,
        suffix=".png" if use_static_amap else MAP_SCREENSHOT_SUFFIX,
        locale=locale,
    )
    if use_static_amap:
        rendered_map_ids = _render_amap_static_maps(map_specs, settings.AMAP_SERVICE_KEY)
        js_map_specs: list[MapScreenshotSpec] = []
        maps_enabled = bool(rendered_map_ids)
    else:
        rendered_map_ids = {spec.id for spec in map_specs} if map_screenshot_key else set()
        js_map_specs = map_specs if map_screenshot_key else []
        maps_enabled = bool(map_screenshot_key)

    map_lookup = {
        spec.id: _relative_asset(Path(spec.output_path), export_root)
        for spec in map_specs
        if spec.id in rendered_map_ids
    }
    fallbacks = {
        spec.id: _relative_asset(maps_dir / f"{spec.id}-route.svg", export_root)
        for spec in map_specs
        if _route_diagram(spec, maps_dir / f"{spec.id}-route.svg")
    }
    for map_id, image in fallbacks.items():
        map_lookup.setdefault(map_id, image)
    poi_images = (
        _fetch_poi_images(
            trip,
            poi_dir,
            export_root,
            preview_resolver,
            max_per_day=max_poi_images_per_day,
        )
        if include_poi_images and preview_resolver is not None
        else {}
    )

    context = _build_html_context(
        trip,
        map_lookup=map_lookup,
        poi_images=poi_images,
        maps_enabled=maps_enabled,
        paper_size=paper_size,
        preview_resolver=preview_resolver,
        provider=provider,
        locale=locale,
    )
    context["overview_fallback"] = fallbacks.get("overview")
    for day in context["days"]:
        day["map_fallback"] = fallbacks.get(f"day-{day['date'].isoformat()}")
    html_path.write_text(_render_html(context), encoding="utf-8")

    render_spec = {
        "maps": [asdict(spec) for spec in js_map_specs],
        "htmlPath": str(html_path.resolve()),
        "pdfPath": str(pdf_path.resolve()),
        "paperSize": paper_size,
        "provider": provider,
        "locale": locale,
    }
    render_spec_path.write_text(json.dumps(render_spec, indent=2), encoding="utf-8")

    if web_root is None:
        _run_pdf_renderer(render_spec_path, map_screenshot_key, provider)
    else:
        _run_pdf_renderer(render_spec_path, map_screenshot_key, provider, web_root=web_root)
    return PdfExportResult(pdf_path=pdf_path, html_path=html_path, assets_dir=assets_dir)


def _run_pdf_renderer(
    render_spec_path: Path,
    map_key: str,
    provider: Literal["google", "amap"] = "google",
    *,
    web_root: Path | None = None,
) -> None:
    script = (web_root if web_root is not None else Path("web")) / "scripts" / "render-pdf.mjs"
    if not script.exists():
        raise FileNotFoundError(f"PDF renderer script not found: {script}")
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Node.js is required for PDF export.")
    env = os.environ.copy()
    if provider == "amap":
        env["AMAP_JS_KEY"] = map_key
    else:
        env["GOOGLE_MAPS_API_KEY"] = map_key
    try:
        subprocess.run(  # noqa: S603
            [node, str(script), "--spec", str(render_spec_path)],
            check=True,
            env=env,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Node.js is required for PDF export.") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "PDF rendering failed. Run `cd web && npm install` to ensure "
            "Playwright is installed, then retry."
        ) from exc


def _route_diagram(spec: MapScreenshotSpec, destination: Path) -> bool:
    """Write a local SVG from the same geometry used for provider maps."""
    paths = [
        (
            path,
            polyline.decode(path.encoded_polyline)
            if path.encoded_polyline
            else [(p["lat"], p["lng"]) for p in (path.points or [])],
        )
        for path in spec.paths
    ]
    points = [(m.lat, m.lng) for m in spec.markers] + [p for _, line in paths for p in line]
    if not points:
        return False
    south, north = min(p[0] for p in points), max(p[0] for p in points)
    west, east = min(p[1] for p in points), max(p[1] for p in points)
    scale = min(850 / max(east - west, 0.0001), 335 / max(north - south, 0.0001))

    def pixel(lat: float, lng: float) -> tuple[float, float]:
        return 450 + (lng - (west + east) / 2) * scale, 198 - (lat - (south + north) / 2) * scale

    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 435">',
        '<rect width="900" height="435" fill="#f1f5f9"/>',
    ]
    for path, line in paths:
        coords = " ".join(f"{x:.2f},{y:.2f}" for x, y in (pixel(*p) for p in line))
        dash = ' stroke-dasharray="8 5"' if path.geodesic else ""
        svg.append(
            f'<polyline points="{coords}" fill="none" stroke="{path.color}" '
            f'stroke-width="3"{dash}/>'
        )
    for marker in spec.markers:
        x, y = pixel(marker.lat, marker.lng)
        svg.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4" fill="{marker.color}" stroke="white"/>'
        )
    caption = (
        "行程路線圖（無底圖）" if spec.locale == "zh" else "Itinerary route diagram (no basemap)"
    )
    svg.append(
        f'<text x="24" y="413" fill="#334155" font-family="sans-serif" font-size="16">'
        f"{caption}</text></svg>"
    )
    destination.write_text("".join(svg), encoding="utf-8")
    return True


def _build_map_specs(
    trip: Trip,
    maps_dir: Path,
    suffix: str = MAP_SCREENSHOT_SUFFIX,
    *,
    locale: PdfLocale = "en",
) -> list[MapScreenshotSpec]:
    """Plan one route map per day plus a whole-trip overview.

    ``suffix`` picks the image format: browser screenshots are written as
    ``.jpg`` (much smaller than PNG for map tiles); Amap static maps arrive as
    PNG bytes and keep ``.png``.
    """
    specs: list[MapScreenshotSpec] = []
    overview_markers: list[MapMarkerSpec] = []
    overview_paths: list[MapPathSpec] = []

    for day_index, day in enumerate(trip.days):
        color = DAY_COLORS[day_index % len(DAY_COLORS)]
        markers, paths = _map_elements_for_day(day, trip.places, color, day_index + 1)
        overview_markers.extend(markers)
        overview_paths.extend(paths)
        specs.append(
            MapScreenshotSpec(
                id=f"day-{day.date.isoformat()}",
                title=_format_day_heading(day.date, locale),
                output_path=str((maps_dir / f"day-{day.date.isoformat()}{suffix}").resolve()),
                markers=markers,
                paths=paths,
                locale=locale,
            )
        )

    specs.insert(
        0,
        MapScreenshotSpec(
            id="overview",
            title=label("Full Trip Route Overview", locale),
            output_path=str((maps_dir / f"overview{suffix}").resolve()),
            markers=overview_markers,
            paths=overview_paths,
            locale=locale,
        ),
    )
    return specs


def _map_elements_for_day(
    day: Day,
    places: dict[str, Place],
    color: str,
    day_number: int,
) -> tuple[list[MapMarkerSpec], list[MapPathSpec]]:
    markers: list[MapMarkerSpec] = []
    paths: list[MapPathSpec] = []
    stop_seq = 0

    for item in day.items:
        if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
            path = _path_for_item(item, places, color)
            if path is not None:
                paths.append(path)
            continue

        if not item.place_id:
            continue
        place = places.get(item.place_id)
        if place is None or place.lat is None or place.lng is None:
            continue
        stop_seq += 1
        markers.append(
            MapMarkerSpec(
                lat=place.lat,
                lng=place.lng,
                label=str(stop_seq) if day_number == 0 else f"{day_number}.{stop_seq}",
                color=color,
                title=f"{stop_seq}. {item.title}",
                duration_minutes=_item_duration_minutes(item),
            )
        )

    return markers, paths


def _path_for_item(
    item: Item,
    places: dict[str, Place],
    color: str,
) -> MapPathSpec | None:
    if item.polyline:
        return MapPathSpec(
            color=color,
            encoded_polyline=item.polyline,
            geodesic=item.type == ItemType.FLIGHT,
            weight=4 if item.type == ItemType.FLIGHT else 5,
            duration_minutes=_item_duration_minutes(item),
        )
    if item.waypoints and len(item.waypoints) >= 2:
        return MapPathSpec(
            color=color,
            points=[{"lat": lat, "lng": lng} for lat, lng in item.waypoints],
            geodesic=item.type == ItemType.FLIGHT,
            weight=4 if item.type == ItemType.FLIGHT else 5,
            duration_minutes=_item_duration_minutes(item),
        )
    if item.type == ItemType.FLIGHT and item.from_place_id and item.to_place_id:
        start = places.get(item.from_place_id)
        end = places.get(item.to_place_id)
        if (
            start is None
            or end is None
            or start.lat is None
            or start.lng is None
            or end.lat is None
            or end.lng is None
        ):
            return None
        return MapPathSpec(
            color=color,
            points=[
                {"lat": start.lat, "lng": start.lng},
                {"lat": end.lat, "lng": end.lng},
            ],
            geodesic=item.type == ItemType.FLIGHT,
            weight=4 if item.type == ItemType.FLIGHT else 5,
            duration_minutes=_item_duration_minutes(item),
        )
    return None


def _fetch_poi_images(
    trip: Trip,
    poi_dir: Path,
    export_root: Path,
    preview_resolver: LocationPreviewResolver
    | AmapLocationPreviewResolver
    | BaiduPanoramaPreviewResolver
    | None,
    *,
    max_per_day: int,
) -> dict[str, str]:
    images: dict[str, str] = {}
    if preview_resolver is None:
        return images

    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        for day in trip.days:
            for place_id in _day_visual_place_ids(day)[:max_per_day]:
                place = trip.places.get(place_id)
                if place is None or place.lat is None or place.lng is None:
                    continue
                preview = preview_resolver.resolve(place)
                if preview is None or not preview.image_url:
                    continue
                key = f"{day.date.isoformat()}:{place.id}"
                out = poi_dir / f"{day.date.isoformat()}-{_slugify(place.id)}.jpg"
                if not out.exists():
                    try:
                        resp = client.get(preview.image_url)
                    except httpx.HTTPError:
                        continue
                    if resp.status_code != 200:
                        continue
                    if not resp.headers.get("content-type", "").startswith("image"):
                        continue
                    out.write_bytes(resp.content)
                images[key] = _relative_asset(out, export_root)
    return images


def _day_visual_place_ids(day: Day) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in day.items:
        if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
            continue
        if not item.place_id or item.place_id in seen:
            continue
        seen.add(item.place_id)
        out.append(item.place_id)
    return out


def _build_html_context(
    trip: Trip,
    *,
    map_lookup: dict[str, str],
    poi_images: dict[str, str],
    maps_enabled: bool,
    paper_size: str,
    preview_resolver: LocationPreviewResolver
    | AmapLocationPreviewResolver
    | BaiduPanoramaPreviewResolver
    | None = None,
    provider: str = "google",
    locale: PdfLocale = "en",
) -> dict[str, Any]:
    """Prepare the original guidebook layout in the requested language.

    Args:
        trip: Source trip; localization uses a copy.
        map_lookup: Rendered map paths by map ID.
        poi_images: Preview paths by day/place key.
        maps_enabled: Whether map screenshots can be generated.
        paper_size: Print format.
        preview_resolver: Existing provider preview resolver.
        provider: Existing map provider.
        locale: Requested guidebook language.

    Returns:
        Context for the established A4 HTML template.
    """
    source_places = trip.places
    trip = localize_trip(trip, locale)
    days = []
    for day in trip.days:
        day_id = f"day-{day.date.isoformat()}"
        days.append(
            {
                "date": day.date,
                "heading": _format_day_heading(day.date, locale),
                "title": day.title,
                "base": day.base,
                "notes": day.notes,
                "forecasts": day_weather(day, trip),
                "pending": [
                    pid
                    for pid, d in stops(day, trip)
                    if not any(
                        f.place_id == pid and f.local_date == d for f in day_weather(day, trip)
                    )
                ],
                "changes": day.changes_en if locale == "en" and day.changes_en else day.changes,
                "map_image": map_lookup.get(day_id),
                "entries": [_item_context(item, trip.places, locale) for item in day.items],
                "poi_images": _poi_image_context(
                    day,
                    trip.places,
                    poi_images,
                    preview_resolver,
                    provider=provider,
                    locale=locale,
                    source_places=source_places,
                ),
            }
        )

    return {
        "trip": trip,
        "date_range": (
            f"{_short_date(trip.metadata.start_date, locale)} - "
            f"{_short_date(trip.metadata.end_date, locale)}"
        ),
        "overview_map": map_lookup.get("overview"),
        "maps_enabled": maps_enabled,
        "paper_size": paper_size,
        "provider": provider,
        "locale": locale,
        "days": days,
        "reservations": _reservation_groups(trip.reservations, locale),
        "place_directory": _place_directory(
            trip,
            preview_resolver,
            provider=provider,
            locale=locale,
            source_places=source_places,
        ),
        "budget_total": _format_money(trip.budget.total_ceiling_usd),
        "generated_at": date.today().isoformat(),
        "font_stack": PDF_FONT_STACK,
    }


def _item_context(item: Item, places: dict[str, Place], locale: PdfLocale = "en") -> dict[str, Any]:
    """Prepare one localized activity or transit row.

    Args:
        item: Display-localized source item.
        places: Display-localized locations.
        locale: Output language for labels, durations and units.

    Returns:
        Existing item template fields.
    """
    place = places.get(item.place_id) if item.place_id else None
    start = _format_time(item.time_window.start) if item.time_window else ""
    end = _format_time(item.time_window.end) if item.time_window else ""
    if (
        item.scheduled_start
        and item.scheduled_end
        and item.scheduled_start.date() != item.scheduled_end.date()
    ):
        end += f" ({item.scheduled_end:%m-%d})"
    route = ""
    if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
        start_place = places.get(item.from_place_id or "")
        end_place = places.get(item.to_place_id or "")
        route = " -> ".join(p.name for p in (start_place, end_place) if p is not None and p.name)
    return {
        "id": item.id,
        "type": item.type.value,
        "luggage": item.luggage,
        "type_label": label(item.type.value, locale)
        if locale == "zh"
        else item.type.value.replace("_", " ").title(),
        "title": item.title,
        "time": _time_range(start, end),
        "duration": _format_duration(
            item.duration_seconds,
            item.time_window.duration_minutes if item.time_window else None,
            locale=locale,
        ),
        "place": place,
        "route": route,
        "mode": item.mode.value if item.mode else "",
        "carrier": item.carrier,
        "vehicle_id": item.vehicle_id,
        "cost": _format_cost(item.cost_total, item.cost_estimate_per_person, locale),
        "booking_status": item.booking_status.value,
        "booking_url": item.booking_url,
        "tags": item.tags,
        "notes": item.notes,
    }


def _poi_image_context(
    day: Day,
    places: dict[str, Place],
    poi_images: dict[str, str],
    preview_resolver: LocationPreviewResolver
    | AmapLocationPreviewResolver
    | BaiduPanoramaPreviewResolver
    | None,
    provider: str = "google",
    locale: PdfLocale = "en",
    source_places: dict[str, Place] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for place_id in _day_visual_place_ids(day):
        place = places.get(place_id)
        if place is None:
            continue
        image = poi_images.get(f"{day.date.isoformat()}:{place.id}")
        if image:
            original = source_places.get(place.id, place) if source_places is not None else place
            lookup = preview_resolver.resolve(original) if preview_resolver is not None else None
            out.append(
                {
                    "name": place.name,
                    "address": place.address,
                    "image": image,
                    "street_view_url": (
                        lookup.click_url
                        if lookup and lookup.click_url
                        else (
                            _amap_click_url(place)
                            if provider == "amap"
                            else _street_view_click_url(place)
                        )
                    ),
                    "street_view_note": preview_message(lookup.message, locale) if lookup else None,
                    "kind": lookup.kind if lookup else None,
                    "kind_label": _preview_kind_label(lookup.kind, locale) if lookup else None,
                }
            )
    return out


def _metadata_text(reservation: Reservation, key: str) -> str | None:
    """Return a non-empty string stored under ``reservation.metadata[key]``."""
    value: Any = (reservation.metadata or {}).get(key)
    return value if isinstance(value, str) and value else None


def _reservation_groups(
    reservations: list[Reservation], locale: PdfLocale = "en"
) -> list[dict[str, Any]]:
    """Group localized bookings with their original comparisons and metadata.

    Args:
        reservations: Display-localized reservations.
        locale: Language of group names and comparison tables.

    Returns:
        Grouped entries for the original reservation section and appendix.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for res in reservations:
        table = option_table(res)
        grouped.setdefault(res.type.value, []).append(
            {
                "id": res.id,
                "title": res.title,
                "dates": ", ".join(d.isoformat() for d in res.related_day_dates),
                "cost": _format_money(res.cost_total),
                "confirmation": res.confirmation_code,
                "booking_url": res.booking_url,
                "notes": res.notes,
                "terms": (_metadata_text(res, "terms_en") if locale == "en" else None)
                or _metadata_text(res, "terms"),
                "priced_at": _metadata_text(res, "priced_at"),
                "comparison": comparison_context(table, locale=locale)
                if table is not None
                else None,
            }
        )
    return [
        {
            "title": label(kind, locale) if locale == "zh" else kind.replace("_", " ").title(),
            "entries": items,
        }
        for kind, items in sorted(grouped.items())
    ]


def _place_directory(
    trip: Trip,
    preview_resolver: LocationPreviewResolver
    | AmapLocationPreviewResolver
    | BaiduPanoramaPreviewResolver
    | None,
    provider: str = "google",
    locale: PdfLocale = "en",
    source_places: dict[str, Place] | None = None,
) -> list[dict[str, Any]]:
    used_ids = {
        item.place_id
        for day in trip.days
        for item in day.items
        if item.place_id and item.type not in (ItemType.TRANSIT, ItemType.FLIGHT)
    }
    places = [trip.places[pid] for pid in used_ids if pid in trip.places]
    places.sort(key=lambda p: p.name.lower())
    out: list[dict[str, Any]] = []
    for p in places:
        original = source_places.get(p.id, p) if source_places is not None else p
        preview = preview_resolver.resolve(original) if preview_resolver is not None else None
        out.append(
            {
                "name": p.name,
                "address": p.address,
                "rating": p.rating,
                "notes": p.notes,
                "maps_url": _amap_maps_url(p) if provider == "amap" else _google_maps_url(p),
                "street_view_url": (
                    preview.click_url
                    if preview and preview.click_url
                    else (_amap_click_url(p) if provider == "amap" else _street_view_click_url(p))
                ),
                "street_view_note": preview_message(preview.message, locale) if preview else None,
                "kind": preview.kind if preview else None,
                "kind_label": _preview_kind_label(preview.kind, locale) if preview else None,
            }
        )
    return out


def _render_html(context: dict[str, Any]) -> str:
    """Render escaped trip data using localized template-owned labels.

    Args:
        context: Prepared guidebook data and language.

    Returns:
        Printable HTML using the established guidebook template.
    """
    env = Environment(autoescape=True)
    env.globals["tr"] = lambda text: label(text, context.get("locale", "en"))
    return env.from_string(_HTML_TEMPLATE).render(**context)


def _format_day_heading(value: date, locale: PdfLocale = "en") -> str:
    # Build day-of-month without a leading zero portably ("%-d" is Unix-only and
    # raises ValueError on Windows; "%#d" is Windows-only — avoid both).
    """Format a day heading without relying on the host process locale.

    Args:
        value: Calendar day.
        locale: Requested language.

    Returns:
        Localized date and weekday.
    """
    if locale == "zh":
        return f"{value.year}年{value.month}月{value.day}日 星期{'一二三四五六日'[value.weekday()]}"
    return f"{value.strftime('%A, %B')} {value.day}, {value.year}"


def _short_date(value: date, locale: PdfLocale = "en") -> str:
    """Format a compact date in the requested language.

    Args:
        value: Calendar date.
        locale: Requested language.

    Returns:
        Localized date label.
    """
    if locale == "zh":
        return f"{value.year}年{value.month}月{value.day}日"
    return f"{value.strftime('%b')} {value.day}, {value.year}"


def _format_time(value: time | None) -> str:
    return value.strftime("%H:%M") if value is not None else ""


def _time_range(start: str, end: str) -> str:
    if start and end:
        return f"{start} - {end}"
    return start or end


def _format_duration(
    seconds: int | None, minutes: int | None = None, *, locale: PdfLocale = "en"
) -> str:
    """Format recorded duration with localized hour and minute units.

    Args:
        seconds: Actual duration in seconds when available.
        minutes: Authored duration fallback.
        locale: Requested unit language.

    Returns:
        Duration label, or an empty string when duration is unknown.
    """
    total_minutes: int | None = None
    if seconds and seconds > 0:
        total_minutes = round(seconds / 60)
    elif minutes and minutes > 0:
        total_minutes = minutes
    if not total_minutes:
        return ""
    if locale == "zh":
        hours, mins = divmod(total_minutes, 60)
        return (f"{hours}小时" if hours else "") + (f"{mins}分钟" if mins else "")
    if total_minutes < 60:
        return f"{total_minutes} min"
    hours, mins = divmod(total_minutes, 60)
    return f"{hours}h {mins}m" if mins else f"{hours}h"


def _format_money(value: float | None) -> str:
    return format_money(value) if value is not None else ""


def _format_cost(total: float | None, per_person: float | None, locale: PdfLocale = "en") -> str:
    """Format recorded costs without inventing a price.

    Args:
        total: Recorded whole-party cost.
        per_person: Recorded per-person cost when total is absent.
        locale: Language for the per-person suffix.

    Returns:
        Cost label, or an empty string when unknown.
    """
    if total is not None:
        return _format_money(total)
    if per_person is not None:
        return f"{_format_money(per_person)}/{'人' if locale == 'zh' else 'pp'}"
    return ""


def _item_duration_minutes(item: Item) -> int | None:
    if item.duration_seconds and item.duration_seconds > 0:
        return round(item.duration_seconds / 60)
    if (
        item.time_window
        and item.time_window.duration_minutes
        and item.time_window.duration_minutes > 0
    ):
        return item.time_window.duration_minutes
    return None


def _google_maps_url(place: Place) -> str | None:
    if place.place_url:
        return place.place_url
    if place.google_place_id:
        return "https://www.google.com/maps/place/?" + urlencode(
            {"q": f"place_id:{place.google_place_id}"}
        )
    if place.lat is None or place.lng is None:
        return None
    return "https://www.google.com/maps/search/?" + urlencode(
        {"api": "1", "query": f"{place.lat},{place.lng}"}
    )


def _street_view_click_url(place: Place) -> str | None:
    if place.street_view_url:
        return place.street_view_url
    if place.lat is None or place.lng is None:
        return None
    return "https://www.google.com/maps?" + urlencode(
        {"layer": "c", "cbll": f"{place.lat},{place.lng}"}
    )


def _amap_click_url(place: Place) -> str | None:
    """Return a clickable uri.amap.com URL for the POI."""
    if place.lat is None or place.lng is None:
        return None
    return "https://uri.amap.com/marker?" + urlencode(
        {"position": f"{place.lng},{place.lat}", "name": place.name or "POI"}
    )


def _amap_maps_url(place: Place) -> str | None:
    """Return an Amap web link for the POI."""
    if place.lat is None or place.lng is None:
        return None
    return "https://uri.amap.com/marker?" + urlencode(
        {"position": f"{place.lng},{place.lat}", "name": place.name or "POI"}
    )


def _relative_asset(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "trip"


def _preview_kind_label(kind: str | None, locale: PdfLocale = "en") -> str | None:
    """Localize the caption for an existing location preview image.

    Args:
        kind: Existing preview source kind.
        locale: Requested caption language.

    Returns:
        Caption when the image source is recognized.
    """
    if kind == "street_view_exact":
        return label("Street View", locale)
    if kind == "panorama":
        return label("Baidu Panorama", locale)
    if kind == "street_view_nearest":
        return label("Nearest Street View", locale)
    if kind == "place_photo":
        return label("Place Photo", locale)
    return None


_HTML_TEMPLATE = """<!doctype html>
<html lang="{{ "zh-CN" if locale == "zh" else "en" }}">
<head>
  <meta charset="utf-8">
  <title>{{ trip.metadata.title }} - Travel Planner</title>
  <style>
    @page { size: {{ paper_size }}; margin: 18mm; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      color: #172033;
      font-family: {{ font_stack|safe }};
      font-size: 13px;
      line-height: 1.45;
      background: #ffffff;
    }
    h1, h2, h3 { margin: 0; color: #0f172a; }
    h1 { font-size: 34px; letter-spacing: 0; }
    h2 { font-size: 22px; margin-bottom: 12px; }
    h3 { font-size: 15px; margin-bottom: 4px; }
    a { color: #1d4ed8; text-decoration: none; }
    .muted { color: #64748b; }
    .cover {
      border-bottom: 2px solid #0f172a;
      padding-bottom: 18px;
      margin-bottom: 20px;
    }
    .meta {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-top: 16px;
    }
    .meta-card, .section, .item, .reservation, .place-card {
      border: 1px solid #dbe3ef;
      border-radius: 8px;
      background: #ffffff;
    }
    .meta-card { padding: 10px 12px; }
    .label {
      color: #64748b;
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }
    .map-image {
      width: 100%;
      border: 1px solid #dbe3ef;
      border-radius: 8px;
      display: block;
      margin: 12px 0 18px;
    }
    .map-missing {
      border: 1px dashed #cbd5e1;
      border-radius: 8px;
      padding: 28px;
      color: #64748b;
      text-align: center;
      margin: 12px 0 18px;
    }
    .section {
      padding: 16px;
      margin: 18px 0;
      break-inside: avoid;
    }
    .day {
      break-before: page;
    }
    .day:first-of-type {
      break-before: auto;
    }
    .item {
      display: grid;
      grid-template-columns: 82px minmax(0, 1fr) 90px;
      gap: 12px;
      padding: 10px 12px;
      margin: 8px 0;
      break-inside: avoid;
    }
    .time { font-weight: 700; color: #334155; font-variant-numeric: tabular-nums; }
    .pill {
      display: inline-block;
      padding: 2px 6px;
      border-radius: 999px;
      background: #eef2ff;
      color: #3730a3;
      font-size: 10px;
      font-weight: 700;
      margin-right: 4px;
      margin-top: 4px;
    }
    .cost { text-align: right; font-weight: 700; color: #155e75; }
    .notes { margin-top: 4px; color: #475569; }
    .reservation-grid, .place-grid, .poi-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
    }
    .reservation, .place-card { padding: 10px 12px; break-inside: avoid; }
    .poi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 10px 0 16px; }
    .poi-card {
      border: 1px solid #dbe3ef;
      border-radius: 8px;
      overflow: hidden;
      break-inside: avoid;
      background: #ffffff;
    }
    .poi-media {
      position: relative;
    }
    .poi-card img { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; display: block; }
    .poi-badge {
      position: absolute;
      top: 6px;
      left: 6px;
      padding: 1px 6px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.72);
      border: 1px solid rgba(203, 213, 225, 0.62);
      color: rgba(15, 23, 42, 0.88);
      font-size: 7px;
      font-weight: 700;
      letter-spacing: 0.02em;
      text-transform: uppercase;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.1);
    }
    .poi-card div { padding: 8px; font-size: 11px; }
    .budget-table {
      width: 100%;
      border-collapse: collapse;
      margin-top: 8px;
    }
    .budget-table td {
      border-top: 1px solid #e2e8f0;
      padding: 6px 0;
    }
    .right { text-align: right; }
    .section.flow { break-inside: auto; }
    .reservation.wide { grid-column: 1 / -1; }
    .terms { margin-top: 4px; color: #334155; font-size: 11px; }
    .option-table {
      width: 100%;
      border-collapse: collapse;
      margin-top: 6px;
      font-size: 9px;
      line-height: 1.3;
    }
    .option-table thead { display: table-header-group; }
    .option-table tr { break-inside: avoid; }
    .option-table th {
      color: #64748b;
      font-weight: 700;
      text-align: left;
      border-bottom: 1px solid #cbd5e1;
      padding: 3px 4px;
      white-space: nowrap;
    }
    .option-table td {
      border-bottom: 1px solid #e2e8f0;
      padding: 2px 4px;
      vertical-align: top;
    }
    .option-table .num {
      text-align: right;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .option-table tr.chosen td { background: #ecfdf5; font-weight: 700; }
    .appendix h3 { margin-top: 14px; }
    .footer {
      color: #94a3b8;
      font-size: 10px;
      margin-top: 20px;
    }
  </style>
</head>
<body>
  {% macro option_rows(comparison, rows) %}
    <table class="option-table">
      <thead>
        <tr>
          {% for header in comparison.headers %}<th>{{ header }}</th>{% endfor %}
          <th></th>
        </tr>
      </thead>
      <tbody>
        {% for row in rows %}
          <tr{% if row.chosen %} class="chosen"{% endif %}>
            {% for cell in row.cells %}
              <td{% if comparison.numeric[loop.index0] %} class="num"{% endif %}>
                {%- if loop.first and row.chosen %}✓ {% endif %}{{ cell }}</td>
            {% endfor %}
            <td>{% if row.url %}<a href="{{ row.url }}">↗</a>{% endif %}</td>
          </tr>
        {% endfor %}
      </tbody>
    </table>
  {% endmacro %}
  <section class="cover">
    <div class="label">{{ tr('Travel Planner Guidebook') }}</div>
    <h1>{{ trip.metadata.title }}</h1>
    <div class="muted">{{ date_range }} - {{ trip.metadata.primary_destination }}</div>
    <div class="meta">
      <div class="meta-card"><div class="label">{{ tr('People') }}</div>
        {{ trip.people|length }}</div>
      <div class="meta-card"><div class="label">{{ tr('Days') }}</div>{{ trip.days|length }}</div>
      <div class="meta-card"><div class="label">{{ tr('Currency') }}</div>
        {{ trip.metadata.currency }}</div>
      <div class="meta-card"><div class="label">{{ tr('Generated') }}</div>{{ generated_at }}</div>
    </div>
  </section>

  <section class="section">
    <h2>{{ tr('Route Overview') }}</h2>
    {% if overview_map %}
      <img class="map-image" src="{{ overview_map }}"
        data-route-fallback="{{ overview_fallback or '' }}"
        alt="{{ tr('Full trip route overview') }}">
    {% elif not maps_enabled %}
      <div class="map-missing">
        {{ tr('Map screenshots are unavailable.') }}
      </div>
    {% endif %}
    {% if trip.notes %}<p class="notes">{{ trip.notes }}</p>{% endif %}
  </section>

  <section class="section flow">
    <h2>{{ tr('Reservations') }}</h2>
    {% for group in reservations %}
      <h3>{{ group.title }}</h3>
      <div class="reservation-grid">
        {% for res in group.entries %}
          <div class="reservation{% if res.comparison %} wide{% endif %}">
            <strong>{{ res.title }}</strong>
            {% if res.dates %}<div class="muted">{{ res.dates }}</div>{% endif %}
            {% if res.confirmation %}
              <div>{{ tr('Confirmation') }}: {{ res.confirmation }}</div>{% endif %}
            {% if res.cost %}<div>{{ res.cost }}</div>{% endif %}
            {% if res.booking_url %}
              <div><a href="{{ res.booking_url }}">{{ tr('Booking link') }}</a></div>
            {% endif %}
            {% if res.notes %}<div class="notes">{{ res.notes }}</div>{% endif %}
            {% if res.terms %}<div class="terms">{{ res.terms }}</div>{% endif %}
            {% if res.priced_at %}<div class="muted">{{ res.priced_at }}</div>{% endif %}
            {% if res.comparison %}
              {{ option_rows(res.comparison, res.comparison.preview) }}
              <div class="muted">
                {{ res.comparison.preview|length }} / {{ res.comparison.total }}
                {{ tr('options shown; the full comparison is in the appendix.') }}
              </div>
            {% endif %}
          </div>
        {% endfor %}
      </div>
    {% else %}
      <div class="muted">{{ tr('No reservations recorded.') }}</div>
    {% endfor %}
  </section>

  {% if budget_total or trip.budget.total_confirmed_usd is not none
        or trip.budget.by_category_caps %}
  <section class="section">
    <h2>{{ tr('Budget') }}</h2>
    <table class="budget-table">
      {% if trip.budget.total_confirmed_usd is not none %}
        <tr style="font-weight:700;font-size:1.05em;">
          <td>{{ tr('Confirmed paid') }}</td>
          <td class="right">${{ "{:,.0f}".format(trip.budget.total_confirmed_usd) }}</td>
        </tr>
      {% endif %}
      {% if budget_total %}
        <tr class="muted">
          <td>{{ tr('Total ceiling') }}</td>
          <td class="right">{{ budget_total }}</td>
        </tr>
      {% endif %}
      {% if trip.budget.by_category_caps %}
        <tr>
          <td colspan="2" style="padding-top:6px;font-weight:600;color:#555;">
            {{ tr('Category caps') }}
          </td>
        </tr>
        {% for key, value in trip.budget.by_category_caps.items() %}
          <tr>
            <td class="muted" style="padding-left:12px;">{{ key.replace("_", " ").title() }}</td>
            <td class="right">${{ "{:,.0f}".format(value) }}</td>
          </tr>
        {% endfor %}
      {% endif %}
    </table>
  </section>
  {% endif %}

  {% for day in days %}
    <section class="section day">
      <div class="label">{{ day.heading }}</div>
      <h2>{{ day.title or tr("Day") }}</h2>
      {% if day.base %}<div class="muted">{{ tr('Base') }}: {{ day.base }}</div>{% endif %}
      {% for f in day.forecasts %}
        <div class="item" style="display:block;break-inside:avoid">
          <strong>{{ trip.places[f.place_id].name }} · {{ f.low_c }}–{{ f.high_c }} °C</strong>
          · {{ '降水' if locale=='zh' else 'Precip.' }} {{ f.rain_pct }}% · {{ f.wind_kmh }} km/h
          <br>{{ f.wear if locale=='zh' else f.wear_en }}
          <div class="muted">{{ f.local_date }} · {{ f.source }} ·
            {{ f.checked_at.isoformat(timespec='minutes') }}</div>
        </div>
      {% endfor %}
      {% if day.pending %}<div class="muted">
        {{ '天气待查' if locale=='zh' else 'Forecast pending' }}:
        {% for pid in day.pending %}
          {{ trip.places[pid].name }}{{ ' · ' if not loop.last }}
        {% endfor %}
      </div>{% endif %}
      {% if day.changes %}
        <h3>{{ '本次调整' if locale=='zh' else 'What changed' }}</h3>
        {% for change in day.changes %}<div class="muted">{{ change }}</div>{% endfor %}
      {% endif %}
      {% if day.map_image %}
        <img class="map-image" src="{{ day.map_image }}"
          data-route-fallback="{{ day.map_fallback or '' }}"
          alt="{{ day.heading }} route map">
      {% endif %}
      {% if day.poi_images %}
        <div class="poi-grid">
          {% for poi in day.poi_images %}
            <div class="poi-card">
              <div class="poi-media">
                <img src="{{ poi.image }}" alt="{{ poi.name }}">
                {% if poi.kind_label %}
                  <div class="poi-badge">{{ poi.kind_label }}</div>
                {% endif %}
              </div>
              <div>
                <strong>{{ poi.name }}</strong>
                {% if poi.address %}<br><span class="muted">{{ poi.address }}</span>{% endif %}
                {% if poi.street_view_url %}
                  <br><a href="{{ poi.street_view_url }}">
                    {% if provider == "amap" %}{{ tr("Amap") }}
                    {% else %}{{ tr('Street View') }}{% endif %}
                  </a>
                {% endif %}
                {% if poi.street_view_note %}
                  <br><span class="muted">{{ poi.street_view_note }}</span>
                {% endif %}
              </div>
            </div>
          {% endfor %}
        </div>
      {% endif %}
      {% for item in day.entries %}
        <div class="item">
          <div class="time">{{ item.time }}</div>
          <div>
            <h3>{{ item.title }}</h3>
            <div class="muted">
              {{ item.type_label }}
              {% if item.duration %} - {{ item.duration }}{% endif %}
              {% if item.place %} - {{ item.place.name }}{% endif %}
              {% if item.route %} - {{ item.route }}{% endif %}
            </div>
            {% if item.luggage %}
              <div class="muted">
                {{ '行李' if locale=='zh' else 'Luggage' }} × {{ item.luggage.pieces }}
              {% if item.luggage.stored_at %} ·
                {{ '寄存' if locale=='zh' else 'Stored at' }}
              {{ trip.places[item.luggage.stored_at].name }}{% endif %}</div>
            {% endif %}
            {% if item.carrier or item.vehicle_id %}
              <div class="muted">{{ item.carrier or "" }} {{ item.vehicle_id or "" }}</div>
            {% endif %}
            {% if item.notes %}<div class="notes">{{ item.notes }}</div>{% endif %}
            {% for tag in item.tags %}<span class="pill">{{ tag }}</span>{% endfor %}
            {% if item.booking_url %}
              {% if 'must-book' in item.tags %}
                <div style="margin-top:4px"><a href="{{ item.booking_url }}"
                  style="font-family:monospace;font-size:10px;word-break:break-all;"
                  >{{ item.booking_url }}</a></div>
              {% else %}
                <div><a href="{{ item.booking_url }}">{{ tr('Booking link') }}</a></div>
              {% endif %}
            {% endif %}
          </div>
          <div class="cost">{{ item.cost }}</div>
        </div>
      {% endfor %}
      {% if day.notes %}<p class="notes">{{ day.notes }}</p>{% endif %}
    </section>
  {% endfor %}

  <section class="section">
    <h2>{{ tr('Place Directory') }}</h2>
    <div class="place-grid">
      {% for place in place_directory %}
        <div class="place-card">
          <strong>{{ place.name }}</strong>
          {% if place.rating %}
            <span class="muted"> - {{ "%.1f"|format(place.rating) }}</span>
          {% endif %}
          {% if place.address %}<div class="muted">{{ place.address }}</div>{% endif %}
          {% if place.notes %}<div class="notes">{{ place.notes }}</div>{% endif %}
          {% if place.maps_url %}
            <a href="{{ place.maps_url }}">
              {% if provider == "amap" %}{{ tr("Amap") }}{% else %}Google Maps{% endif %}
            </a>
          {% endif %}
          {% if place.street_view_url %}
            | <a href="{{ place.street_view_url }}">
              {% if provider == "amap" %}{{ tr("View location") }}
              {% else %}{{ tr('Street View') }}{% endif %}
            </a>
          {% endif %}
          {% if place.street_view_note %}
            <div class="muted">{{ place.street_view_note }}</div>
          {% endif %}
        </div>
      {% endfor %}
    </div>
  </section>

  {% set compared = [] %}
  {% for group in reservations %}{% for res in group.entries %}
    {% if res.comparison %}{% set _ = compared.append(res) %}{% endif %}
  {% endfor %}{% endfor %}
  {% if compared %}
    <section class="section flow appendix day" id="option-appendix">
      <h2>{{ tr('Option Comparisons') }}</h2>
      <div class="muted">
        {{ tr('Every priced option recorded for each booking; the pick is first and marked ✓.') }}
      </div>
      {% for res in compared %}
        <h3>{{ res.title }}</h3>
        <div class="muted">
          {{ res.comparison.total }} {{ tr("options") }}
          {%- if res.priced_at %} - {{ res.priced_at }}{% endif %}
        </div>
        {{ option_rows(res.comparison, res.comparison.rows) }}
      {% endfor %}
    </section>
  {% endif %}

  <div class="footer">
    {{ tr('Generated by Travel Planner.') }}
    {% if provider == "amap" %}
      {{ tr("Map imagery from Amap.") }}
    {% else %}
      {{ tr('Map and Street View imagery from Google when available.') }}
    {% endif %}
  </div>
</body>
</html>
"""
