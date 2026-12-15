# 0122 — Generalized Spend Budgets and Exhaustion Policies


## Context


Session Health already owns *behavioural* guardrails (loops, stalls, crashes) and the usage layer
already records every LLM call with tokens, cost and provenance. What was missing is an
**economic** guardrail: a declarative answer to "this run may spend at most X, and here is what
should happen when it reaches the limit".


Hard-coding one number was rejected up front. Operators think in different units and different
scopes — "$20 per session", "2M tokens per agent", "300k tokens for this thread", "one attempt may
not exceed 500k", "cap `plan/make` mode separately" — and the same run may legitimately carry
several of those simultaneously. The feature is therefore a **rule list**, not a threshold: each
rule is "spend at most X of Y, and report at T1, T2, …", where Y is a scope and X is either a USD
amount or one token metric.


Two properties constrained the design more than anything else:


1. **Usage already has a single choke point.** Every agent, daemon and subagent call funnels
   through `SessionAgentRunner._record_raw_usage()`, so a synchronous in-memory meter fed from there
   can never miss or double-count a call. Polling SQL on every step would be slower *and* racier.
2. **`dispatch_user_input()` auto-unpauses.** Any rule that pauses on "spend ≥ limit" would
   immediately re-pause after the operator's very next message. Exhaustion therefore had to be
   **edge-triggered with a latch**, not level-triggered.


## Decision


### 1. `BudgetConfig` / `BudgetRule` — configuration, not state


`AgentConfig.budget: BudgetConfig` (`src/seamus/config/models.py`) holds the declarative rules:


```python
BudgetScope       = Literal["agent", "session", "thread", "attempt", "mode"]
TokenKind         = Literal["input", "output", "cached_input", "reasoning", "total"]
BudgetOnExhausted = Literal["pause", "grace_then_pause", "autoresume"]
BudgetWhenOver    = Literal["nothing", "complain", "reset"]

class BudgetRule(BaseModel):
    id: str                              # default uuid4().hex[:8]
    scope: BudgetScope
    mode: str | None                     # required iff scope == "mode"
    usd_limit: Decimal | None
    token_limit: int | None
    token_kind: TokenKind | None         # required iff token_limit is set
    thresholds: list[float] = [0.8, 0.95]
    include_daemons: bool = True
    follow_forks: bool = True


class BudgetConfig(BaseModel):
    rules: list[BudgetRule] = []
    on_exhausted: BudgetOnExhausted = "pause"
    when_over_budget: BudgetWhenOver = "nothing"
    grace_inferences: int = 1
    complaint_interval_inferences: int = 10
```


Validators reject the ambiguous cases at configuration time: exactly one of `usd_limit` /
`token_limit`; `token_kind` iff `token_limit`; `mode` iff `scope == "mode"`; thresholds strictly
between 0 and 1 and strictly increasing; unique rule ids; no `${` template expressions in `id` or
`mode`. `grace_inferences` / `complaint_interval_inferences` are *soft*-validated: they are only
meaningful for one policy each, so an ignored setting logs a warning instead of blocking a save.


### 2. Budget edits never fork an Attempt


`budget` is one of the settings that describe *how to police* a run, not *what the run is*.
`execution_fingerprint()` explicitly pops it (`data.pop("budget", None)`), exactly like `health`
and `chat_supervision`, so editing a limit in the config modal does not create a `RECONFIGURE`
Attempt and does not invalidate the current one. `copy_with_overrides()` merges a nested `budget`
override the same way it merges `health`.


### 3. Two quantities, one offset


The evaluator (`BudgetEvaluator`, `src/seamus/harness/budget.py`) tracks two scalars per session:


- `spend_total` — true cumulative spend. Drives the inspector, the chat chip and the audit trail.
- `allowance_offset` — cumulative spend captured at the last reset. **One per session**, shared by
  every rule, because the exhaustion policy itself is global.

The enforced counter is `spend_total − allowance_offset`. A reset is therefore a *meter zero*, never
a limit change: the configured limit is untouched, and lowering a limit below the already-spent
amount behaves predictably.


### 4. Synchronous evaluation at the usage choke point


`_record_raw_usage()` calls `BudgetEvaluator.on_usage(record)` immediately after buffering the
record. The evaluator keeps per-scope counters, each with a **dual view** — daemon-inclusive and
`role != "daemon"` — so `include_daemons` is a property of the rule, not of the counter. Thread
counters resolve forks through `root_resolver` when `follow_forks` is set; mode counters key off the
thread's mode. Nothing is `await`ed in this path: events are appended in memory (the next
`_flush_unpersisted_events_to_sql` persists them because the thread's event list grew) and the live
snapshot goes out via `broadcaster.broadcast_sync()`.


