"""Consecutive-stop connections — the guarantee that *every* adjacent pair of
scheduled stops is joined by a real, routed line on the map.

The explicit day-yaml ``transit`` items only cover the legs a human bothered to
write down (a flight in, a high-speed-rail hop between cities, the one long
mountain drive). Everything else — hopping between two sights in the same city,
walking from the hotel to dinner — is left implicit, so the map drew nothing
between those stops. That is the "only one line" gap.

This module closes it. It walks the whole trip as one ordered sequence of
place-stops. For every consecutive pair that is *not already bridged* by an
explicit transit/flight item, it fetches a real driving route (Amap for China,
Google elsewhere), caches the polyline, and exposes it as a synthetic transit
``Item`` the renderers draw exactly like any other routed leg. Teleport pairs
(bridged by an explicit plane/train/subway leg) are never auto-connected — that
line already exists and is honest as a straight line.

Three entrypoints share one definition of "needed connections" so the server,
the CLI stitch step, and the ``verify`` gate never disagree:

* :func:`stitch_connections` — fetch + cache every missing/stale route.
* :func:`attach_connections` — hydrate ``Day.connections`` from the cache.
* :func:`verify_connections` — list every consecutive pair still missing a real
  cached route (a hard failure for ``build`` / ``serve``).
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from travel_planner.models import Item, ItemType, TransitMode, Trip

# Same ~5 km endpoint tolerance the backfill/verify use for staleness.
_ENDPOINT_TOLERANCE_DEG = 0.05

_CACHE_FILENAME = "route_cache.json"

try:
    import polyline as _polyline_lib
except ImportError:  # pragma: no cover - optional at import time
    _polyline_lib = None  # type: ignore[assignment]


@dataclass(frozen=True)
class Connection:
    """One auto-generated driving link between two consecutive stops."""

    from_id: str
    to_id: str
    day_date: str  # the arriving stop's day — controls the segment's color

    @property
    def key(self) -> str:
        return f"{self.from_id}->{self.to_id}"

    @property
    def item_id(self) -> str:
        return f"auto-{self.from_id}--{self.to_id}"


# ---------------------------------------------------------------------------
# Ordered-stop walk → needed connections
# ---------------------------------------------------------------------------


def _load_places(places_dir: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not places_dir.exists():
        return out
    for fp in places_dir.glob("*.json"):
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            out[d["id"]] = d
        except Exception:  # noqa: BLE001, S112 - skip unreadable place file
            continue
    return out


def _stop_place_id(item: dict[str, Any]) -> str | None:
    """Place id for a *stop* item (activity/meal/lodging), else None.

    Transit/flight items are movements, not stops, and are handled separately.
    """
    if item.get("type") in (ItemType.TRANSIT.value, ItemType.FLIGHT.value):
        return None
    pid = item.get("place_id")
    return str(pid) if pid else None


def compute_needed_connections(
    days: list[tuple[str, list[dict[str, Any]]]],
    places: dict[str, dict[str, Any]],
) -> list[Connection]:
    """Every consecutive stop pair that needs a synthesized driving route.

    ``days`` is ``[(date_str, [item_dict, ...]), ...]`` in itinerary order. We
    walk all stops across the whole trip as a single chain; a pair is emitted
    only when both endpoints have coordinates, they are different places, and no
    explicit transit/flight item sits between them (that explicit leg — road or
    teleport — already owns the connection).
    """
    needed: list[Connection] = []
    prev_id: str | None = None
    bridged_since_prev = False

    for date_str, items in days:
        for item in items:
            if item.get("type") in (ItemType.TRANSIT.value, ItemType.FLIGHT.value):
                # An explicit leg bridges whatever pair straddles it.
                bridged_since_prev = True
                continue
            pid = _stop_place_id(item)
            if pid is None:
                continue
            place = places.get(pid)
            if not place or place.get("lat") is None or place.get("lng") is None:
                # Unmappable stop — can't route to/from it; don't break the chain
                # on a stop we could never draw anyway.
                continue
            if prev_id is not None and pid != prev_id and not bridged_since_prev:
                needed.append(Connection(from_id=prev_id, to_id=pid, day_date=date_str))
            prev_id = pid
            bridged_since_prev = False

    return needed


def _needed_from_snapshot(snapshot_dir: Path) -> tuple[list[Connection], dict[str, dict[str, Any]]]:
    days_dir = snapshot_dir / "days"
    places = _load_places(snapshot_dir / "places")
    days: list[tuple[str, list[dict[str, Any]]]] = []
    if days_dir.exists():
        for yaml_path in sorted(days_dir.glob("*.yaml")):
            raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            date_str = str(raw.get("date") or yaml_path.stem)
            days.append((date_str, list(raw.get("items") or [])))
    return compute_needed_connections(days, places), places


# ---------------------------------------------------------------------------
# Route cache (JSON on disk, keyed by from->to)
# ---------------------------------------------------------------------------


def _cache_path(snapshot_dir: Path) -> Path:
    return snapshot_dir / _CACHE_FILENAME


def _load_cache(snapshot_dir: Path) -> dict[str, dict[str, Any]]:
    p = _cache_path(snapshot_dir)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - a corrupt cache is just a cold cache
        return {}


def _save_cache(snapshot_dir: Path, cache: dict[str, dict[str, Any]]) -> None:
    _cache_path(snapshot_dir).write_text(
        json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _entry_stale(
    entry: dict[str, Any],
    from_p: dict[str, Any] | None,
    to_p: dict[str, Any] | None,
) -> bool:
    """True if a cached route's endpoints have drifted from the current places."""
    encoded = entry.get("polyline")
    if not encoded:
        return True
    if _polyline_lib is None or not from_p or not to_p:
        return False
    for p in (from_p, to_p):
        if p.get("lat") is None or p.get("lng") is None:
            return False
    try:
        pts = _polyline_lib.decode(encoded)
    except Exception:  # noqa: BLE001
        return True
    if not pts or len(pts) < 2:
        return True
    (s_lat, s_lng), (e_lat, e_lng) = pts[0], pts[-1]
    start_ok = (
        abs(s_lat - float(from_p["lat"])) <= _ENDPOINT_TOLERANCE_DEG
        and abs(s_lng - float(from_p["lng"])) <= _ENDPOINT_TOLERANCE_DEG
    )
    end_ok = (
        abs(e_lat - float(to_p["lat"])) <= _ENDPOINT_TOLERANCE_DEG
        and abs(e_lng - float(to_p["lng"])) <= _ENDPOINT_TOLERANCE_DEG
    )
    return not (start_ok and end_ok)


