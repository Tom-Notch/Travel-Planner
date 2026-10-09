"""Travel-Planner CLI."""

from __future__ import annotations

import ipaddress
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, cast

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from travel_planner import __version__
from travel_planner.config import (
    ALLOWED_TAILSCALE_LOGINS_ENV,
    OUTPUT_DIR,
    PLANS_ROOT,
    SNAPSHOTS_DIR,
    Settings,
    active_snapshot_dir,
)
from travel_planner.identity_gate import TAILSCALE_LOGIN_HEADER, parse_login_allowlist

if TYPE_CHECKING:
    from fastapi import FastAPI

# Importing the CLI stays side-effect free. Legacy commands load the repository
# .env into os.environ as main did (subprocesses such as the PDF renderer read
# MAP_READY_TIMEOUT_MS, PLAYWRIGHT_CHROMIUM_PATH and proxy/CA variables from it);
# explicit --workspace runs never promote that dotenv into process credentials.
_WORKSPACE_SCOPED_COMMANDS: frozenset[str] = frozenset({"build", "export"})


def _load_legacy_dotenv() -> None:
    """Populate ``os.environ`` from the repository ``.env`` for a legacy run."""
    load_dotenv()


app = typer.Typer(name="travel-planner", help="Locally-run trip planner.")
snapshot_app = typer.Typer(help="Manage trip plan snapshots.")
migrate_app = typer.Typer(help="One-shot migrations from sibling repos.")
export_app = typer.Typer(help="Export guidebooks and shareable artifacts.")
flights_app = typer.Typer(help="Search and cache flight prices.")
xhs_app = typer.Typer(help="Research Xiaohongshu/RedNote notes via Apify.")
route_app = typer.Typer(help="Fetch and verify real routes for the active plan.")
plan_app = typer.Typer(help="Author a plan: scaffold, then add places/days/items.")
place_app = typer.Typer(help="Add geocoded places to the active plan.")
day_app = typer.Typer(help="Add days to the active plan.")
item_app = typer.Typer(help="Add itinerary items to a day.")
guide_app = typer.Typer(help="Search travel guides via the best available provider.")
app.add_typer(snapshot_app, name="snapshot")
app.add_typer(migrate_app, name="migrate")
app.add_typer(export_app, name="export")
app.add_typer(flights_app, name="flights")
app.add_typer(xhs_app, name="xhs")
app.add_typer(route_app, name="route")
app.add_typer(plan_app, name="plan")
app.add_typer(place_app, name="place")
app.add_typer(day_app, name="day")
app.add_typer(item_app, name="item")
app.add_typer(guide_app, name="guide")


@app.callback()
def _root(ctx: typer.Context) -> None:
    """Load the legacy dotenv unless the command may be workspace-scoped.

    Args:
        ctx (typer.Context): Click context naming the invoked subcommand.
    """
    if ctx.invoked_subcommand not in _WORKSPACE_SCOPED_COMMANDS:
        _load_legacy_dotenv()


@export_app.callback()
def _export_root(ctx: typer.Context) -> None:
    """Load the legacy dotenv for export commands without a --workspace option.

    Args:
        ctx (typer.Context): Click context naming the invoked export command.
    """
    if ctx.invoked_subcommand != "pdf":
        _load_legacy_dotenv()


console = Console()


@app.command()
def version() -> None:
    """Print version + key status."""
    console.print(f"travel-planner [bold]{__version__}[/]")
    s = Settings()
    table = Table(title="Key status", show_header=True)
    table.add_column("Key")
    table.add_column("Status")
    pairs = [
        ("GOOGLE_MAPS_API_KEY", bool(s.GOOGLE_MAPS_API_KEY)),
        ("BAIDU_MAPS_AK", bool(s.BAIDU_MAPS_AK)),
        ("AMAP_JS_KEY", bool(s.AMAP_JS_KEY)),
        ("AMAP_SERVICE_KEY", bool(s.AMAP_SERVICE_KEY)),
        ("ANTHROPIC_API_KEY", bool(s.ANTHROPIC_API_KEY)),
        ("DUFFEL_API_KEY_LIVE", bool(s.DUFFEL_API_KEY_LIVE)),
        ("LITEAPI_API_KEY", bool(s.LITEAPI_API_KEY)),
        ("SERPAPI_API_KEY", bool(s.SERPAPI_API_KEY)),
        ("RAPIDAPI_KEY", bool(s.RAPIDAPI_KEY)),
        ("APIFY_TOKEN", bool(s.APIFY_TOKEN)),
    ]
    for name, present in pairs:
        table.add_row(name, "[green]present[/]" if present else "[yellow]blank → fallback[/]")
    console.print(table)


@app.command()
def init(
    snapshot_name: str = typer.Option("default", "--name", help="Snapshot name to create."),
) -> None:
    """Interactive 5-question setup. Writes plans/snapshots/<name>/trip.yaml."""
    from datetime import date

    from travel_planner.models import (
        Base,
        Budget,
        Day,
        Person,
        Trip,
        TripMetadata,
    )
    from travel_planner.storage import set_current_snapshot, write_trip

    snapshot_dir = SNAPSHOTS_DIR / snapshot_name
    if snapshot_dir.exists():
        if not typer.confirm(f"{snapshot_dir} exists. Overwrite?", default=False):
            raise typer.Abort

    title = typer.prompt("Trip title (e.g. 'Sample Family Trip')", default="My Trip")
    start_str = typer.prompt("Start date (YYYY-MM-DD)")
    end_str = typer.prompt("End date (YYYY-MM-DD)")
    primary_destination = typer.prompt("Primary destination (e.g. 'Honolulu, HI')")
    timezone = typer.prompt("Timezone (IANA, e.g. 'Pacific/Honolulu')", default="UTC")
    headcount = int(typer.prompt("How many people?", default="1"))

    start = date.fromisoformat(start_str)
    end = date.fromisoformat(end_str)
    days = [
        Day(date=start.fromordinal(start.toordinal() + n), timezone=timezone, items=[])
        for n in range((end - start).days + 1)
    ]
    people = [
        Person(id=f"p{i + 1}", name=f"Person {i + 1}", role="leader" if i == 0 else "traveler")
        for i in range(headcount)
    ]
    trip = Trip(
        metadata=TripMetadata(
            id=snapshot_name,
            title=title,
            start_date=start,
            end_date=end,
            primary_destination=primary_destination,
            timezone_default=timezone,
        ),
        people=people,
        bases=[Base(name=primary_destination, nights=[d.date for d in days[:-1]])],
        days=days,
        budget=Budget(),
    )
    write_trip(trip, snapshot_dir)
    set_current_snapshot(PLANS_ROOT, snapshot_name)
    console.print(f"[green]✓[/] Created snapshot [bold]{snapshot_name}[/]")
    console.print(f"  → {snapshot_dir}")
    console.print("Open in Claude Code and ask the planner to add items.")


