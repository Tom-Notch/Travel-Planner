"""The tracked ``trip.example.yaml`` seed stays a loadable snapshot."""

from __future__ import annotations

import shutil
from pathlib import Path

from travel_planner.models import Trip
from travel_planner.storage import load_trip

EXAMPLE: Path = Path(__file__).resolve().parents[2] / "trip.example.yaml"


def test_trip_example_loads_as_a_snapshot_seed(tmp_path: Path) -> None:
    """Copying the example into an empty snapshot yields a valid trip.

    Args:
        tmp_path (Path): Pytest temporary directory.
    """
    snapshot: Path = tmp_path / "plans" / "snapshots" / "sample"
    snapshot.mkdir(parents=True)
    shutil.copyfile(EXAMPLE, snapshot / "trip.yaml")
    trip: Trip = load_trip(snapshot)
    assert trip.metadata.id == "sample-weekend"
    assert [person.id for person in trip.people] == ["traveler-a", "traveler-b"]
    assert [base.place_ref for base in trip.bases] == ["central-hotel"]
    assert trip.budget.total_ceiling_usd == 2000
