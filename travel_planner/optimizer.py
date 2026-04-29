"""Holistic CP-SAT-based trip planner — Tourist Trip Design Problem variant.

Reads ``planner.yaml`` (candidate POI bank + constraints + locks) plus
``places/*.json`` for coordinates, then produces a multi-day itinerary in
``days/*.yaml`` format.

Pipeline
--------
1.  **CP-SAT day-assignment** — pick which candidate goes on which day,
    subject to weekday availability, energy budget, and a coarse time
    budget. Locked anchors are pinned. Restaurants are excluded from this
    stage (they are slot-filled in stage 3).
2.  **Per-day TSP-TW (brute force)** — for each day's chosen candidates,
    try every permutation rooted at the BnB to find the sequence that
    respects open-hour windows, locked start times, and minimizes total
    drive time + idle.
3.  **Restaurant slot-fill** — find lunch/dinner gaps in each day and
    insert the highest-scoring open restaurant near the route. Each
    restaurant is used at most once across the whole trip.
4.  **Emit** — write ``days/<date>.yaml`` matching the existing snapshot
    format, with explicit BnB-return drives between activities.

AUTO-CALIBRATION
----------------
Trip-specific hyperparameters are derived from the candidate set's own
statistics (median pairwise drive, median BnB drive, median activity
duration) by ``auto_calibrate()``. Fields left at 0 (the unset sentinel)
in ``planner.yaml`` are auto-filled per trip; explicit values pass through
as overrides. Switching cities / trip lengths / user profiles no longer
needs per-trip tuning of:

  * ``drive_buffer_minutes``     — half the median pairwise drive
  * ``max_items_per_day``        — window ÷ (median duration + buffer)
  * ``max_drive_minutes_per_day``— items × 2 × median BnB drive
  * ``pair_drive_weight``        — 100 ÷ median pairwise drive (one
                                    median-pair penalty equals one anchor pt)

Still user-judgment (kept as explicit yaml fields):
  * ``max_energy_per_day``, ``max_high_energy_per_day``,
    ``high_energy_threshold``  — human stamina cap, not data-derivable.
  * ``max_zones_per_day``       — depends on geography topology + zone graph.
  * ``day_fill_bonus``          — soft preference for spread vs concentrate.

REMAINING DEBT
--------------
* Replace hard caps with soft objective penalties (so the optimizer
  finds equilibrium without thresholds at all).
* Pareto sweep over (α drive, β zone, γ energy) — frontier of plans.
* LLM-as-router proposes initial weights from trip metadata
  (tropical island, mom-friendly, etc.).
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import date as date_t
from itertools import permutations
from pathlib import Path
from typing import Literal

import yaml
from ortools.sat.python import cp_model

from travel_planner.models import (
    Place,
)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Calibrated from existing Hawaii polylines: 20 km drive ≈ 27 min ⇒ ~12 m/s.
# Apply a 1.1× buffer for parking / stoplights.
DRIVING_SPEED_M_PER_S = 11.0


# ── Data types ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Candidate:
    place_id: str
    kind: Literal["anchor", "activity", "restaurant"]
    duration_minutes: int
    energy_cost: int = 3
    anchor_score: int = 5
    must_book: bool = False
    valid_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    open_min: int = 0
    open_max: int = 24 * 60
    meal_type: Literal["breakfast", "lunch", "dinner", "snack"] | None = None
    title: str = ""
    icon: str | None = None
    cost_per_person: float | None = None
    booking_url: str | None = None
    tags: tuple[str, ...] = ()
    zone: str | None = None  # geographic zone slug (matches zones.* in planner.yaml)


@dataclass(frozen=True)
class Lock:
    place_id: str
    day: date_t
    start_minutes: int | None = None
    note: str = ""


@dataclass(frozen=True)
class Constraints:
    bnb_place_id: str
    earliest_minutes: int
    latest_minutes: int
    max_drive_minutes_per_day: int
    max_energy_per_day: int
    drive_buffer_minutes: int
    active_days: tuple[date_t, ...]
    max_items_per_day: int = 5
    day_fill_bonus: int = 200  # CP-SAT bonus per day with ≥2 items
    pair_drive_weight: int = 3  # multiplier on within-day pairwise drive
    max_high_energy_per_day: int = 1
    high_energy_threshold: int = 5
    max_zones_per_day: int = 2
    # zones[name] = set of adjacent zone names. None means no zone constraint.
    zones: dict[str, frozenset[str]] | None = None


@dataclass
class ScheduledItem:
    candidate: Candidate
    start_minutes: int
    end_minutes: int


@dataclass
class DayPlan:
    day: date_t
    items: list[ScheduledItem]
    total_drive_seconds: int = 0


# ── Geometry ────────────────────────────────────────────────────────────


def _haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    radius = 6371000.0
    lat1, lng1 = math.radians(a[0]), math.radians(a[1])
    lat2, lng2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))


def drive_seconds(a: Place, b: Place) -> int:
    if a.lat is None or a.lng is None or b.lat is None or b.lng is None:
        return 0
    return int(_haversine_m((a.lat, a.lng), (b.lat, b.lng)) / DRIVING_SPEED_M_PER_S)


# ── Loaders ─────────────────────────────────────────────────────────────


def _parse_hhmm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def _to_hhmmss(mins: int) -> str:
    h, m = divmod(mins, 60)
    return f"{h:02d}:{m:02d}:00"


def load_planner(planner_path: Path) -> tuple[list[Candidate], list[Lock], Constraints]:
    raw = yaml.safe_load(planner_path.read_text(encoding="utf-8"))
    cons_raw = raw["constraints"]

    # Zone graph (optional): zones map name → set(adjacent_names).
    zones_raw = raw.get("zones") or {}
    zones: dict[str, frozenset[str]] | None = None
    if zones_raw:
        zones = {name: frozenset(spec.get("adjacent", [])) for name, spec in zones_raw.items()}
        # Symmetrize: if A says B is adjacent, ensure B's set includes A.
        symmetric: dict[str, set[str]] = {n: set(adj) for n, adj in zones.items()}
        for n, adj in zones.items():
            for other in adj:
                symmetric.setdefault(other, set()).add(n)
        zones = {n: frozenset(adj) for n, adj in symmetric.items()}

    zone_assignments: dict[str, str] = raw.get("zone_assignments") or {}

    # Auto-derived fields use 0 as the "unset / please-calibrate" sentinel.
    # `auto_calibrate()` (called by solve_snapshot) replaces 0s with values
    # computed from the candidate set's own statistics — no per-trip tuning.
    constraints = Constraints(
        bnb_place_id=cons_raw["bnb_place_id"],
        earliest_minutes=_parse_hhmm(cons_raw.get("earliest_start", "09:00")),
        latest_minutes=_parse_hhmm(cons_raw.get("latest_end", "23:00")),
        max_drive_minutes_per_day=cons_raw.get("max_drive_minutes_per_day", 0),
        max_energy_per_day=cons_raw.get("max_energy_per_day", 18),
        drive_buffer_minutes=cons_raw.get("drive_buffer_minutes", 0),
        active_days=tuple(date_t.fromisoformat(d) for d in cons_raw["active_days"]),
        max_items_per_day=cons_raw.get("max_items_per_day", 0),
        day_fill_bonus=cons_raw.get("day_fill_bonus", 200),
        pair_drive_weight=cons_raw.get("pair_drive_weight", 0),
        max_high_energy_per_day=cons_raw.get("max_high_energy_per_day", 1),
        high_energy_threshold=cons_raw.get("high_energy_threshold", 5),
        max_zones_per_day=cons_raw.get("max_zones_per_day", 2),
        zones=zones,
    )

    bnb_id = cons_raw["bnb_place_id"]
    candidates: list[Candidate] = []
    for c in raw.get("candidates", []):
        ow = c.get("open_window", ["00:00", "23:59"])
        wd_names = c.get("valid_weekdays", list(WEEKDAYS))
        place_id = c["place"]
        # BnB-once-per-day rule: never schedule a candidate that IS the BnB.
        # The solver structurally routes BnB→...→BnB with no mid-day return; an
        # explicit BnB candidate would let it sneak in as "rest at BnB", which
        # forces a wasted drive-home + drive-back-out. Skip + warn instead.
        if place_id == bnb_id:
            print(
                f"warn: dropping candidate {place_id!r} — equals BnB; "
                f"BnB-once-per-day rule says no mid-day BnB returns",
                file=sys.stderr,
            )
            continue
        candidates.append(
            Candidate(
                place_id=place_id,
                kind=c["kind"],
                duration_minutes=int(c["duration_minutes"]),
                energy_cost=int(c.get("energy_cost", 3)),
                anchor_score=int(c.get("anchor_score", 5)),
                must_book=bool(c.get("must_book", False)),
                valid_weekdays=tuple(WEEKDAYS.index(d) for d in wd_names),
                open_min=_parse_hhmm(ow[0]),
                open_max=_parse_hhmm(ow[1]),
                meal_type=c.get("meal_type"),
                title=c.get("title", ""),
                icon=c.get("icon"),
                cost_per_person=c.get("cost_per_person"),
                booking_url=c.get("booking_url"),
                tags=tuple(c.get("tags", [])),
                zone=c.get("zone") or zone_assignments.get(place_id),
            )
        )

    locks: list[Lock] = []
    for lock_raw in raw.get("locks", []):
        locks.append(
            Lock(
                place_id=lock_raw["place"],
                day=date_t.fromisoformat(lock_raw["day"]),
                start_minutes=_parse_hhmm(lock_raw["start"]) if "start" in lock_raw else None,
                note=lock_raw.get("note", ""),
            )
        )

    return candidates, locks, constraints


def load_places(places_dir: Path) -> dict[str, Place]:
    out: dict[str, Place] = {}
    for fp in places_dir.glob("*.json"):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            out[data["id"]] = Place(**data)
        except Exception as e:  # noqa: BLE001
            print(f"warn: skipping {fp.name}: {e}", file=sys.stderr)
    return out


# ── Auto-calibration: derive hyperparameters from candidate-set stats ──


def _median(xs: list[int], fallback: int) -> int:
    if not xs:
        return fallback
    s = sorted(xs)
    return s[len(s) // 2]


def auto_calibrate(
    constraints: Constraints,
    candidates: list[Candidate],
    places: dict[str, Place],
) -> Constraints:
    """Replace any field still set to 0 (the 'unset' sentinel) with a value
    derived from the candidate set's own statistics. Lets the solver work
    on a new trip without re-tuning per-trip hyperparameters.

    Auto-derived:
      * ``drive_buffer_minutes`` — half the median pairwise drive between
        candidates (adjacent-in-route drives are typically below median).
      * ``max_items_per_day`` — how many median-duration items fit in the
        active window after accounting for buffer drives.
      * ``max_drive_minutes_per_day`` — round-trip-from-BnB upper bound
        for ``max_items_per_day`` candidates at median BnB-drive distance.
      * ``pair_drive_weight`` — scaled so a 1-median-pair drive penalty
        roughly equals one anchor_score point in the objective.

    User-provided non-zero values pass through unchanged.
    """
    activities = [c for c in candidates if c.kind != "restaurant"]
    bnb = places.get(constraints.bnb_place_id)
    if bnb is None or bnb.lat is None or bnb.lng is None:
        return constraints

    pairwise: list[int] = []
    bnb_drives: list[int] = []
    durations = [c.duration_minutes for c in activities if c.duration_minutes > 0]
    for i, c1 in enumerate(activities):
        p1 = places.get(c1.place_id)
        if p1 is None or p1.lat is None or p1.lng is None:
            continue
        bnb_drives.append(drive_seconds(bnb, p1) // 60)
        for c2 in activities[i + 1 :]:
            p2 = places.get(c2.place_id)
            if p2 is None or p2.lat is None or p2.lng is None:
                continue
            d = drive_seconds(p1, p2) // 60
            if d > 0:
                pairwise.append(d)

    median_pair = _median(pairwise, fallback=30)
    median_bnb = _median(bnb_drives, fallback=30)
    median_dur = _median(durations, fallback=75)
    available = max(60, constraints.latest_minutes - constraints.earliest_minutes)

    auto_buffer = max(15, median_pair // 2)
    auto_items = max(3, available // max(1, median_dur + auto_buffer))
    auto_drive = max(120, int(auto_items) * 2 * median_bnb)
    # 1 anchor_score point ≈ 100 in the objective; equate one median-pair drive
    # to one anchor point so neither dominates.
    auto_pair_w = max(1, 100 // max(1, median_pair))

    drive_buffer = constraints.drive_buffer_minutes or auto_buffer
    items_cap = constraints.max_items_per_day or int(auto_items)
    drive_cap = constraints.max_drive_minutes_per_day or auto_drive
    pair_w = constraints.pair_drive_weight or auto_pair_w

    print(
        "auto-calibrate: "
        f"buffer={drive_buffer}m{' (auto)' if not constraints.drive_buffer_minutes else ''} "
        f"items/day={items_cap}{' (auto)' if not constraints.max_items_per_day else ''} "
        f"drive/day={drive_cap}m{' (auto)' if not constraints.max_drive_minutes_per_day else ''} "
        f"pair_w={pair_w}{' (auto)' if not constraints.pair_drive_weight else ''} "
        f"[stats: med_pair={median_pair}m med_bnb={median_bnb}m med_dur={median_dur}m]",
        file=sys.stderr,
    )

    return Constraints(
        bnb_place_id=constraints.bnb_place_id,
        earliest_minutes=constraints.earliest_minutes,
        latest_minutes=constraints.latest_minutes,
        max_drive_minutes_per_day=drive_cap,
        max_energy_per_day=constraints.max_energy_per_day,
        drive_buffer_minutes=drive_buffer,
        active_days=constraints.active_days,
        max_items_per_day=items_cap,
        day_fill_bonus=constraints.day_fill_bonus,
        pair_drive_weight=pair_w,
        max_high_energy_per_day=constraints.max_high_energy_per_day,
        high_energy_threshold=constraints.high_energy_threshold,
        max_zones_per_day=constraints.max_zones_per_day,
        zones=constraints.zones,
    )


# ── Stage 1a: Gillett-Miller polar-sweep day-assignment ─────────────────


def _polar_angle(c: Candidate, bnb: Place, places: dict[str, Place]) -> float:
    """Polar angle from BnB to the candidate's location, in radians."""
    p = places.get(c.place_id)
    if p is None or p.lat is None or p.lng is None or bnb.lat is None or bnb.lng is None:
        return 0.0
    return math.atan2(p.lat - bnb.lat, p.lng - bnb.lng)


