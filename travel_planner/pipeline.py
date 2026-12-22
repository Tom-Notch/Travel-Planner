"""Explicit, bounded enrichment and immutable draft-to-render artifacts.

The host agent reasons and confirms locations. This service supplies operations:
provider candidates are evidence, never silent edits; refresh is compare-and-swap;
build is offline and never changes legacy snapshots or active-plan pointers.
Activation is the single explicit step that shows a built revision in the local
UI: it copies the immutable artifact snapshot into ``plans/snapshots`` and moves
the active pointer, refusing to overwrite hand-maintained snapshots.
"""

from __future__ import annotations

import fcntl
import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
from typing import Any, Literal

import httpx
import polyline
from dotenv import dotenv_values
from pydantic import BaseModel, Field

from travel_planner.change_set import Change, read_change
from travel_planner.config import Settings, detect_map_provider
from travel_planner.connections import compute_needed_connections
from travel_planner.enrichers.amap_directions import (
    fetch_amap_route,
    gcj02_to_wgs84,
    wgs84_to_gcj02,
)
from travel_planner.enrichers.geocode import GeocodeResult, geocode
from travel_planner.live_updates import ActivePlan
from travel_planner.mcp_workflow import (
    CachedRoute,
    DraftStore,
    DraftTrip,
    PlanView,
    ProviderStatus,
    ValidationReport,
    WorkflowError,
    _check_explicit_bridges,
    _geometry_issue,
    require_id,
)
from travel_planner.models import ItemType, Place, TransitMode
from travel_planner.pdf_artifacts import PdfExportStatus, prepare_pdf_exports
from travel_planner.render.builder import build_static
from travel_planner.storage import (
    _atomic_write_text,
    current_snapshot_name,
    set_current_snapshot,
    write_trip,
)

Provider = Literal["google", "amap"]
ProviderChoice = Literal["auto", "google", "amap"]
RouteFetcher = Callable[
    [Provider, tuple[float, float], tuple[float, float], TransitMode, Settings], CachedRoute | None
]
PlaceResolver = Callable[[str, str, Settings], GeocodeResult | None]

