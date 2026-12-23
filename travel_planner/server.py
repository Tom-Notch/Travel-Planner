"""FastAPI sidecar — serves the Trip JSON and the built UI.

Boundary contract::

    GET  /api/trip                       → full Trip aggregate + its content revision
    GET  /api/trip/revision              → {"revision", "snapshot"} of the active plan
                                            (stat + hash only; never backfills)
    GET  /api/events                     → Server-Sent Events: ``event: revision`` on
                                            connect and whenever the plan content changes
    GET  /api/days                       → list of day dates with summary
    GET  /api/days/{date}                → single day + computed legs + gaps
    GET  /api/places/{id}                → cached Place metadata
    GET  /api/places/{id}/preview        → location preview (Street View / panorama)
    GET  /api/budget                     → rolled-up budget snapshot
    GET  /api/snapshots                  → list of snapshots + which is active
    POST /api/snapshots/load/{name}      → switch active snapshot
    GET  /api/health
    GET  /api/maps-key                   → browser map SDK keys + provider recommendation

Live updates: every open ``/api/events`` stream polls a stat signature of the
active snapshot directory (``plans/current.yaml`` → ``plans/snapshots/<name>/``,
or the legacy ``plans/active/``) every 0.5 s. A change that has stayed quiet for
0.4 s is content-hashed and, when the revision differs from the last one sent,
announced as ``event: revision``; the UI then refetches ``/api/trip`` in the
background. There is no WebSocket endpoint.

Access: the app trusts its network boundary. ``serve`` binds loopback with no
authentication by default. When ``TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS`` (or
``serve --allowed-tailscale-login``) is set, every request — API, static UI and
event stream — must carry an allowlisted ``Tailscale-User-Login`` header (see
:mod:`travel_planner.identity_gate`), for publishing a loopback instance through
``tailscale serve``.
"""

from __future__ import annotations

import sys
from datetime import date as date_t
from pathlib import Path
from typing import Final, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from travel_planner.config import (
    OUTPUT_DIR,
    PLANS_ROOT,
    SNAPSHOTS_DIR,
    Settings,
    active_snapshot_dir,
    detect_map_provider,
)
from travel_planner.execution import check_execution
from travel_planner.identity_gate import TailscaleIdentityGate
from travel_planner.live_updates import (
    SSE_HEADERS,
    ActivePlan,
    LiveUpdateSettings,
    PlanRevision,
    PlanRevisionTracker,
    revision_event_stream,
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
    all_gaps,
    all_legs,
)
from travel_planner.weather import show_weather
from travel_planner.web_pdf import router as pdf_router

# Tolerance (degrees) for verifying that cached waypoints[0]/[-1] still match
# the current from_place / to_place coords. Flights cross continents — a
# loose 1.0° catches stale routings (e.g. waypoints still going via LAX
# after switching to SFO). Driving / walking should be much tighter.
_WAYPOINT_TOLERANCE_FLIGHT_DEG = 1.0
_WAYPOINT_TOLERANCE_OTHER_DEG = 0.05

_FRONTEND_DIST: Final[Path] = Path("web") / "dist"
_CORS_ORIGINS: Final[list[str]] = [
    "http://localhost:4321",
    "http://127.0.0.1:4321",
    "http://localhost:8787",
    "http://127.0.0.1:8787",
]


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


router: APIRouter = APIRouter()


def _prepare_snapshot(snap_dir: Path) -> None:
    """Fill missing route geometry on disk before a load (best-effort; may write).

    Args:
        snap_dir (Path): Active snapshot directory.
    """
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


def _read_snapshot(snap_dir: Path) -> Trip:
    """Load a snapshot and hydrate its synthetic connection legs (read-only).

    Args:
        snap_dir (Path): Active snapshot directory.

    Returns:
        Trip: The materialized trip.

    Raises:
        HTTPException: 404 when the snapshot directory is missing.
    """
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


def _load_active() -> Trip:
    """Backfill and load the active snapshot.

    Returns:
        Trip: The active trip.
    """
    snap_dir: Path = active_snapshot_dir()
    _prepare_snapshot(snap_dir)
    return _read_snapshot(snap_dir)


def _plan_revisions(request: Request) -> PlanRevisionTracker:
    """Return the app's shared plan revision tracker.

    Args:
        request (Request): Incoming request.

    Returns:
        PlanRevisionTracker: Tracker installed by :func:`create_app`.

    Raises:
        RuntimeError: If the app was not built with :func:`create_app`.
    """
    tracker: object = request.app.state.plan_revisions
    if not isinstance(tracker, PlanRevisionTracker):
        raise RuntimeError("app.state.plan_revisions is missing; build the app with create_app()")
    return tracker


