"""Polyline backfill — fetches real driving/walking routes for any transit
item that lacks a polyline.

Why: the map renders transit segments by decoding the encoded ``polyline``
field. If polyline is empty, the map falls back to a straight-line
between the two endpoints — which draws routes through the ocean,
mountains, and other places no road actually goes. The
``Item._validate_route`` Pydantic validator (in ``models.py``) refuses
to load any transit item with empty polyline + no waypoints + non-equal
endpoints, so this backfill must run BEFORE editing day yamls.

Run with::

    python -m travel_planner.polyline_backfill <snapshot_name>
    python -m travel_planner.polyline_backfill <snapshot_name> --provider amap

Requires ``GOOGLE_MAPS_API_KEY`` in ``.env`` or environment. The Google
Directions API call is ~$5 per 1000 routes (free tier covers most of a
trip's edits). Amap is available as an explicit alternative.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Literal, cast

import httpx
import yaml

from travel_planner.config import SNAPSHOTS_DIR, Settings

DIRECTIONS_URL = "https://maps.googleapis.com/maps/api/directions/json"

# Tolerance (degrees) for verifying that an existing cached polyline's start
# and end points still match the item's current from/to place coords. Driving
# and walking should be tight — anything beyond ~5km here means the route was
# computed against stale endpoints and must be regenerated.
_POLYLINE_TOLERANCE_DEG = 0.05

try:
    import polyline as _polyline_lib
except ImportError:  # pragma: no cover - optional dependency
    _polyline_lib = None  # type: ignore[assignment]


def _polyline_endpoints_stale(
    encoded: str,
    from_p: dict[str, Any],
    to_p: dict[str, Any],
) -> bool:
    """Return True if the polyline's first/last point diverges from current
    place coords by more than ``_POLYLINE_TOLERANCE_DEG``.

    If the ``polyline`` library isn't installed we can't decode the points,
    so we conservatively keep the cached polyline (returns False).
    """
    if _polyline_lib is None:
        # NOTE: install ``polyline`` package to enable polyline endpoint
        # consistency checking; without it we can only verify waypoints.
        return False
    try:
        decoded = _polyline_lib.decode(encoded)
    except Exception:
        return False
    if not decoded or len(decoded) < 2:
        return False
    start_lat, start_lng = decoded[0]
    end_lat, end_lng = decoded[-1]
    try:
        from_lat = float(from_p["lat"])
        from_lng = float(from_p["lng"])
        to_lat = float(to_p["lat"])
        to_lng = float(to_p["lng"])
    except (KeyError, TypeError, ValueError):
        return False
    start_ok = (
        abs(start_lat - from_lat) <= _POLYLINE_TOLERANCE_DEG
        and abs(start_lng - from_lng) <= _POLYLINE_TOLERANCE_DEG
    )
    end_ok = (
        abs(end_lat - to_lat) <= _POLYLINE_TOLERANCE_DEG
        and abs(end_lng - to_lng) <= _POLYLINE_TOLERANCE_DEG
    )
    return not (start_ok and end_ok)


def _fetch_route(
    api_key: str,
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: str = "driving",
) -> dict[str, Any] | None:
    """Hit Google Directions, return {polyline, distance_m, duration_s} or None."""
    params = {
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "mode": mode,
        "key": api_key,
    }
    resp = httpx.get(DIRECTIONS_URL, params=params, timeout=12.0)
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") != "OK":
        print(
            f"  ! directions API error: {data.get('status')} — {data.get('error_message')}",
            file=sys.stderr,
        )
        return None
    routes = data.get("routes") or []
    if not routes:
        return None
    route = routes[0]
    polyline = (route.get("overview_polyline") or {}).get("points", "")
    legs = route.get("legs") or []
    distance_m = sum((leg.get("distance") or {}).get("value", 0) for leg in legs)
    duration_s = sum((leg.get("duration") or {}).get("value", 0) for leg in legs)
    return {"polyline": polyline, "distance_meters": distance_m, "duration_seconds": duration_s}


def _load_places(places_dir: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    import json

    for fp in places_dir.glob("*.json"):
        try:
            d = json.loads(fp.read_text())
            out[d["id"]] = d
        except Exception as e:
            print(f"  ! skipping {fp.name}: {e}", file=sys.stderr)
    return out


def _run_backfill(
    days_dir: Path,
    places: dict[str, dict[str, Any]],
    fetch_fn: Any,
) -> tuple[int, int]:
    """Core loop: iterate days, fetch missing polylines via fetch_fn, write back."""
    filled = 0
    skipped = 0
    for yaml_path in sorted(days_dir.glob("*.yaml")):
        raw = yaml.safe_load(yaml_path.read_text()) or {}
        items = raw.get("items") or []
        any_changed = False
        for item in items:
            if item.get("type") != "transit":
                continue
            # Teleport modes (train/subway/flight) render as honest straight
            # lines between stations — never backfill a winding driving route
            # for them (keeps in sync with Item._validate_route's exemptions).
            if (item.get("mode") or "") in {"train", "subway", "flight"}:
                continue
            from_id = item.get("from_place_id")
            to_id = item.get("to_place_id")
            if not from_id or not to_id or from_id == to_id:
                continue
            from_p = places.get(from_id)
            to_p = places.get(to_id)
            if not from_p or not to_p:
                print(
                    f"  ! missing place(s) for {item.get('id')}: {from_id} or {to_id}",
                    file=sys.stderr,
                )
                skipped += 1
                continue
            if from_p.get("lat") is None or to_p.get("lat") is None:
                skipped += 1
                continue
            existing_polyline = item.get("polyline")
            if existing_polyline and not _polyline_endpoints_stale(existing_polyline, from_p, to_p):
                continue
            # Empty or stale: fetch a fresh route. Do NOT clear the existing
            # polyline first — if the fetch fails (rate limit / ZERO_RESULTS),
            # keep whatever we already had instead of wiping a good route down
            # to a straight line.
            if existing_polyline:
                print(
                    f"  ~ {yaml_path.name} {item.get('id')}: endpoints diverge — "
                    "refreshing (keeping old route if fetch fails)",
                    file=sys.stderr,
                )
            mode = item.get("mode") or "driving"
            api_mode = "walking" if mode == "walking" else "driving"
            result = fetch_fn(
                (float(from_p["lat"]), float(from_p["lng"])),
                (float(to_p["lat"]), float(to_p["lng"])),
                api_mode,
            )
            if not result:
                skipped += 1
                continue
            item["polyline"] = result["polyline"]
            if not item.get("distance_meters"):
                item["distance_meters"] = result["distance_meters"]
            if not item.get("duration_seconds"):
                item["duration_seconds"] = result["duration_seconds"]
            filled += 1
            any_changed = True
            print(
                f"  ✓ {yaml_path.name} {item.get('id')}: "
                f"{result['distance_meters']}m / {result['duration_seconds']}s"
            )
            time.sleep(0.05)

        if any_changed:
            yaml_path.write_text(
                yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, default_flow_style=False),
                encoding="utf-8",
            )
    return filled, skipped


def backfill_snapshot(
    snapshot_dir: Path,
    *,
    provider: Literal["google", "amap"] = "google",
) -> tuple[int, int]:
    """Backfill every empty-polyline transit item. Returns (filled, skipped).

    Google is the default. Amap Directions is available as an explicit
    alternative via ``provider="amap"``.
    """
    settings = Settings()  # type: ignore[call-arg]

    places = _load_places(snapshot_dir / "places")
    days_dir = snapshot_dir / "days"
    if not days_dir.exists():
        raise FileNotFoundError(f"days/ not found: {days_dir}")

    if provider == "amap":
        if not settings.has_amap_key:
            raise RuntimeError("AMAP_SERVICE_KEY not set; backfill needs it for China trips.")
        from travel_planner.enrichers.amap_directions import fetch_amap_route

        def _amap_fetch(
            origin: tuple[float, float],
            destination: tuple[float, float],
            mode: str,
        ) -> dict[str, Any] | None:
            return fetch_amap_route(settings.AMAP_SERVICE_KEY, origin, destination, mode)

        print(f"[backfill] using Amap Directions for {provider} trip", file=sys.stderr)
        return _run_backfill(days_dir, places, _amap_fetch)
    else:
        if not settings.has_maps_key:
            raise RuntimeError("GOOGLE_MAPS_API_KEY not set; backfill needs it.")

        def _google_fetch(
            origin: tuple[float, float],
            destination: tuple[float, float],
            mode: str,
        ) -> dict[str, Any] | None:
            return _fetch_route(settings.GOOGLE_MAPS_API_KEY, origin, destination, mode)

        print(f"[backfill] using Google Directions for {provider} trip", file=sys.stderr)
        return _run_backfill(days_dir, places, _google_fetch)


def auto_backfill(snapshot_dir: Path) -> tuple[int, int]:
    """Detect the right routing provider for a snapshot and backfill it.

    Shared by the server (on load) and the ``serve`` CLI startup gate so the
    provider choice (Amap for China, Google elsewhere) lives in one place.
    Returns ``(filled, skipped)``; a no-op ``(0, 0)`` when no usable key exists.
    """
    from travel_planner.config import Settings, detect_map_provider

    settings = Settings()  # type: ignore[call-arg]
    if not (settings.has_maps_key or settings.has_amap_key):
        return (0, 0)

    recommended = "google"
    try:
        meta = (yaml.safe_load((snapshot_dir / "trip.yaml").read_text(encoding="utf-8")) or {}).get(
            "trip", {}
        )
        recommended = detect_map_provider(
            meta.get("primary_destination", ""),
            meta.get("timezone_default", "UTC"),
        )
    except Exception:  # noqa: BLE001 - fall back to Google on any read/parse issue
        recommended = "google"

    if recommended == "amap" and settings.has_amap_key:
        provider: Literal["google", "amap"] = "amap"
    elif settings.has_maps_key:
        provider = "google"
    else:
        provider = "amap"
    return backfill_snapshot(snapshot_dir, provider=provider)


def main() -> None:
    args = sys.argv[1:]
    provider: Literal["google", "amap"] = "google"
    usage = (
        "usage: python -m travel_planner.polyline_backfill <snapshot_name> [--provider google|amap]"
    )
    if any(arg in ("-h", "--help") for arg in args):
        print(usage)
        return
    if "--provider" in args:
        idx = args.index("--provider")
        if idx + 1 >= len(args):
            print("--provider requires google or amap", file=sys.stderr)
            sys.exit(2)
        raw_provider = args[idx + 1]
        del args[idx : idx + 2]
        if raw_provider not in ("google", "amap"):
            print("--provider must be google or amap", file=sys.stderr)
            sys.exit(2)
        provider = cast(Literal["google", "amap"], raw_provider)
    else:
        for arg in list(args):
            if arg.startswith("--provider="):
                raw_provider = arg.split("=", 1)[1]
                args.remove(arg)
                if raw_provider not in ("google", "amap"):
                    print("--provider must be google or amap", file=sys.stderr)
                    sys.exit(2)
                provider = cast(Literal["google", "amap"], raw_provider)

    if len(args) < 1:
        print(usage, file=sys.stderr)
        sys.exit(2)
    name = args[0]
    snapshot_dir = SNAPSHOTS_DIR / name
    if not snapshot_dir.exists():
        print(f"snapshot not found: {snapshot_dir}", file=sys.stderr)
        sys.exit(1)
    filled, skipped = backfill_snapshot(snapshot_dir, provider=provider)
    print(f"\nbackfilled: {filled} polylines | skipped: {skipped}")


if __name__ == "__main__":
    main()
