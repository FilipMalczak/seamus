# 0099: Session Health Monitoring, Stall Recovery Ladder, and Hash-Chained Reseeding

## Context

Prior to this decision, Seamus handled fatal unhandled crashes post-mortem via the LLM-based Autocontinue Daemon (`daemons.autocontinue`, [0070-SUPERSEDED-autocontinue-daemon.md](./0070-SUPERSEDED-autocontinue-daemon.md), [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md)), and enforced a coarse superstep cap via `SystemSettings.recursion_limit`. Non-fatal in-turn pathologies had no automated detection or recovery:

1. Repeated identical tool calls, identical tool outputs, and clustered tool errors could spiral without raising a fatal exception.
2. Same-error test/build loops and workspace stagnation (turns producing no filesystem changes) were invisible to error-only counters.
3. Transient provider errors (429 rate limits, 5xx responses, timeouts) either relied on opaque SDK retries or immediately tore down the turn into a `RUN_ERROR` + `Attempt` fork.
4. Empty terminal completions after tool calls or reasoning left sessions stalled in `AWAITING_USER` with only a static `inferenceStopped` marker in the UI.
5. No deterministic sampling seed plumbing existed for decorrelating stuck trajectories upon retry.

## Decision

1. **Typed Stall Signal Taxonomy & Optional EWMA Score Projection**:
   - Deterministic, synchronous, zero-LLM detectors inside `SessionHealthSupervisor` (`src/seamus/harness/health.py`) emit typed `StallSignal` events across four v1 families:
     - **F1 (`infra_transient`)**: `TRANSIENT_PROVIDER_ERROR` (HTTP 429 excluding quota/billing exhaustion, 408/5xx, network/timeout errors).
     - **F2 (`model_loop`)**: `IDENTICAL_TOOL_CALL`, `IDENTICAL_TOOL_OUTPUT`, `TOOL_ERROR_CLUSTER`.
     - **F3 (`progress_stagnation`)**: `SAME_MISTAKE_SIGNATURE` (normalized failure output repeated across runs), `WORKSPACE_STAGNATION` (mutating/execution turns with unchanged workspace state, suppressed in `plan/discuss` and `plan/make` and ignoring read-only inspection tools).
     - **F4 (`user_intent_stall`)**: `CONTINUE_NEEDED` (non-error `RUN_FINISHED` with no assistant text after tool/reasoning activity, respecting `EMPTY_TURN_EXEMPT_TOOLS`, pause state, pending waits, and pending phase transitions).
   - `SessionHealthMiddleware.awrap_tool_call` evaluates completed tool calls synchronously inside the `tools` node before LangGraph enters the next `model` step (eliminating async event-stream races with `DynamicSystemPromptMiddleware`), while `SessionAgentRunner._run_loop` retains `TOOL_CALL_RESULT` evaluation as a deduplicated fallback (`_health_evaluated_tool_call_ids`) for custom/mock agents.
   - An EWMA health score (`0–100`, decaying on signals and recovering monotonically on clean steps) is computed as a UI display projection; interventions are triggered by typed signals and per-signal escalation state rather than a single opaque scalar.

2. **Tiered Recovery Ladder & Unbounded Hash-Chained Seeding**:
   - Responders escalate cheapest-first under per-attempt and per-session budgets with cooldowns and outcome verification:
     - **R0 `BACKOFF_HOLD`**: jittered exponential backoff inside `SessionHealthMiddleware` before failing a turn on transient provider errors (`max_retries=0` on `ReasoningChatOpenAI` when active).
     - **F4 `AUTO_CONTINUE`**: bounded synthetic continuation turn when inference ends empty (`max_empty_continues`).
     - **R2 `EVIDENCE_NOTE`**: deterministic `FACTS + CONSTRAINT + OPTIONS` guidance injected via `DynamicSystemPromptMiddleware` (`<session_health_guidance>` in [prompt.py](../src/seamus/harness/prompt.py)) on the next model call, preserving LangGraph checkpoint fidelity (`INV-078`) and automatically clearing once subsequent behavior recovers.
     - **R6 `TOOLKIT_SWAP`**: temporary attempt-scoped tool ban overlay in `SessionAgentRunner.get_active_tools_for_request()` paired with an `EVIDENCE_NOTE`, automatically lifted after clean steps or by operator override.
     - **R4-B `CLEAN_POINT_RETRY` + R5 `RESAMPLE_KICK`**: cooperative drain via `RunControl.request_drain("health_reseed")`, followed by `HarnessStore.fork_attempt_async(trigger=AttemptTrigger.RECOVERY, ...)` from `find_last_successful_bubble(...)` with `inference.resample_k` incremented.
     - **R7 `PAUSE_CONSULT`**: cooperative drain and session pause (`paused=True`) when budgets are exhausted or in conservative planning phases (`plan/discuss`, `plan/make`).
   - Instead of fixed 4-slice UUID segments, sampling seeds use an unbounded deterministic SHA-256 hash chain (`derive_session_seed(session_id, resample_k) -> 31-bit non-negative int`). `ReasoningChatOpenAI._get_request_payload()` injects `seed` for `openrouter` and `openai` formats when health monitoring is not `off`, and automatically disables `seed` for the session with a diagnostic note if an upstream endpoint rejects `seed` with a 400 error.

3. **Default `observe` Mode, Non-Forking Controls & UI Visibility**:
   - `AgentConfig.health` (`SessionHealthConfig`) defaults to `mode = HealthMode.OBSERVE` so operators collect signal/trigger visibility immediately without autonomous mid-turn interventions until switched to `active`.
   - `AgentConfig.execution_fingerprint()` excludes `"health"` (so toggling `observe` / `active` / `off` or thresholds via `ConfigModal` or `PATCH /session/{id}/health` never triggers a `RECONFIGURE` attempt fork), while retaining `inference.resample_k` inside the fingerprint for exact attempt provenance.
   - `HEALTH_SIGNAL` and `HEALTH_INTERVENTION` persist as structural events in `thread_events` (skipped by `_compute_rewind_plan` so `INV-078` checkpoint rewind semantics remain untouched), while `HEALTH_UPDATED` is broadcast-only. On restart, `SessionHealthSupervisor.rehydrate_from_events()` restores health score, budgets, and incident history from persisted events without requiring additional SQL tables.
   - The Web UI renders paired Trigger→Fix `HealthEventCard` items inline in the chat stream (filterable via the `[H]` toggle / `include_health` query parameter), exposes a live **Health** status pill with 1-click `Active` / `Observe only` / `Off` switching, adds an **Inspector → Health** sub-tab, and adds a **Session Health & Recovery** card in `ConfigModal`.

4. **Deferred Scope**:
   - **R3 `HistoryPrune`** (mid-flight checkpoint message tail replacement) and **R4-A in-place checkpoint replay** are deferred pending dedicated `INV-078` checkpoint-surgery verification.
   - **R1 `EnvRepair`** automated playbooks (beyond existing stale git lock and sandbox recovery), fuzzy near-repeat argument similarity detection, and per-seed cooldown memory are deferred to future iterations and recorded in [backlog.md](../knowledge/backlog.md).

## Consequences

- Operators gain immediate, inspectable visibility into non-fatal agentic stalls and can opt into autonomous recovery per template, agent, or live session, or turn both UI rendering and backend detection off cleanly.
- Existing `autocontinue` failure handling remains intact for fatal errors and acts as the downstream backstop when health retries or `observe` mode let an error terminate the run.
- Steerable showcase queues (`examples/steerable/session-health/`) provide deterministic, offline verification and interactive demonstrations of loop, stagnation, empty-turn, and transient-error scenarios.

