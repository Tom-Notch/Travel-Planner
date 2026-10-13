# Provider Harness & Guaranteed Planning Pipeline — Design

> Historical CLI/provider status (2026-07): **all listed phases marked done.** P1 tool-driven authoring · P2 provider
> registry + unified schemas + adapters · P3 Amap geo provider + registry-backed
> `guide search` · P4 planning playbook (`docs/planning-playbook.md`) · P5
> frontend MapRenderer registry. Future providers (美旅通/Duffel/Amadeus, hotels)
> now plug in as one adapter + one registry entry. Owner: Tom Notch.
> This document is the long-term architecture reference. It is written so a
> _fresh or weak_ agent can pick up any phase and execute it without re-deriving
> the design. If you change the architecture, update this file first.

> Agent-interface update (2026-10): the historical status is not an end-to-end
> guarantee for shared provider middleware, draft transactions, unattended
> orchestration, or MCP. See [MCP workflows](mcp-workflows.md) for the new typed
> agent boundary and explicit remaining integration work. New MCP reads do not
> enrich implicitly; draft editing and publishability are distinct states.

## 0. Guiding principle

**Tools carry the intelligence; the agent only orchestrates.**

A weak model planning a _new_ destination must not be able to produce a broken
plan (flying/straight routes, wrong formats, missing geocodes). Correctness is
enforced by **tools and a guaranteed pipeline**, never by the cleverness of
whichever model is driving. Every capability is a **CLI command** (idempotent,
cached, credential-gated) — the agent composes commands, it never hand-writes
scraping code or hand-draws routes.

Concretely, we optimize for:

1. **Repeatability** — planning Yunnan or Hokkaido follows the _same_ pipeline.
2. **Dumb-agent-proof** — the pipeline refuses to emit an invalid plan.
3. **No on-the-fly code** — data fetching is codified into scripts/subcommands.
4. **Graceful degradation** — a provider with no credentials is skipped, and the
   plan still builds (just without that data).
5. **Extensibility** — adding a provider = add one file + register it.

## 1. Current state (2026-07)

The package already has a plugin-shaped layout, but each provider is ad-hoc:
its own result dataclass, its own client, its own caching, no shared interface.

| Concern                       | Today                                                                                         | Problem                                                                            |
| ----------------------------- | --------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Routing                       | `enrichers/directions.py` (Google) vs `amap_directions.py` (Amap)                             | Same job, two shapes, no interface                                                 |
| Route correctness (output)    | `verify` / `build` / `serve` already hard-fail (`_enforce_route_guarantee` → `typer.Exit(1)`) | **Output is already safe** — a bad plan can't build/serve                          |
| Route correctness (authoring) | agent hand-edits YAML: place ids, lat/lng, item shape                                         | **The real gap** — wrong coords route to the wrong point; no tool-driven authoring |
| Content/guides                | `sources/xiaohongshu.py` (Apify)                                                              | Bespoke schema, bespoke cache                                                      |
| Booking                       | `sources/flights.py` (`FlightOffer`)                                                          | Flights only; no hotel/transport; no common `Offer`                                |
| Preview                       | `street_view.py` (Google/Baidu)                                                               | Bespoke                                                                            |
| Map render (FE)               | `TripMap` (Google) / `AmapTripMap` (Amap)                                                     | Two components, ad-hoc selection                                                   |
| i18n (FE)                     | `lib/i18n` (locale registry + catalog)                                                        | **Already the target pattern** — use as template                                   |
| Authoring                     | Hand-coded per-trip importer modules or agent-written YAML                                    | **No validated, tool-driven authoring path → the "flying routes" pain**            |

## 2. Target architecture

### 2.1 Provider kinds (each its own contract — do NOT force one god-interface)

- **GeoProvider** (backend): directions/routes, geocoding, preview.
  Impls: Google, Amap, Baidu. Output: `Route`, `PlacePreview`.
- **GuideProvider** (backend): search travel notes/guides.
  Impls: Xiaohongshu (Apify), Meilütong, Mafengwo… Output: `GuideNote`.
- **BookingProvider** (backend): search offers for flights / hotels / transport.
  Impls: Duffel, Amadeus (intl); Ctrip/Apify (CN-domestic). Output: `Offer`.
- **MapRenderer** (frontend): basemap + language + theme.
  Impls: Google, Amap.
- **LocaleProvider** (frontend): i18n catalog + formatters. Already exists.

### 2.2 Shared harness (the "central processing + unified format" layer)

Each provider kind gets a `Protocol` (Python) / interface (TS):

```python
class Provider(Protocol):
    id: str                       # "amap", "duffel", "xiaohongshu"
    kind: str                     # "geo" | "guide" | "booking"
    def capabilities(self) -> Capabilities: ...   # regions, modes, output types
    def is_available(self, settings) -> bool: ...  # credentials present?
    def search(self, params) -> list[Normalized]: ...  # → unified schema
```