@app.command()
def verify(
    strict: bool = typer.Option(
        True,
        "--strict/--no-strict",
        help="Exit non-zero when any surface leg lacks a real route.",
    ),
) -> None:
    """Prove every drawn connection is a real route (no straight-line fakes).

    Plane / train / subway are exempt (teleport modes). Every other transit leg
    must carry a real routed polyline whose endpoints match its places.
    """
    from travel_planner.route_guarantee import verify_snapshot_routes

    snapshot_dir = active_snapshot_dir()
    violations = verify_snapshot_routes(snapshot_dir)
    if not violations:
        console.print("[green]✓[/] route guarantee: every surface leg has a real route.")
        return
    console.print(
        f"[red]✗ route guarantee failed — {len(violations)} leg(s) without a real route:[/]"
    )
    for v in violations:
        console.print(f"  [red]•[/] {v}")
    if strict:
        raise typer.Exit(1)


@route_app.command("backfill")
def route_backfill(
    provider: str = typer.Option(
        "auto",
        "--provider",
        help="auto (region-detect) | google | amap.",
    ),
) -> None:
    """Fetch real driving/walking polylines for every surface leg (idempotent).

    First-class wrapper over the backfill that ``serve`` runs automatically, so
    an authoring agent can call one command instead of hand-drawing routes.
    """
    snapshot_dir = active_snapshot_dir()
    if provider == "auto":
        from travel_planner.polyline_backfill import auto_backfill

        filled, skipped = auto_backfill(snapshot_dir)
        console.print(f"[green]✓[/] route backfill: {filled} filled, {skipped} skipped.")
        return
    if provider not in ("google", "amap"):
        console.print("[red]--provider must be auto | google | amap[/]")
        raise typer.Exit(2)
    from typing import cast

    from travel_planner.polyline_backfill import backfill_snapshot

    backfill_snapshot(snapshot_dir, provider=cast("Literal['google', 'amap']", provider))
    console.print(f"[green]✓[/] route backfill done ({provider}).")


@route_app.command("verify")
def route_verify() -> None:
    """Alias for ``verify`` — prove every surface leg has a real route."""
    verify(strict=True)


@plan_app.command("new")
def plan_new(
    slug: str = typer.Argument(..., help="Snapshot slug, e.g. 'hokkaido-2026'."),
    title: str = typer.Option(..., "--title"),
    dest: str = typer.Option(..., "--dest", help="Primary destination."),
    start: str = typer.Option(..., "--start", help="ISO start date."),
    end: str = typer.Option(..., "--end", help="ISO end date."),
    timezone: str = typer.Option("Asia/Shanghai", "--tz"),
    currency: str = typer.Option("CNY", "--currency"),
) -> None:
    """Scaffold a new plan (valid trip.yaml + empty days/places) and make it active."""
    from travel_planner.authoring import AuthoringError, scaffold_plan

    try:
        snap = scaffold_plan(
            slug,
            title=title,
            destination=dest,
            start_date=start,
            end_date=end,
            timezone=timezone,
            currency=currency,
        )
    except (AuthoringError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/]")
        raise typer.Exit(1) from exc
    console.print(f"[green]✓[/] created plan [bold]{slug}[/] (active) at {snap}")


@place_app.command("add")
def place_add(
    place_id: str = typer.Argument(..., help="Place id/slug, e.g. 'sapporo-clock'."),
    name: str = typer.Option(..., "--name"),
    query: str = typer.Option(None, "--query", help="Geocoder query (default: --name)."),
    name_en: str = typer.Option(None, "--name-en"),
) -> None:
    """Geocode a place and write places/<id>.json — correct coords, no hand-editing."""
    from travel_planner.authoring import AuthoringError, add_place

    snap = active_snapshot_dir()
    try:
        place = add_place(snap, place_id, name=name, query=query, name_en=name_en)
    except (AuthoringError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/]")
        raise typer.Exit(1) from exc
    console.print(f"[green]✓[/] {place_id}: {place.lat:.5f},{place.lng:.5f} — {place.address}")


@day_app.command("add")
def day_add(
    day_date: str = typer.Argument(..., help="ISO date, e.g. '2026-08-01'."),
    title: str = typer.Option(None, "--title"),
    base: str = typer.Option(None, "--base"),
    timezone: str = typer.Option("Asia/Shanghai", "--tz"),
) -> None:
    """Create a validated, empty day."""
    from travel_planner.authoring import AuthoringError, add_day

    snap = active_snapshot_dir()
    try:
        add_day(snap, day_date, title=title, base=base, timezone=timezone)
    except (AuthoringError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/]")
        raise typer.Exit(1) from exc
    console.print(f"[green]✓[/] day {day_date} added")


