"""Official MCP SDK stdio transport for explicit travel planning workflows.

Install the optional ``mcp`` extra and pass an explicit absolute workspace.
No HTTP listener, implicit CWD state, or credential values. Enrichment is opt-in.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import yaml
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import MCPServerError, ResourceError, ToolError
from mcp.types import ToolAnnotations

from travel_planner.booking_search import BookingQuery, BookingSearchClient, BookingSearchResult
from travel_planner.decisions import CandidateScores, ConfiguredDecisions, JevDecisions
from travel_planner.field_workflow import field_operation
from travel_planner.mcp_workflow import (
    DEFAULT_WALK_MAX_METERS,
    AnchorResult,
    DraftStore,
    DraftTrip,
    PlanList,
    PlanView,
    ProviderStatus,
    ValidationReport,
    WorkflowError,
)
from travel_planner.models import TransitMode, TripMetadata
from travel_planner.orchestration import PlanOrchestrator
from travel_planner.pipeline import (
    PIPELINE_WORKFLOW,
    ActivationResult,
    BuildArtifact,
    PlaceResolution,
    PlanPipeline,
    ProviderChoice,
    RefreshResult,
)
from travel_planner.planning_models import (
    ExecutionCheck,
    PlanningOutcome,
    PlanningProblem,
    VisitCandidate,
)
from travel_planner.planning_routes import RouteFetcher as PlanningRouteFetcher
from travel_planner.replanning import ReplanRequest
from travel_planner.weather import WeatherRequest


@contextmanager
def _expected_errors(error_type: type[MCPServerError]) -> Iterator[None]:
    """Expose actionable precondition failures without leaking filesystem details.

    Args:
        error_type (type[MCPServerError]): MCP error class to raise.

    Yields:
        None: Control to the wrapped tool or resource body.

    Raises:
        MCPServerError: A sanitized ``error_type`` for expected failures.
    """
    try:
        yield
    except WorkflowError as exc:
        raise error_type(str(exc)) from exc
    except ValueError as exc:
        raise error_type("invalid_draft: local document failed schema/format validation") from exc
    except OSError as exc:
        raise error_type("storage_error: local document could not be read or written") from exc
    except (yaml.YAMLError, KeyError, TypeError, AttributeError) as exc:
        # Malformed legacy snapshots: report the class only, never document content.
        raise error_type(f"unreadable_plan: {type(exc).__name__}") from exc


def build_server(
    workspace: Path,
    *,
    allow_network: bool = False,
    max_provider_calls: int = 8,
    planning_route_fetcher: PlanningRouteFetcher | None = None,
) -> MCPServer[None]:
    """Bind tools to one explicit local workspace.

    Only the explicit ``plan_activate`` tool changes the UI's active snapshot.
    """
    pipeline: PlanPipeline = PlanPipeline(
        workspace,
        allow_network=allow_network,
        max_provider_calls=max_provider_calls,
    )
    store: DraftStore = pipeline.store
    orchestrator: PlanOrchestrator = PlanOrchestrator(
        pipeline, route_fetcher=planning_route_fetcher
    )
    server: MCPServer[None] = MCPServer(
        "travel-planner", instructions=PIPELINE_WORKFLOW, version="0.1.0", log_level="WARNING"
    )
    read: ToolAnnotations = ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
    write: ToolAnnotations = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    )
    network_read: ToolAnnotations = ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
    network_write: ToolAnnotations = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
    artifact_write: ToolAnnotations = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
    activation: ToolAnnotations = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=allow_network,
    )

    @server.tool(annotations=network_read)
    def booking_search(query: BookingQuery, refresh: bool = False) -> BookingSearchResult:
        """Research named-source flights, hotels, rentals and homes without booking.

        Exact-source selection, no silent Google substitution, booking or payment.
        Supported: Skyscanner flights, KAYAK hotels/cars, Airbnb homes and
        Trip.com hotel room/rate plans (one room). Trip.com is explicitly the
        international source, not a claim of domestic Ctrip inventory parity.
        Shenzhou cars use an official anonymous endpoint, no Apify credential:
        supply shenzhou_location city IDs and GCJ-02 pickup point, China-local
        clocks and CNY. Returned daily prices are not all-in rental totals.
        Pending means repeat this SAME query to resume, not that no offers exist.
        Refresh starts a new search only after a terminal previous run. Results
        include metadata.options and option_columns for the existing comparison
        table: merge metadata into the matching reservation via plan_replace_draft
        with a current revision, preserving other metadata and previous research.
        Listed candidates retain unverified fees/conditions and are not certified
        comparable merely because they carry a numeric price. Never change the
        active itinerary or chosen option merely to demonstrate access.

        Args:
            query: Explicit dates, airports/locations, occupancy and rental conditions.
            refresh: Refresh terminal research; actor sources consume free allowance.

        Returns:
            Resumable source research with honest unknowns and reusable table rows.
        """
        with _expected_errors(ToolError):
            if not allow_network:
                raise WorkflowError(
                    "network_disabled: booking research requires server network access"
                )
            cache = store._contained(store.workspace / "plans" / "cache" / "booking-search")
            return BookingSearchClient(
                pipeline.settings(), cache, max_calls=max_provider_calls
            ).search(query, refresh=refresh)

    @server.tool(annotations=read)
    def plan_list() -> PlanList:
        """List local snapshots and drafts, including unreadable entries; never fetch."""
        with _expected_errors(ToolError):
            return store.list()

    @server.tool(annotations=read)
    def plan_get(plan_id: str) -> PlanView:
        """Read an explicit plan's full draft, revision and readiness, even with missing routes."""
        with _expected_errors(ToolError):
            return store.get(plan_id)

    @server.tool(annotations=write)
    def plan_create(metadata: TripMetadata) -> PlanView:
        """Create a new offline draft with typed dates and IANA timezone; existing IDs fail."""
        with _expected_errors(ToolError):
            return store.create(metadata)

    @server.tool(annotations=write)
    def plan_replace_draft(plan_id: str, expected_revision: str, draft: DraftTrip) -> PlanView:
        """Atomically replace the whole draft if its revision matches; reread conflicts.

        Preserve untouched fields from plan_get. Typed transit may lack geometry,
        but dangling references, invalid dates/timezones and duplicate IDs fail.
        Existing snapshots are copied into independent drafts, never overwritten.
        Route geometry is server-owned: route_cache and item polyline, waypoints,
        distance_meters and duration_seconds are ignored here and carried over from
        the current revision while a leg is unchanged; only routes_refresh writes them.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision returned by the last plan_get/write.
            draft (DraftTrip): Full replacement draft.

        Returns:
            PlanView: The published draft, revision and validation.
        """
        with _expected_errors(ToolError):
            return store.replace(plan_id, expected_revision, draft)

    @server.tool(annotations=write)
    def plan_anchor_lodging(
        plan_id: str,
        expected_revision: str,
        mode: TransitMode = TransitMode.UBER,
        walk_max_meters: int = DEFAULT_WALK_MAX_METERS,
    ) -> AnchorResult:
        """Make every day start at last night's lodging and end at tonight's.

        Lodging per night comes from the plan's bases (nights + place_ref). Inserts
        a leg from the lodging to each day's first place when the day starts
        elsewhere, and a leg back when it ends elsewhere; legs within
        walk_max_meters walk, longer ones use mode. Inserted legs have no route
        yet: call routes_refresh next. Offline; revision-checked.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision returned by the last plan_get/write.
            mode (TransitMode): Mode for legs beyond walking distance.
            walk_max_meters (int): Straight-line walking threshold in meters.

        Returns:
            AnchorResult: The updated plan view and the inserted leg ids.
        """
        with _expected_errors(ToolError):
            return store.anchor_lodging(plan_id, expected_revision, mode, walk_max_meters)

    @server.tool(annotations=read)
    def plan_validate(plan_id: str) -> ValidationReport:
        """Check structure and route readiness offline; not live feasibility or availability."""
        with _expected_errors(ToolError):
            return store.get(plan_id).validation

    @server.tool(annotations=read)
    def provider_status() -> ProviderStatus:
        """Report only configured credential presence, not values or authentication; no network."""
        with _expected_errors(ToolError):
            return pipeline.provider_status()

    @server.tool(annotations=network_read)
    def place_resolve(
        query: str, region_hint: str = "", provider: ProviderChoice = "auto"
    ) -> PlaceResolution:
        """Explicit bounded geocode; returns unconfirmed evidence, never edits places.

        Network must be enabled by the server owner at startup. An unavailable
        result remains unknown; a top candidate requires independent/user confirmation.
        """
        with _expected_errors(ToolError):
            return pipeline.place_resolve(query, region_hint, provider)

    @server.tool(annotations=network_write)
    def routes_refresh(
        plan_id: str, expected_revision: str, provider: ProviderChoice = "auto"
    ) -> RefreshResult:
        """Refresh only missing/stale routes under a server-owned provider-call bound.

        This is the only tool that writes route geometry (route_cache and item
        polylines); plan_replace_draft cannot supply or delete it.

        Returns per-route outcomes. Unsupported modes and failures remain
        unresolved. A concurrent draft edit causes revision_conflict, not overwrite.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision the caller last observed.
            provider (ProviderChoice): Routing provider, or "auto".

        Returns:
            RefreshResult: Per-route outcomes, new revision and validation.
        """
        with _expected_errors(ToolError):
            return pipeline.routes_refresh(plan_id, expected_revision, provider)

    @server.tool(annotations=network_write)
    def plan_orchestrate(
        plan_id: str,
        expected_revision: str,
        problem: PlanningProblem | WeatherRequest | ReplanRequest,
        provider: ProviderChoice = "auto",
        retry_failed_routes: bool = False,
    ) -> PlanningOutcome:
        """Plan a trip, run a weather preflight or preview an on-trip revision.

        Set problem.operation=weather to refresh dated point forecasts and rank
        outdoor dates. Set operation=replan for a confirmed position and two anchors.
        Preview changes, issues, ranked suggestions and slack; plan_activate with
        change_id=run_id applies that exact proposal. No implicit activation.

        Code owns spatial/time continuity, meal coverage, required visits,
        precedence, budget and parked vehicles. The model supplies researched
        candidates, not fabricated routes. Network follows server startup policy.
        A run checkpoint preserves acquired evidence. Resume reconciles revisions;
        missing evidence is not a proof of infeasibility. Does not activate the UI.

        Args:
            plan_id: Explicit draft ID.
            expected_revision: Last observed draft revision.
            problem: Boundary states, researched candidate bank and constraints.
            provider: Map supplier or regional automatic choice.
            retry_failed_routes: Re-query prior supplier failures; ordinary resume skips them.

        Returns:
            PlanningOutcome: Feasible witness or actionable unresolved outcome.
        """
        with _expected_errors(ToolError):
            if isinstance(problem, (WeatherRequest, ReplanRequest)):
                return field_operation(
                    pipeline, plan_id, expected_revision, problem, provider, planning_route_fetcher
                )
            return orchestrator.orchestrate(
                plan_id,
                expected_revision,
                problem,
                provider,
                retry_failed_routes=retry_failed_routes,
            )

    @server.tool(annotations=network_read)
    def plan_score_candidates(
        preferences: str,
        candidates: list[VisitCandidate],
        backend: Literal["configured", "jev"] = "configured",
    ) -> CandidateScores:
        """Score preference fit, never availability, routes or feasibility.

        Args:
            preferences: User preference text, not a full conversation transcript.
            candidates: Known options with source descriptions.
            backend: Configured utilities or explicit server-authorized Jev calls.

        Returns:
            CandidateScores: Typed scores usable as planning candidate utilities.
        """
        with _expected_errors(ToolError):
            if backend == "configured":
                return ConfiguredDecisions().score(preferences, candidates)
            if not pipeline.allow_network:
                raise WorkflowError("network_disabled: enable server network access for Jev")
            try:
                return JevDecisions(pipeline.settings().TYPESAFE_API_KEY).score(
                    preferences, candidates
                )
            except ValueError as exc:
                raise WorkflowError(str(exc)) from None

    @server.tool(annotations=read)
    def plan_check_execution(plan_id: str) -> ExecutionCheck:
        """Independently check the current itinerary against its execution contract offline.

        Legacy plans return not_configured, never an unearned feasible label.

        Args:
            plan_id: Explicit draft or snapshot ID.

        Returns:
            ExecutionCheck: Constraint findings for current content.
        """
        with _expected_errors(ToolError):
            return orchestrator.check(plan_id)

    @server.tool(annotations=artifact_write)
    def plan_build(plan_id: str, expected_revision: str) -> BuildArtifact:
        """Build a render-ready revision offline into isolated local artifacts.

        Never changes active pointers or legacy snapshots. Rejects missing/stale
        route geometry and unresolved structure; makes no provider/network calls.
        """
        with _expected_errors(ToolError):
            return pipeline.plan_build(plan_id, expected_revision)

    @server.tool(annotations=activation)
    def plan_activate(
        plan_id: str,
        expected_revision: str,
        snapshot_name: str | None = None,
        change_id: str | None = None,
    ) -> ActivationResult:
        """Publish the final revision and prebuild both PDF languages at workflow end.

        Builds or reuses the revision artifact, copies its snapshot into
        plans/snapshots/<snapshot_name> (default: plan_id) and switches the UI's
        active pointer. Open browsers refresh by themselves. Refuses to replace a
        hand-maintained snapshot; choose another snapshot_name instead.
        With server-owned network access, prepares zh/en PDF guides before returning;
        check pdf_exports for ready/failed. Offline mode skips missing PDFs without
        provider calls. Retry activation to prepare failed exports; ready files are
        reused. Complete all edits and execution checks before this final step.

        Args:
            plan_id (str): Explicit plan identifier.
            expected_revision (str): Revision returned by the last plan_get/write.
            snapshot_name (str | None): Target snapshot name; defaults to plan_id.
            change_id: Optional preview run_id or previous activation undo_id.

        Returns:
            ActivationResult: Activated snapshot, previous pointer and validation.
        """
        with _expected_errors(ToolError):
            return pipeline.plan_activate(
                plan_id, expected_revision, snapshot_name, change_id=change_id
            )

    @server.resource("travel://plans", mime_type="application/json")
    def plans_resource() -> str:
        """Local plan index; read-only and offline."""
        with _expected_errors(ResourceError):
            return store.list().model_dump_json()

    @server.resource("travel://plans/{plan_id}", mime_type="application/json")
    def plan_resource(plan_id: str) -> str:
        """An explicit local plan draft and its current revision."""
        with _expected_errors(ResourceError):
            return store.get(plan_id).model_dump_json()

    @server.resource("travel://workflow", mime_type="text/plain")
    def workflow_resource() -> str:
        """Workflow contract, preconditions, conflict recovery and operation boundaries."""
        return PIPELINE_WORKFLOW

    @server.prompt()
    def plan_trip_workflow(plan_id: str | None = None) -> str:
        """Guide the host agent through explicit, validated, revision-aware planning."""
        selected: str = (
            f"Selected plan_id: {plan_id}.\n" if plan_id else "Select a plan_id first.\n"
        )
        return selected + PIPELINE_WORKFLOW

    return server


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="Travel-Planner MCP server (stdio only; offline by default)"
    )
    parser.add_argument(
        "--workspace", required=True, type=Path, help="Absolute repository/data root"
    )
    parser.add_argument(
        "--allow-network", action="store_true", help="Allow explicit bounded provider tools"
    )
    parser.add_argument(
        "--max-provider-calls",
        type=int,
        default=8,
        help="Maximum provider calls per enrichment operation (1-50; default 8)",
    )
    args: argparse.Namespace = parser.parse_args()
    try:
        server: MCPServer[None] = build_server(
            args.workspace,
            allow_network=args.allow_network,
            max_provider_calls=args.max_provider_calls,
        )
    except ValueError as exc:
        parser.error(str(exc))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
