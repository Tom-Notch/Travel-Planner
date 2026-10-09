<p align="center">
  <img src="web/public/favicon.svg" width="96" height="96" alt="Travel-Planner logo">
</p>

<h1 align="center">Travel-Planner</h1>

<p align="center">
  A local-first, agent-editable trip planner with a day-driven itinerary,
  Google Maps routing, snapshots, and PDF guidebook export.
</p>

<p align="center">
  <a href="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/ci.yml"><img src="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/pre-commit.yml"><img src="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/pre-commit.yml/badge.svg" alt="pre-commit"></a>
  <a href="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/gitleaks.yml"><img src="https://github.com/Tom-Notch/Travel-Planner/actions/workflows/gitleaks.yml/badge.svg" alt="gitleaks"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.12-blue.svg" alt="Python 3.12">
  <img src="https://img.shields.io/badge/node-%3E%3D22.12-339933.svg" alt="Node >=22.12">
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> |
  <a href="#what-it-does">What it does</a> |
  <a href="#run-modes">Run modes</a> |
  <a href="#snapshots">Snapshots</a> |
  <a href="#development">Development</a>
</p>

Travel-Planner is a locally run trip planning app. It keeps source code in git
and real trip data in a private local cache, then renders a two-pane UI:
itinerary days on the left, the map and routes on the right. Agents can edit
the structured trip files, recompute timing, create what-if snapshots, and
export a shareable PDF guidebook.

## Quickstart

This project uses **conda + uv** for Python environment management. Create the
conda environment first, activate it, and only then install Python packages with
`uv pip install`. Do not use `uv sync` for this repo.

```bash
git clone https://github.com/Tom-Notch/Travel-Planner.git
cd Travel-Planner

# Backend environment: Python 3.12 and uv come from conda.
conda env create -f environment.yml
conda activate travel-planner
uv pip install -e '.[dev]'

# Frontend environment.
cd web
npm install
cd ..

# Local configuration. All keys are optional.
cp .env.example .env

# Initialize a trip or load an existing local snapshot.
travel-planner init
travel-planner snapshot list
travel-planner snapshot load <snapshot-name>

# Run the local planner.
travel-planner serve --open
```

`GOOGLE_MAPS_API_KEY` is the highest-impact optional key. It enables richer
places, directions, route screenshots, and Street View thumbnails. The app still
has local/free fallbacks when keys are blank.

Trip state is intentionally local. `travel-planner init` writes real trip data
under `plans/snapshots/<name>/`, and `plans/` is gitignored. The tracked
[`trip.example.yaml`](trip.example.yaml) file is only a schema and sample seed.

## What it does

| Area              | What Travel-Planner gives you                                                    |
| ----------------- | -------------------------------------------------------------------------------- |
| Trip structure    | Trip, people, bases, days, itinerary items, places, reservations, and budget     |
| Itinerary UI      | Day accordion, item timeline, hover selection, map markers, and route polylines  |
| Timing engine     | Travel legs, gap detection, overlap checks, and graceful distance fallbacks      |
| Map enrichment    | Google Maps routes, cached place metadata, Street View thumbnails, and polyfills |
| Scenario planning | Named snapshots, load/save/diff commands, and one repo per trip workflow         |
| Exports           | Static web build and A4 PDF guidebooks with route screenshots                    |

## Run modes

| Mode                       | Command                       | Use case                                                                          |
| -------------------------- | ----------------------------- | --------------------------------------------------------------------------------- |
| **Static build** (default) | `travel-planner build --open` | One-shot output in `plans/output/`, suitable for offline review or sharing.       |
| **Server**                 | `travel-planner serve --open` | FastAPI sidecar with local editing, websocket map sync, and browser refresh.      |
| **Frontend dev**           | `cd web && npm run dev`       | Astro/Vite development server for UI iteration against the local backend or data. |

Server mode defaults to `127.0.0.1:8787`.

## MCP tools and agent harness

Install the optional MCP extra inside the conda environment:

```bash
uv pip install -e '.[dev,mcp]'
travel-planner-mcp --workspace /absolute/path/to/workspace
```

The stdio server exposes typed revision-aware draft authoring, validation,
explicit provider lookup/route refresh, local build artifacts, resources, and a
workflow prompt. `travel-planner-agent` is the bounded MCP-consuming host with
offline scripts, explicit model selection, budgets, and private checkpoints.
Network access is operator opt-in, not an ordinary tool argument.

See [MCP workflows](docs/architecture/mcp-workflows.md) for the 11-768 course
mapping, tool catalog, synthetic demonstration, and integration boundaries.

## Snapshots

Multiple plan variants live under `plans/snapshots/`:

```bash
travel-planner snapshot list
travel-planner snapshot save plan-c-extended-stay
travel-planner snapshot load sample-plan-b
travel-planner snapshot diff plan-a plan-b
```

This keeps what-if planning cheap: branch a plan, try a rearrangement, compare
it with the original, and switch back without losing either version.

## PDF guidebooks

Create a shareable PDF with reservation summaries, budget, full itinerary text,
route screenshots, and optional Street View POI thumbnails:

```bash
travel-planner export pdf --open
```

The default output is `plans/output/pdf/<trip-id>-guide.pdf`. Use
`--output <path>` to choose a different file, or `--no-poi-images` to skip
Street View thumbnails.

## Project layout

```text
travel_planner/
  models.py       Pydantic trip graph
  storage.py      YAML/JSON snapshot read and write layer
  time_engine.py  travel legs, gaps, and overlap logic
  render/         static web build orchestration
  exporters/      PDF guidebook export
  importers/      source-specific migration helpers
  server.py       FastAPI local sidecar
web/
  src/            Astro pages, React itinerary/map UI, and Zustand stores
  scripts/        browser automation helpers for PDF rendering
docs/
  design.md       design notes and tradeoffs
tests/
  unit/           backend model, timing, and export tests
```

## Development

Run backend checks inside the conda environment:

```bash
conda activate travel-planner
pre-commit run --all-files
pytest --cov=travel_planner --cov-report=term
```

Run frontend checks from `web/`:

```bash
npm run build
npx astro check
npx vitest run --coverage
npx playwright test
```

The GitHub workflows mirror these checks with separate jobs for backend,
frontend, pre-commit, and secret scanning.

## Documentation

- [Design notes](docs/design.md)
- [Recommended hooks](docs/recommended-hooks.md)
- [Frontend README](web/README.md)