# ---------------------------------------------------------------------------
# Provider dispatch (mirrors polyline_backfill.auto_backfill)
# ---------------------------------------------------------------------------


def _resolve_fetcher(
    snapshot_dir: Path,
) -> Any | None:
    """Return a ``fetch(origin, dest, mode) -> route|None`` for this snapshot.

    Amap for China trips (when its key is present), Google otherwise. Returns
    ``None`` when no routing key is configured — stitching becomes a no-op and
    verify will surface any still-missing connections.
    """
    from travel_planner.config import Settings, detect_map_provider

    settings = Settings()  # type: ignore[call-arg]
    if not (settings.has_maps_key or settings.has_amap_key):
        return None

    recommended = "google"
    try:
        meta = (yaml.safe_load((snapshot_dir / "trip.yaml").read_text(encoding="utf-8")) or {}).get(
            "trip", {}
        )
        recommended = detect_map_provider(
            meta.get("primary_destination", ""),
            meta.get("timezone_default", "UTC"),
        )
    except Exception:  # noqa: BLE001
        recommended = "google"

    provider: Literal["google", "amap"]
    if recommended == "amap" and settings.has_amap_key:
        provider = "amap"
    elif settings.has_maps_key:
        provider = "google"
    elif settings.has_amap_key:
        provider = "amap"
    else:
        return None

    if provider == "amap":
        from travel_planner.enrichers.amap_directions import fetch_amap_route

        def _amap(
            origin: tuple[float, float], dest: tuple[float, float], mode: str
        ) -> dict[str, Any] | None:
            return fetch_amap_route(settings.AMAP_SERVICE_KEY, origin, dest, mode)

        return _amap

    from travel_planner.polyline_backfill import _fetch_route

    def _google(
        origin: tuple[float, float], dest: tuple[float, float], mode: str
    ) -> dict[str, Any] | None:
        return _fetch_route(settings.GOOGLE_MAPS_API_KEY, origin, dest, mode)

    return _google


