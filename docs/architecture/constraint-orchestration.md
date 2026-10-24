# Constraint-driven travel orchestration

## Contract

The planner constructs an executable state trajectory, not merely a list of
recommended stops. A weaker host supplies typed candidate data; application code
owns routing, sequencing, meals, temporal precedence, daily endpoints, validation,
and publication. Better model judgment should improve preferences, not be required
to remember physical continuity.

Travel duration must originate in an actual Google/Amap route response. Never use
straight-line distance divided by speed, zero for unknown travel, or model-written
duration as a substitute. Cache the supplier, coordinates, requested mode and
departure, response duration, geometry, and retrieval time. Unknown or unsupported
routes remain unresolved. Static walking routes may be reused across departures;
time-dependent routes are tied to the queried departure. Provider durations are
estimates, not guarantees about future real-world conditions.
The current Amap driving adapter exposes a current estimate, not a future-departure
forecast; evidence records this as `current_estimate` rather than claiming otherwise.

## Existing components and choice of implementation

Reuse the existing Pydantic domain, DraftStore revisions, PlanPipeline publication,
official MCP SDK, and provider settings. The old OR-Tools optimizer assumes one
BnB and distance/speed travel estimates; it is not an execution authority. Its
CP-SAT assignment is useful background, but does not represent an on-demand,
departure-dependent routing oracle or vehicle-location state.

Use a small domain-specific, event-driven state search rather than a new generic
workflow engine. Each transition requests a real route at the state's departure,
then advances time through travel, waiting and the visit. The search backtracks
when a locally appealing action prevents meals, precedence or the final boundary.
Do not claim global optimality or infer global infeasibility from missing evidence,
provider budgets or an incomplete candidate bank. LangGraph is not required to
execute this fixed pipeline; no new framework dependency is introduced.

## Typed input

- A planning problem names each day's actual initial/final place and timezone-aware
  start/deadline, available transport modes, and required lunch/dinner windows.
- Candidate visits have stable IDs, place references, duration, timezone-aware
  availability windows, required/optional status, preference utility, meal coverage,
  and recorded cost. Windows are input evidence, not facts invented by the solver.
- Explicit precedence relates candidate IDs. Trip dates, lodging nights and locked
  reservations are reconciled before publishing. Private driving is permitted only
  when the vehicle is at the traveler; its location persists across transitions.
- Candidates are not routes. Clients cannot supply supplier evidence or change a
  previously installed execution contract through ordinary draft replacement.
- Multi-day problems declare `lodging_by_night` explicitly when the draft has no
  lodging yet; an arbitrary terminal place is never inferred to be a hotel.
  Lodging reservations' `related_day_dates` identify their occupied trip nights
  (the final trip day is checkout, not a night); reconcile these with the declared
  lodging and bases. Split ambiguous stay/date associations before orchestration.
- Costs are whole-party USD cents. Candidate costs must match linked reservation
  and confirmed-item totals (per-person prices are multiplied by party size).
  Non-USD accounting and category caps require an explicit model and currently
  return actionable errors. The trip ceiling includes its configured contingency:
  spendable cost is at most `ceiling / (1 + buffer_pct)`.

## Execution and state

State consists of absolute time, place, visited IDs, covered meal slots, accumulated
cost, vehicle location and scheduled actions. Daily terminal states must satisfy
the final place/deadline; the next day starts at the preceding final place unless
an explicitly modeled overnight movement connects them.

The initial implementation finds the first feasible plan, prioritizing earliest
window deadlines; utility breaks deadline ties. It does not optimize utilization
of long idle periods. It reports its search scope rather than calling the result globally
optimal. Optional candidate omission is explicit; required candidates and meals
cannot be silently dropped. Impossible, unsupported and evidence-incomplete cases
are different outcomes.
Imported fixed flight/transit bookings and rental pickup/dropoff contracts are
not yet represented as selectable state transitions. Such reservations explicitly
block re-planning until modeled; they are not silently erased or certified. The
current search does not explore every possible delayed departure, so `not_found`
is not a proof that the finite mathematical problem is infeasible either.

## MCP and persistence

