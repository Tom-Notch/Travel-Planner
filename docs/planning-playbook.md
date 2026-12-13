# Planning Playbook — plan any destination with commands, not cleverness

> For the agent (any model, however weak): **follow these steps in order using
> the CLI.** Do not hand-edit YAML, do not hand-pick coordinates, do not write
> scraping code. The tools enforce correctness; your job is the _content_
> (which places, which days). If a step's command fails, read its error and fix
> that one thing — never work around the tool.

All commands are `travel-planner <...>` and act on the **active** plan (the one
`plan new` / `snapshot load` selected). Run `travel-planner --help` for the full
list.

## 0. See what data you have

```
travel-planner providers        # which guide/booking/geo providers have keys
travel-planner version          # per-key status
```

A provider marked `no key` is simply skipped later — that's fine, the plan still
builds. Never invent a key.

## 1. Scaffold the plan

```
travel-planner plan new <slug> --title "<title>" --dest "<City, Country>" \
    --start YYYY-MM-DD --end YYYY-MM-DD --tz <IANA-tz> --currency <CCY>
```

This creates the snapshot and makes it active. Pick a short kebab-case `<slug>`
(e.g. `hokkaido-2026`).

## 2. Add every place (geocoded for you)

For each location the trip visits — do **not** type coordinates:

```
travel-planner place add <place-id> --name "<中文名>" --name-en "<English name>"
# add --query "<disambiguating search text>" if the name alone is ambiguous
```

The command geocodes via Amap (China) or Google (elsewhere) and writes correct
WGS-84 coordinates. If it can't resolve a place, refine `--query`; do not fall
back to hand-picked coords.

## 3. Add days, then items

```
travel-planner day add YYYY-MM-DD --title "<day title>" --base "<city/base>"
```

Then, per day, add items referencing the place ids from step 2:

```
# an activity / meal / lodging
travel-planner item add YYYY-MM-DD --id <item-id> --title "<title>" \
    --place <place-id> --start HH:MM --end HH:MM [--notes "..."]

# a surface leg between two places (drive/walk/taxi/bus/ferry)
travel-planner item add YYYY-MM-DD --id <item-id> --title "<title>" \
    --type transit --from <place-id> --to <place-id> --mode driving \
    --start HH:MM --end HH:MM

# a flight / train / subway (renders as a straight teleport line — no polyline)
travel-planner item add YYYY-MM-DD --id <item-id> --title "<title>" \
    --type flight --from <airport-place-id> --to <airport-place-id> \
    --start HH:MM --end HH:MM
```

Item shape is validated on write, so a bad `--type` or duplicate id fails
immediately — fix it and re-run.

## 4. Fill real routes, then prove them

```
travel-planner route backfill     # fetches real polylines for every surface leg
travel-planner verify             # non-zero exit if any leg would "fly"
```

`verify` **must** be green before you show the plan to anyone. If it fails, it
names the offending leg — check that leg's `from`/`to` place ids and that both
places geocoded in step 2, then re-run backfill.

## 5. (Optional) enrich with data providers — only if keys exist

```
travel-planner providers                       # confirm availability first
travel-planner xhs search "<keywords>" --run   # RedNote guides (Apify; costs $)
travel-planner flights search ...              # flight prices (SerpAPI/RapidAPI)
```

Use `--dry-run`-style estimates where offered before spending on paid actors.
Skip any provider shown as `no key`.

## 6. Build / serve

```
travel-planner serve --open     # dev server; auto-backfills + verifies first
travel-planner build --open     # static output; verify is a hard precondition
```

Both refuse to emit a plan with a flying route, so the worst that happens is a
clear error, never a broken plan.

---

**Invariant to remember:** correctness (coords, routes, shapes) is the tool's
job; you only decide the itinerary content. If you ever feel the urge to edit a
YAML file or a coordinate by hand, that's a signal a command is missing — say so
instead of hand-hacking.

### Rail, metro and ferry geometry

Try transit routing before falling back. Google transit accepts matching direct
rail/metro geometry; Amap metro can return a line polyline, but intercity rail
results with only station coordinates are not a track shape. For routes not
covered by these APIs, use a sourced WGS-84 GeoJSON extract or OSM API/Overpass
JSON and independently check the route's ordered station/port list.

```sh
python -m travel_planner.rail_geometry PLAN_ID ITEM_ID route-spec.json tracks.geojson
```

The spec contains `stops` (ordered `[lat, lon]` coordinates including both ends),
`source` (URL and attribution), and optionally `corridors` (one list of track-name
preferences per pair of stops). Use a route-specific source or constrain the
extract where parallel services diverge; inspect the output against the published
station sequence before activating the draft. Ferry GeoJSON features must be
tagged `route=ferry` (or `fclass=ferry`); OSM ferry ways must have `route=ferry`.
The tool does not connect disconnected edges, use roads, or invent sea passages.
It updates the draft only; validate, build and activate normally.