@item_app.command("add")
def item_add(
    day_date: str = typer.Argument(..., help="ISO date of the day."),
    item_id: str = typer.Option(..., "--id"),
    title: str = typer.Option(..., "--title"),
    item_type: str = typer.Option(
        "activity",
        "--type",
        help="activity|transit|meal|lodging_check|flight|free_time|note",
    ),
    place: str = typer.Option(None, "--place", help="place_id for activities."),
    from_place: str = typer.Option(None, "--from", help="from_place_id (transit/flight)."),
    to_place: str = typer.Option(None, "--to", help="to_place_id (transit/flight)."),
    mode: str = typer.Option(None, "--mode", help="driving|walking|taxi|… (transit)."),
    start: str = typer.Option(None, "--start", help="HH:MM start."),
    end: str = typer.Option(None, "--end", help="HH:MM end."),
    notes: str = typer.Option("", "--notes"),
    tags: list[str] | None = typer.Option(  # noqa: B008
        None, "--tag", help="Repeatable."
    ),
) -> None:
    """Append a validated item; route geometry is filled later by `route backfill`."""
    from travel_planner.authoring import AuthoringError, add_item

    snap = active_snapshot_dir()
    item: dict[str, Any] = {
        "id": item_id,
        "type": item_type,
        "title": title,
        "notes": notes,
        "tags": tags or [],
    }
    if place:
        item["place_id"] = place
    if from_place:
        item["from_place_id"] = from_place
    if to_place:
        item["to_place_id"] = to_place
    if mode:
        item["mode"] = mode
    if start or end:
        tw: dict[str, str] = {}
        if start:
            tw["start"] = start if len(start) > 5 else f"{start}:00"
        if end:
            tw["end"] = end if len(end) > 5 else f"{end}:00"
        item["time_window"] = tw
    try:
        add_item(snap, day_date, item)
    except (AuthoringError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/]")
        raise typer.Exit(1) from exc
    console.print(f"[green]✓[/] item {item_id} added to {day_date}")


@guide_app.command("search")
def guide_search(
    keywords: list[str] = typer.Argument(  # noqa: B008
        ..., help="Search keywords."
    ),
    region: str = typer.Option("CN", "--region", help="CN | INTL."),
    max_pages: int = typer.Option(1, "--max-pages"),
    run: bool = typer.Option(False, "--run", help="Actually call the (possibly paid) provider."),
) -> None:
    """Search guide notes via the registry-selected provider for the region.

    Credential-gated: with no available provider it degrades to a note, not an
    error. Dry-run by default; pass --run to execute.
    """
    import travel_planner.providers as _providers  # noqa: F401 - registers on import
    from travel_planner.providers import registry

    providers = registry.available("guide", region=region)
    if not providers:
        console.print(
            f"[yellow]No available guide provider for region {region} "
            "(check keys via `travel-planner providers`).[/]"
        )
        return
    provider = providers[0]
    if not run:
        console.print(
            f"[dim]Would search [bold]{provider.id}[/] for {list(keywords)} "
            f"({max_pages} page(s)). Pass --run to execute (may cost $).[/]"
        )
        return
    notes = provider.search(list(keywords), max_pages=max_pages)  # type: ignore[attr-defined]
    console.print(f"[green]✓[/] {provider.id}: {len(notes)} note(s)")
    for note in notes[:20]:
        console.print(f"  • {note.title} — {note.url}")


@app.command("providers")
def providers_list() -> None:
    """List registered data providers + whether each has credentials."""
    import travel_planner.providers as _providers  # noqa: F401 - registers on import
    from travel_planner.providers import registry

    s = Settings()
    table = Table(title="Providers", show_header=True)
    for col in ("kind", "id", "regions", "available", "notes"):
        table.add_column(col)
    for kind in ("geo", "guide", "booking"):
        for provider in registry.all_of(kind):
            caps = provider.capabilities()
            avail = provider.is_available(s)
            table.add_row(
                kind,
                provider.id,
                ",".join(sorted(caps.regions)),
                "[green]yes[/]" if avail else "[yellow]no key[/]",
                caps.notes,
            )
    console.print(table)


def _stitch_connections(snapshot_dir: Path) -> None:
    """Fetch + cache a real driving route for every consecutive stop pair.

    Best-effort: any pair that can't be routed is left for the guarantee below
    to surface as a hard failure.
    """
    try:
        from travel_planner.connections import stitch_connections

        fetched, needed = stitch_connections(snapshot_dir)
        if needed:
            console.print(f"[dim]connections: {fetched} newly stitched, {needed} total needed[/]")
    except Exception as exc:  # noqa: BLE001 - surfaced by the guarantee below
        console.print(f"[yellow]connection stitch skipped: {exc}[/]")


def _enforce_route_guarantee(snapshot_dir: Path) -> None:
    """Hard-fail if any surface leg would render as a straight-line fake."""
    from travel_planner.route_guarantee import verify_snapshot_routes

    violations = verify_snapshot_routes(snapshot_dir)
    if violations:
        console.print(
            f"[red]✗ route guarantee failed — {len(violations)} leg(s) without a real route:[/]"
        )
        for v in violations:
            console.print(f"  [red]•[/] {v}")
        console.print("[yellow]Fix by running the polyline backfill, then retry.[/]")
        raise typer.Exit(1)


