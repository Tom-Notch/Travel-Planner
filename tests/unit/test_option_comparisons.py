"""Bookings must be decided on enough compared, priced options when the trip asks."""

from __future__ import annotations

from datetime import date
from typing import Any

from travel_planner.mcp_workflow import (
    DraftTrip,
    booking_option_issues,
    priced_option_count,
    validate_draft,
)
from travel_planner.models import Reservation, ReservationType


def options(count: int, *, priced: bool = True) -> list[dict[str, Any]]:
    """Build ``count`` distinct option records.

    Args:
        count (int): Number of options.
        priced (bool, optional): Whether each carries a numeric price. Defaults to True.

    Returns:
        list[dict[str, Any]]: Option dictionaries.
    """
    return [
        {"id": f"o{i}", "name": f"Option {i}", "price_total": 100.0 + i if priced else None}
        for i in range(count)
    ]


def trip(minimum: Any, reservations: list[dict[str, Any]]) -> DraftTrip:
    """Build a one-day draft with the given preference and reservations.

    Args:
        minimum (Any): Value for ``preferences.min_options_per_booking`` (None omits it).
        reservations (list[dict[str, Any]]): Reservation payloads.

    Returns:
        DraftTrip: Validated draft.
    """
    preferences: dict[str, Any] = {} if minimum is None else {"min_options_per_booking": minimum}
    return DraftTrip.model_validate(
        {
            "metadata": {
                "id": "t",
                "title": "T",
                "start_date": date(2026, 10, 10).isoformat(),
                "end_date": date(2026, 10, 10).isoformat(),
                "primary_destination": "Pittsburgh",
                "timezone_default": "America/New_York",
            },
            "preferences": preferences,
            "reservations": reservations,
        }
    )


def test_priced_option_count_dedupes_and_skips_unpriced() -> None:
    """Only distinct ids with a finite numeric price count."""
    reservation: Reservation = Reservation(
        id="r",
        type=ReservationType.LODGING,
        title="Hotel",
        metadata={
            "options": [
                *options(3),
                {"id": "o0", "price_total": 1.0},
                {"id": "x", "price_total": True},
                {"id": "y", "price_total": "120"},
                {"price_total": 5.0},
                "not a dict",
            ]
        },
    )
    assert priced_option_count(reservation) == 3


def test_rule_is_off_without_the_preference() -> None:
    """Without min_options_per_booking nothing is required."""
    draft: DraftTrip = trip(None, [{"id": "r", "type": "lodging", "title": "Hotel"}])
    assert booking_option_issues(draft) == []
    assert trip(0, [{"id": "r", "type": "lodging", "title": "Hotel"}]) is not None
    assert booking_option_issues(trip(0, [{"id": "r", "type": "lodging", "title": "H"}])) == []


def test_unbooked_reservations_need_enough_priced_options() -> None:
    """Short comparisons block readiness; booked reservations are exempt."""
    draft: DraftTrip = trip(
        50,
        [
            {
                "id": "short",
                "type": "lodging",
                "title": "Hotel",
                "metadata": {"options": options(12)},
            },
            {
                "id": "unpriced",
                "type": "rental_car",
                "title": "Car",
                "metadata": {"options": options(60, priced=False)},
            },
            {
                "id": "enough",
                "type": "flight",
                "title": "Flight",
                "metadata": {"options": options(50)},
            },
            {"id": "booked", "type": "flight", "title": "Booked", "confirmation_code": "ABC123"},
            {
                "id": "marked",
                "type": "activity",
                "title": "Museum",
                "metadata": {"booking_state": "booked"},
            },
        ],
    )
    assert booking_option_issues(draft) == [
        "reservation short: compared 12 priced options; need at least 50 before recommending",
        "reservation unpriced: compared 0 priced options; need at least 50 before recommending",
    ]
    free: DraftTrip = trip(50, [{"id": "museum", "type": "activity", "title": "Museum"}])
    assert booking_option_issues(free) == []
    custom: DraftTrip = trip(
        50, [{"id": "museum", "type": "activity", "title": "Museum"}]
    ).model_copy(
        update={"preferences": {"min_options_per_booking": 2, "min_options_types": ["activity"]}}
    )
    assert booking_option_issues(custom) == [
        "reservation museum: compared 0 priced options; need at least 2 before recommending"
    ]
    report = validate_draft(draft)
    assert not report.render_ready
    assert report.structure_valid
