"""Static HTML build path.

For v1 we emit a JSON dump under output/data/trip.json plus a small index.html
landing page. The Astro frontend (in `web/`) is the rich UI — running
`npm run build` over there produces the polished static bundle. This builder
is the "data only" half so users can ship plans/output/ without Node.

Once Astro has been built once into `web/dist`, the builder also copies it
into `output/` so the user gets a single shippable folder.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from travel_planner.connections import attach_connections
from travel_planner.execution import check_execution
from travel_planner.storage import load_trip
from travel_planner.time_engine import all_gaps, all_legs
from travel_planner.weather import show_weather


def build_static(snapshot_dir: Path, output_dir: Path, *, web_root: Path | None = None) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    data_dir = output_dir / "data"
    data_dir.mkdir(exist_ok=True)

    trip = load_trip(snapshot_dir)
    execution = check_execution(trip)
    if execution.status == "invalid":
        raise ValueError("execution_not_feasible: " + "; ".join(execution.issues))
    attach_connections(trip, snapshot_dir)
    legs = all_legs(trip)
    gaps = all_gaps(trip)

    payload = {
        "trip": show_weather(trip),
        "legs": {k: [leg.model_dump(mode="json") for leg in v] for k, v in legs.items()},
        "gaps": [g.model_dump(mode="json") for g in gaps],
        "execution_check": execution.model_dump(mode="json"),
    }
    web_dist = (web_root if web_root is not None else Path("web")) / "dist"
    if web_dist.exists():
        for entry in web_dist.iterdir():
            target = output_dir / entry.name
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            if entry.is_dir():
                shutil.copytree(entry, target)
            else:
                shutil.copy2(entry, target)
    else:
        # minimal landing page if Astro hasn't been built yet
        (output_dir / "index.html").write_text(_FALLBACK_INDEX)
    # A frontend bundle may contain a stale data directory; write this revision last.
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "trip.json").write_text(json.dumps(payload, indent=2, default=str))


_FALLBACK_INDEX = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Travel Planner — data ready</title>
<style>
  body {
    font-family: -apple-system, system-ui, sans-serif;
    max-width: 720px;
    margin: 4rem auto;
    padding: 0 1rem;
    line-height: 1.6;
  }
  pre { background: #f4f4f4; padding: 1rem; border-radius: 6px; overflow-x: auto; }
</style>
<h1>Travel Planner</h1>
<p>Trip data is built and available at <a href="data/trip.json">data/trip.json</a>.</p>
<p>To get the polished UI, build the frontend once:</p>
<pre><code>cd web && npm install && npm run build
travel-planner build --open</code></pre>
<p>Or run the live server:</p>
<pre><code>travel-planner serve --open</code></pre>
"""