Counters are **seeded** from SQL once per run (`get_budget_totals`, `_seed_budget_meter`) and then
accumulated locally. Seeding queries only the scopes that actually have a rule, degrades to
zero-seeded counters on failure, and ends with `prime_after_seed()`, which absorbs already-crossed
thresholds silently — money spent before this process started observing must not produce a burst of
advisories or an immediate pause. `agent` scope is additionally re-aggregated from SQL before each
model step, because other sessions of the same agent are spending concurrently.

Priming absorbs *threshold state only* and deliberately keeps queued advisories, because the meter
is re-seeded at the start of **every** turn, not just the first. An advisory is queued by the
`on_usage` check of the call that crossed the threshold and is delivered by the next `before_model`;
clearing the queue while priming would silently swallow every crossing made by the previous turn's
usage, so the operator would never hear about a threshold until the following call happened to cross
another one. "Start-up replay" is suppressed by the fired-threshold set alone, which is exactly what
the seeding is for.


### 5. Exhaustion is edge-triggered with a latch


Crossing the limit **latches** the rule and produces one `BUDGET_EXHAUSTED` event. The latch clears
only on `reset`, an explicit `extend`, `disable`, or a user resume under a non-pausing policy. This
is the whole anti-livelock mechanism: `dispatch_user_input()` clears `session.paused`, so a
level-triggered rule would pause again on the very next turn and the session could never run.


The drain itself reuses the health path verbatim — `request_drain("budget_exhausted")` →
`GraphDrained` → the `_run_loop` `finally` block → `_persist_budget_pause(thread)`, which sets
`session.paused`, persists `paused = true`, broadcasts `SESSION_PAUSED` and deliberately does **not**
set `_pending_pause_wake`. Resume stays user-controlled.


| `on_exhausted` | `when_over_budget` | Behaviour |
|---|---|---|
| `pause` | `nothing` | one pause; unpause → free-running silently |
| `pause` | `complain` | one pause; unpause → free-running + periodic nag |
| `pause` | `reset` | one pause per allowance; each unpause buys a fresh meter |
| `grace_then_pause` | any | one wrap-up advisory + `grace_inferences` calls, then drain |
| `autoresume` | `nothing` | first crossing recorded; keeps running |
| `autoresume` | `complain` | keeps running + periodic nag |
| `autoresume` | `reset` | keeps running; meter zeroes at each crossing |


### 6. Advisories are coalesced and phase-aware


At most **one** directive per check, listing every crossed rule in one compact block plus one
directive chosen by `thread.phase` (discuss → consolidate and `plan()`; make → finalize for
approval; execute → converge and verify; chat → wrap up). One message per crossing would inject N
supervisory messages in a single turn — each of which can trigger an extra inference — so the
advisory would burn the budget it warns about.


Delivery reuses the existing plumbing: `format_supervisory_directive()` for the marker,
`BudgetMiddleware` modelled on `SessionHealthMiddleware`, registered immediately after the health
middleware and before the phase supervisors, and deferred whenever `has_pending_tool_calls()` is
true (injecting between an assistant tool call and its results breaks the tool-call protocol).


Directive text carries **percentages and rounded remaining units only — never dollar amounts**.
A model told "$3.41 left" optimizes against that number; a model told "82% of the allowance used"
converges without learning prices. The operator-facing surfaces (inspector, chip, events) do carry
USD.

Queued advisories are **invalidated by any meter mutation** (`reset`, `extend`, `disable`). Those
percentages describe the allowance as it was before the operator acted, so delivering one after a
reset would report "80% used" of a meter that was just zeroed. Mutations therefore drop the queue
and, where the new state still warrants an advisory, recompute it from the post-mutation counter.


### 7. No new schema


`llm_usage` already stores tokens, cost and `cost_source` per call, and `threads` already stores the
mode needed for mode-scoped rules. `sessions.paused` already exists for the pause path. The only new
state is the per-session allowance offset, which rides on the `BUDGET_RESET` event itself
(`allowance_offsets` + `allowance_offset_usd`), so replaying a session's events reconstructs the
meter exactly. `BUDGET_EXTENDED` / `BUDGET_DISABLED` likewise carry their own mutation, and
`BUDGET_EXHAUSTED` carries the latched `rule_ids`.


### 8. Event semantics


- `BUDGET_UPDATED` is **non-persisted** (live-only) — it is a snapshot, not a fact.
- `BUDGET_THRESHOLD`, `BUDGET_EXHAUSTED`, `BUDGET_EXTENDED`, `BUDGET_RESET`, `BUDGET_DISABLED` are
  **structural flush** types: they force an immediate SQL flush.
- All five are skipped by `extract_branchable_bubbles()` and by
  `GitCheckpointSaver._compute_rewind_plan()`. A budget event may never become a branch point or a
  reseed anchor: branching off "budget exhausted" would produce a forked thread inheriting the same
  exhausted meter.
