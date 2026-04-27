"""Time-engine sanity tests."""

from __future__ import annotations

from datetime import date, time

from travel_planner.models import (
    Day,
    Item,
    ItemType,
    Place,
    TimeWindow,
)
from travel_planner.time_engine import (
    HaversineFallback,
    compute_gaps_for_day,
    compute_legs_for_day,
)


def _place(pid: str, lat: float, lng: float) -> Place:
    return Place(id=pid, name=pid, lat=lat, lng=lng)


def test_haversine_legs_chains_consecutive_items() -> None:
    waikiki = _place("waikiki", 21.2793, -157.8292)
    diamond = _place("diamond", 21.2620, -157.8051)
    hanauma = _place("hanauma", 21.2690, -157.6938)

    items = [
        Item(id="a", type=ItemType.ACTIVITY, title="A", place_id="waikiki"),
        Item(id="b", type=ItemType.ACTIVITY, title="B", place_id="diamond"),
        Item(id="c", type=ItemType.ACTIVITY, title="C", place_id="hanauma"),
    ]
    day = Day(date=date(2026, 5, 12), items=items)
    places = {p.id: p for p in (waikiki, diamond, hanauma)}

    legs = compute_legs_for_day(day, places, HaversineFallback())
    assert len(legs) == 2
    assert legs[0].from_item_id == "a"
    assert legs[0].to_item_id == "b"
    assert legs[1].from_item_id == "b"
    assert legs[1].to_item_id == "c"
    assert legs[0].duration_seconds is not None
    assert legs[0].duration_seconds > 0


def test_gap_detection_flags_long_breaks() -> None:
    items = [
        Item(
            id="morning",
            title="Morning thing",
            time_window=TimeWindow(start=time(9, 0), end=time(11, 0)),
        ),
        Item(
            id="evening",
            title="Evening thing",
            time_window=TimeWindow(start=time(18, 0), end=time(20, 0)),
        ),
    ]
    day = Day(date=date(2026, 5, 12), items=items)
    gaps = compute_gaps_for_day(day)
    assert len(gaps) == 1
    assert gaps[0].severity == "info"
    assert "Free time" in gaps[0].message


def test_overlap_detection_flags_error() -> None:
    items = [
        Item(
            id="a",
            title="First",
            time_window=TimeWindow(start=time(9, 0), end=time(11, 0)),
        ),
        Item(
            id="b",
            title="Second",
            time_window=TimeWindow(start=time(10, 30), end=time(12, 0)),
        ),
    ]
    day = Day(date=date(2026, 5, 12), items=items)
    gaps = compute_gaps_for_day(day)
    assert len(gaps) == 1
    assert gaps[0].severity == "error"
    assert "overlap" in gaps[0].message.lower()
