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
from jinja2 import Environment

from travel_planner.config import CACHE_DIR, OUTPUT_DIR, Settings
from travel_planner.models import Day, Item, ItemType, Place, Reservation, Trip
from travel_planner.storage import load_trip
from travel_planner.street_view import (
    AmapLocationPreviewResolver,
    BaiduPanoramaPreviewResolver,
    LocationPreviewResolver,
)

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


def export_pdf(
    snapshot_dir: Path,
    output_path: Path | None = None,
    *,
    settings: Settings | None = None,
    include_poi_images: bool = True,
    max_poi_images_per_day: int = 6,
    paper_size: str = DEFAULT_PAPER_SIZE,
    map_provider: Literal["google", "amap"] = "google",
) -> PdfExportResult:
    """Export the active trip snapshot to a PDF guidebook.

    Google is the default renderer. Use ``map_provider="amap"`` to render the
    same guide with Amap screenshots, Amap POI photos, and uri.amap.com links.
    """

    trip = load_trip(snapshot_dir)
    settings = settings or Settings()  # type: ignore[call-arg]
    provider = map_provider

    export_root = OUTPUT_DIR / "pdf"
    assets_dir = export_root / "assets"
    maps_dir = assets_dir / "maps"
    poi_dir = assets_dir / "poi"
    export_root.mkdir(parents=True, exist_ok=True)
    if maps_dir.exists():
        shutil.rmtree(maps_dir)
    if poi_dir.exists():
        shutil.rmtree(poi_dir)
    preview_cache = CACHE_DIR / "location_preview.json"
    if preview_cache.exists():
        preview_cache.unlink()
    maps_dir.mkdir(parents=True, exist_ok=True)
    poi_dir.mkdir(parents=True, exist_ok=True)

    # Pick the right resolver & map key for screenshots.
    if provider == "amap":
        preview_resolver = (
            BaiduPanoramaPreviewResolver(settings.BAIDU_MAPS_AK)
            if settings.has_baidu_panorama_key
            else AmapLocationPreviewResolver(settings.AMAP_SERVICE_KEY)
            if settings.has_amap_key
            else None
        )
        map_screenshot_key = settings.AMAP_JS_KEY
    else:
        preview_resolver = (
            LocationPreviewResolver(settings.GOOGLE_MAPS_API_KEY)
            if settings.GOOGLE_MAPS_API_KEY
            else None
        )
        map_screenshot_key = settings.GOOGLE_MAPS_API_KEY

    slug = _slugify(trip.metadata.id or trip.metadata.title)
    pdf_path = output_path or export_root / f"{slug}-guide.pdf"
    html_path = export_root / f"{slug}-guide.html"
    render_spec_path = export_root / f"{slug}-render-spec.json"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    map_specs = _build_map_specs(trip, maps_dir)
    map_lookup = {
        spec.id: _relative_asset(Path(spec.output_path), export_root)
        for spec in map_specs
        if map_screenshot_key
    }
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
        maps_enabled=bool(map_screenshot_key),
        paper_size=paper_size,
        preview_resolver=preview_resolver,
        provider=provider,
    )
    html_path.write_text(_render_html(context), encoding="utf-8")

    render_spec = {
        "maps": [asdict(spec) for spec in map_specs] if map_screenshot_key else [],
        "htmlPath": str(html_path.resolve()),
        "pdfPath": str(pdf_path.resolve()),
        "paperSize": paper_size,
        "provider": provider,
    }
    render_spec_path.write_text(json.dumps(render_spec, indent=2), encoding="utf-8")

    _run_pdf_renderer(render_spec_path, map_screenshot_key, provider)
    return PdfExportResult(pdf_path=pdf_path, html_path=html_path, assets_dir=assets_dir)


def _run_pdf_renderer(
    render_spec_path: Path,
    map_key: str,
    provider: Literal["google", "amap"] = "google",
) -> None:
    script = Path("web") / "scripts" / "render-pdf.mjs"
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


