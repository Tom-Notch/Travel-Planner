"""Revision-aware construction and commit of execution-checked itineraries.

Each request obtains real route evidence, searches for a continuous witness,
re-checks it independently and commits once by compare-and-swap. Progress is
checkpointed privately under ``plans/output/planning-runs``; resuming inspects
the current revision instead of replaying writes.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from travel_planner.config import Settings
from travel_planner.execution import check_execution, render_schedule
from travel_planner.mcp_workflow import (
    DraftDay,
    DraftItem,
    DraftTrip,
    PlanView,
    WorkflowError,
    lodging_by_night,
    require_id,
)
from travel_planner.models import Base, BookingStatus, Day, ItemType, ReservationType
from travel_planner.pipeline import PlanPipeline, Provider, ProviderChoice
from travel_planner.planning_models import (
    ExecutionCheck,
    ExecutionRecord,
    PlanningOutcome,
    PlanningProblem,
    RouteEvidence,
)
from travel_planner.planning_routes import RouteFetcher, RouteOracle, fetch_map_route
from travel_planner.scheduler import TrajectorySearch

DEFAULT_MAX_SEARCH_NODES: int = 50_000


def _atomic_write(path: Path, text: str) -> None:
    """Publish a checkpoint file without exposing partially written content.

    Args:
        path: Destination file.
        text: Complete file content.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor: int
    name: str
    descriptor, name = tempfile.mkstemp(prefix=".run-", dir=path.parent)
    temporary: Path = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class PlanningRun:
    """Private checkpoint of one request: problem, route evidence, stages, outcome."""

    def __init__(self, run_id: str, directory: Path) -> None:
        """Bind a run identifier to its workspace-contained directory.

        Args:
            run_id: Fingerprint of plan, base revision and problem.
            directory: Checkpoint directory under ``plans/output/planning-runs``.
        """
        self.run_id = run_id
        self.directory = directory

    def save_problem(self, problem: PlanningProblem) -> None:
        """Record the exact input contract once.

        Args:
            problem: Validated planning problem.
        """
        path: Path = self.directory / "problem.json"
        if not path.exists():
            _atomic_write(path, problem.model_dump_json(indent=2))

    def routes(self) -> dict[str, RouteEvidence]:
        """Load previously acquired evidence, skipping anything that fails validation.

        Returns:
            dict[str, RouteEvidence]: Evidence keyed by request fingerprint.
        """
        path: Path = self.directory / "routes.json"
        if not path.is_file():
            return {}
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        routes: dict[str, RouteEvidence] = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                try:
                    evidence: RouteEvidence = RouteEvidence.model_validate(value)
                except ValidationError:
                    continue
                if evidence.id == key:
                    routes[key] = evidence
        return routes

    def save_routes(self, routes: dict[str, RouteEvidence]) -> None:
        """Persist completed provider work immediately so interruption loses nothing.

        Args:
            routes: All evidence acquired so far in this run.
        """
        payload: dict[str, Any] = {
            key: value.model_dump(mode="json") for key, value in sorted(routes.items())
        }
        _atomic_write(self.directory / "routes.json", json.dumps(payload, indent=2))

    def event(self, stage: str, **details: Any) -> None:
        """Append one stage event; events are diagnostic and never replayed.

        Args:
            stage: Stage name.
            **details: JSON-serializable, credential-free details.
        """
        self.directory.mkdir(parents=True, exist_ok=True)
        line: str = json.dumps(
            {"at": datetime.now(UTC).isoformat(), "stage": stage, **details}, sort_keys=True
        )
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as output:
            output.write(line + "\n")
            output.flush()
            os.fsync(output.fileno())

    def outcome(self) -> PlanningOutcome | None:
        """Return the committed outcome of this run, if one was recorded.

        Returns:
            PlanningOutcome | None: Committed result, or None.
        """
        path: Path = self.directory / "outcome.json"
        if not path.is_file():
            return None
        try:
            return PlanningOutcome.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            return None

    def save_outcome(self, outcome: PlanningOutcome) -> None:
        """Record the committed result for idempotent resumption.

        Args:
            outcome: Feasible committed outcome.
        """
        _atomic_write(self.directory / "outcome.json", outcome.model_dump_json(indent=2))

    def save_intent(self, draft: DraftTrip) -> None:
        """Persist desired content before committing, permitting lost-ACK reconciliation.

        Args:
            draft: Complete independently checked proposal.
        """
        digest = hashlib.sha256(
            json.dumps(draft.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()
        _atomic_write(self.directory / "intent.json", json.dumps({"digest": digest}))

    def matches_intent(self, draft: DraftTrip) -> bool:
        """Check whether an interrupted commit already produced the current draft.

        Args:
            draft: Current persisted draft, reread before any replay.

        Returns:
            bool: Whether its complete content equals the pre-commit intent.
        """
        path = self.directory / "intent.json"
        if not path.is_file():
            return False
        digest = hashlib.sha256(
            json.dumps(draft.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()
        return bool(json.loads(path.read_text()).get("digest") == digest)


class PlanOrchestrator:
    """Find, check and commit an execution witness for one explicit draft."""

    def __init__(
        self,
        pipeline: PlanPipeline,
        *,
        route_fetcher: RouteFetcher | None = None,
        max_search_nodes: int = DEFAULT_MAX_SEARCH_NODES,
    ) -> None:
        """Reuse the pipeline's workspace, settings and server-owned network policy.

        Args:
            pipeline: Workspace-bound pipeline (store, settings, provider policy).
            route_fetcher: Actual provider adapter or an explicitly injected test double.
            max_search_nodes: Search-state budget per request.
        """
        self.pipeline = pipeline
        self.store = pipeline.store
        self.route_fetcher = route_fetcher or fetch_map_route
        self.max_search_nodes = max_search_nodes

    def _run(
        self,
        plan_id: str,
        revision: str,
        problem: PlanningProblem,
        provider: ProviderChoice = "auto",
    ) -> PlanningRun:
        """Derive a deterministic run so retries of the same request resume it.

        Args:
            plan_id: Explicit plan identifier.
            revision: Base revision the request was made against.
            problem: Planning problem.
            provider: Provider choice, part of request identity.

        Returns:
            PlanningRun: Checkpoint handle.
        """
        fingerprint: str = hashlib.sha256(
            json.dumps(
                {
                    "plan_id": plan_id,
                    "revision": revision,
                    "problem": problem.model_dump(mode="json"),
                    "provider": provider,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()[:24]
        directory: Path = self.store._contained(
            self.store.workspace / "plans" / "output" / "planning-runs" / plan_id / fingerprint
        )
        return PlanningRun(fingerprint, directory)

    @staticmethod
    def _admit(draft: DraftTrip, problem: PlanningProblem) -> None:
        """Reconcile the problem with the draft's places, dates and lodging nights.

        Args:
            draft: Current draft.
            problem: Proposed planning problem.

        Raises:
            WorkflowError: When the problem contradicts the draft.
        """
        issues: list[str] = []
        references: set[str] = {candidate.place_id for candidate in problem.candidates}
        for boundary in problem.days:
            references |= {boundary.start_place_id, boundary.end_place_id}
            if boundary.vehicle_place_id is not None:
                references.add(boundary.vehicle_place_id)
            if boundary.vehicle_end_place_id is not None:
                references.add(boundary.vehicle_end_place_id)
            if not draft.metadata.start_date <= boundary.date <= draft.metadata.end_date:
                issues.append(f"day {boundary.date}: outside trip dates")
        issues.extend(
            f"place {reference!r}: not in draft places"
            for reference in sorted(references)
            if reference not in draft.places
        )
        issues.extend(
            f"place {reference!r}: confirmed coordinates missing"
            for reference in sorted(references)
            if reference in draft.places
            and (draft.places[reference].lat is None or draft.places[reference].lng is None)
        )
        planned: set[date] = {boundary.date for boundary in problem.days}
        expected = {
            draft.metadata.start_date + timedelta(days=offset)
            for offset in range((draft.metadata.end_date - draft.metadata.start_date).days + 1)
        }
        if planned != expected:
            issues.append("daily boundaries must cover every trip date")
        issues.extend(
            f"day {day.date}: existing itinerary day is not covered by the problem"
            for day in draft.days
            if day.date not in planned
        )
        lodging: dict[date, str]
        lodging, _, _ = lodging_by_night(draft)
        for boundary in problem.days:
            before: str | None = lodging.get(boundary.date - timedelta(days=1))
            tonight: str | None = lodging.get(boundary.date)
            if before is not None and boundary.start_place_id != before:
                issues.append(f"day {boundary.date}: must start at last night's lodging {before!r}")
            if tonight is not None and boundary.end_place_id != tonight:
                issues.append(f"day {boundary.date}: must end at tonight's lodging {tonight!r}")
            for slot, hour in (("lunch", 12), ("dinner", 19)):
                at = datetime.combine(boundary.date, time(hour), ZoneInfo(boundary.timezone))
                if (
                    boundary.start.timestamp() <= at.timestamp() < boundary.end_by.timestamp()
                    and slot not in {meal.slot for meal in boundary.meals}
                ):
                    issues.append(f"day {boundary.date}: missing {slot} requirement")
        candidates = {
            candidate.source_item_id or candidate.id: candidate for candidate in problem.candidates
        }
        reservations = {
            candidate.reservation_id: candidate
            for candidate in problem.candidates
            if candidate.reservation_id is not None
        }
        for day in draft.days:
            for item in day.items:
                if item.booking_status not in {
                    BookingStatus.RESERVED,
                    BookingStatus.CONFIRMED,
                    BookingStatus.COMPLETED,
                }:
                    continue
                candidate = candidates.get(item.id)
                if candidate is None or item.type in {ItemType.FLIGHT, ItemType.TRANSIT}:
                    issues.append(
                        f"locked item {item.id}: explicit candidate/transport model required"
                    )
                    continue
                if not candidate.required or candidate.place_id != item.place_id:
                    issues.append(f"locked item {item.id}: preserve required status and place")
                locked_start = item.scheduled_start
                if (
                    locked_start is None
                    and item.time_window is not None
                    and item.time_window.start is not None
                ):
                    locked_start = datetime.combine(
                        day.date, item.time_window.start, ZoneInfo(day.primary_timezone)
                    )
                if locked_start is None or not all(
                    window.start.timestamp() == locked_start.timestamp()
                    and window.end.timestamp()
                    == locked_start.timestamp() + candidate.duration_seconds
                    for window in candidate.windows
                ):
                    issues.append(f"locked item {item.id}: preserve the exact booked time window")
        recorded_fixed_cost = 0
        for reservation in draft.reservations:
            if reservation.type in {ReservationType.ACTIVITY, ReservationType.RESTAURANT}:
                candidate = reservations.get(reservation.id)
                if candidate is None or not candidate.required:
                    issues.append(f"reservation {reservation.id}: required candidate missing")
            elif reservation.type in {ReservationType.FLIGHT, ReservationType.TRANSIT}:
                issues.append(f"reservation {reservation.id}: explicit transport model required")
            elif reservation.type == ReservationType.RENTAL_CAR:
                issues.append(f"reservation {reservation.id}: rental pickup/dropoff model required")
            else:
                price = reservation.cost_total
                if price is None and reservation.cost_per_person is not None:
                    price = reservation.cost_per_person * max(1, len(draft.people))
                if price is not None:
                    recorded_fixed_cost += round(price * 100)
                elif problem.budget_cents is not None:
                    issues.append(f"reservation {reservation.id}: cost missing under total budget")
        if problem.fixed_cost_cents < recorded_fixed_cost:
            issues.append("fixed costs omit recorded lodging/rental/other reservation prices")
        if draft.budget.total_ceiling_usd is not None and (
            problem.budget_cents is None
            or problem.budget_cents > round(draft.budget.total_ceiling_usd * 100)
        ):
            issues.append("planning budget must preserve the trip's total ceiling")
        if issues:
            raise WorkflowError("invalid_problem: " + "; ".join(issues))

    @staticmethod
    def _apply(draft: DraftTrip, record: ExecutionRecord) -> DraftTrip:
        """Replace planned days' items with the rendered witness, keeping day notes.

        Args:
            draft: Current draft.
            record: Server-built execution witness.

        Returns:
            DraftTrip: Proposed draft carrying the witness as its execution contract.
        """
        existing: dict[date, DraftDay] = {day.date: day for day in draft.days}
        rendered: list[Day] = render_schedule(record)
        days: list[DraftDay] = []
        day: Day
        for day in rendered:
            items: list[DraftItem] = [
                DraftItem.model_validate(item.model_dump()) for item in day.items
            ]
            base: DraftDay | None = existing.get(day.date)
            days.append(
                base.model_copy(
                    update={"items": items, "primary_timezone": day.primary_timezone}, deep=True
                )
                if base is not None
                else DraftDay.model_validate({**day.model_dump(), "items": items})
            )
        proposed = draft.model_copy(update={"days": days, "execution": record}, deep=True)
        lodging, _, _ = lodging_by_night(proposed)
        for boundary in record.problem.days:
            if boundary.date < proposed.metadata.end_date and boundary.date not in lodging:
                place = proposed.places[boundary.end_place_id]
                proposed.bases.append(
                    Base(name=place.name, nights=[boundary.date], place_ref=place.id)
                )
        return proposed

    def orchestrate(
        self,
        plan_id: str,
        expected_revision: str,
        problem: PlanningProblem,
        provider: ProviderChoice = "auto",
    ) -> PlanningOutcome:
        """Construct, independently check and commit an executable itinerary.

        Args:
            plan_id: Explicit plan identifier.
            expected_revision: Revision the caller last observed.
            problem: Daily boundaries, candidates and constraints.
            provider: Routing supplier, or "auto".

        Returns:
            PlanningOutcome: Feasible commit, or why none was produced.

        Raises:
            WorkflowError: On structurally invalid drafts or contradictory problems.
        """
        require_id(plan_id)
        run: PlanningRun = self._run(plan_id, expected_revision, problem, provider)
        current: PlanView = self.store.get(plan_id)
        finished: PlanningOutcome | None = run.outcome()
        if finished is not None and finished.revision == current.revision:
            return finished
        if current.revision != expected_revision:
            if run.matches_intent(current.draft):
                recovered_check = check_execution(current.draft)
                if recovered_check.status == "feasible":
                    recovered = PlanningOutcome(
                        status="feasible",
                        revision=current.revision,
                        run_id=run.run_id,
                        check=recovered_check,
                        omitted_candidates=current.draft.execution.omitted_candidates
                        if current.draft.execution
                        else [],
                    )
                    run.save_outcome(recovered)
                    return recovered
            run.event("revision_conflict", observed=current.revision)
            return PlanningOutcome(
                status="revision_conflict",
                revision=current.revision,
                run_id=run.run_id,
                issues=["draft changed after expected_revision; reread and reconcile"],
            )
        if not current.validation.structure_valid:
            raise WorkflowError("invalid_draft: fix structural issues before orchestrating")
        self._admit(current.draft, problem)
        run.save_problem(problem)
        run.event("started", revision=expected_revision)
        settings: Settings = self.pipeline.settings()
        supplier: Provider | None = self.pipeline._provider(
            provider,
            settings,
            current.draft.metadata.primary_destination,
            current.draft.metadata.timezone_default,
        )
        known: dict[str, RouteEvidence] = dict(
            current.draft.execution.routes if current.draft.execution else {}
        )
        known.update(run.routes())
        oracle: RouteOracle = RouteOracle(
            current.draft.places,
            settings,
            supplier,
            allow_network=self.pipeline.allow_network,
            max_calls=self.pipeline.max_provider_calls,
            fetcher=self.route_fetcher,
            routes=known,
            on_evidence=lambda: run.save_routes(oracle.routes),
        )
        search: TrajectorySearch = TrajectorySearch(
            problem, oracle, max_nodes=self.max_search_nodes
        )
        record: ExecutionRecord | None = search.solve()
        gaps: list[str] = sorted(oracle.failures | search.issues)
        run.event(
            "searched",
            nodes=search.nodes,
            provider_calls=oracle.calls,
            cache_hits=oracle.cache_hits,
            issues=gaps,
            found=record is not None,
        )
        if record is None:
            outcome: PlanningOutcome = PlanningOutcome(
                status="evidence_incomplete" if gaps else "not_found",
                revision=current.revision,
                run_id=run.run_id,
                issues=gaps or ["no feasible trajectory over the supplied candidates"],
                provider_calls=oracle.calls,
                cache_hits=oracle.cache_hits,
            )
            run.event(outcome.status)
            return outcome
        proposed: DraftTrip = self._apply(current.draft, record)
        check: ExecutionCheck = check_execution(proposed)
        if check.status != "feasible":
            run.event("witness_rejected", issues=check.issues)
            return PlanningOutcome(
                status="not_found",
                revision=current.revision,
                run_id=run.run_id,
                issues=[f"witness_rejected: {issue}" for issue in check.issues],
                provider_calls=oracle.calls,
                cache_hits=oracle.cache_hits,
                check=check,
            )
        run.save_intent(proposed)
        try:
            published: PlanView = self.store.replace(
                plan_id, expected_revision, proposed, trusted_routes=True
            )
        except WorkflowError as exc:
            if not str(exc).startswith("revision_conflict"):
                raise
            observed: str = self.store.get(plan_id).revision
            run.event("revision_conflict", observed=observed)
            return PlanningOutcome(
                status="revision_conflict",
                revision=observed,
                run_id=run.run_id,
                issues=["draft changed during orchestration; evidence is checkpointed, retry"],
                provider_calls=oracle.calls,
                cache_hits=oracle.cache_hits,
            )
        outcome = PlanningOutcome(
            status="feasible",
            revision=published.revision,
            run_id=run.run_id,
            provider_calls=oracle.calls,
            cache_hits=oracle.cache_hits,
            check=check_execution(published.draft),
            omitted_candidates=record.omitted_candidates,
        )
        run.save_outcome(outcome)
        run.event("committed", revision=published.revision)
        return outcome

    def check(self, plan_id: str) -> ExecutionCheck:
        """Re-check the current revision against its execution contract, offline.

        Args:
            plan_id: Explicit plan identifier.

        Returns:
            ExecutionCheck: Findings for exactly the current revision.
        """
        return check_execution(self.store.get(plan_id).draft)
