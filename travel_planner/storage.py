"""Read/write the on-disk Trip representation.

On-disk shape::

    plans/snapshots/<name>/
        trip.yaml                 # TripMetadata + people + bases + budget + preferences
        days/
            2026-05-11.yaml        # one Day per file
            ...
        reservations/
            flights.yaml           # list of Reservation
            lodging.yaml
            activities.yaml
        places/
            <place-id>.json        # cached Place metadata

Days can also be written as Markdown with YAML front-matter for human edits;
storage detects the suffix and parses appropriately. YAML stays the canonical
write format.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date as date_t
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from travel_planner.models import (
    Base,
    Budget,
    Day,
    Item,
    Person,
    Place,
    Reservation,
    Trip,
    TripMetadata,
)


def _load_yaml(p: Path) -> Any:
    return yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None


def _atomic_write_text(p: Path, text: str) -> None:
    """Write UTF-8 text via a same-directory temporary file renamed into place.

    Concurrent readers (the server, the live-update watcher) therefore see either
    the old or the new file, never a truncated one.

    Args:
        p (Path): Destination file; parent directories are created.
        text (str): Complete file content.
    """
    p.parent.mkdir(parents=True, exist_ok=True)
    descriptor: int
    temporary_name: str
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    temporary: Path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(text)
        os.replace(temporary, p)
    finally:
        temporary.unlink(missing_ok=True)


def _dump_yaml(p: Path, data: Any) -> None:
    _atomic_write_text(
        p, yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    )


def _load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _dump_json(p: Path, data: Any) -> None:
    _atomic_write_text(p, json.dumps(data, indent=2, default=str))


def load_trip(snapshot_dir: Path, *, draft: bool = False) -> Trip:
    """Materialise a Trip; ``draft`` permits not-yet-routed authoring items.

    Draft reads are offline and never backfill missing routes. The existing
    default remains strict for rendering callers.
    """
    if not snapshot_dir.exists():
        raise FileNotFoundError(f"snapshot dir not found: {snapshot_dir}")

    trip_yaml = _load_yaml(snapshot_dir / "trip.yaml") or {}
    metadata = TripMetadata(**trip_yaml.get("trip", {}))
    people = [Person(**p) for p in trip_yaml.get("people", [])]
    bases = [Base(**b) for b in trip_yaml.get("bases", [])]
    budget = Budget(**trip_yaml.get("budget", {}))
    preferences = trip_yaml.get("preferences", {})
    notes = trip_yaml.get("notes", "")

    days_dir = snapshot_dir / "days"
    days: list[Day] = []
    if days_dir.exists():
        for day_path in sorted(days_dir.glob("*.yaml")):
            payload = _load_yaml(day_path) or {}
            days.append(_day_from_payload(payload, draft=draft))

    reservations_dir = snapshot_dir / "reservations"
    reservations: list[Reservation] = []
    if reservations_dir.exists():
        for rfile in sorted(reservations_dir.glob("*.yaml")):
            payload = _load_yaml(rfile) or []
            for entry in payload:
                reservations.append(Reservation(**entry))

    # Files are grouped by reservation type; preserve the planner's cross-type order.
    order: dict[str, int] = {key: i for i, key in enumerate(trip_yaml.get("reservation_order", []))}
    if order:
        reservations.sort(key=lambda r: order.get(r.id, len(order)))
    places_dir = snapshot_dir / "places"
    places: dict[str, Place] = {}
    if places_dir.exists():
        for pf in sorted(places_dir.glob("*.json")):
            payload = _load_json(pf) or {}
            place = Place(**payload)
            if place.id in places:
                raise ValueError(f"duplicate place id {place.id!r} in snapshot")
            places[place.id] = place

    return Trip.model_validate(
        {
            "metadata": metadata,
            "people": people,
            "bases": bases,
            "days": days,
            "reservations": reservations,
            "places": places,
            "budget": budget,
            "preferences": preferences,
            "notes": notes,
            "notes_en": trip_yaml.get("notes_en"),
            "execution": trip_yaml.get("execution"),
        },
        context={"skip_route_check": draft},
    )


def _normalize_time_field(val: Any) -> Any:
    """Coerce sexagesimal-int times back to ``HH:MM:SS`` strings.

    Unquoted YAML scalars like ``10:00:00`` (hour ≥ 10) are parsed by PyYAML
    as base-60 integers (e.g. 36000 instead of "10:00:00"). Pydantic's
    ``time`` validator then attaches a ``tzinfo=UTC`` to the resulting
    ``datetime.time``, which downstream code can't compare against the naive
    times produced by quoted strings — raising TypeError → HTTP 500.
    Normalize at the storage boundary so the model layer always sees strings.
    """
    if isinstance(val, int):
        h, rem = divmod(val, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    return val


def _normalize_item_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``item`` with any int time_window fields stringified."""
    tw = item.get("time_window")
    if not isinstance(tw, dict):
        return item
    needs_fix = isinstance(tw.get("start"), int) or isinstance(tw.get("end"), int)
    if not needs_fix:
        return item
    new_tw = {**tw}
    if "start" in new_tw:
        new_tw["start"] = _normalize_time_field(new_tw["start"])
    if "end" in new_tw:
        new_tw["end"] = _normalize_time_field(new_tw["end"])
    return {**item, "time_window": new_tw}