PIPELINE_WORKFLOW: str = """Travel planning workflow
1. Discover tools and read provider_status and plan_list. Select an explicit plan_id.
2. Read plan_get, or plan_create with typed metadata; retain the revision.
   Before scheduling, confirm day shells and pins and use plan_orchestrate with
   problem.operation=weather and targets (place_id, dates, optional goal sunrise,
   cloud_sea or stars). Compare candidate dates; never move a booking by weather.
   Recheck all actual stops before delivery. Report forecast_gaps and stale data.
   Use individual interests/avoid, not a universal list. Record luggage custody.
   Write item times as time_window or scheduled_start/end; both titles should
   describe the activity without a time prefix. Never invent a missing clock.
   Booked transport needs offset-aware scheduled_start/end on the leg itself.
   For field reports use operation=replan, now, place_id, after_id, before_id,
   luggage, explicit skip_ids, modes, buffer_minutes and researched candidates.
   Review changes/issues. Apply the chosen preview with plan_activate(change_id=
   run_id); reverse via change_id=undo_id with the latest revision.
3. Clarify dates, destination, travelers, budget, pacing and constraints. The host
   agent performs reasoning; tools never autonomously book or pay.
4. Resolve unknown places with place_resolve only if server-owned network access
   is enabled. A returned top candidate is unconfirmed evidence, not a uniquely
   resolved place. Check identity with the user or independent evidence before
   copying coordinates into plan_replace_draft. Never invent routes or prices.
5. Replace the full draft with plan_replace_draft and expected_revision, preserving
   untouched fields. Missing routes are permitted in drafts; plan_validate reports them.
   Route geometry is server-owned: plan_replace_draft ignores route_cache and item
   polyline/waypoints/distance_meters/duration_seconds, keeping the current revision's
   values while a leg's type, mode and endpoints are unchanged (a changed leg loses them,
   as does every leg and cached connection at a place whose pin moved more than 25 m).
   Lodging: every night needs a base with nights + place_ref, and every day must
   start at last night's lodging and end at tonight's (plan_validate reports
   both). plan_anchor_lodging inserts the missing departure/return legs; do not
   pin meals or stops to the lodging place to fake an anchor.
   Bookings: when trip preferences set min_options_per_booking, every unbooked
   reservation needs that many distinct priced, convenient options recorded in
   metadata.options (id, name, price_total, url, ...) plus chosen_option_id;
   validation blocks build/activation until the comparison is recorded.
   Research with booking_search: Skyscanner flights, KAYAK hotels/cars, Airbnb
   homes, explicit Trip.com hotel rates (one room), and Shenzhou daily-rate
   listings (source city IDs, GCJ-02 point, China-local clocks, CNY), no silent
   source substitution. Use explicit dates, people and pickup/return conditions.
   Pending searches resume with the SAME query; refresh only to intentionally
   start a new terminal search. Merge returned metadata into the matching
   reservation without deleting existing fields/options. Supplier-listed rates
   with comparable=false are candidates, not verified comparable alternatives;
   retain unknown fees, terms, baggage and room/driver conditions. They do not
   satisfy min_options_per_booking until independently verified. Airbnb actor
   calculated estimates are not source-confirmed totals. Trip.com rates do not
   establish domestic Ctrip inventory parity. Shenzhou daily prices never become
   all-in rental totals by multiplication. Domestic Ctrip/eHi authenticated access
   gaps must be reported explicitly, not silently substituted with other sources.
6. Explicitly call routes_refresh with the current expected_revision to request
   only missing/stale routes. Per-operation provider calls are bounded by server
   policy. Unsupported modes, absent credentials, failures and limits remain
   unresolved; shuttles follow roads and use driving geometry, while buses and
   ferries never silently become driving routes.
   To construct a timed, executable itinerary instead of editing items by hand, call
   plan_orchestrate with typed daily boundaries (actual start/end places, aware
   start/deadline, modes, meal windows) and candidate visits. The server sequences
   them on real supplier routes, re-checks and commits once. evidence_incomplete
   means missing routes/costs/budget. Same-request retries reuse successful and
   failed route queries; retry_failed_routes=true explicitly refreshes failures.
   Use refresh once after an outage, then return to the default false for resume.
   search_exhausted needs a smaller bank or a larger server search budget, not an
   unchanged retry. Later edits
   are re-checked by plan_check_execution and plan_validate against the same contract.
7. Validate again. plan_build requires a current revision and render_ready draft;
   it builds offline in an isolated revision artifact without changing source
   snapshots or active pointers. CLI build/export --plan uses the same readiness gate.
8. To show the result in the local live UI, call plan_activate with the same
   revision. It builds (or reuses) the artifact offline, copies its snapshot to
   plans/snapshots/<snapshot_name> and switches the UI's active pointer; open
   browsers refresh by themselves. It never overwrites a hand-maintained snapshot;
   pass a different snapshot_name instead. This is the workflow's final step:
   with server-owned network access enabled, it prebuilds BOTH zh/en PDF guides
   before returning. Check pdf_exports.locales for ready; retry activation to
   recover a failed language without rebuilding ready files. Offline activation
   never calls providers and prepares PDFs without network imagery. Downloads
   only serve ready revision-matched files; they never render on demand. Complete
   all edits, translations and execution checks BEFORE this final activation.
9. On revision_conflict, reread and reconcile; never blindly retry stale writes.
Render readiness alone proves offline structure/geometry, not opening hours,
availability, prices or reservations. Only execution_status=feasible additionally
checks modeled time/resource constraints against recorded inputs. New orchestrated
travel durations come only from actual map-supplier responses; no distance/speed
fallback is used. Amap driving estimates are current, not departure forecasts.
Summarize unresolved assumptions for the user.
Network tools expose no keys. Network policy is chosen when starting the server,
not a parameter a host agent can grant itself. No booking/payment/publishing tools.
"""


class PlaceCandidate(BaseModel):
    lat: float
    lng: float
    address: str
    provider: Provider
    coordinate_system: Literal["WGS-84"] = "WGS-84"
    evidence: str = "Provider's top geocode candidate; ambiguity not evaluated."
    requires_confirmation: bool = True


class PlaceResolution(BaseModel):
    query: str
    status: Literal["candidate", "unavailable"]
    candidate: PlaceCandidate | None = None
    reason: str | None = None
    provider_calls: int = 0
    mutated: bool = False