# ---------------------------------------------------------------------------
# Public entrypoints
# ---------------------------------------------------------------------------


def stitch_connections(snapshot_dir: Path) -> tuple[int, int]:
    """Fetch + cache a real driving route for every consecutive stop pair.

    Returns ``(fetched, needed)``. Cache hits cost nothing, so steady-state
    loads make zero network calls. A pair whose route can't be fetched is left
    out of the cache; :func:`verify_connections` will then report it.
    """
    needed, places = _needed_from_snapshot(snapshot_dir)
    if not needed:
        return (0, 0)

    cache = _load_cache(snapshot_dir)
    fetcher = _resolve_fetcher(snapshot_dir)
    fetched = 0
    dirty = False

    for conn in needed:
        from_p = places.get(conn.from_id)
        to_p = places.get(conn.to_id)
        if not from_p or not to_p:
            continue
        existing = cache.get(conn.key)
        if existing and not _entry_stale(existing, from_p, to_p):
            continue
        if fetcher is None:
            continue
        # Throttle: Amap's free tier caps concurrent QPS (error 10021). A short
        # gap before each fetch keeps a cold-cache stitch under the limit.
        time.sleep(0.3)
        result = fetcher(
            (float(from_p["lat"]), float(from_p["lng"])),
            (float(to_p["lat"]), float(to_p["lng"])),
            "driving",
        )
        if not result or not result.get("polyline"):
            print(
                f"  ! could not route {conn.key} — connection left unfilled",
                file=sys.stderr,
            )
            continue
        cache[conn.key] = {
            "polyline": result["polyline"],
            "distance_meters": result.get("distance_meters"),
            "duration_seconds": result.get("duration_seconds"),
        }
        fetched += 1
        dirty = True

    if dirty:
        _save_cache(snapshot_dir, cache)
    return (fetched, len(needed))


def _needed_from_trip(trip: Trip) -> list[Connection]:
    days: list[tuple[str, list[dict[str, Any]]]] = [
        (str(day.date), [item.model_dump(mode="json") for item in day.items]) for day in trip.days
    ]
    places = {pid: p.model_dump(mode="json") for pid, p in trip.places.items()}
    return compute_needed_connections(days, places)


def attach_connections(trip: Trip, snapshot_dir: Path) -> int:
    """Hydrate each ``Day.connections`` from the cache. Returns count attached.

    Synthetic driving ``Item``s carry the cached polyline, so they render (and
    flow) exactly like an explicit routed leg but never appear in the itinerary
    list. Pairs with no cached route are skipped here and caught by verify.
    """
    needed = _needed_from_trip(trip)
    if not needed:
        return 0
    cache = _load_cache(snapshot_dir)
    by_day: dict[str, list[Item]] = {}
    attached = 0
    for conn in needed:
        entry = cache.get(conn.key)
        if not entry or not entry.get("polyline"):
            continue
        item = Item(
            id=conn.item_id,
            type=ItemType.TRANSIT,
            title="",
            mode=TransitMode.DRIVING,
            from_place_id=conn.from_id,
            to_place_id=conn.to_id,
            place_id=conn.to_id,
            polyline=entry["polyline"],
            distance_meters=entry.get("distance_meters"),
            duration_seconds=entry.get("duration_seconds"),
        )
        by_day.setdefault(conn.day_date, []).append(item)
        attached += 1
    for day in trip.days:
        day.connections = by_day.get(str(day.date), [])
    return attached


