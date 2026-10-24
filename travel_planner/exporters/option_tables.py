"""Option comparisons recorded on reservations, prepared for the PDF guidebook.

Before recommending a booking the planner records every priced alternative it
compared in ``reservation.metadata.options`` (one dict per option), an optional
column spec in ``metadata.option_columns`` and the pick in
``metadata.chosen_option_id``. This mirrors ``web/src/lib/options.ts`` so the
PDF shows the same table as the app: deduped rows, the pick first, and the
recorded (or per-kind default) columns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, cast

from travel_planner.exporters.locale import PdfLocale

ColumnKind = Literal["money", "minutes", "number", "bool", "text"]
KINDS: tuple[ColumnKind, ...] = ("money", "minutes", "number", "bool", "text")

# Rows of each comparison shown next to the booking; the appendix lists all.
PREVIEW_ROWS: int = 10
MISSING: str = "—"


@dataclass(frozen=True)
class OptionColumn:
    """One comparison column: option field, Chinese/English header and value kind."""

    key: str
    label: str
    label_en: str | None
    kind: ColumnKind


@dataclass(frozen=True)
class OptionTable:
    """A reservation's comparison: columns, rows (pick first), pick id and row count."""

    columns: tuple[OptionColumn, ...]
    rows: tuple[dict[str, Any], ...]
    chosen_id: str | None
    total: int


DEFAULT_COLUMNS: dict[str, tuple[OptionColumn, ...]] = {
    "lodging": (
        OptionColumn("name", "名称", "Name", "text"),
        OptionColumn("price_total", "总价", "Total", "money"),
        OptionColumn("per_night", "每晚", "Per night", "money"),
        OptionColumn("walk_min", "步行", "Walk", "minutes"),
        OptionColumn("rating", "评分", "Rating", "number"),
        OptionColumn("refundable", "可退", "Refundable", "bool"),
    ),
    "car": (
        OptionColumn("name", "车/门店", "Car / location", "text"),
        OptionColumn("scenario", "方案", "Plan", "text"),
        OptionColumn("price_total", "租金", "Rental", "money"),
        OptionColumn("total_trip_cost", "全程成本", "All-in", "money"),
    ),
    "flight": (
        OptionColumn("name", "航班", "Flight", "text"),
        OptionColumn("stops", "经停", "Stops", "number"),
        OptionColumn("duration_min", "时长", "Duration", "minutes"),
        OptionColumn("price_total", "价格", "Price", "money"),
        OptionColumn("carry_on", "登机箱", "Carry-on", "bool"),
    ),
}


def format_money(value: float) -> str:
    """Format dollars: whole amounts without cents, others with two decimals.

    Args:
        value (float): Amount in USD.

    Returns:
        str: ``$1,024`` or ``$120.80``.
    """
    return f"${value:,.0f}" if float(value).is_integer() else f"${value:,.2f}"


def _family(row: dict[str, Any]) -> str:
    """Pick the default-column family from an option's ``kind``.

    Args:
        row (dict[str, Any]): Option record.

    Returns:
        str: ``car``, ``flight`` or ``lodging``.
    """
    kind: str = str(row.get("kind") or "")
    return kind if kind in ("car", "flight") else "lodging"


def _columns(spec: Any, first_row: dict[str, Any]) -> tuple[OptionColumn, ...]:
    """Read a recorded column spec, or fall back to the family defaults.

    Args:
        spec (Any): ``metadata.option_columns`` as stored.
        first_row (dict[str, Any]): First option, used to pick the default family.

    Returns:
        tuple[OptionColumn, ...]: Columns to show.
    """
    if not isinstance(spec, list):
        return DEFAULT_COLUMNS[_family(first_row)]
    columns: list[OptionColumn] = []
    for raw in spec:
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("key"), str)
            or not isinstance(raw.get("label"), str)
        ):
            continue
        kind: ColumnKind = cast(ColumnKind, raw.get("kind")) if raw.get("kind") in KINDS else "text"
        label_en: str | None = raw["label_en"] if isinstance(raw.get("label_en"), str) else None
        columns.append(OptionColumn(raw["key"], raw["label"], label_en, kind))
    return tuple(columns)


