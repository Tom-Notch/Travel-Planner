"""PDF guidebooks show each booking's recorded option comparison."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from travel_planner.exporters.option_tables import (
    PREVIEW_ROWS,
    comparison_context,
    format_option_cell,
    option_table,
)
from travel_planner.exporters.pdf import _build_html_context, _render_html
from travel_planner.models import Reservation, ReservationType, Trip, TripMetadata


@pytest.mark.parametrize("translated", [None, "", "  "])
def test_english_comparison_falls_back_for_empty_translations(translated: str | None) -> None:
    """Keep original option names when an authored English cell is empty.

    Args:
        translated: Missing or empty English option name.
    """
    table = option_table(
        reservation(
            {
                "options": [
                    {"id": "one", "name": "Original", "name_en": translated, "refundable": True}
                ]
            }
        )
    )
    assert table is not None
    context = comparison_context(table, locale="en")
    assert context["headers"][0] == "Name"
    assert context["rows"][0]["cells"][0] == "Original"
    assert context["rows"][0]["cells"][-1] == "Yes"


def reservation(
    metadata: dict[str, Any], kind: ReservationType = ReservationType.LODGING
) -> Reservation:
    """Build a reservation carrying the given metadata.

    Args:
        metadata (dict[str, Any]): Reservation metadata.
        kind (ReservationType, optional): Reservation type. Defaults to lodging.

    Returns:
        Reservation: The reservation.
    """
    return Reservation(id="r", type=kind, title="Hotel", metadata=metadata)


def lodging_options(count: int) -> list[dict[str, Any]]:
    """Build ``count`` distinct priced lodging options.

    Args:
        count (int): Number of options.

    Returns:
        list[dict[str, Any]]: Option records.
    """
    return [
        {
            "id": f"o{i}",
            "name": f"Option {i}",
            "kind": "hotel",
            "price_total": 100.0 + i,
            "walk_min": 5 + i,
            "refundable": i % 2 == 0,
            "url": f"https://example.com/{i}",
        }
        for i in range(count)
    ]


def test_option_table_is_none_without_recorded_options() -> None:
    """Reservations without usable options produce no table."""
    assert option_table(reservation({})) is None
    assert option_table(reservation({"options": []})) is None
    assert option_table(reservation({"options": [{"name": "no id"}, "junk"]})) is None


def test_option_table_dedupes_pins_the_choice_and_uses_default_columns() -> None:
    """The chosen option leads, duplicates drop, lodging columns are the default."""
    table = option_table(
        reservation(
            {
                "options": [*lodging_options(3), {"id": "o1", "name": "duplicate"}],
                "chosen_option_id": "o2",
            }
        )
    )
    assert table is not None
    assert [row["id"] for row in table.rows] == ["o2", "o0", "o1"]
    assert table.chosen_id == "o2"
    assert table.total == 3
    assert [c.key for c in table.columns][:3] == ["name", "price_total", "per_night"]


def test_option_table_uses_recorded_columns_and_flight_defaults() -> None:
    """A recorded column spec wins; unknown kinds fall back to text."""
    recorded = option_table(
        reservation(
            {
                "options": [{"id": 7, "name": "X", "score": 3}],
                "option_columns": [
                    {"key": "name", "label": "名称"},
                    {"key": "score", "label": "分", "kind": "weird"},
                ],
            }
        )
    )
    assert recorded is not None
    assert [(c.key, c.kind) for c in recorded.columns] == [("name", "text"), ("score", "text")]
    assert recorded.rows[0]["id"] == "7"
    flight = option_table(
        reservation(
            {"options": [{"id": "f", "kind": "flight", "name": "DL 1"}]}, ReservationType.FLIGHT
        )
    )
    assert flight is not None
    assert "carry_on" in [c.key for c in flight.columns]


def test_format_option_cell_formats_each_kind() -> None:
    """Money, minutes, booleans, numbers and gaps render compactly."""
    assert format_option_cell(1024.0, "money") == "$1,024"
    assert format_option_cell(120.8, "money") == "$120.80"
    assert format_option_cell(177, "minutes") == "2h 57m"
    assert format_option_cell(120, "minutes") == "2h"
    assert format_option_cell(13, "minutes") == "13m"
    assert format_option_cell(True, "bool") == "是"
    assert format_option_cell(False, "bool") == "否"
    assert format_option_cell(4.81, "number") == "4.81"
    assert format_option_cell(None, "text") == "—"
    assert format_option_cell("", "money") == "—"


def test_guidebook_shows_terms_preview_and_full_appendix() -> None:
    """Each booking lists its pick, terms and preview; the appendix lists every option."""
    count = PREVIEW_ROWS + 5
    trip = Trip(
        metadata=TripMetadata(
            id="t",
            title="T",
            start_date=date(2026, 10, 10),
            end_date=date(2026, 10, 10),
            primary_destination="Pittsburgh",
        ),
        reservations=[
            Reservation(
                id="hotel",
                type=ReservationType.LODGING,
                title="Hotel pick",
                metadata={
                    "options": lodging_options(count),
                    "chosen_option_id": f"o{count - 1}",
                    "terms": "Free cancellation until Oct 10.",
                    "priced_at": "10/10 00:00 EDT",
                },
            )
        ],
    )
    context = _build_html_context(
        trip, map_lookup={}, poi_images={}, maps_enabled=False, paper_size="A4"
    )
    entry = context["reservations"][0]["entries"][0]
    assert entry["terms"] == "Free cancellation until Oct 10."
    assert entry["priced_at"] == "10/10 00:00 EDT"
    assert entry["comparison"]["total"] == count
    assert len(entry["comparison"]["preview"]) == PREVIEW_ROWS
    assert entry["comparison"]["preview"][0]["chosen"] is True
    assert entry["comparison"]["preview"][0]["cells"][0] == f"Option {count - 1}"
    html = _render_html(context)
    assert 'font-family: "Helvetica Neue"' in html
    assert "Free cancellation until Oct 10." in html
    assert html.count("Option 14") == 2
    assert html.count("Option 3<") == 2
    assert "Option 11" in html.split('id="option-appendix"')[1]
    assert "Option 11" not in html.split('id="option-appendix"')[0]
