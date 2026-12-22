"""Transport-independent contracts for constraint-driven planning and evidence."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

TravelMode = Literal["walking", "driving", "taxi", "uber", "bus", "subway", "train"]
MealSlot = Literal["lunch", "dinner"]


def default_modes() -> list[TravelMode]:
    """Return a fresh pedestrian-only transport assumption.

    Returns:
        list[TravelMode]: Explicit default modes, without assuming a private car.
    """
    return ["walking"]


class PlanningModel(BaseModel):
    """Reject misspelled contract fields instead of silently ignoring them."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Luggage(PlanningModel):
    """Record custody, not merely how many bags were packed."""

    pieces: int = Field(ge=0)
    stored_at: str | None = None
    max_walk_m: int | None = Field(default=None, ge=0)

    @property
    def carried(self) -> int:
        """Return the number of bags currently in hand."""
        return 0 if self.stored_at else self.pieces

    @property
    def walk_limit(self) -> int | None:
        """Return the explicit limit or a configurable carried-bag default."""
        if self.max_walk_m is not None or not self.carried:
            return self.max_walk_m
        return 300 if self.carried >= 2 else 600

    def can_change(self, other: Luggage, place: str) -> bool:
        """Require a visit to storage before changing custody."""
        return self.stored_at == other.stored_at or (
            self.stored_at in (None, place) and other.stored_at in (None, place)
        )


class VisitWindow(PlanningModel):
    """An evidenced absolute-time window, including the full visit duration."""

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> VisitWindow:
        """Reject empty or reversed windows.

        Returns:
            VisitWindow: The validated window.
        """
        if self.end.timestamp() <= self.start.timestamp():
            raise ValueError("window end must follow start")
        return self


class VisitCandidate(PlanningModel):
    """A researched option, not an agent-authored route or final schedule."""

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")
    place_id: str
    title: str
    duration_seconds: int = Field(gt=0)
    windows: list[VisitWindow] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    bags_allowed: bool = True
    luggage_after: Luggage | None = None
    required: bool = False
    utility: float = Field(default=1, ge=0)
    meal: MealSlot | None = None
    cost_cents: int | None = Field(default=None, ge=0)
    source: str = "User-supplied candidate; availability not independently verified"
    source_item_id: str | None = None
    reservation_id: str | None = None


class MealWindow(VisitWindow):
    """A meal requirement may be covered by a restaurant or another meal source."""

    slot: MealSlot


