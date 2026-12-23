"""MCP-facing preflight and local replanning on top of the existing plan pipeline."""

from __future__ import annotations

from travel_planner.change_set import Change
from travel_planner.config import Settings
from travel_planner.mcp_workflow import DraftTrip, PlanView, WorkflowError, validate_draft
from travel_planner.pipeline import PlanPipeline, ProviderChoice
from travel_planner.planning_models import PlanningOutcome
from travel_planner.planning_routes import RouteFetcher, RouteOracle, fetch_map_route
from travel_planner.replanning import Alternative, ReplanRequest, propose
from travel_planner.weather import WeatherRequest, refresh_weather


def field_operation(
    pipeline: PlanPipeline,
    plan_id: str,
    expected_revision: str,
    problem: ReplanRequest | WeatherRequest,
    provider: ProviderChoice = "auto",
    fetcher: RouteFetcher | None = None,
) -> PlanningOutcome:
    """Refresh the draft forecast or preview a bounded, reversible change.

    Args:
        pipeline: Workspace and server-owned network policy.
        plan_id: Selected plan.
        expected_revision: Expected source version.
        problem: Typed observation or preflight.
        provider: Supplier choice for new connections.
        fetcher: Optional route adapter.

    Returns:
        Weather coverage or ranked suggestions with the best change staged locally.
    """
    current: PlanView = pipeline.store.get(plan_id)
    if current.revision != expected_revision:
        raise WorkflowError("revision_conflict: read the current draft first")
    if not current.validation.structure_valid:
        raise WorkflowError("invalid_draft: resolve structural issues first")
    draft: DraftTrip = current.draft.model_copy(deep=True)
    issues: list[str]
    suggestions: list[str]
    calls: int
    if isinstance(problem, WeatherRequest):
        calls, issues, suggestions = refresh_weather(
            draft, problem, max_calls=pipeline.max_provider_calls if pipeline.allow_network else 0
        )
        if draft != current.draft:
            current = pipeline.store.replace(plan_id, expected_revision, draft)
        elif pipeline.store.get(plan_id).revision != expected_revision:
            raise WorkflowError("revision_conflict: forecast source changed")
        return PlanningOutcome(
            status="weather_checked" if not issues else "evidence_incomplete",
            revision=current.revision,
            run_id="weather",
            issues=issues,
            provider_calls=calls,
            render_ready=current.validation.render_ready,
            suggestions=suggestions,
            readiness_issues=current.validation.readiness_issues,
        )
    settings: Settings = pipeline.settings()
    oracle: RouteOracle = RouteOracle(
        draft.places,
        settings,
        pipeline._provider(
            provider, settings, draft.metadata.primary_destination, draft.metadata.timezone_default
        ),
        allow_network=pipeline.allow_network,
        max_calls=pipeline.max_provider_calls,
        fetcher=fetcher or fetch_map_route,
        routes=draft.execution.routes if draft.execution else {},
    )
    options: list[Alternative]
    minutes: int
    options, minutes, issues = propose(draft, problem, oracle)
    if pipeline.store.get(plan_id).revision != expected_revision:
        raise WorkflowError("revision_conflict: draft changed during routing")
    issues.extend(sorted(oracle.failures))
    if not options:
        return PlanningOutcome(
            status="evidence_incomplete" if oracle.failures else "not_found",
            run_id="",
            revision=current.revision,
            issues=issues,
            provider_calls=oracle.calls,
            available_minutes=minutes,
        )
    best: Alternative = options[0]
    changes: list[str] = next(
        day.changes for day in best.draft.days if day.completed_through == problem.after_id
    )
    token: str = Change(
        plan_id=plan_id, revision=current.revision, draft=best.draft, changes=changes
    ).save(pipeline.store)
    issues.extend("forecast needed: " + gap for gap in validate_draft(best.draft).forecast_gaps)
    return PlanningOutcome(
        status="preview",
        run_id=token,
        revision=current.revision,
        provider_calls=oracle.calls,
        available_minutes=minutes,
        spare_minutes=best.spare,
        issues=issues,
        changes=changes,
        render_ready=True,
        suggestions=[f"{v.title} · {v.spare} min spare" for v in options],
    )