class RouteOutcome(BaseModel):
    route_id: str
    kind: Literal["item", "connection"]
    mode: str | None
    status: Literal["ready", "refreshed", "unavailable", "not_required"]
    provider: Provider | None = None
    reason: str | None = None


class RefreshResult(BaseModel):
    plan_id: str
    revision: str
    changed: bool
    provider_calls: int
    max_provider_calls: int
    outcomes: list[RouteOutcome] = Field(default_factory=list)
    validation: ValidationReport


class BuildArtifact(BaseModel):
    plan_id: str
    revision: str
    artifact_directory: str
    snapshot_directory: str
    output_directory: str
    index_html: str
    trip_json: str
    validation: ValidationReport
    network_access: bool = False
    active_plan_changed: bool = False


# Marker written into every snapshot that plan_activate owns. A snapshot without
# it is hand-maintained (legacy) and is never replaced by activation.
ACTIVATION_MARKER: str = ".activated.json"


class ActivationResult(BaseModel):
    """Outcome of making a built revision the local UI's active plan.

    Attributes:
        plan_id (str): Activated plan identifier.
        revision (str): Draft revision that was built and activated.
        snapshot_name (str): Name under ``plans/snapshots`` now marked active.
        snapshot_directory (str): Absolute path of the activated snapshot copy.
        artifact_directory (str): Immutable build artifact the copy came from.
        previous_active (str | None): Active snapshot name before this call.
        validation (ValidationReport): Validation of the activated revision.
        network_access (bool): Whether PDF preparation may use provider access.
        active_plan_changed (bool): Always True; the pointer names this snapshot.
        pdf_exports (PdfExportStatus | None): Prebuilt guidebook readiness.
        pdf_error (str | None): Sanitized preparation failure, if storage/source failed.
    """

    plan_id: str
    revision: str
    snapshot_name: str
    snapshot_directory: str
    artifact_directory: str
    previous_active: str | None
    validation: ValidationReport
    network_access: bool = False
    active_plan_changed: bool = True
    changes: list[str] = Field(default_factory=list)
    undo_id: str | None = None
    pdf_exports: PdfExportStatus | None = None
    pdf_error: Literal["preparation_failed"] | None = None


def _fetch_amap_metro(
    key: str, origin: tuple[float, float], destination: tuple[float, float]
) -> CachedRoute | None:
    def location(point: tuple[float, float]) -> str:
        lat, lng = wgs84_to_gcj02(*point)
        return f"{lng:.6f},{lat:.6f}"

    start = location(origin)
    address = httpx.get(
        "https://restapi.amap.com/v3/geocode/regeo",
        params={"key": key, "location": start},
        timeout=8,
    ).json()
    city = address.get("regeocode", {}).get("addressComponent", {}).get("citycode")
    if not isinstance(city, str) or not city:
        return None
    result = httpx.get(
        "https://restapi.amap.com/v3/direction/transit/integrated",
        params={
            "key": key,
            "origin": start,
            "destination": location(destination),
            "city": city,
            "extensions": "all",
            "strategy": "2",
        },
        timeout=12,
    ).json()
    for option in result.get("route", {}).get("transits", []):
        lines = [
            line
            for segment in option.get("segments", [])
            for line in (segment.get("bus") or {}).get("buslines", [])
        ]
        for line in lines:
            if line.get("type") != "地铁线路" or not line.get("polyline"):
                continue
            points = []
            for pair in line["polyline"].split(";"):
                lng, lat = map(float, pair.split(","))
                points.append(gcj02_to_wgs84(lat, lng))
            if len(set(points)) >= 3 and all(
                math.dist(actual, expected) <= 0.01
                for actual, expected in ((points[0], origin), (points[-1], destination))
            ):
                return CachedRoute(polyline=polyline.encode(points))
    return None


