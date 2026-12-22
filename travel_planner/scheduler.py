"""Event-driven construction of feasible trajectories using actual route requests."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from travel_planner.planning_models import (
    DayBoundary,
    ExecutionRecord,
    Luggage,
    PlanningProblem,
    RouteEvidence,
    ScheduledAction,
    ScheduledDay,
    TravelMode,
)
from travel_planner.planning_routes import RouteOracle


@dataclass(frozen=True)
class SearchState:
    """Physical resources and task history needed for the next transition."""

    place: str
    instant: int
    vehicle: str | None
    visited: frozenset[str]
    spent: int
    bags: Luggage | None = None


def instant(value: int) -> datetime:
    """Construct an absolute UTC instant without local-clock arithmetic.

    Args:
        value: UTC seconds.

    Returns:
        datetime: Timezone-aware UTC time.
    """
    return datetime.fromtimestamp(value, UTC)


class TrajectorySearch:
    """Backtrack over a finite candidate bank; never claim global optimality."""

    def __init__(
        self, problem: PlanningProblem, oracle: RouteOracle, *, max_nodes: int = 50_000
    ) -> None:
        """Bind an immutable contract and routing oracle.

        Args:
            problem: Typed boundary states, visits and constraints.
            oracle: Actual supplier-response acquisition and cache.
            max_nodes: Search-state budget; exhaustion is reported, never infeasibility.
        """
        self.problem = problem
        self.oracle = oracle
        self.max_nodes = max_nodes
        self.nodes = 0
        self.issues: set[str] = set()
        self.required = {candidate.id for candidate in problem.candidates if candidate.required}
        self.candidates = sorted(
            problem.candidates,
            key=lambda candidate: (
                min(window.end.timestamp() for window in candidate.windows),
                -candidate.utility,
                candidate.id,
            ),
        )

    def solve(self) -> ExecutionRecord | None:
        """Construct a full continuous witness, returning no false infeasibility proof.

        Returns:
            ExecutionRecord | None: The first feasible preference-ordered witness.
        """
        day: DayBoundary = self.problem.days[0]
        initial = SearchState(
            day.start_place_id,
            int(day.start.timestamp()),
            day.vehicle_place_id,
            frozenset(),
            self.problem.fixed_cost_cents,
            day.luggage,
        )
        result: tuple[list[ScheduledDay], SearchState] | None = self._day(
            0, initial, [], frozenset()
        )
        if result is None:
            return None
        schedule, final = result
        used: set[str] = {
            action.route_id for day in schedule for action in day.actions if action.route_id
        }
        return ExecutionRecord(
            problem=self.problem,
            routes={key: route for key, route in self.oracle.routes.items() if key in used},
            schedule=schedule,
            omitted_candidates=sorted(
                candidate.id
                for candidate in self.problem.candidates
                if candidate.id not in final.visited
            ),
        )

    def _affordable(self, spent: int) -> bool:
        """Apply the recorded total budget when one is configured.

        Args:
            spent: Accumulated recorded cost in integer cents.

        Returns:
            bool: Whether the cost remains within the contract.
        """
        return self.problem.budget_cents is None or spent <= self.problem.budget_cents

    def _move(
        self, state: SearchState, target: str, mode: TravelMode, day: DayBoundary
    ) -> tuple[SearchState, list[ScheduledAction]] | None:
        """Advance through a physical route without moving a parked private vehicle.

        Args:
            state: Current physical and task state.
            target: Destination place ID.
            mode: Requested transport mode.
            day: Current daily boundary and explicit cost evidence.

        Returns:
            tuple | None: Updated state and travel action, or an unresolved move.
        """
        if state.place == target:
            return state, []
        if mode == "driving" and state.vehicle != state.place:
            return None
        cost: int | None = day.transport_cost_cents.get(mode, 0 if mode == "walking" else None)
        if cost is None and self.problem.budget_cents is not None:
            self.issues.add(f"transport_cost_missing:{day.date}:{mode}")
            return None
        if not self._affordable(state.spent + (cost or 0)):
            return None
        route: RouteEvidence | None = self.oracle.get(
            state.place, target, mode, instant(state.instant)
        )
        if route is None:
            return None
        limit: int | None = state.bags.walk_limit if state.bags else None
        if mode == "walking" and limit is not None and route.distance_meters > limit:
            self.issues.add(f"luggage_walk_limit:{state.place}:{target}:{limit}")
            return None
        end: int = state.instant + route.duration_seconds
        if end > int(day.end_by.timestamp()):
            return None
        action = ScheduledAction(
            id=f"move-{route.id[:16]}-{state.instant}",
            kind="travel",
            from_place_id=state.place,
            to_place_id=target,
            start=instant(state.instant),
            end=instant(end),
            route_id=route.id,
            mode=mode,
            cost_cents=cost,
        )
        return (
            replace(
                state,
                place=target,
                instant=end,
                vehicle=target if mode == "driving" else state.vehicle,
                spent=state.spent + (cost or 0),
            ),
            [action],
        )

    def _day(
        self,
        day_index: int,
        state: SearchState,
        actions: list[ScheduledAction],
        meals: frozenset[str],
    ) -> tuple[list[ScheduledDay], SearchState] | None:
        """Explore visits and only finish a day when its terminal state is feasible.

        Args:
            day_index: Index of the boundary currently being planned.
            state: Current absolute-time physical state.
            actions: Witness prefix within this day.
            meals: Meal slots covered in this day.

        Returns:
            tuple | None: Completed remaining days and final state, if found.
        """
        self.nodes += 1
        if self.nodes > self.max_nodes:
            self.issues.add("search_node_limit")
            return None
        day: DayBoundary = self.problem.days[day_index]
        if not self._affordable(state.spent):
            return None
        for candidate in self.candidates:
            if (
                candidate.required
                and candidate.id not in state.visited
                and all(
                    window.end.timestamp() < state.instant + candidate.duration_seconds
                    for window in candidate.windows
                )
            ):
                return None
        for candidate in self.candidates:
            if candidate.id in state.visited:
                continue
            if state.bags and state.bags.carried and not candidate.bags_allowed:
                continue
            if candidate.luggage_after and not (state.bags or Luggage(pieces=0)).can_change(
                candidate.luggage_after, candidate.place_id
            ):
                continue
            if any(
                edge.after == candidate.id and edge.before not in state.visited
                for edge in self.problem.precedence
            ):
                continue
            if candidate.cost_cents is None and self.problem.budget_cents is not None:
                self.issues.add(f"candidate_cost_missing:{candidate.id}")
                continue
            relevant = [
                window
                for window in candidate.windows
                if window.start.timestamp() < day.end_by.timestamp()
                and window.end.timestamp() >= state.instant + candidate.duration_seconds
            ]
            if not relevant:
                continue
            for mode in self._modes(state, candidate.place_id, day):
                moved = self._move(state, candidate.place_id, mode, day)
                if moved is None:
                    continue
                arrived, movement = moved
                for window in relevant:
                    start: int = max(arrived.instant, int(window.start.timestamp()))
                    deadline: int = min(int(window.end.timestamp()), int(day.end_by.timestamp()))
                    if candidate.meal is not None:
                        requirement = next(
                            (meal for meal in day.meals if meal.slot == candidate.meal), None
                        )
                        if requirement is not None:
                            start = max(start, int(requirement.start.timestamp()))
                            deadline = min(deadline, int(requirement.end.timestamp()))
                    end: int = start + candidate.duration_seconds
                    if end > deadline:
                        continue
                    extension: list[ScheduledAction] = list(movement)
                    if start > arrived.instant:
                        extension.append(self._wait(candidate.place_id, arrived.instant, start))
                    extension.append(
                        ScheduledAction(
                            id=candidate.source_item_id or f"visit-{candidate.id}",
                            kind="visit",
                            from_place_id=candidate.place_id,
                            to_place_id=candidate.place_id,
                            start=instant(start),
                            end=instant(end),
                            candidate_id=candidate.id,
                            cost_cents=candidate.cost_cents,
                        )
                    )
                    updated = replace(
                        arrived,
                        instant=end,
                        visited=arrived.visited | {candidate.id},
                        bags=candidate.luggage_after or arrived.bags,
                        spent=arrived.spent + (candidate.cost_cents or 0),
                    )
                    covered: frozenset[str] = meals | (
                        {candidate.meal} if candidate.meal is not None else set()
                    )
                    result = self._day(day_index, updated, actions + extension, covered)
                    if result is not None:
                        return result
        if not {meal.slot for meal in day.meals} <= meals:
            return None
        for mode in self._modes(state, day.end_place_id, day):
            moved = self._move(state, day.end_place_id, mode, day)
            if moved is None:
                continue
            final, movement = moved
            if day.vehicle_end_place_id is not None and final.vehicle != day.vehicle_end_place_id:
                continue
            prefix = actions + movement
            if final.instant < int(day.end_by.timestamp()):
                prefix.append(self._wait(final.place, final.instant, int(day.end_by.timestamp())))
            completed = ScheduledDay(date=day.date, actions=prefix)
            if day_index == len(self.problem.days) - 1:
                if self.required <= final.visited:
                    return [completed], final
                continue
            following: DayBoundary = self.problem.days[day_index + 1]
            if (
                following.vehicle_place_id is not None
                and following.vehicle_place_id != final.vehicle
            ):
                continue
            if (
                following.luggage
                and final.bags
                and not final.bags.can_change(following.luggage, following.start_place_id)
            ):
                continue
            next_state = replace(
                final,
                bags=following.luggage or final.bags,
                place=following.start_place_id,
                instant=int(following.start.timestamp()),
            )
            tail = self._day(day_index + 1, next_state, [], frozenset())
            if tail is not None:
                days, final_state = tail
                return [completed, *days], final_state
        return None

    @staticmethod
    def _modes(state: SearchState, target: str, day: DayBoundary) -> list[TravelMode]:
        """Branch over transport only when a movement actually happens.

        Args:
            state: Current physical state.
            target: Next place ID.
            day: Current daily boundary.

        Returns:
            list[TravelMode]: Modes worth exploring for this transition.
        """
        return day.modes[:1] if state.place == target else list(day.modes)

    @staticmethod
    def _wait(place: str, start: int, end: int) -> ScheduledAction:
        """Represent waiting/rest explicitly without changing physical resources.

        Args:
            place: Current location.
            start: Beginning UTC seconds.
            end: Ending UTC seconds.

        Returns:
            ScheduledAction: A stationary continuous-time action.
        """
        return ScheduledAction(
            id=f"wait-{start}-{end}",
            kind="wait",
            from_place_id=place,
            to_place_id=place,
            start=instant(start),
            end=instant(end),
        )