@app.command()
def build(
    open_browser: bool = typer.Option(False, "--open"),
    plan_id: str | None = typer.Option(None, "--plan", help="Explicit MCP draft/snapshot ID."),
    workspace: Annotated[
        Path | None, typer.Option("--workspace", help="Absolute data/repository root.")
    ] = None,
) -> None:
    """Build a validated explicit draft, or the legacy active snapshot."""
    from travel_planner.render.builder import build_static

    if plan_id is not None:
        from travel_planner.mcp_workflow import WorkflowError
        from travel_planner.pipeline import PlanPipeline

        if workspace is None:
            raise typer.BadParameter("--workspace is required with --plan")
        try:
            pipeline = PlanPipeline(workspace)
            current = pipeline.store.get(plan_id)
            artifact = pipeline.plan_build(plan_id, current.revision)
        except WorkflowError as exc:
            console.print(f"[red]✗ {exc}[/]")
            raise typer.Exit(1) from exc
        console.print(f"[green]✓[/] Built {artifact.index_html}")
        if open_browser:
            if shutil.which("open"):
                subprocess.run(["open", artifact.index_html], check=False)  # noqa: S603, S607
            elif shutil.which("xdg-open"):
                subprocess.run(["xdg-open", artifact.index_html], check=False)  # noqa: S603, S607
        return
    if workspace is not None:
        raise typer.BadParameter("--workspace requires an explicit --plan")
    _load_legacy_dotenv()
    snapshot_dir = active_snapshot_dir()
    _stitch_connections(snapshot_dir)
    _enforce_route_guarantee(snapshot_dir)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    build_static(snapshot_dir, OUTPUT_DIR)
    console.print(f"[green]✓[/] Built {OUTPUT_DIR}/index.html")
    if open_browser:
        index = OUTPUT_DIR / "index.html"
        if shutil.which("open"):
            subprocess.run(["open", str(index)], check=False)  # noqa: S603, S607
        elif shutil.which("xdg-open"):
            subprocess.run(["xdg-open", str(index)], check=False)  # noqa: S603, S607


_SERVER_IMPORT_PATH: Final[str] = "travel_planner.server:app"
# Open event streams never finish by themselves; cap how long a reload or Ctrl-C
# waits for in-flight responses before uvicorn cancels them.
_GRACEFUL_SHUTDOWN_SECONDS: Final[int] = 3
_GATE_PROBE_PATH: Final[str] = "/api/health"
_GATE_STATIC_PROBE_PATH: Final[str] = "/"


def _serve_allowlist(cli_logins: list[str] | None, settings: Settings) -> frozenset[str]:
    """Resolve the tailnet identity allowlist for this ``serve`` process.

    Args:
        cli_logins (list[str] | None): ``--allowed-tailscale-login`` values.
        settings (Settings): Process settings (environment and ``.env``).

    Returns:
        frozenset[str]: The CLI logins when any were given (they replace
        ``TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS``), else that variable's logins.
        Empty means the gate is off.

    Raises:
        typer.BadParameter: If the option was given but names no login, which
            would otherwise start the server silently ungated.
    """
    if not cli_logins:
        return settings.allowed_tailscale_logins
    logins: frozenset[str] = parse_login_allowlist(cli_logins)
    if not logins:
        raise typer.BadParameter(
            "give at least one non-empty login", param_hint="'--allowed-tailscale-login'"
        )
    return logins


def _is_loopback_host(host: str) -> bool:
    """Tell whether a bind address only accepts connections from this machine.

    Args:
        host (str): Host name or IP address to bind.

    Returns:
        bool: True for ``localhost`` and loopback IPv4/IPv6 addresses.
    """
    candidate: str = host.strip().strip("[]").lower()
    if candidate == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def _identity_gate_failures(server_app: FastAPI, logins: frozenset[str]) -> list[str]:
    """Probe the identity gate in-process, before any port is bound.

    Requests without the header or from an unknown login must get 403 (on the
    API and on the static UI path); every allowlisted login must get 200.

    Args:
        server_app (FastAPI): App about to be served.
        logins (frozenset[str]): Allowlist the gate must enforce.

    Returns:
        list[str]: One message per failed probe; empty when the gate enforces.
    """
    from fastapi.testclient import TestClient

    stranger: str = f"gate-self-test-{secrets.token_hex(8)}@invalid"
    probes: list[tuple[str, str, dict[str, str], int]] = [
        ("API request without an identity header", _GATE_PROBE_PATH, {}, 403),
        ("UI request without an identity header", _GATE_STATIC_PROBE_PATH, {}, 403),
        (
            "API request from a login outside the allowlist",
            _GATE_PROBE_PATH,
            {TAILSCALE_LOGIN_HEADER: stranger},
            403,
        ),
        *(
            (f"API request from {login}", _GATE_PROBE_PATH, {TAILSCALE_LOGIN_HEADER: login}, 200)
            for login in sorted(logins)
        ),
    ]
    failures: list[str] = []
    label: str
    path: str
    headers: dict[str, str]
    expected: int
    client: TestClient = TestClient(server_app, raise_server_exceptions=False)
    try:
        for label, path, headers, expected in probes:
            status: int = client.get(path, headers=headers).status_code
            if status != expected:
                failures.append(f"{label}: expected HTTP {expected}, got {status}")
    finally:
        client.close()
    return failures


def _build_server_app(logins: frozenset[str], host: str) -> FastAPI:
    """Create the app to serve; refuse to start a gate that would not enforce.

    Args:
        logins (frozenset[str]): Identity-gate allowlist; empty disables the gate.
        host (str): Address the server will bind.

    Returns:
        FastAPI: The app, already self-tested when the gate is on.

    Raises:
        typer.Exit: With code 1 when the gate is requested on a non-loopback
            host, or when the in-process self-test shows it is not enforcing.
    """
    if logins:
        if not _is_loopback_host(host):
            console.print(
                f"[red]✗ refusing to start: --host {host} is not a loopback address.[/] "
                "The identity gate trusts the Tailscale-User-Login header, which only "
                "`tailscale serve` can vouch for: bind 127.0.0.1 and publish with "
                "`tailscale serve` (never Funnel)."
            )
            raise typer.Exit(1)
        # Reload workers import the app afresh in a child process and read the
        # allowlist from the environment, exactly as create_app() does below.
        os.environ[ALLOWED_TAILSCALE_LOGINS_ENV] = ",".join(sorted(logins))
    from travel_planner import server

    server_app: FastAPI = server.create_app()
    if not logins:
        return server_app
    failures: list[str] = _identity_gate_failures(server_app, logins)
    failure: str
    if failures:
        console.print("[red]✗ refusing to start: the tailnet identity gate is not enforcing.[/]")
        for failure in failures:
            console.print(f"  [red]•[/] {failure}")
        raise typer.Exit(1)
    console.print(
        f"[green]✓[/] tailnet identity gate enforcing; allowed: {', '.join(sorted(logins))}"
    )
    return server_app