def _build_map_specs(trip: Trip, maps_dir: Path) -> list[MapScreenshotSpec]:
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
                title=_format_day_heading(day.date),
                output_path=str((maps_dir / f"day-{day.date.isoformat()}.png").resolve()),
                markers=markers,
                paths=paths,
            )
        )

    specs.insert(
        0,
        MapScreenshotSpec(
            id="overview",
            title="Full Trip Route Overview",
            output_path=str((maps_dir / "overview.png").resolve()),
            markers=overview_markers,
            paths=overview_paths,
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
    if item.from_place_id and item.to_place_id:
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
) -> dict[str, Any]:
    days = []
    for day in trip.days:
        day_id = f"day-{day.date.isoformat()}"
        days.append(
            {
                "date": day.date,
                "heading": _format_day_heading(day.date),
                "title": day.title,
                "base": day.base,
                "notes": day.notes,
                "map_image": map_lookup.get(day_id),
                "entries": [_item_context(item, trip.places) for item in day.items],
                "poi_images": _poi_image_context(
                    day,
                    trip.places,
                    poi_images,
                    preview_resolver,
                    provider=provider,
                ),
            }
        )

    return {
        "trip": trip,
        "date_range": (
            f"{_short_date(trip.metadata.start_date)} - {_short_date(trip.metadata.end_date)}"
        ),
        "overview_map": map_lookup.get("overview"),
        "maps_enabled": maps_enabled,
        "paper_size": paper_size,
        "provider": provider,
        "days": days,
        "reservations": _reservation_groups(trip.reservations),
        "place_directory": _place_directory(trip, preview_resolver, provider=provider),
        "budget_total": _format_money(trip.budget.total_ceiling_usd),
        "generated_at": date.today().isoformat(),
    }


def _item_context(item: Item, places: dict[str, Place]) -> dict[str, Any]:
    place = places.get(item.place_id) if item.place_id else None
    start = _format_time(item.time_window.start) if item.time_window else ""
    end = _format_time(item.time_window.end) if item.time_window else ""
    route = ""
    if item.type in (ItemType.TRANSIT, ItemType.FLIGHT):
        start_place = places.get(item.from_place_id or "")
        end_place = places.get(item.to_place_id or "")
        route = " -> ".join(p.name for p in (start_place, end_place) if p is not None and p.name)
    return {
        "id": item.id,
        "type": item.type.value,
        "title": item.title,
        "time": _time_range(start, end),
        "duration": _format_duration(
            item.duration_seconds,
            item.time_window.duration_minutes if item.time_window else None,
        ),
        "place": place,
        "route": route,
        "mode": item.mode.value if item.mode else "",
        "carrier": item.carrier,
        "vehicle_id": item.vehicle_id,
        "cost": _format_cost(item.cost_total, item.cost_estimate_per_person),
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
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for place_id in _day_visual_place_ids(day):
        place = places.get(place_id)
        if place is None:
            continue
        image = poi_images.get(f"{day.date.isoformat()}:{place.id}")
        if image:
            lookup = preview_resolver.resolve(place) if preview_resolver is not None else None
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
                    "street_view_note": lookup.message if lookup else None,
                    "kind": lookup.kind if lookup else None,
                    "kind_label": _preview_kind_label(lookup.kind) if lookup else None,
                }
            )
    return out


def _reservation_groups(reservations: list[Reservation]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for res in reservations:
        grouped.setdefault(res.type.value, []).append(
            {
                "title": res.title,
                "dates": ", ".join(d.isoformat() for d in res.related_day_dates),
                "cost": _format_money(res.cost_total),
                "confirmation": res.confirmation_code,
                "booking_url": res.booking_url,
                "notes": res.notes,
            }
        )
    return [
        {"title": kind.replace("_", " ").title(), "entries": items}
        for kind, items in sorted(grouped.items())
    ]


def _place_directory(
    trip: Trip,
    preview_resolver: LocationPreviewResolver
    | AmapLocationPreviewResolver
    | BaiduPanoramaPreviewResolver
    | None,
    provider: str = "google",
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
        preview = preview_resolver.resolve(p) if preview_resolver is not None else None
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
                "street_view_note": preview.message if preview else None,
                "kind": preview.kind if preview else None,
                "kind_label": _preview_kind_label(preview.kind) if preview else None,
            }
        )
    return out


def _render_html(context: dict[str, Any]) -> str:
    env = Environment(autoescape=True)
    return env.from_string(_HTML_TEMPLATE).render(**context)


def _format_day_heading(value: date) -> str:
    # Build day-of-month without a leading zero portably ("%-d" is Unix-only and
    # raises ValueError on Windows; "%#d" is Windows-only — avoid both).
    return f"{value.strftime('%A, %B')} {value.day}, {value.year}"


def _short_date(value: date) -> str:
    return f"{value.strftime('%b')} {value.day}, {value.year}"


def _format_time(value: time | None) -> str:
    return value.strftime("%H:%M") if value is not None else ""


def _time_range(start: str, end: str) -> str:
    if start and end:
        return f"{start} - {end}"
    return start or end


def _format_duration(seconds: int | None, minutes: int | None = None) -> str:
    total_minutes: int | None = None
    if seconds and seconds > 0:
        total_minutes = round(seconds / 60)
    elif minutes and minutes > 0:
        total_minutes = minutes
    if not total_minutes:
        return ""
    if total_minutes < 60:
        return f"{total_minutes} min"
    hours, mins = divmod(total_minutes, 60)
    return f"{hours}h {mins}m" if mins else f"{hours}h"


def _format_money(value: float | None) -> str:
    if value is None:
        return ""
    return f"${value:,.0f}" if float(value).is_integer() else f"${value:,.2f}"


def _format_cost(total: float | None, per_person: float | None) -> str:
    if total is not None:
        return _format_money(total)
    if per_person is not None:
        return f"{_format_money(per_person)}/pp"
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