class DayBoundary(PlanningModel):
    """Actual start/end states; all instants include UTC offsets."""

    date: date
    timezone: str
    start_place_id: str
    end_place_id: str
    start: AwareDatetime
    end_by: AwareDatetime
    modes: list[TravelMode] = Field(default_factory=default_modes, min_length=1)
    meals: list[MealWindow]
    luggage: Luggage | None = None
    vehicle_place_id: str | None = None
    vehicle_end_place_id: str | None = None
    # Explicit recorded/user-supplied per-leg prices, not guessed by the model.
    transport_cost_cents: dict[TravelMode, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_boundary(self) -> DayBoundary:
        """Check date/time alignment and unique meal slots.

        Returns:
            DayBoundary: The validated boundary.
        """
        zone: ZoneInfo = ZoneInfo(self.timezone)
        if self.start.astimezone(zone).date() != self.date:
            raise ValueError("start instant must belong to the named local day")
        if self.end_by.timestamp() <= self.start.timestamp():
            raise ValueError("daily deadline must follow start")
        if self.end_by.astimezone(zone).date() != self.date:
            raise ValueError("overnight days require an explicit split at the boundary")
        if len({meal.slot for meal in self.meals}) != len(self.meals):
            raise ValueError("meal slots must be unique within a day")
        if any(value < 0 for value in self.transport_cost_cents.values()):
            raise ValueError("transport costs cannot be negative")
        if "driving" in self.modes and self.vehicle_place_id is None:
            raise ValueError("private driving requires the vehicle's actual initial place")
        return self


class Precedence(PlanningModel):
    """If the after visit is selected, the before visit must already be complete."""

    before: str
    after: str


class PlanningProblem(PlanningModel):
    """Finite candidate-bank problem; not a promise of worldwide optimality."""

    days: list[DayBoundary] = Field(min_length=1)
    candidates: list[VisitCandidate]
    precedence: list[Precedence] = Field(default_factory=list)
    budget_cents: int | None = Field(default=None, ge=0)
    fixed_cost_cents: int = Field(default=0, ge=0)
    lodging_by_night: dict[date, str] = Field(default_factory=dict)
    currency: Literal["USD"] = "USD"

    @model_validator(mode="after")
    def unique_and_connected(self) -> PlanningProblem:
        """Reject ambiguous identifiers, invalid precedence and disconnected days.

        Returns:
            PlanningProblem: The validated finite planning problem.
        """
        ids: set[str] = {candidate.id for candidate in self.candidates}
        if len(ids) != len(self.candidates):
            raise ValueError("candidate IDs must be unique")
        sources = [
            candidate.source_item_id for candidate in self.candidates if candidate.source_item_id
        ]
        reservations = [
            candidate.reservation_id for candidate in self.candidates if candidate.reservation_id
        ]
        if len(set(sources)) != len(sources) or len(set(reservations)) != len(reservations):
            raise ValueError("source item and reservation references must be unique")
        aliases: dict[str, str] = {}
        for candidate in self.candidates:
            for alias in (candidate.source_item_id, candidate.id, f"visit-{candidate.id}"):
                if alias is None:
                    continue
                if alias in aliases and aliases[alias] != candidate.id:
                    raise ValueError("candidate source item aliases must be unambiguous")
                aliases[alias] = candidate.id
        if len({day.date for day in self.days}) != len(self.days):
            raise ValueError("day dates must be unique")
        if self.days != sorted(self.days, key=lambda day: day.start.timestamp()):
            raise ValueError("days must be in chronological order")
        for first, second in zip(self.days, self.days[1:], strict=False):
            if first.end_by.timestamp() > second.start.timestamp():
                raise ValueError("daily time boundaries overlap")
            if first.end_place_id != second.start_place_id:
                raise ValueError("daily boundaries teleport between nights")
        for edge in self.precedence:
            if edge.before not in ids or edge.after not in ids or edge.before == edge.after:
                raise ValueError("precedence must refer to distinct existing candidates")
        return self


class RouteEvidence(PlanningModel):
    """Server-owned response from one actual map-supplier route request."""

    id: str
    supplier: Literal["google", "amap"]
    from_place_id: str
    to_place_id: str
    origin: tuple[float, float]
    destination: tuple[float, float]
    mode: TravelMode
    requested_departure: AwareDatetime
    fetched_at: AwareDatetime
    duration_seconds: int = Field(gt=0)
    distance_meters: int = Field(ge=0)
    polyline: str
    response_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    time_model: Literal["static", "departure_specific", "current_estimate"]


class ScheduledAction(PlanningModel):
    """One fully timed state transition or visit in an execution witness."""

    id: str
    kind: Literal["travel", "visit", "wait"]
    from_place_id: str
    to_place_id: str
    start: AwareDatetime
    end: AwareDatetime
    candidate_id: str | None = None
    route_id: str | None = None
    mode: TravelMode | None = None
    cost_cents: int | None = Field(default=0, ge=0)


class ScheduledDay(PlanningModel):
    """A day's continuous witness, including explicitly represented waiting."""

    date: date
    actions: list[ScheduledAction]


class ExecutionRecord(PlanningModel):
    """Persist the contract and evidence with the editable trip, not in a prompt."""

    problem: PlanningProblem
    routes: dict[str, RouteEvidence]
    schedule: list[ScheduledDay]
    omitted_candidates: list[str]
    scope: str = (
        "Feasible witness over supplied candidates and recorded evidence; not global optimum"
    )


class ExecutionCheck(PlanningModel):
    """Independent constraint-checking result, distinct from map render readiness."""

    status: Literal["not_configured", "feasible", "invalid"]
    revision: str | None = None
    issues: list[str] = Field(default_factory=list)
    visited_candidates: list[str] = Field(default_factory=list)
    total_cost_cents: int | None = None
    known_cost_cents: int = 0
    scope: str = "Modeled constraints and supplied availability/cost evidence, not live inventory"


class PlanningOutcome(PlanningModel):
    """Stable orchestration outcomes without conflating missing evidence and no solution."""

    status: Literal[
        "feasible",
        "not_found",
        "evidence_incomplete",
        "search_exhausted",
        "revision_conflict",
        "weather_checked",
        "preview",
    ]
    revision: str
    run_id: str
    suggestions: list[str] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)
    available_minutes: int | None = None
    spare_minutes: int | None = None
    issues: list[str] = Field(default_factory=list)
    provider_calls: int = 0
    cache_hits: int = 0
    check: ExecutionCheck | None = None
    render_ready: bool = False
    readiness_issues: list[str] = Field(default_factory=list)
    omitted_candidates: list[str] = Field(default_factory=list)


def utc_seconds(value: datetime) -> int:
    """Convert an aware instant to an integral UTC timestamp.

    Args:
        value: Timezone-aware instant.

    Returns:
        int: UTC seconds suitable for arithmetic across time zones and DST.
    """
    return int(value.timestamp())
