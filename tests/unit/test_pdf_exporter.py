"""Unit coverage for PDF guidebook export helpers."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from travel_planner.config import Settings
from travel_planner.exporters import pdf as pdf_module
from travel_planner.exporters.locale import PREVIEW_MESSAGES, PdfLocale, preview_message
from travel_planner.exporters.pdf import (
    _STATIC_MAX_MARKERS,
    _STATIC_MAX_PATHS,
    MapMarkerSpec,
    MapPathSpec,
    MapScreenshotSpec,
    _amap_static_url,
    _build_html_context,
    _build_map_specs,
    _google_maps_url,
    _render_html,
    _street_view_click_url,
)
from travel_planner.models import Day, Item, ItemType, Place, TransitMode, Trip, TripMetadata
from travel_planner.storage import load_trip, write_trip
from travel_planner.street_view import LocationPreviewResolver


@pytest.mark.parametrize("message", list(PREVIEW_MESSAGES))
def test_preview_messages_follow_export_language(message: str) -> None:
    """Prevent adapter-owned bilingual or English captions leaking into another locale.

    Args:
        message: Each fixed preview-adapter caption.
    """
    english = preview_message(message, "en")
    chinese = preview_message(message, "zh")
    assert english is not None
    assert chinese is not None
    assert all(not "\u4e00" <= char <= "\u9fff" for char in english)
    assert any("\u4e00" <= char <= "\u9fff" for char in chinese)


def test_preview_distance_preserves_measurement_when_localized() -> None:
    """Retain the observed distance, not a translated or invented approximation."""
    message = (
        "Street View unavailable at the exact spot; using the nearest available panorama 31 m away."
    )
    assert preview_message(message, "zh") == "该位置没有可用街景，改用距离 31 米的最近全景。"
    assert preview_message(message, "en") == message


def test_english_display_never_changes_provider_lookup_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use source identity for both image retrieval and directory preview resolution.

    Args:
        tmp_path: Isolated source and export directories.
        monkeypatch: Replace network/image rendering with observed boundary doubles.
    """
    calls: list[str] = []

    class Resolver(LocationPreviewResolver):
        """Observe source names without contacting a provider."""

        def resolve(self, place: Place) -> None:
            """Record the source place passed to preview resolution.

            Args:
                place: Location from the unlocalized source trip.

            Returns:
                None, because this test does not fetch imagery.
            """
            calls.append(place.name)

    def images(trip: Trip, *args: Any, **kwargs: Any) -> dict[str, str]:
        """Observe the image-fetch boundary without network access.

        Args:
            trip: Trip supplied for image acquisition.
            *args: Unused output and resolver arguments.
            **kwargs: Unused preview-count setting.

        Returns:
            Empty image mapping for the test renderer.
        """
        calls.extend(place.name for place in trip.places.values())
        return {}

    def render(spec: Path, *args: Any, **kwargs: Any) -> None:
        """Write a synthetic PDF instead of starting Chromium.

        Args:
            spec: Renderer specification.
            *args: Unused provider options.
            **kwargs: Unused renderer options.

        Returns:
            None.
        """
        output = Path(json.loads(spec.read_text())["pdfPath"])
        output.write_bytes(b"%PDF-1.7\n%%EOF")

    trip = _sample_trip()
    trip.places["home"].name = "原始地点"
    trip.places["home"].name_en = "English display name"
    source = tmp_path / "source"
    write_trip(trip, source)
    monkeypatch.setattr(pdf_module, "LocationPreviewResolver", Resolver)
    monkeypatch.setattr(pdf_module, "_fetch_poi_images", images)
    monkeypatch.setattr(pdf_module, "_run_pdf_renderer", render)
    result = pdf_module.export_pdf(
        source,
        settings=Settings(_env_file=None, GOOGLE_MAPS_API_KEY="synthetic"),
        locale="en",
        export_root=tmp_path / "output",
        cache_root=tmp_path / "cache",
    )
    assert "原始地点" in calls
    assert "English display name" not in calls
    assert "English display name" in result.html_path.read_text()


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_guidebook_uses_authored_language_without_modifying_source(
    tmp_path: Path, locale: PdfLocale
) -> None:
    """Select translated titles, notes, places and labels, including storage roundtrip.

    Args:
        tmp_path: Disposable snapshot directory.
        locale: Language under test.
    """
    trip = _sample_trip()
    trip.metadata.title = "中文行程"
    trip.metadata.title_en = "English trip"
    trip.notes = "中文说明"
    trip.notes_en = "English overview"
    trip.days[0].title = "中文日期"
    trip.days[0].title_en = "English day"
    trip.days[0].notes = "中文日期说明"
    trip.days[0].notes_en = "English day notes"
    item = trip.days[0].items[0]
    item.title = "中文活动"
    item.title_en = "English activity"
    item.notes = "中文活动说明"
    item.notes_en = "English activity notes"
    place = trip.places["home"]
    place.name = "中文地点"
    place.name_en = "English place"
    place.notes = "中文地点说明"
    place.notes_en = "English place notes"
    write_trip(trip, tmp_path)
    loaded = load_trip(tmp_path)
    assert loaded.notes_en == "English overview"
    assert loaded.places["home"].notes_en == "English place notes"
    context = _build_html_context(
        loaded,
        map_lookup={},
        poi_images={},
        maps_enabled=False,
        paper_size="A4",
        locale=locale,
    )
    html = _render_html(context)
    if locale == "en":
        assert '<html lang="en">' in html
        assert all(
            text in html
            for text in (
                "English trip",
                "English overview",
                "English day",
                "English activity notes",
                "English place notes",
                "Route Overview",
            )
        )
        assert "中文" not in html
    else:
        assert '<html lang="zh-CN">' in html
        assert all(text in html for text in ("中文行程", "中文说明", "中文活动说明", "路线总览"))
        assert "English activity" not in html
    assert loaded.metadata.title == "中文行程"
    assert loaded.days[0].items[0].notes == "中文活动说明"
    assert all(s.locale == locale for s in _build_map_specs(loaded, tmp_path, locale=locale))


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
    assert specs[1].output_path.endswith("day-2026-05-12.jpg")
    static = _build_map_specs(_sample_trip(), tmp_path, suffix=".png")
    assert [Path(s.output_path).name for s in static] == ["overview.png", "day-2026-05-12.png"]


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
    assert "Heiti SC" in context["font_stack"]
    assert context["days"][0]["poi_images"][0]["image"] == "assets/poi/poi.jpg"