def _preview_kind_label(kind: str | None) -> str | None:
    if kind == "street_view_exact":
        return "Street View"
    if kind == "panorama":
        return "百度全景"
    if kind == "street_view_nearest":
        return "Nearest Street View"
    if kind == "place_photo":
        return "Place Photo"
    return None


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{{ trip.metadata.title }} - Travel Planner</title>
  <style>
    @page { size: {{ paper_size }}; margin: 18mm; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      color: #172033;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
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
    .footer {
      color: #94a3b8;
      font-size: 10px;
      margin-top: 20px;
    }
  </style>
</head>
<body>
  <section class="cover">
    <div class="label">Travel Planner Guidebook</div>
    <h1>{{ trip.metadata.title }}</h1>
    <div class="muted">{{ date_range }} - {{ trip.metadata.primary_destination }}</div>
    <div class="meta">
      <div class="meta-card"><div class="label">People</div>{{ trip.people|length }}</div>
      <div class="meta-card"><div class="label">Days</div>{{ trip.days|length }}</div>
      <div class="meta-card"><div class="label">Currency</div>{{ trip.metadata.currency }}</div>
      <div class="meta-card"><div class="label">Generated</div>{{ generated_at }}</div>
    </div>
  </section>

  <section class="section">
    <h2>Route Overview</h2>
    {% if overview_map %}
      <img class="map-image" src="{{ overview_map }}" alt="Full trip route overview">
    {% elif not maps_enabled %}
      <div class="map-missing">
        Map screenshots require
        {% if provider == "amap" %}AMAP_JS_KEY{% else %}GOOGLE_MAPS_API_KEY{% endif %}.
      </div>
    {% endif %}
    {% if trip.notes %}<p class="notes">{{ trip.notes }}</p>{% endif %}
  </section>

  <section class="section">
    <h2>Reservations</h2>
    {% for group in reservations %}
      <h3>{{ group.title }}</h3>
      <div class="reservation-grid">
        {% for res in group.entries %}
          <div class="reservation">
            <strong>{{ res.title }}</strong>
            {% if res.dates %}<div class="muted">{{ res.dates }}</div>{% endif %}
            {% if res.confirmation %}<div>Confirmation: {{ res.confirmation }}</div>{% endif %}
            {% if res.cost %}<div>{{ res.cost }}</div>{% endif %}
            {% if res.booking_url %}
              <div><a href="{{ res.booking_url }}">Booking link</a></div>
            {% endif %}
            {% if res.notes %}<div class="notes">{{ res.notes }}</div>{% endif %}
          </div>
        {% endfor %}
      </div>
    {% else %}
      <div class="muted">No reservations recorded.</div>
    {% endfor %}
  </section>

  <section class="section">
    <h2>Budget</h2>
    <table class="budget-table">
      {% if trip.budget.total_confirmed_usd is not none %}
        <tr style="font-weight:700;font-size:1.05em;">
          <td>Confirmed paid</td>
          <td class="right">${{ "{:,.0f}".format(trip.budget.total_confirmed_usd) }}</td>
        </tr>
      {% endif %}
      {% if budget_total %}
        <tr class="muted">
          <td>Total ceiling</td>
          <td class="right">{{ budget_total }}</td>
        </tr>
      {% endif %}
      {% if trip.budget.by_category_caps %}
        <tr>
          <td colspan="2" style="padding-top:6px;font-weight:600;color:#555;">
            Category caps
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

  {% for day in days %}
    <section class="section day">
      <div class="label">{{ day.heading }}</div>
      <h2>{{ day.title or "Day" }}</h2>
      {% if day.base %}<div class="muted">Base: {{ day.base }}</div>{% endif %}
      {% if day.map_image %}
        <img class="map-image" src="{{ day.map_image }}" alt="{{ day.heading }} route map">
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
                    {% if provider == "amap" %}高德地图{% else %}Street View{% endif %}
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
              {{ item.type.replace("_", " ").title() }}
              {% if item.duration %} - {{ item.duration }}{% endif %}
              {% if item.place %} - {{ item.place.name }}{% endif %}
              {% if item.route %} - {{ item.route }}{% endif %}
            </div>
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
                <div><a href="{{ item.booking_url }}">Booking link</a></div>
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
    <h2>Place Directory</h2>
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
              {% if provider == "amap" %}高德地图{% else %}Google Maps{% endif %}
            </a>
          {% endif %}
          {% if place.street_view_url %}
            | <a href="{{ place.street_view_url }}">
              {% if provider == "amap" %}查看位置{% else %}Street View{% endif %}
            </a>
          {% endif %}
          {% if place.street_view_note %}
            <div class="muted">{{ place.street_view_note }}</div>
          {% endif %}
        </div>
      {% endfor %}
    </div>
  </section>

  <div class="footer">
    Generated by Travel Planner.
    {% if provider == "amap" %}
      Map imagery from 高德地图(Amap).
    {% else %}
      Map and Street View imagery from Google when available.
    {% endif %}
  </div>
</body>
</html>
"""
