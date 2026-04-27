"""Smoke tests for the data models."""

from __future__ import annotations

from datetime import date, time

from travel_planner.models import (
    Day,
    Item,
    ItemType,
    Place,
    TimeWindow,
    Trip,
    TripMetadata,
)


def test_trip_minimal_round_trip() -> None:
    trip = Trip(
        metadata=TripMetadata(
            id="t1",
            title="Test trip",
            start_date=date(2026, 5, 11),
            end_date=date(2026, 5, 13),
            primary_destination="Honolulu, HI",
        ),
    )
    assert trip.metadata.id == "t1"
    assert trip.day_for(date(2026, 5, 11)) is None  # no days yet


def test_day_with_items() -> None:
    item = Item(
        id="x1",
        type=ItemType.ACTIVITY,
        title="Snorkel",
        place_id="hanauma",
        time_window=TimeWindow(start=time(9, 0), end=time(13, 0)),
        cost_estimate_per_person=25,
    )
    day = Day(date=date(2026, 5, 13), items=[item])
    assert day.items[0].title == "Snorkel"
    assert day.items[0].time_window is not None
    assert day.items[0].time_window.start == time(9, 0)


def test_place_optional_coords() -> None:
    p = Place(id="x", name="Somewhere")
    assert p.lat is None
    assert p.lng is None
