"""Travel-Planner CLI."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Literal, cast

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from travel_planner import __version__
from travel_planner.config import (
    OUTPUT_DIR,
    PLANS_ROOT,
    SNAPSHOTS_DIR,
    Settings,
    active_snapshot_dir,
)

# Load .env at CLI entry — keeps library imports side-effect free.
load_dotenv()

app = typer.Typer(name="travel-planner", help="Locally-run trip planner.")
snapshot_app = typer.Typer(help="Manage trip plan snapshots.")
migrate_app = typer.Typer(help="One-shot migrations from sibling repos.")
export_app = typer.Typer(help="Export guidebooks and shareable artifacts.")
flights_app = typer.Typer(help="Search and cache flight prices.")
app.add_typer(snapshot_app, name="snapshot")
app.add_typer(migrate_app, name="migrate")
app.add_typer(export_app, name="export")
app.add_typer(flights_app, name="flights")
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
) -> None:
    """Build the static HTML output to plans/output/."""
    from travel_planner.render.builder import build_static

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


@app.command()
def serve(
    open_browser: bool = typer.Option(False, "--open"),
) -> None:
    """Start FastAPI server + Astro dev server. UI at http://127.0.0.1:8787."""
    s = Settings()
    # Backfill real routes, then hard-fail if any surface leg is still a fake
    # straight line — a plan never gets served with an unreal connection.
    snapshot_dir = active_snapshot_dir()
    try:
        from travel_planner.polyline_backfill import auto_backfill

        auto_backfill(snapshot_dir)
    except Exception as exc:  # noqa: BLE001 - surfaced by the guarantee below
        console.print(f"[yellow]route backfill skipped: {exc}[/]")
    _stitch_connections(snapshot_dir)
    _enforce_route_guarantee(snapshot_dir)
    console.print(
        f"[green]✓[/] starting backend at http://{s.TRAVEL_PLANNER_HOST}:{s.TRAVEL_PLANNER_PORT}"
    )
    console.print(
        "[dim]Astro dev server runs separately: cd web && npm run dev (proxies to backend)[/]"
    )
    import uvicorn

    if open_browser and shutil.which("open"):
        subprocess.Popen(  # noqa: S603
            ["open", f"http://{s.TRAVEL_PLANNER_HOST}:{s.TRAVEL_PLANNER_PORT}"]  # noqa: S607
        )
    uvicorn.run(
        "travel_planner.server:app",
        host=s.TRAVEL_PLANNER_HOST,
        port=s.TRAVEL_PLANNER_PORT,
        reload=True,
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
) -> None:
    """Export the active trip as an A4 PDF guidebook with route screenshots."""
    from travel_planner.exporters.pdf import export_pdf

    if map_provider not in ("google", "amap"):
        raise typer.BadParameter("--map-provider must be google or amap")
    provider = cast(Literal["google", "amap"], map_provider)

    snapshot_dir = active_snapshot_dir()
    result = export_pdf(
        snapshot_dir,
        output_path=output,
        settings=Settings(),
        include_poi_images=poi_images and max_poi_images_per_day > 0,
        max_poi_images_per_day=max_poi_images_per_day,
        map_provider=provider,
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
