"""Tests for the route-geometry guarantee harness.

The invariant: every surface transit leg (drive/walk/bus/taxi/…) must carry a
real routed polyline; plane/train/subway are exempt. A straight-line fake must
be caught.
"""

from __future__ import annotations

import json
from pathlib import Path

import polyline as polyline_lib
import yaml

from travel_planner.route_guarantee import verify_snapshot_routes


def _write_snapshot(
    root: Path,
    *,
    items: list[dict],
    places: dict[str, dict],
) -> Path:
    (root / "days").mkdir(parents=True)
    (root / "places").mkdir(parents=True)
    (root / "trip.yaml").write_text("trip:\n  id: t\n", encoding="utf-8")
    (root / "days" / "2026-07-08.yaml").write_text(
        yaml.safe_dump({"date": "2026-07-08", "items": items}, allow_unicode=True),
        encoding="utf-8",
    )
    for slug, data in places.items():
        (root / "places" / f"{slug}.json").write_text(
            json.dumps({"id": slug, **data}), encoding="utf-8"
        )
    return root


PLACES = {
    "a": {"name": "A", "lat": 27.20, "lng": 100.05},
    "b": {"name": "B", "lat": 27.82, "lng": 99.70},
}


def test_teleport_modes_are_exempt(tmp_path: Path) -> None:
    snap = _write_snapshot(
        tmp_path,
        items=[
            {"id": "rail", "type": "transit", "mode": "train", "title": "A→B rail"},
            {"id": "fly", "type": "flight", "title": "A→B flight"},
        ],
        places=PLACES,
    )
    assert verify_snapshot_routes(snap) == []


def test_surface_leg_without_polyline_is_a_violation(tmp_path: Path) -> None:
    snap = _write_snapshot(
        tmp_path,
        items=[
            {
                "id": "drive",
                "type": "transit",
                "mode": "driving",
                "from_place_id": "a",
                "to_place_id": "b",
                "title": "A→B drive",
            }
        ],
        places=PLACES,
    )
    violations = verify_snapshot_routes(snap)
    assert len(violations) == 1
    assert violations[0].item_id == "drive"
    assert "no real polyline" in violations[0].reason


def test_surface_leg_with_matching_polyline_passes(tmp_path: Path) -> None:
    encoded = polyline_lib.encode([(27.20, 100.05), (27.50, 99.90), (27.82, 99.70)])
    snap = _write_snapshot(
        tmp_path,
        items=[
            {
                "id": "drive",
                "type": "transit",
                "mode": "driving",
                "from_place_id": "a",
                "to_place_id": "b",
                "polyline": encoded,
                "title": "A→B drive",
            }
        ],
        places=PLACES,
    )
    assert verify_snapshot_routes(snap) == []


def test_stale_polyline_endpoints_are_a_violation(tmp_path: Path) -> None:
    # Route ends far from place "b" — a stale/wrong route.
    encoded = polyline_lib.encode([(27.20, 100.05), (10.00, 10.00)])
    snap = _write_snapshot(
        tmp_path,
        items=[
            {
                "id": "drive",
                "type": "transit",
                "mode": "driving",
                "from_place_id": "a",
                "to_place_id": "b",
                "polyline": encoded,
                "title": "A→B drive",
            }
        ],
        places=PLACES,
    )
    violations = verify_snapshot_routes(snap)
    assert len(violations) == 1
    assert "stale" in violations[0].reason