def _day_from_payload(payload: dict[str, Any], *, draft: bool = False) -> Day:
    items: list[Item] = [
        Item.model_validate(_normalize_item_payload(i), context={"skip_route_check": draft})
        for i in payload.get("items", [])
    ]
    return Day.model_validate(
        {
            "date": payload["date"],
            "title": payload.get("title"),
            "title_en": payload.get("title_en"),
            "base": payload.get("base"),
            "base_en": payload.get("base_en"),
            "primary_timezone": payload.get(
                "primary_timezone", payload.get("timezone", "Pacific/Honolulu")
            ),
            "pacing": payload.get("pacing"),
            "completed_through": payload.get("completed_through"),
            "observed_at": payload.get("observed_at"),
            "forecasts": payload.get("forecasts", []),
            "changes": payload.get("changes", []),
            "changes_en": payload.get("changes_en", []),
            "items": items,
            "notes": payload.get("notes", ""),
            "notes_en": payload.get("notes_en"),
        },
        context={"skip_route_check": draft},
    )


def write_trip(trip: Trip, snapshot_dir: Path) -> None:
    """Write a Trip aggregate back to disk in the canonical layout."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    trip_yaml: dict[str, Any] = {
        "trip": trip.metadata.model_dump(mode="json"),
        "people": [p.model_dump(mode="json", exclude_none=True) for p in trip.people],
        "bases": [b.model_dump(mode="json", exclude_none=True) for b in trip.bases],
        "budget": trip.budget.model_dump(mode="json", exclude_none=True),
    }
    if trip.reservations:
        trip_yaml["reservation_order"] = [r.id for r in trip.reservations]
    if trip.preferences:
        trip_yaml["preferences"] = trip.preferences
    if trip.notes:
        trip_yaml["notes"] = trip.notes
    if trip.notes_en:
        trip_yaml["notes_en"] = trip.notes_en
    if trip.execution is not None:
        trip_yaml["execution"] = trip.execution.model_dump(mode="json")
    _dump_yaml(snapshot_dir / "trip.yaml", trip_yaml)

    for day in trip.days:
        payload: dict[str, Any] = {
            "date": day.date.isoformat(),
            "title": day.title,
            "base": day.base,
            "primary_timezone": day.primary_timezone,
            "items": [i.model_dump(mode="json", exclude_none=True) for i in day.items],
            "notes": day.notes,
        }
        # Preserve English display fields when present (bilingual content).
        for _src, _key in (
            (day.title_en, "title_en"),
            (day.base_en, "base_en"),
            (day.notes_en, "notes_en"),
        ):
            if _src:
                payload[_key] = _src
        if day.completed_through and day.observed_at:
            payload["completed_through"] = day.completed_through
            payload["observed_at"] = day.observed_at.isoformat()
        if day.forecasts:
            payload["forecasts"] = [f.model_dump(mode="json") for f in day.forecasts]
        if day.changes:
            payload["changes"] = day.changes
        if day.changes_en:
            payload["changes_en"] = day.changes_en
        if day.pacing is not None:
            payload["pacing"] = day.pacing.value
        _dump_yaml(snapshot_dir / "days" / f"{day.date.isoformat()}.yaml", payload)

    by_type: dict[str, list[Reservation]] = {}
    for res in trip.reservations:
        by_type.setdefault(res.type.value, []).append(res)
    for kind, items in by_type.items():
        _dump_yaml(
            snapshot_dir / "reservations" / f"{kind}s.yaml",
            [i.model_dump(mode="json", exclude_none=True) for i in items],
        )

    for pid, place in trip.places.items():
        _dump_json(
            snapshot_dir / "places" / f"{pid}.json",
            place.model_dump(exclude_none=True, mode="json"),
        )


def list_snapshots(plans_root: Path) -> list[str]:
    snaps = plans_root / "snapshots"
    if not snaps.exists():
        return []
    return sorted([p.name for p in snaps.iterdir() if p.is_dir()])


def set_current_snapshot(plans_root: Path, name: str) -> None:
    target = plans_root / "snapshots" / name
    if not target.exists():
        raise FileNotFoundError(f"snapshot {name} not found at {target}")
    current_file = plans_root / "current.yaml"
    current_file.parent.mkdir(parents=True, exist_ok=True)
    _dump_yaml(
        current_file,
        {"snapshot": name, "switched_at": datetime.now().isoformat(timespec="seconds")},
    )


def current_snapshot_name(plans_root: Path) -> str | None:
    cf = plans_root / "current.yaml"
    if not cf.exists():
        return None
    data = _load_yaml(cf) or {}
    return data.get("snapshot")


__all__ = [
    "load_trip",
    "write_trip",
    "list_snapshots",
    "set_current_snapshot",
    "current_snapshot_name",
]


# Re-export for type-only consumers
date = date_t