def _fetch_route(
    provider: Provider,
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: TransitMode,
    settings: Settings,
) -> CachedRoute | None:
    """No global cache, no implicit settings, and no raw provider errors/logs."""
    request_mode: str = "walking" if mode == TransitMode.WALKING else "driving"
    if provider == "amap":
        if mode == TransitMode.SUBWAY:
            return _fetch_amap_metro(settings.AMAP_SERVICE_KEY, origin, destination)
        if mode == TransitMode.TRAIN:
            return None  # Intercity stop coordinates are not a track shape.
        # The legacy client logs exception URLs; discard that stream here.
        with redirect_stderr(io.StringIO()):
            result: dict[str, Any] | None = fetch_amap_route(
                settings.AMAP_SERVICE_KEY, origin, destination, request_mode
            )
        return CachedRoute.model_validate(result) if result else None
    params: dict[str, str] = {
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "mode": request_mode,
        "key": settings.GOOGLE_MAPS_API_KEY,
    }
    rail = mode in {TransitMode.TRAIN, TransitMode.SUBWAY}
    if mode == TransitMode.BUS or rail:
        params.update(mode="transit", transit_mode=mode.value)
    response: httpx.Response = httpx.get(
        "https://maps.googleapis.com/maps/api/directions/json", params=params, timeout=12.0
    )
    response.raise_for_status()
    data: Any = response.json()
    if data.get("status") != "OK" or not data.get("routes"):
        return None
    route: dict[str, Any] = data["routes"][0]
    legs: list[dict[str, Any]] = route.get("legs") or []
    if rail:
        transit_steps = [
            step
            for leg in legs
            for step in leg.get("steps", [])
            if step.get("travel_mode") == "TRANSIT"
        ]
        if len(transit_steps) != 1:
            return None
        step = transit_steps[0]
        vehicle = step.get("transit_details", {}).get("line", {}).get("vehicle", {}).get("type")
        accepted = (
            {"SUBWAY", "METRO_RAIL"}
            if mode == TransitMode.SUBWAY
            else {"RAIL", "HEAVY_RAIL", "COMMUTER_TRAIN", "HIGH_SPEED_TRAIN", "LONG_DISTANCE_TRAIN"}
        )
        encoded = step.get("polyline", {}).get("points", "")
        points = polyline.decode(encoded)
        if (
            vehicle not in accepted
            or len(set(points)) < 3
            or any(
                math.dist(actual, expected) > 0.01
                for actual, expected in ((points[0], origin), (points[-1], destination))
            )
        ):
            return None
        return CachedRoute(polyline=encoded)
    if mode == TransitMode.BUS and not any(
        step.get("transit_details", {}).get("line", {}).get("vehicle", {}).get("type") == "BUS"
        for leg in legs
        for step in leg.get("steps", [])
    ):
        return None
    return CachedRoute(
        polyline=route.get("overview_polyline", {}).get("points", ""),
        distance_meters=sum(int(leg.get("distance", {}).get("value", 0)) for leg in legs),
        duration_seconds=sum(int(leg.get("duration", {}).get("value", 0)) for leg in legs),
    )


def _resolve_place(query: str, region_hint: str, settings: Settings) -> GeocodeResult | None:
    return geocode(query, region_hint=region_hint, settings=settings)


