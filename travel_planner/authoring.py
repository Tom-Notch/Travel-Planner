"""Tool-driven plan authoring.

The agent authors plans through these validated helpers instead of hand-editing
YAML. Every write goes through the Pydantic models, so malformed shapes (bad
item types, missing fields) can't enter, and ``place add`` geocodes for real so
coordinates — and therefore routes — are correct by construction.

Pairs with the CLI: ``plan new`` / ``place add`` / ``day add`` / ``item add``,
then ``route backfill`` + ``verify``.
"""

from __future__ import annotations

import json
from datetime import date as date_cls
from pathlib import Path
from typing import Any

import yaml

from travel_planner.config import SNAPSHOTS_DIR, Settings
from travel_planner.enrichers.geocode import geocode
from travel_planner.models import Day, Item, Place, TripMetadata
from travel_planner.storage import set_current_snapshot


class AuthoringError(RuntimeError):
    """Raised when an authoring step cannot be completed."""


def _snapshot_dir(slug: str) -> Path:
    return SNAPSHOTS_DIR / slug


def scaffold_plan(
    slug: str,
    *,
    title: str,
    destination: str,
    start_date: str,
    end_date: str,
    timezone: str = "Asia/Shanghai",
    currency: str = "CNY",
    make_active: bool = True,
) -> Path:
    """Create a fresh snapshot dir with a minimal, valid trip.yaml + empty dirs."""
    snap = _snapshot_dir(slug)
    if snap.exists():
        raise AuthoringError(f"plan {slug!r} already exists at {snap}")

    metadata = TripMetadata(
        id=slug,
        title=title,
        start_date=date_cls.fromisoformat(start_date),
        end_date=date_cls.fromisoformat(end_date),
        primary_destination=destination,
        timezone_default=timezone,
        currency=currency,
    )
    (snap / "days").mkdir(parents=True)
    (snap / "places").mkdir(parents=True)
    trip_yaml: dict[str, Any] = {
        "trip": metadata.model_dump(mode="json", exclude_none=True),
        "people": [],
        "bases": [],
        "budget": {"currency": currency, "buffer_pct": 0.15},
    }
    (snap / "trip.yaml").write_text(
        yaml.safe_dump(trip_yaml, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    if make_active:
        set_current_snapshot(SNAPSHOTS_DIR.parent, slug)
    return snap


def _trip_destination(snap: Path) -> str:
    try:
        data = yaml.safe_load((snap / "trip.yaml").read_text(encoding="utf-8")) or {}
        return str((data.get("trip") or {}).get("primary_destination") or "")
    except OSError:
        return ""


def add_place(
    snap: Path,
    place_id: str,
    *,
    name: str,
    query: str | None = None,
    name_en: str | None = None,
    settings: Settings | None = None,
) -> Place:
    """Geocode ``query`` (default: ``name``) and write a validated places/<id>.json."""
    if not snap.exists():
        raise AuthoringError(f"snapshot not found: {snap}")
    result = geocode(
        query or name,
        region_hint=_trip_destination(snap),
        settings=settings,
    )
    if result is None:
        raise AuthoringError(
            f"could not geocode {query or name!r} — check AMAP_SERVICE_KEY / "
            "GOOGLE_MAPS_API_KEY, or pass explicit coords."
        )
    place = Place(
        id=place_id,
        name=name,
        name_en=name_en,
        address=result.address,
        lat=result.lat,
        lng=result.lng,
    )
    path = snap / "places" / f"{place_id}.json"
    path.write_text(
        json.dumps(
            place.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return place


def add_day(
    snap: Path,
    day_date: str,
    *,
    title: str | None = None,
    base: str | None = None,
    timezone: str = "Asia/Shanghai",
) -> Path:
    """Create days/<date>.yaml with a validated, empty-item day."""
    day = Day(
        date=date_cls.fromisoformat(day_date),
        title=title,
        base=base,
        primary_timezone=timezone,
        items=[],
    )
    payload = day.model_dump(mode="json", exclude_none=True)
    payload.setdefault("items", [])
    path = snap / "days" / f"{day_date}.yaml"
    if path.exists():
        raise AuthoringError(f"day {day_date} already exists")
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def add_item(snap: Path, day_date: str, item: dict[str, Any]) -> Item:
    """Validate ``item`` against the Item model and append it to the day."""
    path = snap / "days" / f"{day_date}.yaml"
    if not path.exists():
        raise AuthoringError(f"day {day_date} not found — run `day add` first")
    # Skip the route-polyline check: transit items are authored before
    # `route backfill` fills their geometry. Load-time + `verify` still enforce.
    validated = Item.model_validate(item, context={"skip_route_check": True})
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = data.get("items") or []
    if any(existing.get("id") == validated.id for existing in items):
        raise AuthoringError(f"item id {validated.id!r} already exists on {day_date}")
    items.append(validated.model_dump(mode="json", exclude_none=True))
    data["items"] = items
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return validated
