"""Lodging anchors: every night has lodging; every day starts and ends there."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import polyline
import pytest

from travel_planner.config import Settings
from travel_planner.mcp_workflow import (
    AnchorResult,
    CachedRoute,
    DraftStore,
    DraftTrip,
    PlanView,
    WorkflowError,
    anchor_days_to_lodging,
    day_endpoints,
    lodging_by_night,
    validate_draft,
)
from travel_planner.models import TransitMode, TripMetadata
from travel_planner.pipeline import PlanPipeline, Provider, RefreshResult


def trip_metadata() -> TripMetadata:
    """Build metadata for a three-day, two-night fixture trip.

    Returns:
        TripMetadata: Trip ``anchored`` from 2026-10-10 to 2026-10-12.
    """
    return TripMetadata(
        id="anchored",
        title="Anchored trip",
        start_date=date(2026, 10, 10),
        end_date=date(2026, 10, 12),
        primary_destination="Pittsburgh",
        timezone_default="America/New_York",
    )


def payload() -> dict[str, Any]:
    """Build a draft whose middle day neither starts nor ends at its lodging.

    ``hotel-a`` (night 10/10) is ~0.6 km from the museum; ``hotel-b`` (night
    10/11) is ~3 km from the park.

    Returns:
        dict[str, Any]: JSON-shaped draft document.
    """
    return {
        "metadata": trip_metadata().model_dump(mode="json"),
        "places": {
            "hotel-a": {
                "id": "hotel-a",
                "name": "旅馆A",
                "name_en": "Hotel A",
                "lat": 40.440,
                "lng": -79.950,
            },
            "museum": {"id": "museum", "name": "Museum", "lat": 40.445, "lng": -79.947},
            "park": {"id": "park", "name": "Park", "lat": 40.470, "lng": -79.930},
            "hotel-b": {"id": "hotel-b", "name": "旅馆B", "lat": 40.445, "lng": -79.947},
        },
        "bases": [
            {"name": "A", "nights": ["2026-10-10"], "place_ref": "hotel-a"},
            {"name": "B", "nights": ["2026-10-11"], "place_ref": "hotel-b"},
        ],
        "days": [
            {
                "date": "2026-10-10",
                "primary_timezone": "America/New_York",
                "items": [
                    {"id": "arrive", "title": "Museum", "place_id": "museum"},
                    {"id": "sleep-a", "title": "Hotel A", "place_id": "hotel-a"},
                ],
            },
            {
                "date": "2026-10-11",
                "primary_timezone": "America/New_York",
                "items": [
                    {"id": "visit", "title": "Museum again", "place_id": "museum"},
                    {"id": "picnic", "title": "Park", "place_id": "park"},
                ],
            },
            {
                "date": "2026-10-12",
                "primary_timezone": "America/New_York",
                "items": [{"id": "checkout", "title": "Hotel B", "place_id": "hotel-b"}],
            },
        ],
    }


def anchor_issues(draft: DraftTrip) -> list[str]:
    """Return only the lodging-related readiness issues of a draft.

    Args:
        draft (DraftTrip): Draft to validate.

    Returns:
        list[str]: Issues mentioning lodging or a day's start/end.
    """
    return [
        issue
        for issue in validate_draft(draft).readiness_issues
        if issue.startswith("night ") or (issue.startswith("day ") and "lodging" in issue)
    ]


def straight_route(
    provider: Provider,
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: TransitMode,
    settings: Settings,
) -> CachedRoute:
    """Return provider-double geometry between the requested endpoints.

    Args:
        provider (Provider): Selected provider.
        origin (tuple[float, float]): Origin ``(lat, lng)``.
        destination (tuple[float, float]): Destination ``(lat, lng)``.
        mode (TransitMode): Requested mode.
        settings (Settings): Provider settings (unused).

    Returns:
        CachedRoute: Two-point polyline.
    """
    return CachedRoute(
        polyline=polyline.encode([origin, destination]), distance_meters=900, duration_seconds=600
    )


def test_lodging_by_night_maps_nights_and_flags_conflicts() -> None:
    """Nights map to lodging; double-booked nights and unplaced bases are flagged."""
    trip: DraftTrip = DraftTrip.model_validate(payload())
    lodging: dict[date, str]
    issues: list[str]
    readiness: list[str]
    lodging, issues, readiness = lodging_by_night(trip)
    assert lodging == {date(2026, 10, 10): "hotel-a", date(2026, 10, 11): "hotel-b"}
    assert issues == []
    assert readiness == []

    doubled: dict[str, Any] = payload()
    doubled["bases"].append({"name": "C", "nights": ["2026-10-10"], "place_ref": "park"})
    doubled["bases"].append({"name": "Tent", "nights": ["2026-10-11"]})
    _, issues, readiness = lodging_by_night(DraftTrip.model_validate(doubled))
    assert issues == [
        "night 2026-10-10: assigned to more than one base",
        "night 2026-10-11: assigned to more than one base",
    ]
    assert readiness == []
    assert not validate_draft(DraftTrip.model_validate(doubled)).structure_valid


def test_validation_reports_unanchored_days_and_missing_nights() -> None:
    """A day must start at last night's lodging and end at tonight's."""
    draft: DraftTrip = DraftTrip.model_validate(payload())
    assert anchor_issues(draft) == [
        "day 2026-10-11: starts at 'museum', not last night's lodging 'hotel-a'",
        "day 2026-10-11: ends at 'park', not tonight's lodging 'hotel-b'",
    ]
    assert not validate_draft(draft).render_ready

    unplaced: dict[str, Any] = payload()
    unplaced["bases"] = [unplaced["bases"][0], {"name": "Unknown", "nights": ["2026-10-11"]}]
    assert "night 2026-10-11: base 'Unknown' has no lodging place_ref" in anchor_issues(
        DraftTrip.model_validate(unplaced)
    )
    missing: dict[str, Any] = payload()
    missing["bases"] = missing["bases"][:1]
    assert "night 2026-10-11: no lodging (add a base with place_ref)" in anchor_issues(
        DraftTrip.model_validate(missing)
    )


def test_first_and_last_day_are_free_and_endpoints_follow_legs() -> None:
    """The trip's own start and end are not lodging; leg endpoints count."""
    trip: DraftTrip = DraftTrip.model_validate(payload())
    assert day_endpoints(trip.days[0]) == ("museum", "hotel-a")
    anchored: DraftTrip = anchor_days_to_lodging(trip)[0]
    assert day_endpoints(anchored.days[1]) == ("hotel-a", "hotel-b")
    assert anchored.days[0].items == trip.days[0].items
    assert anchored.days[2].items == trip.days[2].items