_TELEPORT_MODES: frozenset[str] = frozenset(
    {TransitMode.TRAIN.value, TransitMode.SUBWAY.value, TransitMode.FLIGHT.value}
)


def infer_teleport_endpoints(trip: Trip) -> int:
    """Give endpoint-less teleport legs their from/to from the adjacent stops.

    Inter-city train/flight legs in the itinerary often omit ``from_place_id`` /
    ``to_place_id`` (nobody hand-writes them), so the map drew nothing and the
    city clusters looked like disconnected islands. Here we fill each teleport
    leg's missing endpoint from the nearest scheduled stop before/after it in the
    whole-trip order, so a train renders as a straight "teleport" line linking
    the two cities. Purely in-memory; the yaml is never rewritten. Returns the
    number of endpoints filled.

    A leg at the very start/end of the trip (an arrival flight with no prior
    stop, a departure flight with no next stop) is left partial and simply stays
    undrawn — it genuinely has no in-trip location to connect to.
    """
    # Flatten the trip into an ordered sequence tagged as either a mappable stop
    # (its place id) or a teleport leg (the Item to fill).
    seq: list[tuple[str, Any]] = []
    for day in trip.days:
        for item in day.items:
            is_teleport = item.type == ItemType.FLIGHT or (
                item.type == ItemType.TRANSIT
                and item.mode is not None
                and item.mode.value in _TELEPORT_MODES
            )
            if is_teleport:
                seq.append(("leg", item))
                continue
            pid = item.place_id
            place = trip.places.get(pid) if pid else None
            if place and place.lat is not None and place.lng is not None:
                seq.append(("stop", pid))

    filled = 0
    for i, (kind, obj) in enumerate(seq):
        if kind != "leg":
            continue
        item = obj
        prev_stop = next((seq[j][1] for j in range(i - 1, -1, -1) if seq[j][0] == "stop"), None)
        next_stop = next((seq[j][1] for j in range(i + 1, len(seq)) if seq[j][0] == "stop"), None)
        if item.from_place_id is None and prev_stop is not None:
            item.from_place_id = prev_stop
            filled += 1
        if item.to_place_id is None and next_stop is not None:
            item.to_place_id = next_stop
            if item.place_id is None:
                item.place_id = next_stop
            filled += 1
    return filled


def verify_connections(snapshot_dir: Path) -> list[str]:
    """Every consecutive stop pair still lacking a real cached route.

    Returned strings are ready to print as verify violations. An empty list
    means every adjacent stop is joined by a real routed line.
    """
    needed, places = _needed_from_snapshot(snapshot_dir)
    if not needed:
        return []
    cache = _load_cache(snapshot_dir)
    violations: list[str] = []
    for conn in needed:
        entry = cache.get(conn.key)
        from_p = places.get(conn.from_id)
        to_p = places.get(conn.to_id)
        if not entry or not entry.get("polyline"):
            violations.append(
                f"{conn.day_date} · {conn.from_id} → {conn.to_id}: consecutive stops "
                "have no connecting route — run "
                "`python -m travel_planner.connections <snapshot>` to stitch it"
            )
            continue
        if _entry_stale(entry, from_p, to_p):
            violations.append(
                f"{conn.day_date} · {conn.from_id} → {conn.to_id}: cached route is "
                "stale (endpoints drifted) — re-run the stitch"
            )
    return violations


def main() -> None:
    from travel_planner.config import SNAPSHOTS_DIR

    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("usage: python -m travel_planner.connections <snapshot_name>")
        return
    snapshot_dir = SNAPSHOTS_DIR / args[0]
    if not snapshot_dir.exists():
        print(f"snapshot not found: {snapshot_dir}", file=sys.stderr)
        sys.exit(1)
    fetched, needed = stitch_connections(snapshot_dir)
    print(f"stitched {fetched} new route(s); {needed} consecutive connection(s) needed")


if __name__ == "__main__":
    main()