def _many_markers(count: int) -> list[MapMarkerSpec]:
    return [
        MapMarkerSpec(
            lat=25.0 + i * 0.01,
            lng=100.0 + i * 0.01,
            label=str(i),
            color="#2563eb",
            title=f"stop {i}",
        )
        for i in range(count)
    ]


def _many_paths(count: int) -> list[MapPathSpec]:
    return [
        MapPathSpec(
            color="#dc2626",
            points=[{"lat": 25.0 + i, "lng": 100.0 + i}, {"lat": 26.0 + i, "lng": 101.0 + i}],
        )
        for i in range(count)
    ]


def test_amap_static_url_caps_markers_and_coalesces_paths() -> None:
    # Amap's static-map endpoint rejects requests with too many elements, so an
    # overview with many stops/legs must be thinned and merged into one request.
    spec = MapScreenshotSpec(
        id="overview",
        title="Overview",
        output_path="overview.png",
        markers=_many_markers(40),
        paths=_many_paths(9),
    )

    url = _amap_static_url(spec, key="TESTKEY")
    assert url is not None
    # Markers are thinned to the safe cap (one block per marker, joined by "|").
    assert url.count("mid,") <= _STATIC_MAX_MARKERS
    # Nine legs collapse into a single continuous route line (no "|" in paths).
    assert "key=TESTKEY" in url
    paths_segment = url.split("paths=", 1)[1]
    assert paths_segment.count("|") == 0


def test_amap_static_url_keeps_separate_paths_under_cap() -> None:
    spec = MapScreenshotSpec(
        id="day",
        title="Day",
        output_path="day.png",
        markers=_many_markers(3),
        paths=_many_paths(_STATIC_MAX_PATHS),
    )

    url = _amap_static_url(spec, key="TESTKEY")
    assert url is not None
    # At or below the cap, each leg keeps its own colour block.
    paths_segment = url.split("paths=", 1)[1]
    assert paths_segment.count("|") == _STATIC_MAX_PATHS - 1


def test_amap_static_url_empty_when_no_geometry() -> None:
    spec = MapScreenshotSpec(id="empty", title="", output_path="e.png", markers=[], paths=[])
    assert _amap_static_url(spec, key="TESTKEY") is None


def test_public_place_links_do_not_require_api_key() -> None:
    place = Place(id="poi", name="Museum", lat=21.31, lng=-157.86, google_place_id="abc123")

    assert "place_id%3Aabc123" in (_google_maps_url(place) or "")
    street_view = _street_view_click_url(place)
    assert street_view is not None
    assert "layer=c" in street_view
    assert "21.31%2C-157.86" in street_view


def test_local_route_diagram_without_basemap(tmp_path: Path) -> None:
    """A plan with track geometry can render a map without a provider key."""
    from travel_planner.exporters.pdf import MapPathSpec, MapScreenshotSpec, _route_diagram

    destination = tmp_path / "route.svg"
    spec = MapScreenshotSpec(
        id="day",
        title="Route",
        output_path=str(destination),
        markers=[],
        paths=[
            MapPathSpec(
                color="#2563eb",
                points=[
                    {"lat": 23.5, "lng": 120.7},
                    {"lat": 23.6, "lng": 120.8},
                ],
            )
        ],
    )
    assert _route_diagram(spec, destination)
    svg = destination.read_text()
    assert "<polyline" in svg
    assert "no basemap" in svg
