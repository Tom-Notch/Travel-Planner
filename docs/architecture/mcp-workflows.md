# Agent-facing MCP workflow

## Why this boundary

The original planner already has valuable models, authoring helpers, time and
route checks, and provider adapters. Its agent interface is a mix of shell
commands, hand-edited YAML, implicit active-snapshot state, and instructions in
`CLAUDE.md`. Exposing every CLI command as an MCP tool would preserve those
problems. This iteration instead gives agents a typed, workspace-scoped draft
editing workflow while keeping the existing CLI and UI.

The MCP server is an **environment interface**, not a new reasoning model or
an autonomous booking agent. The host chooses what to do next; application code
validates and executes the request. No new LLM framework is needed.

## Course-to-design mapping

This design draws on CMU **11-768: AI Agents**, Fall 2026. Slide numbers below
refer to the lecture PDFs, not an inferred generic agent architecture. Personal
Notability copies and annotations are not included in this repository.

| Course evidence                       | Application decision                                                                                                                                                                                              |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Tool Use, slides 24 and 28            | Typed registration/dispatch is necessary, but schema validity is not trip correctness. Check dates, references, and route readiness in application code.                                                          |
| Tool Use, slides 42–46                | MCP standardizes discovery and invocation. Use the maintained [official Python SDK](https://github.com/modelcontextprotocol/python-sdk); do not implement JSON-RPC or expose upstream secrets as tool parameters. |
| Tool Use, slides 49–50                | Parallelize independent reads only. Edits depend on the last observed plan revision.                                                                                                                              |
| Tool Use, slides 54–56                | Test discovery, arguments, operation order, and the resulting plan, including operational errors. A discoverable tool list is not end-to-end proof.                                                               |
| Memory and Skills, slides 9 and 29–32 | Put compact reusable guidance in an on-demand prompt; keep tested state manipulation in code. Read detail resources when needed instead of dumping all trips into context.                                        |
| Planning, slides 13, 16, 18, and 46   | Represent preconditions and persistent state; let validation feedback change the proposed itinerary. A plan is revisable, not guaranteed correct.                                                                 |

## Contracts

The [constraint orchestration](constraint-orchestration.md) path adds
`plan_orchestrate`, which constructs a timed state trajectory from a finite
candidate bank using actual supplier routing responses. `plan_check_execution`
checks the current editable trip against its server-owned persisted contract.
Its feasible label is distinct from legacy render readiness.
`plan_score_candidates` optionally uses Jev for preference matching; application
code still owns all physical constraints.

- The server owns one explicit absolute workspace root. A tool supplies plan
  IDs, not arbitrary file paths. The active-snapshot pointer is not authority.
- Inspection is draft-aware and offline. Reading a plan must not silently
  geocode, backfill routes, incur provider costs, or alter the snapshot.
- Draft changes are validated before commit and use a revision precondition.
  A stale caller must inspect again, reconcile, and retry; it must not overwrite
  a newer draft. Local write coordination and revisions are not a distributed
  lock against unrelated editors.
- Missing route geometry is valid **draft state**, not evidence that a trip is
  publishable. Integrity and route findings must remain distinguishable.
- Route geometry is **server-owned**. `plan_replace_draft` ignores a caller's
  `route_cache` and item `polyline`, `waypoints`, `distance_meters` and
  `duration_seconds`; it carries them over from the current revision while a
  leg's type, mode and endpoints are unchanged, and drops them for a changed or
  new leg. Moving a place's coordinates more than `MOVED_PLACE_METERS` (25 m)
  also drops the geometry of every leg and cached connection that starts or ends
  there, so refining a pin (for example to a booked address) re-routes its legs.
  Only `routes_refresh` (or a legacy snapshot's backfilled files) can
  supply them, so a model cannot make a straight line look routed.
- Provider availability describes capability or credential presence, never
  credential values. The host cannot create authorization by supplying a
  Boolean in an ordinary tool call.
- Every day is anchored to lodging. Each night needs a base (`nights` +
  `place_ref`); each day must start where the previous night was spent and end
  where the coming night is spent (the trip's own first start and last end are
  free). Validation reports unanchored days and nights without lodging as
  readiness issues, so such a plan cannot be built or activated.
  `plan_anchor_lodging` inserts the missing departure/return legs (walking within
  ~1.2 km straight-line, otherwise the chosen mode); routes come from the next
  `routes_refresh`. Meals or stops must not be pinned to the lodging place to
  fake an anchor.
- Bookings are decided on recorded comparisons. When the trip's preferences set
  `min_options_per_booking`, every unbooked reservation needs at least that many
  distinct priced options in `metadata.options` (each with `id`, `name`,
  `price_total`, `url`, plus fields such as walking minutes or flight times) and a
  `chosen_option_id`; otherwise validation reports a readiness issue. The web UI
  renders these as a sortable comparison table under each booking.
- Activation is the only operation that changes what the local UI shows.
  `plan_activate` builds (or reuses) the revision artifact offline, copies its
  snapshot into `plans/snapshots/<snapshot_name>` with a rename swap, marks the
  copy as activation-owned (`.activated.json`) and atomically repoints
  `plans/current.yaml`. A snapshot without that marker is hand-maintained and is
  never replaced; activate under another name instead. Open browsers pick up the
  change through the server's live-update stream without a manual reload.
- No bookings, purchases, arbitrary shell execution, or public deployment.

## Running the tools and harness

Use the repository's conda environment, then install the optional transport:

```bash
conda activate travel-planner
uv pip install -e '.[dev,mcp]'
travel-planner-mcp --workspace /absolute/path/to/workspace
```

The stdio process needs no HTTP port or public deployment. Its workspace is
explicit; the MCP client's working directory does not select a plan.

| Tools                                                       | Contract                                                                                                |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `plan_list`, `plan_get`, `plan_validate`, `provider_status` | Offline inspection, revisions, integrity/readiness, credential presence only                            |
| `plan_create`, `plan_replace_draft`                         | Typed atomic draft authoring; revision conflicts require reconciliation                                 |
| `place_resolve`                                             | Explicit bounded provider lookup; returns an unconfirmed candidate, not a uniquely verified destination |
| `routes_refresh`                                            | Explicit revision-checked missing/stale route refresh; unsupported modes and failures remain unresolved |
| `plan_build`                                                | Validated, revision-specific local snapshot/output artifact; original snapshots are untouched           |
| `plan_anchor_lodging`                                       | Offline, revision-checked: insert legs so each day starts and ends at that night's lodging              |
| `plan_activate`                                             | Offline: show a render-ready revision in the local UI; never replaces a hand-maintained snapshot        |

Network tools require operator startup `--allow-network`; provider calls are
bounded by `--max-provider-calls`. The host/model cannot grant this policy in a
tool argument. Credentials are read server-side from the workspace environment.
Resources are `travel://plans`, `travel://plans/{plan_id}`, and
`travel://workflow`; retrieve `plan_trip_workflow` for the on-demand playbook.

The actual bounded agent host is `travel_planner.agent_harness`. It discovers
tool schemas/prompts over MCP, correlates tool results with call IDs, serializes
mutations, handles errors and budget stops, records validation evidence, and
saves private checkpoints under `plans/output/agent-runs/`. Resume re-inspects
unknown write outcomes instead of blindly replaying them. The injected model
interface supports deterministic offline responses; an explicit `--model`
uses the project's existing Anthropic dependency and upstream environment key.
No paid model is selected by default.

Run the included synthetic demonstration in a **fresh scratch workspace**:

```bash
mkdir /tmp/travel-mcp-demo
travel-planner-agent --workspace /tmp/travel-mcp-demo \
  --offline-script examples/mcp/offline-agent.json \
  --task "Demonstrate synthetic offline planning only"
```

The [script](../../examples/mcp/offline-agent.json) is an offline orchestration
fixture, not a researched trip or evidence of real-model planning quality.
The CLI's explicit `build --plan` path consumes the same validated draft
pipeline; legacy active-snapshot commands remain available.

## Intended agent trajectory

1. Discover tools and load the planning prompt.
2. List or inspect the explicitly named draft; retain its revision.
3. Resolve requirements and gather location evidence using an appropriate
   authorized provider. Do not invent coordinates or confirmed reservations.
4. Propose a typed draft edit. Keep independent place research separate from
   dependent itinerary changes.
5. Apply against the inspected revision; on conflict, inspect and reconcile.
6. Run validation. Report unresolved references, time conflicts, and route
   readiness; repair the draft before claiming the task is complete.
7. Explicitly resolve/refresh missing provider evidence when server policy
   permits it, validate again, and build the selected revision locally.
8. Activate the revision so the local UI shows it; connected browsers update by
   themselves.

## Evaluation and boundaries

Offline protocol tests should launch the real stdio server with the official
SDK client, discover tools/resources/prompts, and execute a complete draft
trajectory. Test invalid IDs, stale revisions, invalid dates/references, and
recovery after an error as well as successful edits.

This implementation does not certify live provider reliability, real-model
tool selection, booking success, or real-world availability. The new
`plan_orchestrate` capability searches for a modeled-feasible witness, not a
globally optimal tour. The validated build/export paths share the
draft pipeline; existing active-snapshot UI editing is not automatically
migrated. Offline host/protocol trajectories and injected provider tests are
execution evidence, not a live-model or real-travel benchmark.