- **Registry** (`travel_planner/providers/registry.py`): providers self-register
  (`@register`). `registry.available(kind, region=…)` returns only providers
  whose `is_available()` is true and whose `capabilities` match — this is where
  **credential-gating** and **region selection** live. In-repo providers by
  default; the registry can later also read `entry_points` for third-party
  plugins without changing call sites.
- **Middleware** (applied uniformly, not re-implemented per provider): caching
  (TTL / content-hash under `plans/cache/<kind>/`), **cost estimation + budget
  guard + `--dry-run`**, rate-limit / retry / timeout.
- **Anti-corruption / normalization**: every adapter maps its raw response to a
  unified **Pydantic** model (`Route`, `GuideNote`, `Offer`, `PlacePreview`).
  These models are the contract the rest of the app depends on.

### 2.3 Unified schemas (sketch)

- `Offer{ kind: flight|hotel|transport, price_usd, currency_native, segments|nights,
provider_id, deep_link, booked: bool }`
- `GuideNote{ title, url, images[], summary, place_refs[], rating?, cost_hint? }`
- `Route{ from_id, to_id, mode, polyline, distance_m, duration_s, coord_system }`

## 3. The guaranteed planning pipeline (the "flying routes" fix)

Planning a new destination runs a **fixed, tool-enforced** pipeline. Content
(which places, which days) is the agent's job; correctness is the tools' job.

```
travel-planner plan new <slug> --dest "…" --dates … --lang zh,en
      → scaffolds trip.yaml + empty days
travel-planner place add <slug> <name>        # geocodes via GeoProvider, writes places/*.json
travel-planner day add <slug> <date> --item … # adds items referencing place ids
travel-planner route backfill <slug>          # fills real polylines (region-appropriate provider)
travel-planner verify <slug>                  # route_guarantee + connections; NON-ZERO EXIT on violation
travel-planner enrich <slug> [flights|guides] # optional, only if creds present
travel-planner build <slug> --open            # verify is a hard precondition
```

**Enforcement rule:** `build` and `serve` MUST call `verify` and **refuse to
emit** a plan with route violations. Authoring commands (`day add`, etc.) should
run a fast local check and warn. This is what makes "flying routes" structurally
impossible regardless of the driving model.

## 4. Construction blueprint (phased; each phase self-contained)

Dependency order top-to-bottom. Each phase ends green (tests + `verify`).

- **Phase 1 — Tool-driven authoring.** Output-side enforcement already exists
  (`build`/`serve` hard-fail via `_enforce_route_guarantee`). The gap is the
  _authoring_ side: the agent hand-writes YAML and fumbles place coords/shape.
  Add first-class idempotent commands so the agent never hand-edits YAML:
  `travel-planner plan new <slug>` (scaffold), `place add` (geocode via
  GeoProvider → writes `places/*.json` with correct lat/lng), `day add` /
  `item add` (validated against the models), and `route backfill` (first-class
  wrapper over `backfill_snapshot`). Deliverable: a new trip is authored
  entirely through validated commands, so wrong coords / broken shapes can't
  enter in the first place. _Files: `cli.py`, new `commands/authoring.py`._
- **Phase 2 — Provider registry + Protocols + normalization.** Introduce
  `providers/{registry,base}.py` and the per-kind Protocols; wrap the existing
  GeoProvider (google/amap directions), GuideProvider (xiaohongshu), and
  BookingProvider (flights) as registered adapters emitting unified schemas.
  Centralize caching/cost middleware. No behavior change; pure consolidation.
- **Phase 3 — CLI-ify every data source.** Every provider = a subcommand
  (`travel-planner guide search`, `flights search`, …) that is credential-gated
  and cached, so the agent never writes fetch code. Add `--dry-run` cost preview.
- **Phase 4 — Planning playbook (skill).** A documented, command-driven
  procedure (a skill / `docs`) that a weak agent follows to plan any destination
  end-to-end. This is the "hand it to a dumb model" deliverable.
- **Phase 5 — Frontend parity.** Fold `TripMap`/`AmapTripMap` selection behind a
  small `MapRenderer` registry mirroring the i18n locale registry.

## 5. Provider inventory (current + planned, credential-gated)

- Geo: **Amap** (`AMAP_SERVICE_KEY`, CN), **Google** (`GOOGLE_MAPS_API_KEY`, intl).
- Guide: **Xiaohongshu/Apify** (`APIFY_TOKEN`); planned: Meilütong, Mafengwo.
- Booking: **flights via Apify** today; planned **Duffel** / **Amadeus** (intl,
  only if the user supplies a key); CN-domestic (Ctrip/12306) stays scrape-based.
- Any provider with no credential is **skipped**, not an error.