@app.command()
def activate(
    plan_id: Annotated[str, typer.Option("--plan", help="Explicit MCP draft/snapshot ID.")],
    workspace: Annotated[Path, typer.Option("--workspace", help="Absolute data/repository root.")],
    snapshot_name: Annotated[
        str | None,
        typer.Option("--snapshot-name", help="Snapshot to activate under; defaults to --plan."),
    ] = None,
) -> None:
    """Show a draft's current render-ready revision in the local live UI.

    Builds (or reuses) the revision artifact offline, copies it into
    ``plans/snapshots`` and switches the active pointer. A running server and its
    open browsers pick the change up without a restart or manual reload.

    Args:
        plan_id (str): Explicit MCP draft/snapshot ID.
        workspace (Path): Absolute data/repository root.
        snapshot_name (str | None, optional): Target snapshot name. Defaults to None,
            which activates under ``plan_id``.

    Raises:
        typer.Exit: When the draft is stale or not render-ready, or the target
            snapshot is hand-maintained.
    """
    from travel_planner.mcp_workflow import PlanView, WorkflowError
    from travel_planner.pipeline import ActivationResult, PlanPipeline

    try:
        pipeline: PlanPipeline = PlanPipeline(workspace)
        current: PlanView = pipeline.store.get(plan_id)
        result: ActivationResult = pipeline.plan_activate(plan_id, current.revision, snapshot_name)
    except WorkflowError as exc:
        console.print(f"[red]✗ {exc}[/]")
        raise typer.Exit(1) from exc
    console.print(
        f"[green]✓[/] Active snapshot: {result.snapshot_name} "
        f"(previously {result.previous_active}; revision {result.revision})"
    )


@app.command()
def serve(
    open_browser: bool = typer.Option(False, "--open"),
    host: Annotated[
        str | None,
        typer.Option(
            "--host",
            help="Bind address. Defaults to TRAVEL_PLANNER_HOST (127.0.0.1).",
        ),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            min=1,
            max=65535,
            help="Bind port. Defaults to TRAVEL_PLANNER_PORT (8787).",
        ),
    ] = None,
    reload: Annotated[
        bool,
        typer.Option(
            "--reload/--no-reload",
            help=(
                "Restart when source files change (development). Use --no-reload for "
                "long-running instances so a later checkout cannot swap in new code."
            ),
        ),
    ] = True,
    allowed_tailscale_logins: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-tailscale-login",
            help=(
                "Admit only requests whose Tailscale-User-Login header is this login "
                "(repeatable). Replaces TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS. Needs a "
                "loopback --host behind `tailscale serve`; startup self-tests the gate."
            ),
        ),
    ] = None,
) -> None:
    """Start the backend: API + built UI at http://127.0.0.1:8787 by default.

    The Astro dev server runs separately (cd web && npm run dev).
    \f
    Args:
        open_browser (bool, optional): Open the UI in a browser. Defaults to False.
        host (str | None, optional): Bind address. Defaults to None, meaning
            ``TRAVEL_PLANNER_HOST``.
        port (int | None, optional): Bind port. Defaults to None, meaning
            ``TRAVEL_PLANNER_PORT``.
        reload (bool, optional): Restart on source changes. Defaults to True.
        allowed_tailscale_logins (list[str] | None, optional): Identity-gate
            allowlist overriding the environment. Defaults to None.

    Raises:
        typer.Exit: When the identity gate cannot be started safely, or the
            route guarantee fails.
    """
    settings: Settings = Settings()
    bind_host: str = host if host is not None else settings.TRAVEL_PLANNER_HOST
    bind_port: int = port if port is not None else settings.TRAVEL_PLANNER_PORT
    logins: frozenset[str] = _serve_allowlist(allowed_tailscale_logins, settings)
    server_app: FastAPI = _build_server_app(logins, bind_host)
    # Backfill real routes, then hard-fail if any surface leg is still a fake
    # straight line — a plan never gets served with an unreal connection.
    snapshot_dir: Path = active_snapshot_dir()
    try:
        from travel_planner.polyline_backfill import auto_backfill

        auto_backfill(snapshot_dir)
    except Exception as exc:  # noqa: BLE001 - surfaced by the guarantee below
        console.print(f"[yellow]route backfill skipped: {exc}[/]")
    _stitch_connections(snapshot_dir)
    _enforce_route_guarantee(snapshot_dir)
    console.print(f"[green]✓[/] starting backend at http://{bind_host}:{bind_port}")
    console.print(
        "[dim]Astro dev server runs separately: cd web && npm run dev (proxies to backend)[/]"
    )
    import uvicorn

    if open_browser and shutil.which("open"):
        subprocess.Popen(  # noqa: S603
            ["open", f"http://{bind_host}:{bind_port}"]  # noqa: S607
        )
    # Without reload, serve the exact app object the gate self-test just probed.
    uvicorn.run(
        _SERVER_IMPORT_PATH if reload else server_app,
        host=bind_host,
        port=bind_port,
        reload=reload,
        timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_SECONDS,
    )


@snapshot_app.command("list")
def snapshot_list() -> None:
    """List all snapshots and mark the active one."""
    from travel_planner.storage import current_snapshot_name, list_snapshots

    names = list_snapshots(PLANS_ROOT)
    current = current_snapshot_name(PLANS_ROOT)
    if not names:
        console.print("[yellow]No snapshots yet. Run `travel-planner init` first.[/]")
        return
    table = Table(show_header=True)
    table.add_column("Name")
    table.add_column("Active")
    for n in names:
        table.add_row(n, "✓" if n == current else "")
    console.print(table)