def _angular_distance(a: float, b: float) -> float:
    """Wrap-around angular distance in radians, in [0, π]."""
    diff = a - b
    while diff > math.pi:
        diff -= 2 * math.pi
    while diff < -math.pi:
        diff += 2 * math.pi
    return abs(diff)


def sweep_assignment(
    candidates: list[Candidate],
    locks: list[Lock],
    constraints: Constraints,
    places: dict[str, Place],
) -> dict[date_t, list[Candidate]]:
    """Gillett-Miller (1974) polar-sweep clustering, adapted for time-window
    + weekday-constrained multi-day tourist trip design.

    Pipeline
    --------
    1. Pin locked anchors to their fixed days.
    2. Sort remaining (non-restaurant) candidates by polar angle from BnB
       — ties broken by descending anchor_score so high-value items are
       placed before less-valuable angular neighbors.
    3. For each candidate in sweep order, find the *feasible* set of days
       (weekday OK, energy/drive/time/items budgets unbroken) and choose
       the day whose existing items are angularly closest. This is the
       gestalt "items in the same direction cluster on the same day"
       intuition, formalized.
    """
    bnb = places.get(constraints.bnb_place_id)
    if bnb is None or bnb.lat is None or bnb.lng is None:
        raise RuntimeError("BnB has no coordinates")

    activities = [c for c in candidates if c.kind != "restaurant"]
    days = list(constraints.active_days)
    buckets: dict[date_t, list[Candidate]] = {d: [] for d in days}
    by_place = {c.place_id: c for c in activities}

    # Pin locks first
    locked: set[str] = set()
    for lock in locks:
        if lock.place_id in by_place and lock.day in buckets:
            buckets[lock.day].append(by_place[lock.place_id])
            locked.add(lock.place_id)

    # Pre-compute polar angle + drive-from-BnB for every candidate
    angles = {c.place_id: _polar_angle(c, bnb, places) for c in activities}
    drive_to_min = {
        c.place_id: drive_seconds(bnb, places.get(c.place_id, bnb)) // 60 for c in activities
    }

    def fits_day(c: Candidate, d: date_t) -> bool:
        if d.weekday() not in c.valid_weekdays:
            return False
        cur = buckets[d]
        if len(cur) >= constraints.max_items_per_day:
            return False
        if sum(x.energy_cost for x in cur) + c.energy_cost > constraints.max_energy_per_day:
            return False
        if c.energy_cost >= constraints.high_energy_threshold:
            cur_high = sum(1 for x in cur if x.energy_cost >= constraints.high_energy_threshold)
            if cur_high >= constraints.max_high_energy_per_day:
                return False
        cur_drive = sum(2 * drive_to_min[x.place_id] for x in cur)
        if cur_drive + 2 * drive_to_min[c.place_id] > constraints.max_drive_minutes_per_day:
            return False
        cur_time = sum(x.duration_minutes + constraints.drive_buffer_minutes for x in cur)
        avail = constraints.latest_minutes - constraints.earliest_minutes
        if cur_time + c.duration_minutes + constraints.drive_buffer_minutes > avail:
            return False
        return True

    def angular_dist_to_day(c: Candidate, d: date_t) -> float:
        cur = buckets[d]
        if not cur:
            return 0.0
        avg = sum(angles[x.place_id] for x in cur) / len(cur)
        return _angular_distance(angles[c.place_id], avg)

    # Sort unlocked candidates by polar angle (sweep direction), then by
    # descending anchor_score so high-value items get first dibs on a day.
    unlocked = [c for c in activities if c.place_id not in locked]
    unlocked.sort(key=lambda c: (angles[c.place_id], -c.anchor_score))

    for c in unlocked:
        feasible = [d for d in days if fits_day(c, d)]
        if not feasible:
            continue  # dropped — no day has capacity for this candidate
        # Tie-break: tightest angular cluster, then earliest day
        chosen = min(feasible, key=lambda d: (angular_dist_to_day(c, d), d.toordinal()))
        buckets[chosen].append(c)

    return buckets


