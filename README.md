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
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue.svg" alt="GPL-3.0-only license"></a>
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

<p align="center">
  <a href="docs/images/planner-preview.webp"><img src="docs/images/planner-preview.webp" width="100%" alt="San Francisco and Marin in Travel-Planner: a laptop with the itinerary and route, and a phone with the same day in dark mode"></a>
</p>

<p align="center">
  <a href="docs/images/planner-desktop.webp">Desktop</a> · <a href="docs/images/planner-mobile.webp">Mobile</a> · <a href="#pdf-guidebooks">PDF preview</a><br>
  <sub>Sample itinerary · Map data ©2026 Google · Routes: <a href="https://project-osrm.org/">OSRM</a> / <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a></sub>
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
| **Server**                 | `travel-planner serve --open` | FastAPI backend plus the built UI; open tabs pick up plan edits on their own.     |
| **Frontend dev**           | `cd web && npm run dev`       | Astro/Vite development server for UI iteration against the local backend or data. |

Server mode defaults to `127.0.0.1:8787` (`TRAVEL_PLANNER_HOST` /
`TRAVEL_PLANNER_PORT`); override per run with `--host` and `--port`. It
restarts on source edits unless started with `--no-reload`.

### Download a PDF from the app

Click **PDF** beside the trip title (desktop sidebar or mobile top bar). The
download uses the existing A4 guidebook: overview and daily route maps, itinerary,
reservations and option comparisons, budget, place directory and optional previews.
It uses the current **中 / EN** selection for labels and authored bilingual fields.
Missing authored translations retain their original text, as in the app; export
does not call a translation service or rewrite the trip.

The browser handles the PDF natively: desktop browsers download it; mobile browsers
can download, preview, save to Files, or share using their own PDF controls. The
planner stays open. The download is private, revision-pinned and protected by the
same tailnet identity gate.

PDFs are **not compiled when you click**. At the end of the orchestration workflow,
after all edits, translations and validation, `plan_activate` publishes the final
snapshot and prebuilds **both Chinese and English** guidebooks before returning.
The button shows preparation/readiness and downloads the matching prebuilt file.
Switching language does not start another render. Files persist across server
restarts in `plans/exports/pdf/<format-version>/<content-revision>/`, outside the
hashed source snapshot. Repeating activation reuses ready files; a new content
revision must prepare new files and never falls back to an older guidebook.

Preparation follows the MCP server's existing `--allow-network` policy, because
maps/previews use providers. Offline activation still publishes the plan but marks
missing exports `network_disabled`. Check `pdf_exports.locales` in the activation
result; a failed language does not undo the plan or the other language. Retry
activation to prepare it again. Status/download GETs are read-only: neither can
start rendering or enqueue work. Legacy snapshots or direct YAML edits need final
activation through the draft workflow before their new revision has a download.

PDF generation runs on the server, which needs Node and the existing Playwright
Chromium installation (`cd web && npx playwright install chromium`). No PDF library,
printer setup or browser extension is needed on the viewing device. The same
language selection is available from the CLI with `travel-planner export pdf --locale zh`.

### Live refresh

The backend announces plan changes over Server-Sent Events, so an open UI can
refetch the trip in the background instead of needing a manual reload:

| Endpoint                 | Returns                                                                     |
| ------------------------ | --------------------------------------------------------------------------- |
| `GET /api/events`        | `event: revision` with `{"revision", "snapshot"}` on connect and per change |
| `GET /api/trip/revision` | the same `{"revision", "snapshot"}` payload, for polling clients            |
| `GET /api/trip`          | the trip, with the `revision` and `snapshot` it was read at                 |

The revision is a content hash of the active snapshot directory (plus the
snapshot name), so touching a file or rewriting identical bytes never counts as
a change, while switching snapshots always does. A burst of multi-file writes
is announced once, after the files have been quiet for 0.4 s.

## Tailnet access (identity gate)

To open the planner from another computer over Tailscale, run a second,
loopback-only instance with an identity allowlist and publish it with
`tailscale serve` (tailnet-only HTTPS):

```bash
travel-planner serve --host 127.0.0.1 --port 8788 --no-reload \
  --allowed-tailscale-login you@example.com
tailscale serve --bg --https=8443 http://127.0.0.1:8788
```

`tailscale serve` drops client-supplied `Tailscale-User-*` headers and sets
`Tailscale-User-Login` only for requests from user-owned devices; tagged
devices (shared robots, servers) never carry it. With an allowlist configured,
every request (API, UI files and the event stream) that lacks exactly one
allowlisted login gets a plain-text `403`. Before binding, `serve` self-tests
the gate in-process and refuses to start if it does not enforce, or if the bind
address is not loopback.

