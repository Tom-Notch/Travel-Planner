# CLAUDE.md — Travel-Planner

Project-local instructions for any Claude Code / Codex / Cursor session inside
this repo. **This file IS the canonical source of agent guidance** — the
optional `.claude/skills/travel-planner/SKILL.md` is gitignored per-machine
state and (if it exists) just points back here.

## Field planning defaults

Before **every trip**, establish dated day shells, confirmed pins and individual
travelers. Run `plan_orchestrate` with `problem.operation=weather` and candidate
`targets` (place_id, dates, optional goal: sunrise, cloud_sea, stars). Check
hourly comparisons before choosing dates. A cloud-layer proxy is not a promise
of a view. Review official closures and local warnings separately. With network
disabled, missing coordinates or dates beyond 16 days, flag pending locations;
never substitute seasonal averages as forecasts. Refresh all scheduled stops
before delivery and check `plan_validate.forecast_gaps`. Compare city and
mountain clothing, rain and wind, not just a trip-wide average.

Use each person's opt-in `interests` and `avoid` tags, never a universal interest
profile. Record `luggage` at the day start, and `luggage_after` for real drop-off
and pickup visits. The walking defaults (600 m with one bag, 300 m with two
or more) can be overridden with `max_walk_m`. Use actual supplier distances.
Write start/end clocks in each item's `time_window` or exact instants in
`scheduled_start` and `scheduled_end`, not as prefixes in either language's title.
Keep alternate times and caveats in notes. Never infer a departure for a
duration-only route or an unscheduled stop.
Enter booked transport's dated, offset-aware `scheduled_start` and
`scheduled_end` directly on the leg. Supply dated directional `services`
(leaves, arrives, service, source) to check a timetable. No inventory inference.

For an on-trip report use `plan_get` first and confirm the exact pin. Use
`plan_orchestrate` with `problem.operation=replan`, aware `now`, `place_id`,
`after_id` (completed through), `before_id` (next preserved timed commitment),
`buffer_minutes`, actual `luggage`, permitted `modes`, participating `travelers`,
and `skip_ids` for any dispensable visits. Supply researched nearby candidates
with absolute opening windows and duration, including their weather targets
in preflight. One visit per alternative, or omit candidates to reconnect
directly. Confirmed bookings, completed rows and fixed items are protected.
Review `changes`, `issues`, `available_minutes` and `spare_minutes`. Use `choose`
to preview a specific candidate. Only `plan_activate` with the returned
`change_id=run_id` and original revision commits the chosen preview and
regenerates the live view and both PDF locales. Check both states. Save
`undo_id` and the returned revision to reverse that change via the same call.
Never force a stale change through. The synthetic six-day replay lives in
`tests/unit/test_taiwan_replay.py` and browser checks in `web/tests/e2e/on-trip.spec.ts`.

## MCP-first workflow

For new executable itineraries, prefer `plan_orchestrate` with researched typed
candidates and actual daily initial/final states. Code sequences visits, obtains
real map-supplier durations, covers lunch/dinner, enforces precedence and budget,
tracks parked vehicles, independently checks the result and commits once.
`plan_check_execution` rechecks edits. Never use the legacy distance/speed optimizer
or Haversine diagnostic to supply travel times for a publishable itinerary.
Jev is optional semantic scoring via `plan_score_candidates`, not a physical checker.

Preserve requested booking sources: Skyscanner flights, KAYAK hotels/cars, Airbnb
homes, and Ctrip/eHi/Shenzhou domestically. A bot block, login page, search link,
actor listing or sandbox response is not a verified comparable quote. Consult
`docs/architecture/booking-source-access.md` before claiming source coverage.
Use `booking_search` for Skyscanner/KAYAK, Airbnb homes, explicit Trip.com
hotel rate plans and Shenzhou public daily-rate listings. Repeat the
same pending query to resume without starting another run. Merge its metadata
into the matching reservation's existing options, preserving all other fields.
Unverified rows remain `comparable=false` and cannot satisfy a minimum verified
comparison count. Hotel member/private rates are excluded; source-listed amounts
are not all-in checkout guarantees. The adapter only uses verified existing free
Apify allowance. Airbnb actor-calculated estimates are not source-confirmed
totals. Trip.com is the international source, not domestic Ctrip inventory parity.
Shenzhou uses the official anonymous mobile endpoint, not an Apify actor. Require
source-resolved city IDs, a GCJ-02 pickup point, China-local pickup/return clocks
and CNY. Display daily rates separately; do not multiply them into rental totals.
Domestic Ctrip/eHi authenticated access is not integrated. eHi requires a human login;
never open a user browser or reuse their cookies silently.
The owner skipped both logins for the current merge; retain them as follow-up,
not a landing blocker. Legacy explicit Google Flights uses echoed one-way
whole-party totals, never a passenger multiplier. It cannot select return flights
and must not claim an outbound-only round-trip response is a complete itinerary.