class PlanPipeline:
    """Workspace-bound service with an explicit server-owner network policy."""

    def __init__(
        self,
        workspace: Path,
        *,
        allow_network: bool = False,
        max_provider_calls: int = 8,
        route_fetcher: RouteFetcher | None = None,
        place_resolver: PlaceResolver | None = None,
    ) -> None:
        if not 1 <= max_provider_calls <= 50:
            raise WorkflowError("invalid_policy: max_provider_calls must be between 1 and 50")
        self.store: DraftStore = DraftStore(workspace)
        self.allow_network: bool = allow_network
        self.max_provider_calls: int = max_provider_calls
        self._route_fetcher: RouteFetcher = route_fetcher or _fetch_route
        self._place_resolver: PlaceResolver = place_resolver or _resolve_place

    def settings(self) -> Settings:
        """Only this workspace's dotenv; shell overrides; never read the CWD."""
        env_file: Path = self.store._contained(self.store.workspace / ".env")
        configured: dict[str, str | None] = (
            dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
        )
        values: dict[str, Any] = {
            name: os.environ.get(name, configured.get(name)) or field.default
            for name, field in Settings.model_fields.items()
        }
        return Settings(_env_file=None, **values)

    def provider_status(self) -> ProviderStatus:
        return self.store.provider_status().model_copy(
            update={
                "network_access": self.allow_network,
                "note": (
                    "Presence only, not authenticated. Network is "
                    f"{'enabled' if self.allow_network else 'disabled'}; "
                    f"at most {self.max_provider_calls} provider calls per explicit operation."
                ),
            }
        )

    def _provider(
        self, choice: ProviderChoice, settings: Settings, destination: str, timezone: str = "UTC"
    ) -> Provider | None:
        credentials: dict[Provider, bool] = {
            "google": bool(settings.GOOGLE_MAPS_API_KEY),
            "amap": bool(settings.AMAP_SERVICE_KEY),
        }
        if choice != "auto":
            return choice if credentials[choice] else None
        preferred: Provider = detect_map_provider(destination, timezone)
        alternate: Provider = "google" if preferred == "amap" else "amap"
        return next(
            (provider for provider in (preferred, alternate) if credentials[provider]), None
        )

    def place_resolve(
        self, query: str, region_hint: str = "", provider: ProviderChoice = "auto"
    ) -> PlaceResolution:
        if not query.strip() or len(query) > 500 or len(region_hint) > 500:
            raise WorkflowError("invalid_query: provide a nonempty query of at most 500 characters")
        if not self.allow_network:
            return PlaceResolution(query=query, status="unavailable", reason="network_disabled")
        settings: Settings = self.settings()
        selected: Provider | None = self._provider(provider, settings, region_hint or query)
        if selected is None:
            return PlaceResolution(query=query, status="unavailable", reason="credentials_missing")
        # Bound geocode's fallback loop to exactly one selected provider.
        chosen_settings: Settings = settings.model_copy(
            update={
                "GOOGLE_MAPS_API_KEY": settings.GOOGLE_MAPS_API_KEY if selected == "google" else "",
                "AMAP_SERVICE_KEY": settings.AMAP_SERVICE_KEY if selected == "amap" else "",
            }
        )
        try:
            result: GeocodeResult | None = self._place_resolver(query, region_hint, chosen_settings)
            if result is not None and (
                math.isfinite(result.lat)
                and -90 <= result.lat <= 90
                and math.isfinite(result.lng)
                and -180 <= result.lng <= 180
                and result.provider == selected
            ):
                return PlaceResolution(
                    query=query,
                    status="candidate",
                    provider_calls=1,
                    candidate=PlaceCandidate(
                        lat=result.lat,
                        lng=result.lng,
                        address=result.address,
                        provider=result.provider,
                    ),
                )
        except Exception:  # noqa: BLE001 - provider errors must never expose key-bearing URLs
            result = None  # Stable output; never include key-bearing request exceptions.
        return PlaceResolution(
            query=query, status="unavailable", provider_calls=1, reason="provider_unavailable"
        )

    def routes_refresh(
        self, plan_id: str, expected_revision: str, provider: ProviderChoice = "auto"
    ) -> RefreshResult:
        current: PlanView = self.store.get(plan_id)
        if current.revision != expected_revision:
            raise WorkflowError("revision_conflict: reread and reconcile before refreshing")
        if not current.validation.structure_valid:
            raise WorkflowError("invalid_draft: fix structural issues before refreshing routes")
        draft: DraftTrip = current.draft.model_copy(deep=True)
        settings: Settings = self.settings()
        selected: Provider | None = self._provider(
            provider, settings, draft.metadata.primary_destination, draft.metadata.timezone_default
        )
        outcomes: list[RouteOutcome] = []
        calls: int = 0
        changed: bool = False

        def refresh(
            route_id: str,
            kind: Literal["item", "connection"],
            mode: TransitMode | None,
            encoded: str | None,
            start_id: str | None,
            end_id: str | None,
            route_provider: Provider | None = selected,
        ) -> CachedRoute | None:
            nonlocal calls
            outcome: RouteOutcome = RouteOutcome(
                route_id=route_id,
                kind=kind,
                mode=mode.value if mode else None,
                status="unavailable",
                provider=route_provider,
            )
            outcomes.append(outcome)
            if mode == TransitMode.FLIGHT:
                outcome.status = "not_required"
                return None
            start: Place | None = draft.places.get(start_id) if start_id else None
            end: Place | None = draft.places.get(end_id) if end_id else None
            if (
                start is None
                or end is None
                or any(
                    coordinate is None for coordinate in (start.lat, start.lng, end.lat, end.lng)
                )
            ):
                outcome.reason = "coordinates_missing"
                return None
            if start_id == end_id or _geometry_issue(encoded, start, end) is None:
                outcome.status = "ready"
                return None
            if not self.allow_network:
                outcome.reason = "network_disabled"
                return None
            if route_provider is None:
                outcome.reason = "credentials_missing"
                return None
            allowed_modes: set[TransitMode] = {
                TransitMode.DRIVING,
                TransitMode.WALKING,
                TransitMode.UBER,
                TransitMode.TAXI,
                # Airport/rental shuttles run on public roads: driving geometry.
                TransitMode.SHUTTLE,
            }
            if route_provider == "google":
                allowed_modes.update({TransitMode.BUS, TransitMode.TRAIN, TransitMode.SUBWAY})
            elif route_provider == "amap":
                allowed_modes.add(TransitMode.SUBWAY)
            if mode not in allowed_modes:
                outcome.reason = "unsupported_mode"
                return None
            if calls >= self.max_provider_calls:
                outcome.reason = "provider_call_limit"
                return None
            calls += 1
            try:
                assert start.lat is not None
                assert start.lng is not None
                assert end.lat is not None
                assert end.lng is not None
                assert mode is not None
                route: CachedRoute | None = self._route_fetcher(
                    route_provider, (start.lat, start.lng), (end.lat, end.lng), mode, settings
                )
                if route is None:
                    outcome.reason = "provider_unavailable"
                elif _geometry_issue(route.polyline, start, end) is not None or any(
                    value is not None and value < 0
                    for value in (route.duration_seconds, route.distance_meters)
                ):
                    outcome.reason = "invalid_provider_geometry"
                else:
                    outcome.status = "refreshed"
                    return route
            except Exception:  # noqa: BLE001 - provider boundary returns sanitized stable outcomes
                outcome.reason = "provider_unavailable"
            return None

        for day in draft.days:
            for item in day.items:
                if item.type not in (ItemType.TRANSIT, ItemType.FLIGHT):
                    continue
                route: CachedRoute | None = refresh(
                    item.id,
                    "item",
                    TransitMode.FLIGHT if item.type == ItemType.FLIGHT else item.mode,
                    item.polyline,
                    item.from_place_id,
                    item.to_place_id,
                )
                if (
                    route is None
                    and provider == "auto"
                    and item.mode == TransitMode.SUBWAY
                    and outcomes[-1].reason in {"provider_unavailable", "invalid_provider_geometry"}
                ):
                    alternate: Provider = "amap" if selected == "google" else "google"
                    if (
                        self._provider(alternate, settings, draft.metadata.primary_destination)
                        is not None
                    ):
                        route = refresh(
                            item.id,
                            "item",
                            item.mode,
                            item.polyline,
                            item.from_place_id,
                            item.to_place_id,
                            alternate,
                        )
                if route is not None:
                    item.polyline = route.polyline
                    item.distance_meters = route.distance_meters
                    item.duration_seconds = route.duration_seconds
                    changed = True
        days: list[tuple[str, list[dict[str, Any]]]] = [
            (day.date.isoformat(), [item.model_dump(mode="json") for item in day.items])
            for day in sorted(draft.days, key=lambda day: day.date)
        ]
        _check_explicit_bridges(days, [])
        places: dict[str, dict[str, Any]] = {
            pid: place.model_dump(mode="json") for pid, place in draft.places.items()
        }
        # Duplicate same-pair connections share a single bounded provider call.
        visited: set[str] = set()
        for connection in compute_needed_connections(days, places):
            if connection.key in visited:
                continue
            visited.add(connection.key)
            cached: CachedRoute | None = draft.route_cache.get(connection.key)
            route = refresh(
                connection.key,
                "connection",
                TransitMode.DRIVING,
                cached.polyline if cached else None,
                connection.from_id,
                connection.to_id,
            )
            if route is not None:
                draft.route_cache[connection.key] = route
                changed = True
        # Provider work happens outside the writer lock. Compare-and-swap prevents
        # a slow provider response from overwriting a concurrent authoring edit.
        if changed:
            # The only writer of server-owned route geometry.
            current = self.store.replace(plan_id, expected_revision, draft, trusted_routes=True)
        elif self.store.get(plan_id).revision != expected_revision:
            raise WorkflowError("revision_conflict: draft changed while refreshing; reread")
        return RefreshResult(
            plan_id=plan_id,
            revision=current.revision,
            changed=changed,
            provider_calls=calls,
            max_provider_calls=self.max_provider_calls,
            outcomes=outcomes,
            validation=current.validation,
        )

    def plan_build(self, plan_id: str, expected_revision: str) -> BuildArtifact:
        """Publish a complete isolated revision artifact, entirely offline."""
        require_id(plan_id)
        with self.store._writer_lock(plan_id):
            return self._build_locked(plan_id, expected_revision)

    def _build_locked(self, plan_id: str, expected_revision: str) -> BuildArtifact:
        """Materialize the pinned revision under the existing writer lock."""
        current: PlanView = self.store.get(plan_id)
        if current.revision != expected_revision:
            raise WorkflowError("revision_conflict: reread before building")
        if not current.validation.render_ready:
            raise WorkflowError("not_render_ready: validate and resolve draft issues before build")
        base: Path = self.store._contained(self.store.workspace / "plans" / "artifacts" / plan_id)
        base.mkdir(parents=True, exist_ok=True)
        fingerprint: str = hashlib.sha256(current.revision.encode()).hexdigest()
        artifact: Path = self.store._contained(base / fingerprint)
        if not artifact.exists():
            temporary: Path = Path(tempfile.mkdtemp(prefix=".artifact-", dir=base))
            try:
                snapshot: Path = temporary / "snapshot"
                write_trip(current.draft, snapshot)
                (snapshot / "route_cache.json").write_text(
                    json.dumps(
                        {
                            key: value.model_dump(mode="json")
                            for key, value in current.draft.route_cache.items()
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                web_root: Path = self.store._contained(self.store.workspace / "web")
                if (web_root / "dist").exists():
                    self.store._contained(web_root / "dist")
                    for entry in (web_root / "dist").rglob("*"):
                        self.store._contained(entry)
                build_static(snapshot, temporary / "output", web_root=web_root)
                (temporary / "manifest.json").write_text(
                    json.dumps(
                        {
                            "plan_id": plan_id,
                            "revision": current.revision,
                            "validation": current.validation.model_dump(mode="json"),
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(temporary, artifact)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
        snapshot = self.store._contained(artifact / "snapshot")
        output: Path = self.store._contained(artifact / "output")
        index: Path = self.store._contained(output / "index.html")
        data: Path = self.store._contained(output / "data" / "trip.json")
        if not index.is_file() or not data.is_file() or not (snapshot / "trip.yaml").is_file():
            raise WorkflowError("artifact_invalid: existing revision artifact is incomplete")
        return BuildArtifact(
            plan_id=plan_id,
            revision=current.revision,
            artifact_directory=str(artifact),
            snapshot_directory=str(snapshot),
            output_directory=str(output),
            index_html=str(index),
            trip_json=str(data),
            validation=current.validation,
        )

    @contextmanager
    def _activation_lock(self) -> Iterator[None]:
        """Serialize activations; plan IDs cannot start with a dot, so no collision.

        Yields:
            None: While the workspace-wide activation lock is held.
        """
        lock_dir: Path = self.store._contained(self.store.workspace / "plans" / ".mcp-locks")
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path: Path = self.store._contained(lock_dir / ".activation.lock")
        descriptor: int = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def plan_activate(
        self,
        plan_id: str,
        expected_revision: str,
        snapshot_name: str | None = None,
        *,
        change_id: str | None = None,
    ) -> ActivationResult:
        """Publish a render-ready revision, then prebuild its bilingual guidebooks.

        Builds (or reuses) the revision artifact, copies its snapshot to
        ``plans/snapshots/<snapshot_name>`` through a same-filesystem rename swap,
        marks the copy as activation-owned, then atomically points
        ``plans/current.yaml`` at it. The artifact itself is never modified.
        At the workflow tail, prepare both PDF locales using the server's network
        policy. Offline activation renders without network imagery. Renderer failures do not
        undo a valid published plan; their readiness is returned explicitly.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision the caller last observed.
            snapshot_name (str | None, optional): Snapshot name to activate under.
                Defaults to ``plan_id``.

        Returns:
            ActivationResult: Activated snapshot, previous pointer and validation.

        Raises:
            WorkflowError: On revision conflicts, unready drafts, invalid names, or
                when the target snapshot is hand-maintained (no activation marker).
        """
        name: str = require_id(snapshot_name or plan_id)
        if change_id is None:
            artifact: BuildArtifact = self.plan_build(plan_id, expected_revision)
            with self.store._writer_lock(plan_id):
                if self.store.get(plan_id).revision != expected_revision:
                    raise WorkflowError("revision_conflict: changed before activation")
                return self._publish(plan_id, name, artifact)
        with self.store._writer_lock(plan_id):
            current: PlanView = self.store.get(plan_id)
            if current.revision != expected_revision:
                raise WorkflowError("revision_conflict: preview again")
            patch: Change = read_change(self.store, current, change_id)
            if not current.validation.render_ready:
                raise WorkflowError("not_render_ready: cannot guarantee undo of current revision")
            path: Path = self.store._draft_path(plan_id)
            original: str | None = path.read_text() if path.exists() else None
            try:
                edited: PlanView = self.store._write(plan_id, patch.draft)
                artifact = self._build_locked(plan_id, edited.revision)
                undo: str = Change(
                    plan_id=plan_id,
                    revision=edited.revision,
                    draft=current.draft,
                    changes=["Undo: restore previous itinerary"],
                ).save(self.store)
                result: ActivationResult = self._publish(plan_id, name, artifact)
            except Exception:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write_text(path, original)
                raise
            return result.model_copy(update={"undo_id": undo, "changes": patch.changes})

    def _publish(self, plan_id: str, name: str, artifact: BuildArtifact) -> ActivationResult:
        """Swap a verified artifact and regenerate both locales under the activation lock."""
        plans_root: Path = self.store._contained(self.store.workspace / "plans")
        target: Path = self.store._contained(plans_root / "snapshots" / name)
        with self._activation_lock():
            if target.exists() and not (target / ACTIVATION_MARKER).is_file():
                raise WorkflowError(
                    f"activation_conflict: snapshot {name!r} is hand-maintained; "
                    "pass a different snapshot_name"
                )
            staging: Path = self.store._contained(plans_root / ".activation")
            staging.mkdir(parents=True, exist_ok=True)
            token: str = uuid.uuid4().hex
            staged: Path = self.store._contained(staging / f"{name}.{token}")
            retired: Path = self.store._contained(staging / f"{name}.{token}.retired")
            try:
                shutil.copytree(Path(artifact.snapshot_directory), staged)
                (staged / ACTIVATION_MARKER).write_text(
                    json.dumps(
                        {
                            "plan_id": plan_id,
                            "revision": artifact.revision,
                            "artifact_directory": artifact.artifact_directory,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    os.replace(target, retired)
                try:
                    previous: str | None = current_snapshot_name(plans_root)
                    os.replace(staged, target)
                    set_current_snapshot(plans_root, name)
                except Exception:
                    if target.exists() and not staged.exists():
                        os.replace(target, staged)
                    if retired.exists() and not target.exists():
                        os.replace(retired, target)
                    raise
            finally:
                for leftover in (staged, retired):
                    if leftover.exists():
                        shutil.rmtree(leftover)
            pdf_exports: PdfExportStatus | None = None
            pdf_error: Literal["preparation_failed"] | None = None
            try:
                pdf_exports = prepare_pdf_exports(
                    ActivePlan(directory=target, snapshot=name),
                    plans_root=plans_root,
                    settings=self.settings(),
                    web_root=self.store.workspace / "web",
                    allow_network=self.allow_network,
                )
            except Exception:  # noqa: BLE001 - publication survives a private export failure
                pdf_error = "preparation_failed"
        return ActivationResult(
            plan_id=plan_id,
            revision=artifact.revision,
            snapshot_name=name,
            snapshot_directory=str(target),
            artifact_directory=artifact.artifact_directory,
            previous_active=previous,
            validation=artifact.validation,
            network_access=self.allow_network,
            pdf_exports=pdf_exports,
            pdf_error=pdf_error,
        )