- Never publish this instance with `tailscale funnel`, and never bind it to
  `0.0.0.0`, a LAN address or the tailnet IP: the header is only trustworthy
  while `tailscale serve` is the sole way in.
- `--allowed-tailscale-login` is repeatable and replaces
  `TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS` (comma-separated). Logins compare
  case-insensitively. Set the variable per process, not in the shared `.env`,
  or the plain local instance starts answering `403` too.
- The gate protects only the instance it runs in. An ungated server bound to
  `0.0.0.0` is still reachable on the tailnet interface by any device your
  tailnet policy lets through, so keep the ungated instance on loopback (or
  LAN-only) when tagged devices share the tailnet.
- `/api/maps-key` hands browser map keys to allowlisted viewers; add the
  `https://<machine>.<tailnet>.ts.net:<port>` origin to the keys' referrer or
  domain allowlists.
- Use `--no-reload` for long-running instances so a later checkout cannot
  hot-swap different code into the running server.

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

### Constraint-driven orchestration

`plan_orchestrate` takes typed daily initial/final states, researched candidate
visits, lunch/dinner windows, precedence, modes and recorded costs. Application
code requests actual Google/Amap routes, constructs a continuous timed itinerary,
checks it independently, and commits against the inspected revision. Unknown
travel times are never replaced by distance/speed estimates. Repeating the same
request resumes checkpointed evidence and reconciles an already completed write.

`plan_check_execution` rechecks the current editable plan offline; subsequent
invalidating edits prevent build/activation. Legacy plans remain readable but are
not relabeled executable. The app distinguishes checked conditions, execution
conflicts and plans not yet checked. Availability/price inputs still need evidence.

`plan_score_candidates` has replaceable `configured` and `jev` backends. Jev uses
the optional official SDK (`uv pip install -e '.[dev,mcp,jev]'`) and server-side
`TYPESAFE_API_KEY`; it scores preference fit, never physical feasibility. The
configured backend is deterministic, not a pretend live-model evaluation.

See [constraint orchestration](docs/architecture/constraint-orchestration.md) for
the model, search scope, persisted evidence and acceptance criteria; see
[booking-source access](docs/architecture/booking-source-access.md) for the
verified headless/API boundaries of flight, lodging and car-rental research.

`booking_search` researches Skyscanner flights, KAYAK hotels/cars, Airbnb homes
and explicit Trip.com hotel rate plans (one room) through
maintained Apify actors using the existing free allowance (`APIFY_TOKEN` and
server-owned network access required). The tool returns resumable source
evidence and metadata for the existing booking comparison tables, never makes
bookings, and never silently substitutes another platform. Source-listed prices
retain unknown fees/terms; incomplete rows do not count as verified comparable
alternatives. The legacy `flights search` also defaults to Skyscanner; use
`--platform google_flights` to explicitly choose Google instead.
Airbnb calculated estimates remain explicitly unverified. Trip.com rate evidence
is not relabeled as domestic Ctrip inventory. `platform=shenzhou, kind=car`
also queries the official anonymous mobile endpoint without Apify credentials;
explicit city IDs, a GCJ-02 pickup point, China-local clocks and CNY are required.
Its daily rates are separate columns, never manufactured all-in rental totals.
Domestic Ctrip and eHi authenticated access remain separate; the owner skipped
both logins for this merge. The legacy explicit Google alternative retains the
source's whole-party price (no second adult multiplier), with a separate cache
contract; its one-way-only boundary is explicit rather than presenting an
outbound selection as a completed round trip.

## Snapshots

Multiple plan variants live under `plans/snapshots/`:

```bash
travel-planner snapshot list
travel-planner snapshot save plan-c-extended-stay
travel-planner snapshot load plan-b
travel-planner snapshot diff plan-a plan-b
```

This keeps what-if planning cheap: branch a plan, try a rearrangement, compare
it with the original, and switch back without losing either version.

## PDF guidebooks

<p align="center">
  <a href="docs/images/pdf-overview.webp"><img src="docs/images/pdf-overview.webp" width="48%" alt="Page 1 of the exported A4 guide: San Francisco and Marin route overview"></a>
  <a href="docs/images/pdf-itinerary.webp"><img src="docs/images/pdf-itinerary.webp" width="48%" alt="Page 4 of the same guide: the Golden Gate route with stop times and driving legs"></a>
</p>

<p align="center"><sub>Pages 1 and 4 of the same sample PDF · Map data ©2026 Google · Routes: <a href="https://project-osrm.org/">OSRM</a> / <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a></sub></p>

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

## License

Copyright © 2026 Mukai Yu. Travel-Planner is licensed under the
[GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`).
Third-party software and map data remain subject to their own licenses and terms.