When this project's MCP server is connected, prefer its typed draft tools,
resources, and workflow prompt over hand-editing YAML or constructing shell
commands. Use explicit plan IDs, inspect the revision before changing a draft,
and reconcile revision conflicts instead of overwriting newer state. Validate
after editing; unresolved routes are draft findings, not a publishable plan.
Read-only inspection must not trigger provider calls.

See [MCP workflow architecture](docs/architecture/mcp-workflows.md) for the
course-grounded design, setup, and current integration boundaries. The CLI
playbook below remains a legacy fallback for capabilities not yet exposed over
MCP; MCP support alone does not migrate the existing UI/CLI or fix all provider
middleware. Do not book, pay, or deploy publicly.

## Source-vs-cache split (KEY PRINCIPLE)

- **Tracked in git:** Python source under `travel_planner/`, frontend source
  under `web/`, skill, hooks, configs, docs.
- **NEVER commit:** anything under `plans/` (entire user trip data tree).
  `.gitignore` enforces this.
- **`plans/.gitkeep`** exists only so the directory survives clean clones; the
  rest is local cache.

## When the user says "plan my trip" / "find me an itinerary"

Activate the `.claude/skills/travel-planner` skill. It walks them through:

1. `cp .env.example .env` if needed; ask which keys they have.
1. If `plans/current.yaml` doesn't point at an existing snapshot → 5-question
   setup, OR offer `travel-planner snapshot load <name>` if any snapshot
   exists.
1. If active trip exists → start the server and open the UI.

## Python environment

Frontend CI uses Node 22. On newer Node versions with native WebStorage, run
Vitest with `NODE_OPTIONS=--no-webstorage npx vitest run` so jsdom owns the browser
storage implementation. Do not change application behavior to mask that runtime
test-environment mismatch.

`conda + uv`, NOT venv. If env doesn't exist:

```bash
conda env create -f environment.yml
conda activate travel-planner
uv pip install -e '.[dev]'
```

## CLI surface

```bash
travel-planner init                          # 5-question new trip
travel-planner build [--open]                # static HTML build to plans/output/
travel-planner serve [--open]                # FastAPI at localhost:8787 (--host/--port/--no-reload)
travel-planner snapshot save <name>          # snapshot active state
travel-planner snapshot load <name>          # switch active to snapshot
travel-planner snapshot list                 # list snapshots
travel-planner snapshot diff <a> <b>         # show what differs
 travel-planner export pdf [--open]           # A4 PDF guidebook with route maps
travel-planner version
```

## Hooks (live in `.claude/settings.json`)

- **PostToolUse on Edit/Write of `plans/snapshots/**/_.yaml,_.md`\*\*: recompute
  travel times, regenerate static build artifacts (open UIs refresh via SSE).
