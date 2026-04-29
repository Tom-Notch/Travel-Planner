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
    constraints = Constraints(
        bnb_place_id=cons_raw["bnb_place_id"],
        earliest_minutes=_parse_hhmm(cons_raw.get("earliest_start", "09:00")),
        latest_minutes=_parse_hhmm(cons_raw.get("latest_end", "23:00")),
        max_drive_minutes_per_day=cons_raw.get("max_drive_minutes_per_day", 240),
        max_energy_per_day=cons_raw.get("max_energy_per_day", 18),
        drive_buffer_minutes=cons_raw.get("drive_buffer_minutes", 30),
        active_days=tuple(date_t.fromisoformat(d) for d in cons_raw["active_days"]),
        max_items_per_day=cons_raw.get("max_items_per_day", 5),
        day_fill_bonus=cons_raw.get("day_fill_bonus", 200),
        pair_drive_weight=cons_raw.get("pair_drive_weight", 3),
        max_high_energy_per_day=cons_raw.get("max_high_energy_per_day", 1),
        high_energy_threshold=cons_raw.get("high_energy_threshold", 5),
    )

    candidates: list[Candidate] = []
    for c in raw.get("candidates", []):
        ow = c.get("open_window", ["00:00", "23:59"])
        wd_names = c.get("valid_weekdays", list(WEEKDAYS))
        candidates.append(
            Candidate(
                place_id=c["place"],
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


# ── Stage 1: CP-SAT day-assignment ──────────────────────────────────────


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


def slot_fill_meals(
    day: date_t,
    seq: list[ScheduledItem],
    candidates: list[Candidate],
    places: dict[str, Place],
    used_restaurants: set[str],
    constraints: Constraints,
) -> list[ScheduledItem]:
    """Insert one lunch + one dinner from the restaurant pool, if a viable
    gap exists. Mutates `used_restaurants`."""
    weekday = day.weekday()
    restaurants = [c for c in candidates if c.kind == "restaurant"]
    out = list(seq)

    for meal, target, half in [("lunch", 12 * 60 + 30, 90), ("dinner", 19 * 60, 90)]:
        gap = _gap_for_meal(out, target, half)
        if gap is None:
            continue
        gap_start, gap_end = gap
        # Filter eligible restaurants
        eligible: list[Candidate] = []
        for r in restaurants:
            if r.place_id in used_restaurants:
                continue
            if r.meal_type not in (meal, "snack"):
                continue
            if weekday not in r.valid_weekdays:
                continue
            # Restaurant must fit within the gap and within its own open window
            earliest = max(gap_start, r.open_min)
            latest = min(gap_end, r.open_max)
            if earliest + r.duration_minutes > latest:
                continue
            eligible.append(r)
        if not eligible:
            continue

        # Score: prefer higher anchor + closer to nearby items.
        # Bind gap bounds as default args so the closure doesn't capture
        # the loop variable.
        def score_r(r: Candidate, _gs: int = gap_start, _ge: int = gap_end) -> float:
            base = r.anchor_score
            place = places.get(r.place_id)
            prev = next((s for s in reversed(out) if s.end_minutes <= _gs), None)
            nxt = next((s for s in out if s.start_minutes >= _ge), None)
            drive_penalty = 0.0
            if prev and place:
                prev_p = places.get(prev.candidate.place_id)
                if prev_p:
                    drive_penalty += drive_seconds(prev_p, place) / 60.0
            if nxt and place:
                nxt_p = places.get(nxt.candidate.place_id)
                if nxt_p:
                    drive_penalty += drive_seconds(place, nxt_p) / 60.0
            return base - 0.05 * drive_penalty

        best = max(eligible, key=score_r)
        used_restaurants.add(best.place_id)
        # Insert at earliest feasible time within the gap
        start_t = max(gap_start, best.open_min)
        out.append(ScheduledItem(best, start_t, start_t + best.duration_minutes))
        out.sort(key=lambda s: s.start_minutes)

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


def solve_snapshot(input_dir: Path, output_dir: Path) -> None:
    """Run the full solver pipeline. Reads planner.yaml + places from
    `input_dir`; writes day yamls + copies trip.yaml + places into `output_dir`."""
    planner_path = input_dir / "planner.yaml"
    candidates, locks, constraints = load_planner(planner_path)
    places = load_places(input_dir / "places")
    bnb = places.get(constraints.bnb_place_id)
    if bnb is None:
        raise RuntimeError(f"BnB place not found: {constraints.bnb_place_id}")

    n_d = len(constraints.active_days)
    print(f"loaded {len(candidates)} candidates, {len(locks)} locks, {n_d} active days")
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
            "usage: python -m travel_planner.optimizer <input_snapshot> <output_snapshot>",
            file=sys.stderr,
        )
        sys.exit(2)
    in_dir = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    solve_snapshot(in_dir, out_dir)


if __name__ == "__main__":
    main()
