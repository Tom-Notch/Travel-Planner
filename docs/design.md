# Travel-Planner — design notes

## How the itinerary and map work together

Select a day to see its timeline and route together. On desktop, the
timeline sits beside the map so you can check the order of stops and the
time between them without switching views. On mobile, the day panel
keeps the itinerary within reach while you explore the map.

Travel Planner stores each trip locally as YAML and JSON. You can ask an
agent to move a stop or try a different route, then compare the revised
plan with a saved snapshot.

## Data shape

```
Trip
├── metadata        (id, dates, destination, timezone, currency)
├── people[]        (id, name, role, preferences)
├── bases[]         (where you sleep — name + nights[] + place_ref)
├── days[]          (one per date, ordered)
│   └── items[]     (Activity / Meal / Transit / Lodging / Flight / FreeTime)
│       └── time_window: { start, end, duration_minutes }
│           place_id: → Place (FK)
│           cost / booking_url / tags / booking_status
├── reservations[]  (parallel track — Flights, Lodgings, Cars, Restaurants)
├── places{}        (cached Google Place metadata, cross-day reuse)
└── budget          (caps + buffer)
```

The hierarchy lives on disk as one YAML per day + one JSON per place. See
`travel_planner/storage.py`.

## Architecture diagram

```
┌─────────────────────────────────────────────────────────────────┐
│  Claude Code (agent)                                             │
│  • reads CLAUDE.md + plans/snapshots/<active>/                  │
│  • calls google-maps MCP for geocode/places/directions          │
│  • writes day/yaml + places/json files                          │
│                                                                  │
│  ↓                                                               │
│                                                                  │
│  travel_planner (Python pkg, conda + uv)                         │
│  ├─ models.py      — Pydantic v2 typed graph                    │
│  ├─ storage.py     — read/write YAML/JSON                       │
│  ├─ time_engine.py — leg + gap computation (haversine fallback) │
│  ├─ render/        — static HTML build                          │
│  ├─ exporters/     — PDF guidebook, ICS, Calendar push          │
│  ├─ cli.py         — typer: init, build, serve, snapshot, …    │
│  └─ server.py      — FastAPI: /api/trip, /api/events (SSE)     │
│                                                                  │
│  ↓ JSON over /api                                                │
│                                                                  │
│  web/ (Astro 5 + React 19)                                       │
│  ├─ DayList → DayCard → ItineraryItem  (left panel accordion)   │
│  ├─ TripMap (Google Maps JS SDK)        (right panel)           │
│  └─ Zustand stores: trip, ui (selection / hover)                │
└─────────────────────────────────────────────────────────────────┘
```

## Source-vs-cache split

The core discipline is simple: **source code in git, trip data local.**

- Tracked: `travel_planner/`, `web/`, `tests/`, `docs/`, root examples
- Gitignored: `plans/` (the entire trip data tree), `output/`, `web/dist/`,
  `.claude/`, `.env`

A fresh clone is a _codebase_. You configure your one trip and your data
stays local. `trip.example.yaml` is only a tracked schema/sample seed; the real
`trip.yaml` lives under `plans/snapshots/<name>/`.

## Design choices we deliberately picked

| Choice          | What we picked                                        | Why                                             |
| --------------- | ----------------------------------------------------- | ----------------------------------------------- |
| Source of truth | YAML+JSON on disk                                     | Versionable, human-editable, agent-editable     |
| Hierarchy       | Trip → Day → Item                                     | Groups stops and travel legs by day             |
| Time engine     | Pure-Python, haversine fallback, Distance Matrix swap | Unit-testable in isolation; degrades gracefully |
| Map             | Google Maps or Amap                                   | Shows stops and routes for the selected day     |
| Snapshots       | Per-named directory under `plans/snapshots/`          | Cheap branching; one-line CLI to switch / diff  |
| Multi-trip      | One repo per trip (clone the codebase)                | Keeps gitignored cache simple                   |
| UI state        | Zustand for client, no server-side React              | Local app — server is dumb JSON pipe            |

## Things deliberately out of scope (v1)

- Collaboration / sharing (single user)
- Mobile native (responsive web is good enough for local viewing)
- Day-of GPS tracking ("you're 5 min from your next item")
- Direct booking (call Stripe / Expedia / etc.) — _plan, don't execute_
- Public deploy (UI is loopback-only)
- Email confirmation auto-import (later — Gmail MCP is wired)

## What would make v2

- Drag-reorder items inside a day (the data layer supports it; just need UI)
- What-if branching surface with side-by-side timeline diff
- More PDF templates beyond the current A4 guidebook export
- Google Calendar push (`mcp__claude_ai_Google_Calendar__create_event`)
- Auto-fill open gaps via Anthropic API + nearby-search
- Real-time price refresh via Kiwi / Skiplagged / LiteAPI MCPs