- **Stop**: print session diff summary ("added 3 places to day 2; day 4 still
  has 2.5h gap 14:00-16:30").

## Style

- Python: PEP 8, type-annotated everything, immutable dataclasses where
  possible, ruff + mypy strict.
- TypeScript: strict mode, Zustand for client state, TanStack Query for
  server state.
- Markdown days: front-matter YAML for structure, free-form prose underneath
  for human notes.

## Orchestration playbook (the agent's job)

When the user says _"plan my trip"_ / _"add a museum to day 2"_ / _"what's the gap on day 4"_:

### Setup phase (skip if already done)

1. If `.env` doesn't exist: `cp .env.example .env`. Tell the user it's safe to
   leave any key blank — the planner falls back to free/cached behavior.
   `GOOGLE_MAPS_API_KEY` is the most-impactful single key (unlocks places,
   directions, distance matrix, weather, Street View).

1. If no snapshot exists yet (`plans/snapshots/` is empty): run
   `travel-planner init` and ask the 5 questions: title, start_date,
   end_date, primary_destination, headcount.

1. If a snapshot exists but no `plans/current.yaml`: prompt user to pick one
   via `travel-planner snapshot load <name>`.

### Run phase

4. Default mode is `serve`. Run `travel-planner serve --open` and tell user
   the UI is at `http://127.0.0.1:8787` (with proxy from Astro at `:4321`
   in dev).

1. For static export: `travel-planner build --open` produces a single
   `plans/output/` folder you can email or take offline.

1. For PDF export: `travel-planner export pdf --open` writes
   `plans/output/pdf/<trip-id>-guide.pdf`. It uses Google Maps screenshots for
   the overview and each day when `GOOGLE_MAPS_API_KEY` is set, plus optional
   Street View POI thumbnails.

   The workflow's final `plan_activate` prebuilds BOTH `zh` and `en` PDF files using
   the same exporter, after all content edits/translations and validation. With
   MCP `--allow-network`, it returns after preparation; inspect `pdf_exports.locales`
   for ready/failed. Offline activation skips missing exports without provider
   calls. Retrying activation reuses ready languages and retries missing/failed
   ones. The webpage's desktop/mobile **PDF** action only downloads the prebuilt
   current revision in the active UI language. Neither the download GET nor
   `/api/export/pdf/status` compiles or queues work. Do not introduce JIT rendering.
   Reuse this A4 layout rather than creating a separate web-only print format.
   `GET /api/export/pdf?locale=...&revision=...` returns a revision-pinned native
   PDF attachment; the CLI accepts
   `--locale`. Populate authored `*_en` fields when preparing bilingual trip content;
   export selects them deterministically and falls back to original text when absent.
   Artifacts live outside the snapshot under `plans/exports/pdf/`; bump
   `PDF_FORMAT_VERSION` if a template/exporter change must invalidate the same
   source revision. Do not delete ready files after downloads.

### Edit phase (the killer feature)

When the user asks to add/move/remove items:

1. **Resolve places before writing.** If the item references a new location,
   call `mcp__google-maps__maps_geocode` (or `maps_search_places`) first to
   get coords. Cache the Place under
   `plans/snapshots/<active>/places/<slug>.json`.

1. **Write structured YAML.** Items live in
   `plans/snapshots/<active>/days/<YYYY-MM-DD>.yaml`. Each Item has:
   `id, type, title, place_id, time_window, cost_estimate_per_person, booking_url, tags`.

1. **Don't recompute legs by hand.** The time engine
   (`travel_planner/time_engine.py`) handles distance + gap detection.
   Just save and refresh the UI.

1. **Surface conflicts.** After every write, run `travel_planner.time_engine`
   on the affected day and tell the user about overlaps or sub-30min
   transit-not-feasible windows.

1. **Finalize the complete update once.** For orchestrated drafts, finish edits
   and authored translations, then run `plan_check_execution` / `plan_validate`
   and `plan_activate` at the current revision. Final activation is also the
   bilingual PDF preparation step; do not render on each intermediate edit or on
   a download click. Direct YAML/legacy edits are not a finalized draft workflow
   and do not automatically regenerate guidebooks.

### What-if scenarios

- `travel-planner snapshot save <name>` — branch a new scenario.
- `travel-planner snapshot diff <a> <b>` — show what differs.
- Use this freely. Cheap to create, easy to discard.

## Recommended hooks (set these up locally; not committed)

In `.claude/settings.json`:

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Edit|Write",
        "command": "travel-planner build --quiet || true"
      }
    ],
    "Stop": [
      {
        "command": "echo 'Session ended. Run `travel-planner serve --open` to view.'"
      }
    ]
  }
}
```

## What this project intentionally is NOT

- Not a booking platform — execution / payment is out of scope. This is a
  _planner_. Once the plan is locked, you book externally.
- Not collaborative — single user. If you need to share, export the static
  build folder or PDF.
- Not deployed — the web UI is local-only. Never deploy to a public URL.
- Not a Wanderlog clone — Wanderlog is great at what it does. This trades
  Wanderlog's mobile / sync / collaboration for agent-editability + git
  versioning of source code.
