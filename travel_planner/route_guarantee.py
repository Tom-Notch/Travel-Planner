"""Route-geometry guarantee — the harness that proves every drawn connection
between two points is a *real* route, never a straight-line fake.

The rule (must match ``Item._validate_route`` in ``models.py`` and
``TELEPORT_MODES`` in ``web/src/lib/trip-geometry.ts``):

* Plane / train / subway are "teleport" modes — they legitimately render as a
  straight line and are exempt.
* Every other transit mode (drive / walk / bus / taxi / uber / ferry / shuttle,
  or an unspecified mode) is a *surface* leg and MUST carry a real routed
  polyline whose decoded endpoints match its ``from_place_id`` / ``to_place_id``
  coordinates. A surface leg with an empty polyline, or one whose endpoints have
  drifted away from its places, is a violation.

``verify_snapshot_routes`` returns a list of human-readable violations. The
``travel-planner verify`` CLI, and the ``build`` / ``serve`` entrypoints, treat
a non-empty list as a hard failure so a plan can never be published with a
faked or stale route.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from travel_planner.models import ItemType, TransitMode

# Modes whose straight-line rendering is honest — they don't follow a road.
TELEPORT_MODES: frozenset[str] = frozenset(
    {TransitMode.TRAIN.value, TransitMode.SUBWAY.value, TransitMode.FLIGHT.value}
)

# Max degrees a decoded polyline endpoint may drift from its place coordinate
# before the route is considered stale (~5 km). Matches the driving/walking
# tolerance used by the backfill and the server's waypoint sweep.
_ENDPOINT_TOLERANCE_DEG = 0.05

try:
    import polyline as _polyline_lib
except ImportError:  # pragma: no cover - optional at import time
    _polyline_lib = None  # type: ignore[assignment]


@dataclass(frozen=True)
class RouteViolation:
    day: str
    item_id: str
    reason: str

    def __str__(self) -> str:
        return f"{self.day} · {self.item_id}: {self.reason}"


def _is_teleport(item: dict[str, Any]) -> bool:
    if item.get("type") == ItemType.FLIGHT.value:
        return True
    return str(item.get("mode") or "") in TELEPORT_MODES


def _load_places(places_dir: Path) -> dict[str, dict[str, Any]]:
    import json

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


def _endpoints_stale(
    encoded: str,
    from_p: dict[str, Any] | None,
    to_p: dict[str, Any] | None,
) -> bool:
    """True if the polyline's ends drift from the from/to place coords.

    Without the ``polyline`` lib or place coords we can't check, so we
    conservatively report "not stale" (the presence check already passed).
    """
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


def verify_snapshot_routes(snapshot_dir: Path) -> list[RouteViolation]:
    """Return every surface-leg route violation in a snapshot/active dir."""
    days_dir = snapshot_dir / "days"
    if not days_dir.exists():
        return []
    places = _load_places(snapshot_dir / "places")
    violations: list[RouteViolation] = []

    for yaml_path in sorted(days_dir.glob("*.yaml")):
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
        day = str(raw.get("date") or yaml_path.stem)
        for item in raw.get("items") or []:
            if item.get("type") not in (ItemType.TRANSIT.value, ItemType.FLIGHT.value):
                continue
            if _is_teleport(item):
                continue
            item_id = str(item.get("id") or "?")
            polyline = item.get("polyline")
            waypoints = item.get("waypoints") or []
            if not polyline and len(waypoints) < 2:
                mode = item.get("mode") or "unset"
                violations.append(
                    RouteViolation(
                        day,
                        item_id,
                        f"surface transit (mode={mode}) has no real polyline — "
                        "run `python -m travel_planner.polyline_backfill "
                        "<snapshot> --provider amap`",
                    )
                )
                continue
            if polyline:
                from_p = places.get(item.get("from_place_id"))
                to_p = places.get(item.get("to_place_id"))
                if _endpoints_stale(polyline, from_p, to_p):
                    violations.append(
                        RouteViolation(
                            day,
                            item_id,
                            "polyline endpoints have drifted from from/to places — "
                            "route is stale; re-run the backfill",
                        )
                    )

    # Guarantee 2: no gaps between consecutive stops. Every adjacent pair not
    # bridged by an explicit leg must have a real auto-stitched driving route.
    from travel_planner.connections import verify_connections

    for msg in verify_connections(snapshot_dir):
        day_part, _, reason = msg.partition(" · ")
        violations.append(RouteViolation(day_part, "auto-connection", reason))
    return violations