def test_anchoring_inserts_walk_and_ride_legs_once() -> None:
    """Short legs walk, long ones use the chosen mode, and a rerun adds nothing."""
    draft: DraftTrip = DraftTrip.model_validate(payload())
    anchored: DraftTrip
    inserted: list[str]
    anchored, inserted = anchor_days_to_lodging(draft, TransitMode.TAXI)
    assert inserted == ["lodging-depart-20261011", "lodging-return-20261011"]
    middle = anchored.days[1].items
    assert (middle[0].from_place_id, middle[0].to_place_id) == ("hotel-a", "museum")
    assert middle[0].mode == TransitMode.WALKING
    assert middle[0].title == "从旅馆A出发"
    assert middle[0].title_en == "Leave Hotel A"
    assert (middle[-1].from_place_id, middle[-1].to_place_id) == ("park", "hotel-b")
    assert middle[-1].mode == TransitMode.TAXI
    assert middle[-1].title_en == "Back to 旅馆B"
    assert anchor_issues(anchored) == []
    assert anchor_days_to_lodging(anchored)[1] == []
    assert draft.days[1].items[0].id == "visit"


def test_day_without_located_items_moving_lodging_gets_a_move_leg() -> None:
    """A lodging change with no legs is flagged and fixed with one move leg."""
    moving: dict[str, Any] = payload()
    moving["days"][1]["items"] = [{"id": "rest", "title": "Rest"}]
    draft: DraftTrip = DraftTrip.model_validate(moving)
    assert anchor_issues(draft) == [
        "day 2026-10-11: moves lodging from 'hotel-a' to 'hotel-b' without any leg"
    ]
    anchored: DraftTrip
    inserted: list[str]
    anchored, inserted = anchor_days_to_lodging(draft)
    assert inserted == ["lodging-move-20261011"]
    assert anchor_issues(anchored) == []


def test_store_anchoring_is_revision_checked_and_routes_complete_it(tmp_path: Path) -> None:
    """Anchoring writes a new revision; routes_refresh then makes it render-ready.

    Args:
        tmp_path (Path): Pytest temporary workspace.
    """
    store: DraftStore = DraftStore(tmp_path)
    created: PlanView = store.create(trip_metadata())
    stored: PlanView = store.replace(
        "anchored", created.revision, DraftTrip.model_validate(payload())
    )
    with pytest.raises(WorkflowError, match="revision_conflict"):
        store.anchor_lodging("anchored", created.revision)
    with pytest.raises(WorkflowError, match="invalid_policy"):
        store.anchor_lodging("anchored", stored.revision, walk_max_meters=-1)

    result: AnchorResult = store.anchor_lodging("anchored", stored.revision)
    assert result.inserted == ["lodging-depart-20261011", "lodging-return-20261011"]
    assert result.plan.revision != stored.revision
    again: AnchorResult = store.anchor_lodging("anchored", result.plan.revision)
    assert again.inserted == []
    assert again.plan.revision == result.plan.revision

    pipeline: PlanPipeline = PlanPipeline(
        tmp_path, allow_network=True, route_fetcher=straight_route
    )
    (tmp_path / ".env").write_text("GOOGLE_MAPS_API_KEY=fixture\n", encoding="utf-8")
    refreshed: RefreshResult = pipeline.routes_refresh("anchored", result.plan.revision, "google")
    assert refreshed.validation.render_ready, refreshed.validation.readiness_issues
