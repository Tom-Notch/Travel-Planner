"""FastAPI sidecar — serves the Trip JSON to the Astro frontend.

Boundary contract::

    GET  /api/trip                       → full Trip aggregate
    GET  /api/days                       → list of day dates with summary
    GET  /api/days/{date}                → single day + computed legs + gaps
    GET  /api/places/{id}                → cached Place metadata
    GET  /api/budget                     → rolled-up budget snapshot
    GET  /api/snapshots                  → list of snapshots + which is active
    POST /api/snapshots/load/{name}      → switch active snapshot
    GET  /api/health
    GET  /api/maps-key                   → frontend pulls Google Maps JS key from here
                                            (loopback-only; settings.local.json never leaves disk)

WebSocket /ws broadcasts a `{event: "trip_changed"}` whenever the file
watcher detects edits under the active snapshot in plans/snapshots/. (v1: file
watcher TODO; right now the frontend can refetch on demand.)
"""

from __future__ import annotations

import sys
from datetime import date as date_t
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from travel_planner.config import (
    OUTPUT_DIR,
    PLANS_ROOT,
    SNAPSHOTS_DIR,
    Settings,
    active_snapshot_dir,
    detect_map_provider,
)
from travel_planner.models import ItemType, Trip
from travel_planner.storage import (
    current_snapshot_name,
    list_snapshots,
    load_trip,
    set_current_snapshot,
)
from travel_planner.street_view import LocationPreviewResolver
from travel_planner.time_engine import (
    HaversineFallback,
    all_gaps,
    all_legs,
)

# Tolerance (degrees) for verifying that cached waypoints[0]/[-1] still match
# the current from_place / to_place coords. Flights cross continents — a
# loose 1.0° catches stale routings (e.g. waypoints still going via LAX
# after switching to SFO). Driving / walking should be much tighter.
_WAYPOINT_TOLERANCE_FLIGHT_DEG = 1.0
_WAYPOINT_TOLERANCE_OTHER_DEG = 0.05


def _strip_stale_waypoints(trip: Trip) -> None:
    """Clear waypoints whose endpoints no longer match the item's from/to places.

    When a flight is re-routed (e.g. Delta via LAX → United via SFO), the
    cached great-circle waypoints can be silently left behind pointing at
    the old hub. The map then renders a wrong arc instead of an honest
    straight line. This sweep mutates the in-memory trip so the API
    response reflects current coordinates only.
    """
    for day in trip.days:
        for item in day.items:
            if not item.waypoints:
                continue
            if not item.from_place_id or not item.to_place_id:
                continue
            from_place = trip.place_for(item.from_place_id)
            to_place = trip.place_for(item.to_place_id)
            if from_place is None or to_place is None:
                continue
            if (
                from_place.lat is None
                or from_place.lng is None
                or to_place.lat is None
                or to_place.lng is None
            ):
                continue
            tol = (
                _WAYPOINT_TOLERANCE_FLIGHT_DEG
                if item.type == ItemType.FLIGHT
                else _WAYPOINT_TOLERANCE_OTHER_DEG
            )
            start_lat, start_lng = item.waypoints[0]
            end_lat, end_lng = item.waypoints[-1]
            start_ok = (
                abs(start_lat - from_place.lat) <= tol and abs(start_lng - from_place.lng) <= tol
            )
            end_ok = abs(end_lat - to_place.lat) <= tol and abs(end_lng - to_place.lng) <= tol
            if not (start_ok and end_ok):
                print(
                    f"[route] WARNING: stripping stale waypoints on {item.id!r} "
                    f"({item.from_place_id} → {item.to_place_id}); "
                    f"cached endpoints {item.waypoints[0]}..{item.waypoints[-1]} "
                    f"diverge from current places "
                    f"({from_place.lat},{from_place.lng})..({to_place.lat},{to_place.lng})",
                    file=sys.stderr,
                )
                item.waypoints = []