# ── Stage 1b: CP-SAT day-assignment (alternative; kept for comparison) ──


def solve_assignment(
    candidates: list[Candidate],
    locks: list[Lock],
    constraints: Constraints,
    places: dict[str, Place],
) -> dict[date_t, list[Candidate]]:
    """Pick which non-restaurant candidates go on which active day."""
    activities = [c for c in candidates if c.kind != "restaurant"]
    days = list(constraints.active_days)
    n_days = len(days)
    n_cands = len(activities)
    if n_cands == 0:
        return {d: [] for d in days}

    bnb = places.get(constraints.bnb_place_id)
    if bnb is None:
        raise RuntimeError(f"BnB place not found: {constraints.bnb_place_id}")

    # Round-trip drive proxy: 2 × haversine drive from BnB. Used for the per-day
    # drive budget. Upper-bounds the actual drive (which routes BnB→A→B→BnB
    # and saves the A↔B leg compared to two round trips).
    drive_rt: list[int] = []
    for c in activities:
        p = places.get(c.place_id)
        if p is None:
            drive_rt.append(0)
            continue
        drive_rt.append(2 * (drive_seconds(bnb, p) // 60))

    model = cp_model.CpModel()
    x: dict[tuple[int, int], cp_model.IntVar] = {
        (c, d): model.NewBoolVar(f"x_{c}_{d}") for c in range(n_cands) for d in range(n_days)
    }
    y: dict[int, cp_model.IntVar] = {}
    for c in range(n_cands):
        y[c] = model.NewBoolVar(f"y_{c}")
        model.Add(sum(x[c, d] for d in range(n_days)) == y[c])

    # Locks
    by_place = {c.place_id: i for i, c in enumerate(activities)}
    for lock in locks:
        if lock.place_id not in by_place:
            continue
        if lock.day not in days:
            continue
        ci = by_place[lock.place_id]
        di = days.index(lock.day)
        model.Add(x[ci, di] == 1)

    # Weekday gates
    for ci, cand in enumerate(activities):
        for di, day in enumerate(days):
            if day.weekday() not in cand.valid_weekdays:
                model.Add(x[ci, di] == 0)

    # Per-day energy budget
    for di in range(n_days):
        model.Add(
            sum(activities[ci].energy_cost * x[ci, di] for ci in range(n_cands))
            <= constraints.max_energy_per_day
        )

    # Per-day item cap (keeps brute-force TSP-TW tractable + caps over-packing)
    for di in range(n_days):
        model.Add(sum(x[ci, di] for ci in range(n_cands)) <= constraints.max_items_per_day)

    # Per-day high-energy cap — friend's heuristic: don't stack snorkel + trail
    high_e_indices = [
        ci
        for ci in range(n_cands)
        if activities[ci].energy_cost >= constraints.high_energy_threshold
    ]
    for di in range(n_days):
        model.Add(sum(x[ci, di] for ci in high_e_indices) <= constraints.max_high_energy_per_day)

    # Per-day coarse time budget — sum(durations + drive_buffer) ≤ available
    available = constraints.latest_minutes - constraints.earliest_minutes
    for di in range(n_days):
        model.Add(
            sum(
                (activities[ci].duration_minutes + constraints.drive_buffer_minutes) * x[ci, di]
                for ci in range(n_cands)
            )
            <= available
        )

    # Per-day drive budget — round-trip-from-BnB proxy
    for di in range(n_days):
        model.Add(
            sum(drive_rt[ci] * x[ci, di] for ci in range(n_cands))
            <= constraints.max_drive_minutes_per_day
        )

    # Bonus per day filled with ≥2 items — encourages spreading load
    day_filled: list[cp_model.IntVar] = []
    for di in range(n_days):
        df = model.NewBoolVar(f"day_filled_{di}")
        # df == 1 ⇒ sum(x[*, di]) ≥ 2
        model.Add(sum(x[ci, di] for ci in range(n_cands)) >= 2).OnlyEnforceIf(df)
        # df == 0 ⇒ sum(x[*, di]) ≤ 1
        model.Add(sum(x[ci, di] for ci in range(n_cands)) <= 1).OnlyEnforceIf(df.Not())
        day_filled.append(df)

    # Geographic zone constraint — per day, items must lie in ≤ max_zones_per_day
    # zones, and any pair of zones used together must be adjacent in the zone
    # graph. This is the LLM-as-router step: I (the LLM) hand-label each
    # candidate's zone; CP-SAT enforces the topology. Encoding:
    #   zone_used[d, z] ⟺ any candidate with zone z assigned to day d
    #   sum_z zone_used[d, z] ≤ max_zones_per_day
    #   ∀ non-adjacent pairs (z1, z2): zone_used[d, z1] + zone_used[d, z2] ≤ 1
    if constraints.zones:
        zone_names = sorted(constraints.zones.keys())
        zone_to_cands: dict[str, list[int]] = {z: [] for z in zone_names}
        unzoned: list[str] = []
        for ci, cand in enumerate(activities):
            if cand.zone and cand.zone in zone_to_cands:
                zone_to_cands[cand.zone].append(ci)
            else:
                unzoned.append(cand.place_id)
        if unzoned:
            print(
                f"warn: {len(unzoned)} candidates lack zone tag: {unzoned[:6]}",
                file=sys.stderr,
            )

        zone_used: dict[tuple[int, str], cp_model.IntVar] = {}
        for di in range(n_days):
            for z in zone_names:
                zu = model.NewBoolVar(f"zone_used_{di}_{z}")
                zone_used[(di, z)] = zu
                members = [x[ci, di] for ci in zone_to_cands[z]]
                if members:
                    model.AddMaxEquality(zu, members)
                else:
                    model.Add(zu == 0)
            model.Add(sum(zone_used[(di, z)] for z in zone_names) <= constraints.max_zones_per_day)

        # Forbid non-adjacent zone pairs on the same day
        for i, z1 in enumerate(zone_names):
            adj1 = constraints.zones.get(z1, frozenset())
            for z2 in zone_names[i + 1 :]:
                if z2 not in adj1:
                    for di in range(n_days):
                        model.Add(zone_used[(di, z1)] + zone_used[(di, z2)] <= 1)

    # Within-day pairwise drive penalty — drives geographic clustering. For
    # each pair (c1, c2) and day d, z=1 iff both are scheduled that day; we
    # penalize z by their pairwise drive minutes. Only the lower bound is
    # needed because the optimizer naturally drives z to 0 when allowed.
    pair_penalty: list[tuple[int, cp_model.IntVar]] = []
    for c1 in range(n_cands):
        p1 = places.get(activities[c1].place_id)
        if p1 is None:
            continue
        for c2 in range(c1 + 1, n_cands):
            p2 = places.get(activities[c2].place_id)
            if p2 is None:
                continue
            d_min = drive_seconds(p1, p2) // 60
            if d_min <= 0:
                continue
            for di in range(n_days):
                z = model.NewBoolVar(f"both_{c1}_{c2}_{di}")
                model.Add(z >= x[c1, di] + x[c2, di] - 1)
                pair_penalty.append((d_min, z))

    # Objective: anchor sum + must-book bonus + day-fill bonus − pairwise drive
    model.Maximize(
        sum(activities[ci].anchor_score * 100 * y[ci] for ci in range(n_cands))
        + sum(50 * y[ci] for ci in range(n_cands) if activities[ci].must_book)
        + sum(constraints.day_fill_bonus * df for df in day_filled)
        - constraints.pair_drive_weight * sum(d_min * z for d_min, z in pair_penalty)
    )

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 30.0
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"CP-SAT could not solve (status={status})")

    out: dict[date_t, list[Candidate]] = {d: [] for d in days}
    for ci in range(n_cands):
        for di in range(n_days):
            if solver.Value(x[ci, di]) == 1:
                out[days[di]].append(activities[ci])
    return out


# ── Stage 2: per-day TSP-TW (brute force) ───────────────────────────────


def sequence_day(
    selected: list[Candidate],
    locks_for_day: list[Lock],
    bnb: Place,
    places: dict[str, Place],
    constraints: Constraints,
) -> list[ScheduledItem]:
    """Brute-force TSP-TW. With ≤8 items per day, ≤40320 perms — sub-second."""
    if not selected:
        return []
    locked_starts: dict[str, int] = {
        L.place_id: L.start_minutes
        for L in locks_for_day
        if L.start_minutes is not None and L.place_id in {c.place_id for c in selected}
    }

    best_seq: list[ScheduledItem] | None = None
    best_score = float("-inf")

    for perm in permutations(selected):
        cur_t = constraints.earliest_minutes
        cur_place = bnb
        seq: list[ScheduledItem] = []
        feasible = True
        for cand in perm:
            place = places.get(cand.place_id)
            if place is None:
                feasible = False
                break
            drive_min = max(1, drive_seconds(cur_place, place) // 60)
            arrive = cur_t + drive_min
            target_start = max(arrive, cand.open_min)
            if cand.place_id in locked_starts:
                lock_start = locked_starts[cand.place_id]
                if arrive > lock_start:
                    feasible = False
                    break
                target_start = lock_start
            if target_start + cand.duration_minutes > cand.open_max:
                feasible = False
                break
            if target_start + cand.duration_minutes > constraints.latest_minutes:
                feasible = False
                break
            seq.append(ScheduledItem(cand, target_start, target_start + cand.duration_minutes))
            cur_t = target_start + cand.duration_minutes
            cur_place = place
        if not feasible:
            continue

        drive_back = max(1, drive_seconds(cur_place, bnb) // 60)
        end_t = cur_t + drive_back
        if end_t > constraints.latest_minutes:
            continue

        # Score: prefer smaller total wall-clock span (drives + waits).
        first_drive = seq[0].start_minutes - constraints.earliest_minutes if seq else 0
        gap_sum = first_drive + drive_back
        for i in range(1, len(seq)):
            gap_sum += seq[i].start_minutes - seq[i - 1].end_minutes
        score_val = -gap_sum
        if score_val > best_score:
            best_score = score_val
            best_seq = seq

    return best_seq or []


# ── Stage 3: restaurant slot-fill ───────────────────────────────────────


def _gap_for_meal(
    seq: list[ScheduledItem], target_t: int, half_window: int
) -> tuple[int, int] | None:
    """Find a gap in the day around `target_t` ± `half_window` (minutes).

    Returns (gap_start, gap_end) covering the meal slot, or None if the
    target falls inside a scheduled item.
    """
    lo, hi = target_t - half_window, target_t + half_window
    # Are we inside an item already?
    for s in seq:
        if s.start_minutes < hi and s.end_minutes > lo:
            return None
    # Find the gap: between the latest end before lo and the earliest start after hi.
    gap_start = lo
    for s in seq:
        if s.end_minutes <= lo and s.end_minutes > gap_start:
            gap_start = s.end_minutes
    gap_end = hi
    for s in seq:
        if s.start_minutes >= hi and s.start_minutes < gap_end:
            gap_end = s.start_minutes
    if gap_end <= gap_start:
        return None
    return gap_start, gap_end


def _meal_type_for_clock(t_minutes: int) -> str:
    """Classify a clock time into meal type used by restaurant filter."""
    if t_minutes < 11 * 60:
        return "snack"
    if t_minutes < 15 * 60:
        return "lunch"
    if t_minutes < 17 * 60:
        return "snack"
    return "dinner"


def _find_gaps(seq: list[ScheduledItem], lo: int, hi: int, min_gap: int) -> list[tuple[int, int]]:
    """Every gap of ≥ min_gap minutes within [lo, hi] not covered by any item."""
    sorted_seq = sorted(seq, key=lambda x: x.start_minutes)
    pts = [(lo, lo)] + [(s.start_minutes, s.end_minutes) for s in sorted_seq] + [(hi, hi)]
    gaps: list[tuple[int, int]] = []
    for i in range(len(pts) - 1):
        a, b = pts[i][1], pts[i + 1][0]
        if b - a >= min_gap:
            gaps.append((max(a, lo), min(b, hi)))
    return gaps


def _zones_used_in_seq(seq: list[ScheduledItem]) -> set[str]:
    return {s.candidate.zone for s in seq if s.candidate.zone}


def _zone_addition_ok(
    seq: list[ScheduledItem],
    new_zone: str | None,
    constraints: Constraints,
) -> bool:
    """Return True if adding an item with `new_zone` keeps the day's zone
    set within max_zones_per_day and adjacency-feasible."""
    if not constraints.zones or not new_zone:
        return True
    cur_zones = _zones_used_in_seq(seq)
    proposed = cur_zones | {new_zone}
    if len(proposed) > constraints.max_zones_per_day:
        return False
    # All pairs must be adjacent (or equal) in the zone graph
    proposed_list = list(proposed)
    for i, z1 in enumerate(proposed_list):
        for z2 in proposed_list[i + 1 :]:
            if z2 not in constraints.zones.get(z1, frozenset()):
                return False
    return True


def slot_fill_meals(
    day: date_t,
    seq: list[ScheduledItem],
    candidates: list[Candidate],
    places: dict[str, Place],
    used_restaurants: set[str],
    constraints: Constraints,
) -> list[ScheduledItem]:
    """Aggressively fill gaps with restaurants. The "restaurants are mutable"
    rule means we should place *more* of them, not fewer — they fill dead
    time on otherwise-sparse days. Approach: each round, find every gap
    ≥ 30 min within operating hours, classify by clock time
    (snack / lunch / dinner), and insert the highest-scoring open
    compatible restaurant whose zone respects the day's zone-adjacency
    invariant. Iterates until no further insertions are feasible.

    Each restaurant is used at most once across the trip.
    """
    weekday = day.weekday()
    restaurants = [c for c in candidates if c.kind == "restaurant"]
    out = list(seq)

    bnb = places.get(constraints.bnb_place_id)

    def drives_around(r: Candidate, gap_start: int, gap_end: int) -> tuple[int, int, int, int]:
        """Return (start_t, end_t, drive_in_min, drive_out_min) for inserting r
        in the gap. start_t respects open_min and the drive in from the previous
        item (or BnB if no prev). end_t = start_t + r.duration. drive_out is
        from r to the next item (or back to BnB if no next).

        Returns (-1, ...) if infeasible.
        """
        place = places.get(r.place_id)
        prev = next((s for s in reversed(out) if s.end_minutes <= gap_start), None)
        nxt = next((s for s in out if s.start_minutes >= gap_end), None)
        prev_p = places.get(prev.candidate.place_id) if prev else bnb
        nxt_p = places.get(nxt.candidate.place_id) if nxt else bnb
        drive_in = drive_seconds(prev_p, place) // 60 if (prev_p and place) else 0
        drive_out = drive_seconds(place, nxt_p) // 60 if (nxt_p and place) else 0
        prev_end = prev.end_minutes if prev else constraints.earliest_minutes
        nxt_start = nxt.start_minutes if nxt else constraints.latest_minutes
        start_t = max(prev_end + drive_in, r.open_min)
        end_t = start_t + r.duration_minutes
        if end_t + drive_out > nxt_start:
            return (-1, -1, drive_in, drive_out)
        if end_t > r.open_max:
            return (-1, -1, drive_in, drive_out)
        return (start_t, end_t, drive_in, drive_out)

    for _ in range(8):
        gaps = _find_gaps(out, constraints.earliest_minutes, constraints.latest_minutes, min_gap=30)
        if not gaps:
            break
        inserted_any = False
        for gap_start, gap_end in gaps:
            mid = (gap_start + gap_end) // 2
            meal_type = _meal_type_for_clock(mid)

            eligible: list[tuple[Candidate, int, int]] = []  # (r, start, end)
            for r in restaurants:
                if r.place_id in used_restaurants:
                    continue
                if r.meal_type not in (meal_type, "snack"):
                    continue
                if weekday not in r.valid_weekdays:
                    continue
                if not _zone_addition_ok(out, r.zone, constraints):
                    continue
                start_t, end_t, _di, _do = drives_around(r, gap_start, gap_end)
                if start_t < 0:
                    continue
                eligible.append((r, start_t, end_t))
            if not eligible:
                continue

            def score_pair(
                item: tuple[Candidate, int, int],
                _gs: int = gap_start,
                _ge: int = gap_end,
            ) -> float:
                r, _s, _e = item
                _ws, _we, drive_in, drive_out = drives_around(r, _gs, _ge)
                return r.anchor_score - 0.05 * (drive_in + drive_out)

            best, start_t, end_t = max(eligible, key=score_pair)
            used_restaurants.add(best.place_id)
            out.append(ScheduledItem(best, start_t, end_t))
            out.sort(key=lambda s: s.start_minutes)
            inserted_any = True
            break
        if not inserted_any:
            break

    return out


# ── Stage 4: emit day yamls ─────────────────────────────────────────────


def _make_transit_item(
    item_id: str,
    from_place: Place,
    to_place: Place,
    start_minutes: int,
) -> dict:
    """Build a transit Item dict (no polyline — left for time_engine to backfill)."""
    secs = drive_seconds(from_place, to_place)
    title = (
        f"Drive — {from_place.name.split('(')[0].strip()} → {to_place.name.split('(')[0].strip()}"
    )
    return {
        "id": item_id,
        "type": "transit",
        "title": title,
        "notes": "",
        "place_id": to_place.id,
        "from_place_id": from_place.id,
        "to_place_id": to_place.id,
        "mode": "driving",
        "polyline": "",
        "waypoints": [],
        "time_window": {
            "start": _to_hhmmss(start_minutes),
            "duration_minutes": max(1, secs // 60),
        },
        "distance_meters": int(
            _haversine_m((from_place.lat, from_place.lng), (to_place.lat, to_place.lng))
        )
        if (from_place.lat and to_place.lat)
        else None,
        "duration_seconds": secs,
        "booking_status": "unbooked",
        "tags": [],
    }


def _make_activity_item(seq_idx: int, day_idx: int, item: ScheduledItem) -> dict:
    c = item.candidate
    type_for_kind = {"anchor": "activity", "activity": "activity", "restaurant": "meal"}
    item_type = type_for_kind.get(c.kind, "activity")
    tags = list(c.tags)
    if c.kind == "anchor":
        tags = ["anchor", *tags]
    if c.must_book:
        tags = [*tags, "must-book"]
    payload = {
        "id": f"{day_idx:02d}-{seq_idx:02d}-{c.place_id}",
        "type": item_type,
        "title": c.title or c.place_id.replace("-", " ").title(),
        "notes": "",
        "place_id": c.place_id,
        "waypoints": [],
        "time_window": {
            "start": _to_hhmmss(item.start_minutes),
            "duration_minutes": c.duration_minutes,
        },
        "booking_status": "unbooked",
        "tags": tags,
    }
    if c.cost_per_person is not None:
        payload["cost_estimate_per_person"] = c.cost_per_person
    if c.icon:
        payload["icon"] = c.icon
    if c.booking_url:
        payload["booking_url"] = c.booking_url
    return payload


def render_day(
    day: date_t,
    seq: list[ScheduledItem],
    bnb: Place,
    places: dict[str, Place],
    day_idx: int,
) -> dict:
    """Build the yaml-ready dict for one day, with explicit BnB→...→BnB drives."""
    items: list[dict] = []
    if not seq:
        return {
            "date": day.isoformat(),
            "title": "(unscheduled — solver did not place any activities)",
            "base": "Waikiki",
            "primary_timezone": "Pacific/Honolulu",
            "items": [],
            "notes": "",
            "pacing": "chill",
        }

    cur_t = seq[0].start_minutes
    # Drive from BnB to first item — start the drive as late as possible
    first_place = places[seq[0].candidate.place_id]
    first_drive_secs = drive_seconds(bnb, first_place)
    drive_start = max(0, cur_t - max(1, first_drive_secs // 60))
    items.append(_make_transit_item(f"{day_idx:02d}-00-drive-out", bnb, first_place, drive_start))

    for i, sched in enumerate(seq):
        place = places[sched.candidate.place_id]
        # Inter-item drive (if not first)
        if i > 0:
            prev_place = places[seq[i - 1].candidate.place_id]
            prev_end = seq[i - 1].end_minutes
            items.append(
                _make_transit_item(
                    f"{day_idx:02d}-{i:02d}-drive",
                    prev_place,
                    place,
                    prev_end,
                )
            )
        items.append(_make_activity_item(i + 1, day_idx, sched))

    # Drive back to BnB
    last_place = places[seq[-1].candidate.place_id]
    last_end = seq[-1].end_minutes
    items.append(_make_transit_item(f"{day_idx:02d}-99-drive-home", last_place, bnb, last_end))

    titles = [
        s.candidate.title or s.candidate.place_id for s in seq if s.candidate.kind != "restaurant"
    ]
    title = " + ".join(titles[:3]) if titles else "Day"
    pacing = "balanced" if 3 <= len(seq) <= 5 else "chill" if len(seq) < 3 else "packed"
    return {
        "date": day.isoformat(),
        "title": title,
        "base": "Waikiki",
        "primary_timezone": "Pacific/Honolulu",
        "items": items,
        "notes": "",
        "pacing": pacing,
    }


# ── Top-level pipeline ──────────────────────────────────────────────────


def solve_snapshot(
    input_dir: Path,
    output_dir: Path,
    method: Literal["sweep", "cpsat"] = "sweep",
) -> None:
    """Run the full solver pipeline. Reads planner.yaml + places from
    ``input_dir``; writes day yamls into ``output_dir``.

    `method` selects the stage-1 day-assignment algorithm:
      - ``"sweep"``: Gillett-Miller polar-sweep clustering (default, mirrors
        the user's visual map workflow — cluster by direction-from-depot).
      - ``"cpsat"``: CP-SAT constraint optimizer with pairwise drive penalty.
    """
    planner_path = input_dir / "planner.yaml"
    candidates, locks, constraints = load_planner(planner_path)
    places = load_places(input_dir / "places")
    bnb = places.get(constraints.bnb_place_id)
    if bnb is None:
        raise RuntimeError(f"BnB place not found: {constraints.bnb_place_id}")

    n_d = len(constraints.active_days)
    print(
        f"loaded {len(candidates)} candidates, {len(locks)} locks, {n_d} active days "
        f"(method={method})"
    )
    constraints = auto_calibrate(constraints, candidates, places)
    if method == "sweep":
        assignment = sweep_assignment(candidates, locks, constraints, places)
    else:
        assignment = solve_assignment(candidates, locks, constraints, places)

    day_plans: list[tuple[date_t, list[ScheduledItem]]] = []
    used_restaurants: set[str] = set()
    for day in constraints.active_days:
        selected = assignment[day]
        locks_for_day = [L for L in locks if L.day == day]
        seq = sequence_day(selected, locks_for_day, bnb, places, constraints)
        seq = slot_fill_meals(day, seq, candidates, places, used_restaurants, constraints)
        day_plans.append((day, seq))
        names = [s.candidate.title or s.candidate.place_id for s in seq]
        print(f"  {day} ({day.strftime('%a')}) — {len(seq)} items: {', '.join(names)}")

    # Emit
    output_dir.mkdir(parents=True, exist_ok=True)
    days_dir = output_dir / "days"
    days_dir.mkdir(exist_ok=True)
    for idx, (day, seq) in enumerate(day_plans, start=1):
        rendered = render_day(day, seq, bnb, places, day_idx=12 + idx - 1)
        path = days_dir / f"{day.isoformat()}.yaml"
        path.write_text(
            yaml.safe_dump(rendered, sort_keys=False, allow_unicode=True, default_flow_style=False),
            encoding="utf-8",
        )
        print(f"  wrote {path.relative_to(output_dir.parent.parent)}")


def main() -> None:
    if len(sys.argv) < 3:
        print(
            "usage: python -m travel_planner.optimizer <input_snapshot>"
            " <output_snapshot> [--method sweep|cpsat]",
            file=sys.stderr,
        )
        sys.exit(2)
    in_dir = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    method: Literal["sweep", "cpsat"] = "sweep"
    if "--method" in sys.argv:
        idx = sys.argv.index("--method")
        if idx + 1 < len(sys.argv):
            arg = sys.argv[idx + 1]
            if arg in ("sweep", "cpsat"):
                method = arg  # type: ignore[assignment]
    solve_snapshot(in_dir, out_dir, method=method)


if __name__ == "__main__":
    main()
