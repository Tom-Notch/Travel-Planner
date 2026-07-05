"""Tests for the consecutive-stop connection harness.

The invariant: every adjacent pair of scheduled stops must be joined by a real
route. Where no explicit transit/flight item bridges the pair, a driving
connection is *needed*; where one does, it is not. These tests cover the pure
gap-detection walk (no network) and the on-disk verify gate.
"""

from __future__ import annotations

import json
from pathlib import Path

import polyline as polyline_lib
import yaml

from travel_planner.connections import (
    compute_needed_connections,
    verify_connections,
)

PLACES = {
    "cuihu": {"id": "cuihu", "name": "翠湖", "lat": 25.05, "lng": 102.70},
    "oldstreet": {"id": "oldstreet", "name": "老街", "lat": 25.04, "lng": 102.71},
    "dali": {"id": "dali", "name": "大理", "lat": 25.60, "lng": 100.27},
}


def _stop(place_id: str) -> dict:
    return {"id": f"s-{place_id}", "type": "activity", "place_id": place_id}


def test_gap_between_two_stops_needs_a_connection() -> None:
    days = [("2026-07-08", [_stop("cuihu"), _stop("oldstreet")])]
    needed = compute_needed_connections(days, PLACES)
    assert len(needed) == 1
    assert (needed[0].from_id, needed[0].to_id) == ("cuihu", "oldstreet")
    assert needed[0].day_date == "2026-07-08"


def test_explicit_transit_between_stops_bridges_the_pair() -> None:
    days = [
        (
            "2026-07-08",
            [
                _stop("cuihu"),
                {
                    "id": "drive",
                    "type": "transit",
                    "mode": "driving",
                    "from_place_id": "cuihu",
                    "to_place_id": "oldstreet",
                    "polyline": "abc",
                },
                _stop("oldstreet"),
            ],
        )
    ]
    assert compute_needed_connections(days, PLACES) == []


def test_teleport_leg_also_bridges_the_pair() -> None:
    # A flight/train between two stops is a legitimate straight-line bridge; no
    # driving connection should be synthesized across it.
    days = [
        (
            "2026-07-08",
            [
                _stop("cuihu"),
                {"id": "fly", "type": "flight", "mode": "flight"},
                _stop("dali"),
            ],
        )
    ]
    assert compute_needed_connections(days, PLACES) == []


def test_same_place_twice_needs_no_connection() -> None:
    days = [("2026-07-08", [_stop("cuihu"), _stop("cuihu")])]
    assert compute_needed_connections(days, PLACES) == []


def test_unmappable_stop_does_not_break_the_chain() -> None:
    # A stop with no coords is skipped without severing the surrounding pair.
    days = [("2026-07-08", [_stop("cuihu"), _stop("ghost"), _stop("oldstreet")])]
    needed = compute_needed_connections(days, PLACES)
    assert [(c.from_id, c.to_id) for c in needed] == [("cuihu", "oldstreet")]


def test_chain_spans_day_boundaries() -> None:
    days = [
        ("2026-07-08", [_stop("cuihu")]),
        ("2026-07-09", [_stop("oldstreet")]),
    ]
    needed = compute_needed_connections(days, PLACES)
    assert len(needed) == 1
    # Colored by the arriving day.
    assert needed[0].day_date == "2026-07-09"


def test_verify_flags_a_missing_cached_route(tmp_path: Path) -> None:
    (tmp_path / "days").mkdir()
    (tmp_path / "places").mkdir()
    (tmp_path / "days" / "2026-07-08.yaml").write_text(
        yaml.safe_dump(
            {"date": "2026-07-08", "items": [_stop("cuihu"), _stop("oldstreet")]},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    for slug, data in PLACES.items():
        (tmp_path / "places" / f"{slug}.json").write_text(json.dumps(data))

    # No route_cache.json yet → the consecutive pair is an unmet guarantee.
    violations = verify_connections(tmp_path)
    assert len(violations) == 1
    assert "cuihu" in violations[0]
    assert "oldstreet" in violations[0]

    # A cached route whose endpoints match the two places clears the violation.
    encoded = polyline_lib.encode([(25.05, 102.70), (25.04, 102.71)])
    (tmp_path / "route_cache.json").write_text(
        json.dumps({"cuihu->oldstreet": {"polyline": encoded}})
    )
    assert verify_connections(tmp_path) == []
