"""Unit coverage for PDF guidebook export helpers."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from travel_planner.exporters.pdf import (
    _build_html_context,
    _build_map_specs,
    _google_maps_url,
    _street_view_click_url,
)
from travel_planner.models import Day, Item, ItemType, Place, TransitMode, Trip, TripMetadata


def _sample_trip() -> Trip:
    home = Place(id="home", name="Home Base", lat=21.28, lng=-157.83)
    poi = Place(
        id="poi",
        name="Museum",
        address="1 Museum Way",
        lat=21.31,
        lng=-157.86,
        google_place_id="abc123",
        notes="Important stop.",
    )
    day = Day(
        date=date(2026, 5, 12),
        title="Museum Day",
        items=[
            Item(id="breakfast", title="Breakfast", place_id="home"),
            Item(
                id="drive",
                type=ItemType.TRANSIT,
                title="Drive to museum",
                from_place_id="home",
                to_place_id="poi",
                mode=TransitMode.DRIVING,
                waypoints=[(21.28, -157.83), (21.31, -157.86)],
                duration_seconds=900,
            ),
            Item(id="museum", title="Museum visit", place_id="poi"),
        ],
    )
    return Trip(
        metadata=TripMetadata(
            id="sample-trip",
            title="Sample Trip",
            start_date=date(2026, 5, 12),
            end_date=date(2026, 5, 12),
            primary_destination="Honolulu",
        ),
        days=[day],
        places={home.id: home, poi.id: poi},
    )


def test_build_map_specs_includes_overview_and_day(tmp_path: Path) -> None:
    specs = _build_map_specs(_sample_trip(), tmp_path)

    assert [s.id for s in specs] == ["overview", "day-2026-05-12"]
    assert len(specs[0].markers) == 2
    assert len(specs[0].paths) == 1
    assert specs[1].output_path.endswith("day-2026-05-12.png")


def test_html_context_links_maps_and_poi_images() -> None:
    trip = _sample_trip()
    context = _build_html_context(
        trip,
        map_lookup={
            "overview": "assets/maps/overview.png",
            "day-2026-05-12": "assets/maps/day.png",
        },
        poi_images={"2026-05-12:poi": "assets/poi/poi.jpg"},
        maps_enabled=True,
        paper_size="A4",
    )

    assert context["overview_map"] == "assets/maps/overview.png"
    assert context["days"][0]["map_image"] == "assets/maps/day.png"
    assert context["days"][0]["entries"][1]["duration"] == "15 min"
    assert context["paper_size"] == "A4"
    assert context["days"][0]["poi_images"][0]["image"] == "assets/poi/poi.jpg"


def test_public_place_links_do_not_require_api_key() -> None:
    place = Place(id="poi", name="Museum", lat=21.31, lng=-157.86, google_place_id="abc123")

    assert "place_id%3Aabc123" in (_google_maps_url(place) or "")
    street_view = _street_view_click_url(place)
    assert street_view is not None
    assert "layer=c" in street_view
    assert "21.31%2C-157.86" in street_view
