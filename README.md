# Travel-Planner

Locally-run, agent-orchestrated trip planner. **Day-driven itinerary on the
left, Google Map on the right.** Click a day → expands its timeline, draws its
route on the map. Inspired by Wanderlog, but local-only, no collaboration, no
sync, fully agent-editable from Claude Code.

> Sister project to [Housing-Radar](https://github.com/Tom-Notch/Housing-Radar).
> Same architectural bones (Python 3.12 + conda + uv backend, Astro 5 + React 19
>
> - shadcn frontend), different domain.

## Design principles

1. **Source code in git, trip data in local cache.** Everything under `plans/`
   is gitignored. The repo is a _codebase_; clone it, configure for your trip,
   and your trip data stays on your machine.
1. **Agent-native.** A project skill at `.claude/skills/travel-planner/SKILL.md`
   teaches Claude (and Codex / Cursor agents) how to read & write the trip
   structure. You converse with the agent to add items; the planner renders.
1. **Day-driven hierarchy.** Trip → Day → Item, ordered. Time arithmetic, gap
   detection, opening-hours checks all derive from this shape.
1. **One trip per clone.** Each cloned repo serves a single trip's data.
   Snapshots inside `plans/snapshots/` let you keep alternatives (Plan A vs B
   vs what-if scenarios) and switch between them in one command.
1. **Local-only UI.** Web UI runs on `localhost:8787`; never deployed publicly.

## Quickstart

This project uses **conda + uv** for Python env management (mirrors
Housing-Radar / Unified-Spherical-Frontend).

```bash
git clone https://github.com/Tom-Notch/Travel-Planner.git && cd Travel-Planner

# Backend env (Python 3.12 + uv via conda)
conda env create -f environment.yml
conda activate travel-planner
uv pip install -e '.[dev]'

# Frontend (Astro + React)
cd web && npm install && cd ..

# Configure (all keys optional — every feature has a free fallback)
cp .env.example .env
# Edit .env for your Google Maps key (most-impactful single key).

# Init or migrate
travel-planner init                                  # 5-question setup
# or, to load an existing snapshot:
travel-planner snapshot list
travel-planner snapshot load sample-plan-A

# Run
travel-planner serve --open
```

Or, simpler: open this repo in Claude Code and ask _"plan my Hawaii trip"_.
The project-local skill at `.claude/skills/travel-planner/SKILL.md` walks the
rest.

Trip state is intentionally local: `travel-planner init` writes the real
`trip.yaml` under `plans/snapshots/<name>/`, and `plans/` is gitignored. The
tracked `trip.example.yaml` is only a schema/sample seed, not an active config.

## Two run modes

| Mode                       | Command                       | Use case                                                                                  |
| -------------------------- | ----------------------------- | ----------------------------------------------------------------------------------------- |
| **Static build** (default) | `travel-planner build --open` | One-shot. Output is a self-contained `plans/output/` folder you can email / take offline. |
| **Server**                 | `travel-planner serve --open` | FastAPI at `localhost:8787`. Live editing from the agent. WebSocket-driven map sync.      |

## Layout

```
┌─────────────────────────────────┬────────────────────────────┐
│  Sample itinerary                │                            │
│ ─────────────────────────────── │                            │
│  ▸ Day 1  Sample activity       │                            │
│  ▸ Day 2  Sample activity       │     [Google Map: that      │
│      ◇ 09:30 USS Arizona         │      day's route polyline   │
│      ◇ 12:00 Lunch — Highway In  │      auto-fit, color-coded  │
│      ◇ 16:45 Mauka Warriors Luau │      markers]               │
│  ▸ Day 3  Sample activity        │                            │
│  ▸ Day 4  Sample activity        │                            │
│  ▸ Day 5  Sample activity        │                            │
│  ▸ Day 6  Sample activity        │                            │
│  ▸ Day 7  Sample activity        │                            │
│  ▸ Day 8  Sample activity        │                            │
└─────────────────────────────────┴────────────────────────────┘
```

## Snapshots

Multiple plan variants live under `plans/snapshots/`:

```bash
travel-planner snapshot list                              # see all
travel-planner snapshot save plan-c-extended-stay        # snapshot the active state
travel-planner snapshot load sample-plan-B          # switch active to plan B
travel-planner snapshot diff plan-a plan-b               # show what differs
```

## PDF guidebook export

Create a shareable A4 PDF with reservation summaries, budget, full itinerary
text, one full-trip route screenshot, one focused route screenshot per day, and
Google Street View POI thumbnails when `GOOGLE_MAPS_API_KEY` is set:

```bash
travel-planner export pdf --open
```

The default output is `plans/output/pdf/<trip-id>-guide.pdf`. Use
`--output <path>` to choose a different file, or `--no-poi-images` to skip
Street View thumbnails.

## Agent integration

The skill at `.claude/skills/travel-planner/SKILL.md` handles:

- _"Add Hanauma Bay to day 2 at 10am"_ — geocodes, slots, recomputes travel times
- _"What's the gap on day 4?"_ — runs the time engine
- _"Move Pearl Harbor to day 3 — what breaks?"_ — what-if planner
- _"Build the PDF guidebook"_ — wraps `travel-planner export pdf`
- _"Push it to my Google Calendar"_ — uses Calendar MCP

## Tech stack

- **Backend:** Python 3.12 (httpx, pydantic v2, pydantic-settings, FastAPI, Typer, Rich)
- **Frontend:** Astro 5 + React 19 + TypeScript + Tailwind v4 + shadcn/ui +
  Google Maps JS SDK + Zustand + Framer Motion + TanStack Query
- **Exports:** A4 PDF guidebooks via Playwright/Chromium, with Google Maps route
  screenshots and optional Street View thumbnails
- **Env management:** conda + uv

## License

MIT.