def _live_settings(request: Request) -> LiveUpdateSettings:
    """Return the app's event-stream timing.

    Args:
        request (Request): Incoming request.

    Returns:
        LiveUpdateSettings: Settings installed by :func:`create_app`.

    Raises:
        RuntimeError: If the app was not built with :func:`create_app`.
    """
    settings: object = request.app.state.live_updates
    if not isinstance(settings, LiveUpdateSettings):
        raise RuntimeError("app.state.live_updates is missing; build the app with create_app()")
    return settings


@router.get("/api/health")
def health() -> dict[str, str]:
    """Report liveness.

    Returns:
        dict[str, str]: ``{"status": "ok"}``.
    """
    return {"status": "ok"}


@router.get("/api/maps-key")
def maps_key() -> dict[str, object]:
    """Return the browser map SDK keys and the recommended renderer.

    These keys are meant for the browser, so anyone who can reach this server
    can read them: local callers on the default loopback bind, or allowlisted
    tailnet identities when the identity gate is on. Restrict the keys by HTTP
    referrer at the provider. Google remains the default renderer; for China
    trips the response may recommend Amap, which the frontend exposes as an
    explicit alternative.

    Returns:
        dict[str, object]: Provider, recommendation, available providers and keys.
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


@router.get("/api/trip")
def get_trip(request: Request) -> JSONResponse:
    """Return the active trip with legs, gaps and its content revision.

    Args:
        request (Request): Incoming request.

    Returns:
        JSONResponse: ``{"trip", "legs", "gaps", "revision", "snapshot"}``.
    """
    snap_dir: Path = active_snapshot_dir()
    _prepare_snapshot(snap_dir)
    # Hash after this request's own backfill writes but before reading: the
    # payload is never older than the revision it reports, and the backfill a
    # live refetch triggers does not come back as yet another change.
    plan_revision: PlanRevision = _plan_revisions(request).revision(
        ActivePlan.from_directory(snap_dir)
    )
    trip: Trip = _read_snapshot(snap_dir)
    _strip_stale_waypoints(trip)
    legs = all_legs(trip)
    gaps = all_gaps(trip)
    payload: dict[str, object] = {
        "trip": show_weather(trip),
        "legs": {k: [leg.model_dump(mode="json") for leg in v] for k, v in legs.items()},
        "gaps": [g.model_dump(mode="json") for g in gaps],
        "execution_check": check_execution(trip).model_dump(mode="json"),
        **plan_revision.to_payload(),
    }
    return JSONResponse(payload)


@router.get("/api/trip/revision")
def get_trip_revision(request: Request) -> dict[str, str | None]:
    """Return the active plan's content revision without loading or backfilling it.

    Args:
        request (Request): Incoming request.

    Returns:
        dict[str, str | None]: ``{"revision": ..., "snapshot": ...}``; the
        snapshot is ``None`` for the legacy ``plans/active/`` directory or when
        no plan is configured.
    """
    return _plan_revisions(request).current_state().revision.to_payload()


@router.get("/api/events")
async def get_events(request: Request) -> StreamingResponse:
    """Stream ``revision`` events: one on connect, then one per settled change.

    Args:
        request (Request): Incoming request; the stream ends when it disconnects.

    Returns:
        StreamingResponse: A ``text/event-stream`` response.
    """
    stream = revision_event_stream(
        _plan_revisions(request), _live_settings(request), request.is_disconnected
    )
    return StreamingResponse(stream, media_type="text/event-stream", headers=dict(SSE_HEADERS))


@router.get("/api/places/{place_id}/preview")
def get_place_preview(
    place_id: str,
    provider: Literal["google", "amap"] = "google",
) -> dict[str, object] | None:
    """Return a location preview (Street View, panorama or photo) for a place.

    Args:
        place_id (str): Place to preview.
        provider (Literal["google", "amap"], optional): Preview source family.
            Defaults to "google".

    Returns:
        dict[str, object] | None: The preview, or None when no key or imagery exists.

    Raises:
        HTTPException: 404 when the place is unknown.
    """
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

        amap_resolver = AmapLocationPreviewResolver(settings.AMAP_SERVICE_KEY)
        preview = amap_resolver.resolve(place)
        return preview.to_dict() if preview is not None else None

    if not settings.GOOGLE_MAPS_API_KEY:
        return None
    preview_resolver = LocationPreviewResolver(settings.GOOGLE_MAPS_API_KEY)
    preview = preview_resolver.resolve(place)
    return preview.to_dict() if preview is not None else None


@router.get("/api/days")
def list_days() -> list[dict[str, object]]:
    """List the trip's days with a short summary each.

    Returns:
        list[dict[str, object]]: Date, title, base and item count per day.
    """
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


@router.get("/api/days/{day_date}")
def get_day(day_date: str) -> dict[str, object]:
    """Return one day with its computed legs, gaps and referenced places.

    Args:
        day_date (str): ISO date of the day.

    Returns:
        dict[str, object]: The day payload.

    Raises:
        HTTPException: 400 for a malformed date, 404 when the day is missing.
    """
    trip = _load_active()
    try:
        target = date_t.fromisoformat(day_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"bad date: {day_date}") from e
    day = trip.day_for(target)
    if not day:
        raise HTTPException(status_code=404, detail=f"no day for {day_date}")

    from travel_planner.time_engine import compute_gaps_for_day, recorded_legs_for_day

    return {
        "day": show_weather(trip)["days"][trip.days.index(day)],
        "legs": [leg.model_dump(mode="json") for leg in recorded_legs_for_day(day)],
        "gaps": [g.model_dump(mode="json") for g in compute_gaps_for_day(day)],
        "places": {
            i.place_id: trip.places[i.place_id].model_dump(mode="json")
            for i in day.items
            if i.place_id and i.place_id in trip.places
        },
    }


@router.get("/api/places/{place_id}")
def get_place(place_id: str) -> dict[str, object]:
    """Return cached metadata for one place.

    Args:
        place_id (str): Place to look up.

    Returns:
        dict[str, object]: The place.

    Raises:
        HTTPException: 404 when the place is unknown.
    """
    trip = _load_active()
    place = trip.place_for(place_id)
    if not place:
        raise HTTPException(status_code=404, detail=f"no place {place_id}")
    return place.model_dump(mode="json")


@router.get("/api/budget")
def get_budget() -> dict[str, object]:
    """Roll reservations and item costs up into a budget snapshot.

    Returns:
        dict[str, object]: Totals by category, overall estimate and ceiling.
    """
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


@router.get("/api/snapshots")
def get_snapshots() -> dict[str, object]:
    """List snapshots and the active one.

    Returns:
        dict[str, object]: ``{"snapshots": [...], "active": name | None}``.
    """
    return {
        "snapshots": list_snapshots(PLANS_ROOT),
        "active": current_snapshot_name(PLANS_ROOT),
    }


@router.post("/api/snapshots/load/{name}")
def post_snapshots_load(name: str) -> dict[str, str]:
    """Switch the active snapshot.

    Args:
        name (str): Snapshot to activate.

    Returns:
        dict[str, str]: ``{"active": name}``.

    Raises:
        HTTPException: 404 when the snapshot does not exist.
    """
    if not (SNAPSHOTS_DIR / name).exists():
        raise HTTPException(status_code=404, detail=f"snapshot {name} not found")
    set_current_snapshot(PLANS_ROOT, name)
    return {"active": name}


def _mount_frontend(application: FastAPI, frontend_dir: Path | None) -> None:
    """Serve the static UI build so a single ``serve`` command hosts everything.

    Args:
        application (FastAPI): App to mount onto; mounts go after the API routes.
        frontend_dir (Path | None): Built UI directory; ``None`` means ``web/dist``,
            falling back to ``plans/output`` at ``/output`` when that is missing.
    """
    dist: Path = frontend_dir if frontend_dir is not None else _FRONTEND_DIST
    if dist.exists():
        application.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
    elif OUTPUT_DIR.exists():
        application.mount(
            "/output", StaticFiles(directory=str(OUTPUT_DIR), html=True), name="output"
        )


def create_app(
    *,
    allowed_logins: frozenset[str] | None = None,
    frontend_dir: Path | None = None,
    live_settings: LiveUpdateSettings | None = None,
) -> FastAPI:
    """Build the planner app: API, live updates, optional identity gate, static UI.

    Args:
        allowed_logins (frozenset[str] | None, optional): Tailnet logins admitted
            by the identity gate; an empty set disables the gate. Defaults to
            None, which reads ``Settings().allowed_tailscale_logins``.
        frontend_dir (Path | None, optional): Built UI to serve at ``/``.
            Defaults to None, meaning ``web/dist``.
        live_settings (LiveUpdateSettings | None, optional): Event-stream
            timing. Defaults to None, meaning production timing.

    Returns:
        FastAPI: The configured application.
    """
    gate_logins: frozenset[str] = (
        Settings().allowed_tailscale_logins if allowed_logins is None else allowed_logins
    )
    application: FastAPI = FastAPI(
        title="Travel Planner",
        description="Local trip-planner backend. Loopback by default; optional tailnet gate.",
        version="0.1.0",
    )
    application.state.plan_revisions = PlanRevisionTracker()
    application.state.live_updates = live_settings or LiveUpdateSettings()
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if gate_logins:
        # Added last, so it is the outermost middleware: nothing else (CORS
        # included) runs for a request the gate rejects.
        application.add_middleware(TailscaleIdentityGate, allowed_logins=gate_logins)
    application.include_router(router)
    application.include_router(pdf_router)
    _mount_frontend(application, frontend_dir)
    return application


app: FastAPI = create_app()