@snapshot_app.command("save")
def snapshot_save(name: str = typer.Argument(..., help="Snapshot name")) -> None:
    """Snapshot the currently-active trip data under a new name."""
    src = active_snapshot_dir()
    dst = SNAPSHOTS_DIR / name
    if dst.exists():
        if not typer.confirm(f"{dst} exists. Overwrite?", default=False):
            raise typer.Abort
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    console.print(f"[green]✓[/] Snapshot saved to {dst}")


@snapshot_app.command("load")
def snapshot_load(name: str = typer.Argument(...)) -> None:
    """Switch the active trip to an existing snapshot."""
    from travel_planner.storage import set_current_snapshot

    set_current_snapshot(PLANS_ROOT, name)
    console.print(f"[green]✓[/] Active snapshot is now [bold]{name}[/]")


@snapshot_app.command("diff")
def snapshot_diff(
    a: str = typer.Argument(...),
    b: str = typer.Argument(...),
) -> None:
    """Diff two snapshots — surfaces day count, item count, budget delta."""
    from travel_planner.storage import load_trip

    ta = load_trip(SNAPSHOTS_DIR / a)
    tb = load_trip(SNAPSHOTS_DIR / b)
    table = Table(title=f"{a}  vs  {b}")
    table.add_column("Metric")
    table.add_column(a, justify="right")
    table.add_column(b, justify="right")
    table.add_column("Δ", justify="right")
    metrics: list[tuple[str, int | float, int | float]] = [
        ("Days", len(ta.days), len(tb.days)),
        ("Items (total)", sum(len(d.items) for d in ta.days), sum(len(d.items) for d in tb.days)),
        ("Reservations", len(ta.reservations), len(tb.reservations)),
        ("Places cached", len(ta.places), len(tb.places)),
    ]
    for label, va, vb in metrics:
        delta = vb - va
        sign = "+" if delta > 0 else ""
        table.add_row(label, str(va), str(vb), f"{sign}{delta}" if delta else "—")
    console.print(table)


@migrate_app.command("hawaii")
def migrate_hawaii(
    activate: str = typer.Option(
        "sample-plan-A",
        "--activate",
        help="Snapshot name to set as active after migration.",
    ),
) -> None:
    """Migrate Plan A and Plan B from a sibling archived-trip repo.

    Writes structured YAML under plans/snapshots/sample-plan-{A,B}/ and
    sets the active snapshot to whatever --activate names.
    """
    from travel_planner.importers.hawaii_plan import migrate_all
    from travel_planner.storage import set_current_snapshot

    names = migrate_all(PLANS_ROOT)
    for n in names:
        console.print(f"[green]✓[/] migrated {n} → plans/snapshots/{n}/")
    if activate in names:
        set_current_snapshot(PLANS_ROOT, activate)
        console.print(f"[green]✓[/] active snapshot is now [bold]{activate}[/]")


@export_app.command("pdf")
def export_pdf_command(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="PDF output path. Defaults to plans/output/pdf/<trip-id>-guide.pdf.",
        ),
    ] = None,
    open_file: Annotated[
        bool,
        typer.Option("--open", help="Open the PDF after export."),
    ] = False,
    poi_images: Annotated[
        bool,
        typer.Option(
            "--poi-images/--no-poi-images",
            help=(
                "Include provider-specific POI thumbnails when the selected "
                "map provider has a service key."
            ),
        ),
    ] = True,
    max_poi_images_per_day: Annotated[
        int,
        typer.Option(
            "--max-poi-images-per-day",
            min=0,
            help="Maximum POI thumbnails to include per day.",
        ),
    ] = 6,
    map_provider: Annotated[
        str,
        typer.Option(
            "--map-provider",
            help="Map renderer for screenshots and POI previews: google or amap.",
        ),
    ] = "google",
    plan_id: str | None = typer.Option(None, "--plan", help="Explicit MCP draft/snapshot ID."),
    workspace: Annotated[
        Path | None, typer.Option("--workspace", help="Absolute data/repository root.")
    ] = None,
) -> None:
    """Export a validated explicit draft, or active trip, as an A4 PDF guidebook."""
    from travel_planner.exporters.pdf import export_pdf

    if map_provider not in ("google", "amap"):
        raise typer.BadParameter("--map-provider must be google or amap")
    provider = cast(Literal["google", "amap"], map_provider)

    settings = Settings()
    export_root: Path | None = None
    cache_root: Path | None = None
    web_root: Path | None = None
    if plan_id is not None:
        from travel_planner.mcp_workflow import WorkflowError
        from travel_planner.pipeline import PlanPipeline

        if workspace is None:
            raise typer.BadParameter("--workspace is required with --plan")
        try:
            pipeline = PlanPipeline(workspace)
            current = pipeline.store.get(plan_id)
            artifact = pipeline.plan_build(plan_id, current.revision)
            snapshot_dir = Path(artifact.snapshot_directory)
            settings = pipeline.settings()
            export_root = Path(artifact.artifact_directory) / "pdf"
            cache_root = Path(artifact.artifact_directory) / "cache"
            web_root = pipeline.store._contained(pipeline.store.workspace / "web")
        except WorkflowError as exc:
            console.print(f"[red]✗ {exc}[/]")
            raise typer.Exit(1) from exc
    else:
        if workspace is not None:
            raise typer.BadParameter("--workspace requires an explicit --plan")
        # Legacy path keeps main's behaviour: the PDF draws no auto-connections,
        # so it is not gated on the route guarantee (load_trip stays strict).
        _load_legacy_dotenv()
        settings = Settings()
        snapshot_dir = active_snapshot_dir()
    result = export_pdf(
        snapshot_dir,
        output_path=output,
        settings=settings,
        include_poi_images=poi_images and max_poi_images_per_day > 0,
        max_poi_images_per_day=max_poi_images_per_day,
        map_provider=provider,
        export_root=export_root,
        cache_root=cache_root,
        web_root=web_root,
    )
    console.print(f"[green]✓[/] PDF guidebook written to {result.pdf_path}")
    console.print(f"[dim]HTML source: {result.html_path}[/]")
    if open_file and shutil.which("open"):
        subprocess.run(["open", str(result.pdf_path)], check=False)  # noqa: S603, S607


