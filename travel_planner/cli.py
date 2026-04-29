"""Travel-Planner CLI."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Annotated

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
app.add_typer(snapshot_app, name="snapshot")
app.add_typer(migrate_app, name="migrate")
app.add_typer(export_app, name="export")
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
def build(
    open_browser: bool = typer.Option(False, "--open"),
) -> None:
    """Build the static HTML output to plans/output/."""
    from travel_planner.render.builder import build_static

    snapshot_dir = active_snapshot_dir()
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
                "Include Google Street View thumbnails for day POIs when "
                "GOOGLE_MAPS_API_KEY is set."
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
) -> None:
    """Export the active trip as an A4 PDF guidebook with route screenshots."""
    from travel_planner.exporters.pdf import export_pdf

    snapshot_dir = active_snapshot_dir()
    result = export_pdf(
        snapshot_dir,
        output_path=output,
        settings=Settings(),
        include_poi_images=poi_images and max_poi_images_per_day > 0,
        max_poi_images_per_day=max_poi_images_per_day,
    )
    console.print(f"[green]✓[/] PDF guidebook written to {result.pdf_path}")
    console.print(f"[dim]HTML source: {result.html_path}[/]")
    if open_file and shutil.which("open"):
        subprocess.run(["open", str(result.pdf_path)], check=False)  # noqa: S603, S607


def main() -> None:
    app()


if __name__ == "__main__":
    main()