app = FastAPI(
    title="Travel Planner",
    description="Local trip-planner backend. Loopback-only. No auth.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:4321",
        "http://127.0.0.1:4321",
        "http://localhost:8787",
        "http://127.0.0.1:8787",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _load_active() -> Trip:
    snap_dir = active_snapshot_dir()
    # Auto-fetch real road routes for any transit item that lacks a polyline.
    # Runs before load_trip() so the Pydantic models see complete geometry
    # (Amap for China, Google elsewhere — the choice lives in auto_backfill).
    try:
        from travel_planner.polyline_backfill import auto_backfill

        filled, _skipped = auto_backfill(snap_dir)
        if filled:
            print(f"[server] auto-backfilled {filled} polyline(s)", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - backfill is best-effort on load
        print(f"[server] backfill skipped: {exc}", file=sys.stderr)
    # Stitch a real driving route between every consecutive stop pair that no
    # explicit leg bridges, so the map connects the whole itinerary. Cache hits
    # cost nothing — steady-state loads make zero network calls.
    try:
        from travel_planner.connections import stitch_connections

        fetched, _needed = stitch_connections(snap_dir)
        if fetched:
            print(f"[server] stitched {fetched} connection route(s)", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - stitching is best-effort on load
        print(f"[server] connection stitch skipped: {exc}", file=sys.stderr)
    try:
        trip = load_trip(snap_dir)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    # Hydrate synthetic connection legs from the cache (additive map geometry;
    # never touches the itinerary list).
    try:
        from travel_planner.connections import (
            attach_connections,
            infer_teleport_endpoints,
        )

        # Link city clusters: give inter-city train/flight legs their endpoints
        # so they draw as straight teleport lines, then stitch driving routes.
        infer_teleport_endpoints(trip)
        attach_connections(trip, snap_dir)
    except Exception as exc:  # noqa: BLE001 - connections are additive geometry
        print(f"[server] connection attach skipped: {exc}", file=sys.stderr)
    return trip


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/maps-key")
def maps_key() -> dict[str, object]:
    """Loopback-only — map JS SDK keys + recommendation for the frontend.

    Google remains the default renderer. For China trips the response may
    recommend Amap, but the frontend exposes it as an explicit alternative.
    """
    s = Settings()
    recommended_provider = "google"
    try:
        trip = _load_active()
        recommended_provider = detect_map_provider(
            destination=trip.metadata.primary_destination,
            timezone=trip.metadata.timezone_default,
        )
    except (FileNotFoundError, HTTPException):
        recommended_provider = "google"
    available_providers: list[str] = []
    if s.GOOGLE_MAPS_API_KEY:
        available_providers.append("google")
    if s.AMAP_JS_KEY:
        available_providers.append("amap")
    return {
        "provider": "google",
        "recommended_provider": recommended_provider,
        "available_providers": available_providers,
        "key": s.GOOGLE_MAPS_API_KEY,
        "amap_js_key": s.AMAP_JS_KEY,
    }


@app.get("/api/trip")
def get_trip() -> JSONResponse:
    trip = _load_active()
    _strip_stale_waypoints(trip)
    provider = HaversineFallback()  # v1 fallback; Google Distance Matrix wired later
    legs = all_legs(trip, provider)
    gaps = all_gaps(trip)
    payload = {
        "trip": trip.model_dump(mode="json"),
        "legs": {k: [leg.model_dump(mode="json") for leg in v] for k, v in legs.items()},
        "gaps": [g.model_dump(mode="json") for g in gaps],
    }
    return JSONResponse(payload)


@app.get("/api/places/{place_id}/preview")
def get_place_preview(
    place_id: str,
    provider: Literal["google", "amap"] = "google",
) -> dict[str, object] | None:
    trip = _load_active()
    place = trip.place_for(place_id)
    if place is None:
        raise HTTPException(status_code=404, detail=f"no place {place_id}")
    settings = Settings()

    if provider == "amap":
        if settings.has_baidu_panorama_key:
            from travel_planner.street_view import BaiduPanoramaPreviewResolver

            resolver = BaiduPanoramaPreviewResolver(settings.BAIDU_MAPS_AK)
            preview = resolver.resolve(place)
            if preview is not None and preview.image_url:
                return preview.to_dict()

        if not settings.has_amap_key:
            return None
        from travel_planner.street_view import AmapLocationPreviewResolver

        resolver = AmapLocationPreviewResolver(settings.AMAP_SERVICE_KEY)
        preview = resolver.resolve(place)
        return preview.to_dict() if preview is not None else None

    if not settings.GOOGLE_MAPS_API_KEY:
        return None
    preview_resolver = LocationPreviewResolver(settings.GOOGLE_MAPS_API_KEY)
    preview = preview_resolver.resolve(place)
    return preview.to_dict() if preview is not None else None


@app.get("/api/days")
def list_days() -> list[dict[str, object]]:
    trip = _load_active()
    return [
        {
            "date": d.date.isoformat(),
            "title": d.title,
            "base": d.base,
            "item_count": len(d.items),
        }
        for d in trip.days
    ]


@app.get("/api/days/{day_date}")
def get_day(day_date: str) -> dict[str, object]:
    trip = _load_active()
    try:
        target = date_t.fromisoformat(day_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"bad date: {day_date}") from e
    day = trip.day_for(target)
    if not day:
        raise HTTPException(status_code=404, detail=f"no day for {day_date}")

    from travel_planner.time_engine import compute_gaps_for_day, compute_legs_for_day

    provider = HaversineFallback()
    return {
        "day": day.model_dump(mode="json"),
        "legs": [
            leg.model_dump(mode="json") for leg in compute_legs_for_day(day, trip.places, provider)
        ],
        "gaps": [g.model_dump(mode="json") for g in compute_gaps_for_day(day)],
        "places": {
            i.place_id: trip.places[i.place_id].model_dump(mode="json")
            for i in day.items
            if i.place_id and i.place_id in trip.places
        },
    }


@app.get("/api/places/{place_id}")
def get_place(place_id: str) -> dict[str, object]:
    trip = _load_active()
    place = trip.place_for(place_id)
    if not place:
        raise HTTPException(status_code=404, detail=f"no place {place_id}")
    return place.model_dump(mode="json")


@app.get("/api/budget")
def get_budget() -> dict[str, object]:
    trip = _load_active()
    by_category: dict[str, float] = {}
    for r in trip.reservations:
        if r.cost_total is None:
            continue
        by_category[r.type.value] = by_category.get(r.type.value, 0.0) + r.cost_total
    item_costs = 0.0
    for d in trip.days:
        for i in d.items:
            if i.cost_total is not None:
                item_costs += i.cost_total
            elif i.cost_estimate_per_person is not None:
                item_costs += i.cost_estimate_per_person * len(trip.people)
    by_category["activities_unbooked"] = item_costs
    return {
        "by_category": by_category,
        "total_estimated": sum(by_category.values()),
        "ceiling": trip.budget.total_ceiling_usd,
        "buffer_pct": trip.budget.buffer_pct,
        "currency": trip.budget.currency,
    }


@app.get("/api/snapshots")
def get_snapshots() -> dict[str, object]:
    return {
        "snapshots": list_snapshots(PLANS_ROOT),
        "active": current_snapshot_name(PLANS_ROOT),
    }


@app.post("/api/snapshots/load/{name}")
def post_snapshots_load(name: str) -> dict[str, str]:
    if not (SNAPSHOTS_DIR / name).exists():
        raise HTTPException(status_code=404, detail=f"snapshot {name} not found")
    set_current_snapshot(PLANS_ROOT, name)
    return {"active": name}


# Serve the static build at root (so a single `serve` command can host everything).
if (Path("web") / "dist").exists():
    app.mount("/", StaticFiles(directory="web/dist", html=True), name="frontend")
elif OUTPUT_DIR.exists():
    app.mount("/output", StaticFiles(directory=str(OUTPUT_DIR), html=True), name="output")