@export_app.command("packing-list")
def export_packing_list(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the packing list to a file instead of stdout.",
        ),
    ] = None,
) -> None:
    """Generate a categorized packing list from the active trip plan.

    The list is mined from your day notes (BUY / Wear / NO X / etc.) and
    enriched with sensible defaults for flights, beach activities, and
    high-altitude items.
    """
    from datetime import date as _date

    from travel_planner.packing_list import generate_packing_list, render_packing_list
    from travel_planner.storage import load_trip

    snapshot_dir = active_snapshot_dir()
    trip = load_trip(snapshot_dir)
    packing = generate_packing_list(trip)
    text = render_packing_list(trip, packing, today_iso=_date.today().isoformat())

    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        console.print(f"[green]✓[/] Packing list written to {output}")
    else:
        # Plain print — keep formatting intact (no Rich markup).
        print(text)  # noqa: T201


@flights_app.command("search")
def flights_search(
    origin: str = typer.Argument(..., help="Origin IATA code, e.g. PIT"),
    destination: str = typer.Argument(..., help="Destination IATA code, e.g. HNL"),
    date: str = typer.Argument(..., help="Departure date YYYY-MM-DD"),
    pax: int = typer.Option(1, "--pax", "-p", help="Number of passengers"),
    cabin: str = typer.Option(
        "economy",
        "--cabin",
        "-c",
        help="Cabin class: economy | premium_economy | business | first",
    ),
    exclude: list[str] | None = typer.Option(  # noqa: B008
        None,
        "--exclude",
        "-x",
        help="Carrier name fragments to exclude (repeatable). E.g. -x delta -x united",
    ),
    top: int = typer.Option(10, "--top", "-n", help="Max results to show"),
    bust_cache: bool = typer.Option(False, "--bust-cache", help="Ignore cache, fetch fresh"),
) -> None:
    """Search flights via SerpAPI (Google Flights), with optional carrier exclusion.

    Examples:

        travel-planner flights search PIT HNL 2026-05-11 --pax 4

        travel-planner flights search HNL HFE 2026-05-17 --pax 1 \\
            -x delta -x united -x american -x alaska -x hawaiian
    """
    from travel_planner.sources.flights import FlightSearchClient, SearchParams

    s = Settings()
    if not s.SERPAPI_API_KEY and not s.RAPIDAPI_KEY:
        console.print(
            "[red]No flight API key found.[/] Set SERPAPI_API_KEY or RAPIDAPI_KEY in .env."
        )
        raise typer.Exit(1)

    params = SearchParams(
        origin=origin.upper(),
        destination=destination.upper(),
        date=date,
        passengers=pax,
        cabin=cabin,
        exclude_carriers=frozenset(exclude or []),
    )

    with console.status("Searching flights…"):
        client = FlightSearchClient(settings=s)
        offers = client.search(params, bust_cache=bust_cache)

    if not offers:
        console.print("[yellow]No results found.[/]")
        return

    route = f"{origin.upper()} → {destination.upper()}  |  {date}  |  {pax} pax  |  {cabin}"
    table = Table(title=f"Flights {route}", show_header=True)
    table.add_column("#", style="dim", width=3)
    table.add_column("Carriers")
    table.add_column("Route")
    table.add_column("Stops", justify="center")
    table.add_column("Duration", justify="right")
    table.add_column("Depart", justify="right")
    table.add_column("Arrive", justify="right")
    table.add_column("Total", justify="right", style="bold green")
    table.add_column("Per pax", justify="right")
    table.add_column("Src", style="dim")

    from travel_planner.sources.flights import _hhmm  # noqa: PLC0415

    for i, o in enumerate(offers[:top], 1):
        first, last = o.segments[0], o.segments[-1]
        via = o.via_airports
        route = (
            f"{first.origin}→{'→'.join(via)}→{last.destination}"
            if via
            else f"{first.origin}→{last.destination}"
        )
        stops = "nonstop" if o.num_stops == 0 else f"{o.num_stops}"
        h, m = divmod(o.total_duration_min, 60)
        table.add_row(
            str(i),
            " + ".join(o.carriers),
            route,
            stops,
            f"{h}h{m:02d}m",
            _hhmm(first.depart_time),
            _hhmm(last.arrive_time),
            f"${o.price_usd:.0f}",
            f"${o.price_per_person:.0f}",
            o.source,
        )

    console.print(table)
    shown = min(top, len(offers))
    console.print(f"[dim]{len(offers)} results — showing top {shown}. Cached 4h.[/]")
    if exclude:
        console.print(f"[dim]Excluded carriers: {', '.join(sorted(exclude))}[/]")


@flights_app.command("clear-cache")
def flights_clear_cache(
    origin: str = typer.Argument(...),
    destination: str = typer.Argument(...),
    date: str = typer.Argument(...),
    pax: int = typer.Option(1, "--pax", "-p"),
    cabin: str = typer.Option("economy", "--cabin", "-c"),
) -> None:
    """Remove a cached flight search result."""
    from travel_planner.sources.flights import FlightSearchClient, SearchParams

    params = SearchParams(
        origin=origin.upper(),
        destination=destination.upper(),
        date=date,
        passengers=pax,
        cabin=cabin,
    )
    FlightSearchClient().clear_cache(params)
    console.print(f"[green]✓[/] Cache cleared for {origin.upper()}→{destination.upper()} on {date}")