Expose a revision-aware `plan_orchestrate` operation plus offline
`plan_check_execution`. Orchestration obtains evidence, constructs the itinerary,
validates it independently, then commits once with compare-and-swap. Build and
activation continue through PlanPipeline. Checkpoint the problem, route evidence
and stage events privately under `plans/output/planning-runs/`; resume must inspect
the current revision instead of replaying writes. Reads never call suppliers.
Supplier failures are checkpointed as negative query results too, so a small
provider budget can advance past failed modes on the next request. Ordinary resume
does not repeat those paid requests; `retry_failed_routes=true` explicitly refreshes
negative results once after a transient outage, then resume with the default false;
do not set it on every retry. It retains positive evidence. Server network-policy
and call-budget refusals are not cached; actual timeouts, HTTP/provider failures
and no-route responses are cached negatives until explicitly refreshed. The adapter
does not prove whether an unavailable response is permanent, so these remain
`evidence_incomplete`, not an infeasibility claim. `search_exhausted`
means the search frontier was not checkpointed: reduce the candidate bank or
increase the server-side search budget; unchanged retries do not resume it.

Attach the execution contract and server-owned route evidence to the draft and
snapshot so a subsequent edit is checked against the same rules. Existing legacy
snapshots remain readable but are not relabeled execution-certified. An execution
check is revision-specific and proves modeled constraints against recorded input
evidence, not hotel inventory, prices or opening hours beyond that evidence.
The same contract reconciles current dates, timezones, bookings, lodging and budget
on admission and every edit re-check. Confirmed source item identity and booking
metadata survive replanning. Other unbooked itinerary items are replaced; retain
desired visits by including them in the candidate bank. Day notes are preserved.
Local snapshots and private evidence files remain trusted local storage, not a
signed response archive: response hashes are diagnostics, not supplier signatures.
Concurrent identical requests are not a distributed job queue; route forecasts
are recorded estimates without live inventory or automatic freshness guarantees.

## Model boundary

Use a replaceable typed decision interface for semantic candidate scoring and
preference classification. Jev is one optional implementation (Choice/Score/Noul),
not a source of physical facts or a replacement for the scheduler/checker. Its
credentials remain server-side; network inference is explicit. A deterministic
backend makes controlled tests independent of model access. Synthetic tests are
not evidence of Jev or any live weak model's performance.

Jev's returned score is normalized from its 0..2 rubric to utility 0..1.
Live `jev-1.14.0` responses independently round probabilities and scores to two
decimal places. Validation allows only the accumulated rounding error (0.015
for three probabilities and 0.020 for their weighted mean versus score), while
still rejecting nonfinite, out-of-range, missing-level or inconsistent outputs.
Returned probabilities remain unchanged; utility uses the provider's score,
not a reconstructed higher-precision estimate.

### Credential routing and explicit live verification

Keep `TYPESAFE_API_KEY` in the server environment, never in model tool arguments.
On macOS a credential stored under Keychain service `OpenClaw TypeSafe API`,
account `api-key`, can be injected only for the child command:

```bash
conda activate travel-planner
TYPESAFE_API_KEY="$(security find-generic-password -s 'OpenClaw TypeSafe API' -a api-key -w)" \
  python -m tests.integration.jev_probe \
  --output plans/output/validation/jev-live-smoke.json
```

Use the same environment injection when starting `travel-planner-mcp` with an
explicit workspace and `--allow-network`. Do not enable shell tracing or print
the environment. No credential file or service configuration change is needed.

The explicit probe sends synthetic descriptions only. It checks direct scoring,
reversed preferences, MCP tool discovery and scoring through an actual stdio
subprocess pinned to this checkout, plus rejection when server network access
is disabled. It writes credential-free observations and never activates a plan.
It is not collected by ordinary pytest, and is not an end-to-end trip-quality,
route, price, availability or weak-model benchmark.

## Acceptance

1. A disordered, minimally capable candidate-proposing host completes a known
   solvable task through real MCP discovery and orchestration.
2. Validate spatial/time continuity, actual supplier durations, daily boundary
   states, meals, precedence, required visits, budget and vehicle resources.
3. Exercise backtracking/optional omission, unavailable routing, stale revisions,
   cache reuse, interrupted/resumed work and preservation of independent edits.
4. Refuse forged evidence and re-check a modified published trajectory; invalid
   drafts never acquire an execution-feasible label.
5. Separate deterministic provider fixtures, live supplier probes and live model
   evaluations. Report feasible-plan production, not only invalid-plan rejection.
