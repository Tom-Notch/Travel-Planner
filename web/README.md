# Travel-Planner — frontend (Astro + React)

Local-only UI for the Travel-Planner backend. **Map on the right, day-stack
accordion on the left.** Click a day → expands the timeline + draws that day's
route on the map.

## Quickstart

```sh
npm install
npm run dev          # http://localhost:4321 (proxies /api → :8787)
```

You also need the FastAPI backend running:

```sh
# from the repo root, in a separate terminal:
travel-planner serve
```

## Commands

| Command           | Action                                         |
| :---------------- | :--------------------------------------------- |
| `npm install`     | Installs dependencies                          |
| `npm run dev`     | Dev server at `localhost:4321`                 |
| `npm run build`   | Build to `./dist/`                             |
| `npm run preview` | Preview the build                              |
| `npx vitest`      | Component tests                                |
| `npx playwright test` | E2E (spins up dev server)                  |

## Layout

- `src/components/MapApp.tsx` — top-level layout (left panel + right map)
- `src/components/DayList.tsx` — vertical accordion of days
- `src/components/DayCard.tsx` — single collapsible day with stagger-reveal
- `src/components/ItineraryItem.tsx` — single timeline item, hover-linked to map
- `src/components/TripMap.tsx` — Google Maps SDK wrapper
- `src/lib/api.ts` — fetch wrappers for the FastAPI backend
- `src/lib/types.ts` — TypeScript mirrors of the Pydantic models
- `src/lib/utils.ts` — `cn()`, day color cycle, time/date/currency formatters
- `src/stores/trip.ts` — Zustand store: trip data, loading state
- `src/stores/ui.ts` — Zustand store: which day is expanded, which item is hovered/selected