def option_table(reservation: Any) -> OptionTable | None:
    """Read a reservation's recorded option comparison.

    Args:
        reservation (Any): Reservation with a ``metadata`` mapping.

    Returns:
        OptionTable | None: Columns and rows (dicts with a string or numeric ``id``,
            deduped by id, the chosen option first); None when nothing usable was recorded.
    """
    metadata: dict[str, Any] = reservation.metadata or {}
    raw: Any = metadata.get("options")
    if not isinstance(raw, list):
        return None
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        option_id: Any = entry.get("id")
        if isinstance(option_id, bool) or not isinstance(option_id, str | int | float):
            continue
        key: str = str(option_id)
        if key in seen:
            continue
        seen.add(key)
        rows.append({**entry, "id": key})
    if not rows:
        return None
    chosen: Any = metadata.get("chosen_option_id")
    chosen_id: str | None = (
        str(chosen) if isinstance(chosen, str | int) and not isinstance(chosen, bool) else None
    )
    ordered: list[dict[str, Any]] = [r for r in rows if r["id"] == chosen_id] + [
        r for r in rows if r["id"] != chosen_id
    ]
    return OptionTable(
        columns=_columns(metadata.get("option_columns"), rows[0]),
        rows=tuple(ordered),
        chosen_id=chosen_id,
        total=len(ordered),
    )


def format_option_cell(value: Any, kind: ColumnKind, locale: PdfLocale = "zh") -> str:
    """Format one cell for print.

    Args:
        value (Any): Raw option value.
        kind (ColumnKind): Column kind.
        locale: Requested print language.

    Returns:
        str: Display text (``—`` for missing values).
    """
    if value is None or value == "":
        return MISSING
    if kind == "bool":
        if locale == "en":
            return "Yes" if value is True else "No" if value is False else MISSING
        return "是" if value is True else "否" if value is False else MISSING
    number: float | None = (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
    )
    if kind == "money":
        return format_money(number) if number is not None else str(value)
    if kind == "minutes" and number is not None:
        minutes: int = round(number)
        hours, rest = divmod(minutes, 60)
        return f"{minutes}m" if hours == 0 else f"{hours}h {rest}m" if rest else f"{hours}h"
    if kind == "number" and number is not None:
        return f"{number:g}"
    return str(value)


def comparison_context(
    table: OptionTable, preview_rows: int = PREVIEW_ROWS, *, locale: PdfLocale = "zh"
) -> dict[str, Any]:
    """Shape a comparison for the HTML template.

    Args:
        table (OptionTable): Comparison to render.
        preview_rows (int, optional): Rows shown next to the booking. Defaults to PREVIEW_ROWS.
        locale: Language for headers, authored text and boolean values.

    Returns:
        dict[str, Any]: ``headers``, ``total``, ``preview`` and ``rows`` (each row: ``cells``,
            ``chosen``, ``url``, ``details``).
    """
    rows: list[dict[str, Any]] = [
        {
            "cells": [
                format_option_cell(
                    _localized_value(row, column.key, locale),
                    column.kind,
                    locale,
                )
                for column in table.columns
            ],
            "chosen": row["id"] == table.chosen_id,
            "url": row.get("url") if isinstance(row.get("url"), str) else None,
            "details": row.get("details") if isinstance(row.get("details"), str) else None,
        }
        for row in table.rows
    ]
    return {
        "headers": [
            column.label_en or column.label if locale == "en" else column.label
            for column in table.columns
        ],
        "numeric": [column.kind != "text" for column in table.columns],
        "total": table.total,
        "preview": rows[:preview_rows],
        "rows": rows,
    }


def _localized_value(row: dict[str, Any], key: str, locale: PdfLocale) -> Any:
    """Select a translated cell, falling back for null, empty or whitespace text.

    Args:
        row: Recorded option row.
        key: Column key.
        locale: Requested language.

    Returns:
        Authored cell value without dropping zero or false values.
    """
    translated = row.get(f"{key}_en") if locale == "en" else None
    if translated is None or isinstance(translated, str) and not translated.strip():
        return row.get(key)
    return translated