@xhs_app.command("search")
def xhs_search(
    keywords: Annotated[
        list[str],
        typer.Argument(help="One or more Xiaohongshu search keywords."),
    ],
    max_pages: Annotated[
        int,
        typer.Option("--max-pages", "-p", min=1, max=50, help="Search pages per keyword."),
    ] = 1,
    run: Annotated[
        bool,
        typer.Option(
            "--run",
            help="Actually call the paid Apify actor. Without this, only estimate cost.",
        ),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Cache JSON path. Defaults to plans/cache/xiaohongshu/search-<timestamp>.json.",
        ),
    ] = None,
    env_file: Annotated[
        Path | None,
        typer.Option(
            "--env-file",
            help="Optional extra .env file to load before reading APIFY_TOKEN.",
        ),
    ] = None,
    actor_id: Annotated[
        str,
        typer.Option(
            "--actor",
            help="Apify actor id, either user/name or user~name.",
        ),
    ] = "sian.agency/xiaohongshu-rednote-scraper",
) -> None:
    """Search Xiaohongshu notes and cache planning candidates.

    The command defaults to a dry-run cost estimate because the underlying
    Apify actor is pay-per-result. Add --run once the keyword/page cap looks
    right.
    """
    from datetime import datetime

    from travel_planner.config import CACHE_DIR
    from travel_planner.sources.xiaohongshu import (
        XiaohongshuApifyClient,
        estimate_search_cost_usd,
        write_notes_cache,
    )

    if env_file:
        load_dotenv(env_file, override=False)

    estimate = estimate_search_cost_usd(len(keywords), max_pages)
    console.print(
        f"[bold]XHS search estimate[/]: {len(keywords)} keyword(s) × {max_pages} page(s) "
        f"≈ [green]${estimate:.2f}[/] max-ish with the default actor"
    )
    if not run:
        console.print("[yellow]Dry run only.[/] Add --run to call Apify and write cache.")
        return

    s = Settings()
    if not s.APIFY_TOKEN:
        console.print("[red]No APIFY_TOKEN found.[/] Set it in .env or pass --env-file.")
        raise typer.Exit(1)

    if output is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = CACHE_DIR / "xiaohongshu" / f"search-{stamp}.json"

    with console.status("Searching Xiaohongshu via Apify..."):
        client = XiaohongshuApifyClient(token=s.APIFY_TOKEN, actor_id=actor_id)
        notes = client.search_notes(keywords=list(keywords), max_pages=max_pages)
        path = write_notes_cache(notes, output)

    table = Table(title=f"Xiaohongshu candidates ({len(notes)})", show_header=True)
    table.add_column("#", style="dim", width=3)
    table.add_column("Keyword")
    table.add_column("Title")
    table.add_column("Likes", justify="right")
    table.add_column("Saves", justify="right")
    table.add_column("Author")
    for i, note in enumerate(notes[:15], 1):
        table.add_row(
            str(i),
            note.keyword,
            note.title[:42],
            str(note.liked_count or 0),
            str(note.collected_count or 0),
            note.user_name[:18],
        )
    console.print(table)
    console.print(f"[green]✓[/] Wrote {path}")
    if len(notes) > 15:
        console.print(f"[dim]Showing first 15 of {len(notes)} notes.[/]")


@app.command("check-urls")
def check_urls() -> None:
    """Check all booking_url fields in the active snapshot for broken links.

    Makes concurrent HEAD requests (with GET fallback) and reports each URL's
    status. Flags 4xx/5xx errors and path-changing redirects that suggest the
    stored URL should be updated.
    """
    import asyncio

    from travel_planner.url_checker import UrlCheck, check_all

    snapshot_dir = active_snapshot_dir()
    with console.status("Checking booking URLs…"):
        results = asyncio.run(check_all(snapshot_dir))

    if not results:
        console.print("[yellow]No booking_url fields found in active snapshot.[/]")
        return

    table = Table(title="Booking URL Health Check", show_header=True)
    table.add_column("Day", style="dim", width=12)
    table.add_column("Activity", max_width=36)
    table.add_column("MB", justify="center", width=4)
    table.add_column("Status", justify="center", width=8)
    table.add_column("Notes", max_width=50)

    issues = 0
    warnings = 0

    def _sort_key(x: UrlCheck) -> tuple[bool, bool, str]:
        return (x.ok and x.redirect_type != "path", x.inconclusive, x.day)

    for r in sorted(results, key=_sort_key):
        mb = "★" if r.is_must_book else ""
        if r.inconclusive:
            status_str = "[yellow]⚠ n/a[/]"
            notes = "bot-blocked / timeout — verify manually"
            warnings += 1
        elif r.error:
            status_str = "[red]✗ err[/]"
            notes = r.error
            issues += 1
        elif not r.ok:
            status_str = f"[red]✗ {r.status}[/]"
            notes = ""
            issues += 1
        elif r.redirect_type == "path":
            status_str = f"[yellow]↪ {r.status}[/]"
            notes = f"→ {r.final_url}"
            issues += 1
        elif r.redirect_type == "trivial":
            status_str = f"[dim]↪ {r.status}[/]"
            notes = "(http→https or www — OK)"
        else:
            status_str = f"[green]✓ {r.status}[/]"
            notes = ""
        table.add_row(r.day, r.title, mb, status_str, notes)

    console.print(table)
    if issues:
        console.print(f"\n[red]{issues} URL(s) are broken.[/]")
    elif warnings:
        console.print(
            f"\n[yellow]{warnings} URL(s) could not be verified (bot protection)"
            " — open manually to confirm.[/]"
        )
    else:
        console.print("\n[green]All booking URLs are healthy.[/]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