- No transcript preset change and no new renderer. `_extract_typed_bubbles()` has no fallback
  branch, so unknown `BUDGET_*` types create no transcript rows, and the advisory itself already
  renders through the existing `SupervisoryMessageBlock`.


### 9. Steerable usage emission


`SteerableChatModel` emitted no usage at all, which made every budget rule untestable and
undemoable under the only zero-cost provider. `SteerableResponse` gained opt-in `input_tokens` /
`output_tokens` / `cached_input_tokens` (default `0`), and the model emits one `RawUsage` through a
`_usage_sink` hook when a response declares a non-zero count. Defaults are zero, so existing queues
behave byte-identically. Because a scripted call has no provider cost, steerable sessions have
`cost_source == "unavailable"`: only **token** limits are demonstrable there, and USD rules log a
single advisory-only warning.


### 10. Three session-control endpoints, no config fork


`POST …/session/{id}/budget/{extend,reset,disable}` mutate the **live** meter and append the
corresponding event to the open thread. They intentionally require a running runner (HTTP 409
otherwise): the mutation is a runtime fact about the current meter, not a configuration change — a
persisted config edit would fork an Attempt and would not affect an in-flight session. Extending a
rule clears its latch and recomputes fired thresholds so lower thresholds do not replay; resetting
zeroes the meter and re-arms everything; disabling disarms enforcement without discarding
accumulated spend.


### 11. Operator surfaces


- **Config modal** — a `Spend Budgets` card (`BudgetSection.tsx`) with per-rule unit/scope/limit/
  report-at/threshold controls, plus policy selectors. Client-side validation mirrors the backend
  validators so a bad draft is caught before the save round-trip.
- **Inspector** — a `Spend Budgets` card in the `inference` sub-tab next to the usage card: per-rule
  meters with latched/suspended state, `Extend 2x`, `Reset`, `Disable`, total spend, allowance
  offset and the unresolvable-cost counter. `build_inspect_report()` shows `budget = None` for
  read-only/archived reports.
- **Chat top bar** — `chat-budget-chip` next to the existing cost chip, showing the *tightest*
  rule's percentage; the tooltip shows scope, limit and true `spend_total`. The chip is fed by
  `BUDGET_UPDATED` over SSE, so it tracks spend without a refetch. The cost chip and the health pill
  are unchanged.


### 12. Backlog, not scope


Per-clock complaint cadence (a "nag every N minutes" mode) and USD-denominated metrics for providers
that report no cost are deliberately out of scope and recorded in
[backlog.md](../knowledge/backlog.md).


## Consequences


- Budgets are expressible per scope in the unit the operator thinks in, and several rules can be
  active at once — the tightest one wins in the chip, each one independently reports and latches.
- Exhaustion is observable (`BUDGET_EXHAUSTED`), explainable (threshold advisories), and recoverable
  (`extend` / `reset` / `disable` / resume) without restarting the session.
- Config edits are cheap: no Attempt fork, no fingerprint churn.
- The meter is windowed by a single per-session offset, so a reset applies to every rule at once.
  That is a deliberate simplification matching the global exhaustion policy.
- Rule scopes that depend on other sessions (`agent`) require a SQL re-aggregate before each model
  step; scopes local to this session (`session`, `attempt`, `thread`, `mode`) do not.
- Budget advisories are *soft*: the model may ignore them. Only the drain is hard.
- `steerable` sessions can exercise the token path but never the USD path, because a scripted call
  has no resolvable cost.


## Cross-References


- [REQ-079](../knowledge/requirements.md#req-079-spend-budgets-and-exhaustion-policies)
- [INV-093](../knowledge/invariants.md#inv-093-budget-accounting-and-edge-triggered-exhaustion)
- [vocabulary.md — Spend Budget](../knowledge/vocabulary.md#spend-budget)
- [abstractions.md](../knowledge/abstractions.md) (`BudgetConfig`, `BudgetRule`, `BudgetEvaluator`,
  `BudgetMiddleware`)
- [0097-llm-usage-and-cost-tracking.md](./0097-llm-usage-and-cost-tracking.md) (the usage ledger this
  reads)
- [0099-session-health-and-recovery.md](./0099-session-health-and-recovery.md) (pause/drain reuse)
- [0102-agent-supervision-middleware.md](./0102-agent-supervision-middleware.md) (middleware order)
- [0104-supervisory-message-marker-and-health-directives.md](./0104-supervisory-message-marker-and-health-directives.md)
  (the directive marker)
- [0056-steerable-model-provider.md](./0056-steerable-model-provider.md) (scripted usage emission)
- [0110-chat-mode-supervision.md](./0110-chat-mode-supervision.md) (the config-card pattern reused)
