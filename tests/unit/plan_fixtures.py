"""Throwaway plans/ trees for live-update, identity-gate and ``serve`` tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

# Variables that would make a request touch the network or change the gate.
ISOLATED_VARIABLES: tuple[str, ...] = (
    "GOOGLE_MAPS_API_KEY",
    "AMAP_JS_KEY",
    "AMAP_SERVICE_KEY",
    "BAIDU_MAPS_AK",
    "TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS",
    "TRAVEL_PLANNER_HOST",
    "TRAVEL_PLANNER_PORT",
)

_TRIP_YAML: str = """\
trip:
  id: fixture-trip
  title: Fixture trip
  start_date: '2026-10-10'
  end_date: '2026-10-10'
  primary_destination: Pittsburgh
  timezone_default: America/New_York
"""

_DAY_YAML: str = """\
date: '2026-10-10'
title: {title}
primary_timezone: America/New_York
items:
- id: museum
  title: Museum
  place_id: museum
"""


@dataclass(frozen=True)
class PlanWorkspace:
    """A temporary working directory holding ``plans/`` with snapshot ``alpha`` active."""

    root: Path
    plans: Path

    def snapshot(self, name: str) -> Path:
        """Return the directory of a named snapshot.

        Args:
            name (str): Snapshot name.

        Returns:
            Path: ``plans/snapshots/<name>`` (may not exist yet).
        """
        return self.plans / "snapshots" / name

    def activate(self, name: str) -> None:
        """Point ``plans/current.yaml`` at a snapshot.

        Args:
            name (str): Snapshot name to activate.
        """
        (self.plans / "current.yaml").write_text(f"snapshot: {name}\n", encoding="utf-8")


def write_plan(directory: Path, *, day_title: str = "Day one") -> Path:
    """Write a minimal, loadable plan (one day, one place, empty route cache).

    Args:
        directory (Path): Snapshot directory to create.
        day_title (str, optional): Title of the single day; vary it to create
            distinct content. Defaults to "Day one".

    Returns:
        Path: ``directory``.
    """
    (directory / "days").mkdir(parents=True)
    (directory / "places").mkdir()
    (directory / "trip.yaml").write_text(_TRIP_YAML, encoding="utf-8")
    (directory / "days" / "2026-10-10.yaml").write_text(
        _DAY_YAML.format(title=day_title), encoding="utf-8"
    )
    place: dict[str, object] = {"id": "museum", "name": "Museum", "lat": 40.44, "lng": -79.95}
    (directory / "places" / "museum.json").write_text(json.dumps(place), encoding="utf-8")
    (directory / "route_cache.json").write_text("{}", encoding="utf-8")
    return directory
