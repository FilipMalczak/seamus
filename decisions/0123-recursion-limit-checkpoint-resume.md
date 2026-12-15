# 0123 — Recursion-Limit Checkpoint Resumption and GC

## Context

Seamus previously relied solely on raising LangGraph's `recursion_limit` (`DEFAULT_RECURSION_LIMIT = 5000`, configurable via `SEAMUS_RECURSION_LIMIT` and `SystemSettings.recursion_limit`) to avoid premature `GraphRecursionError` crashes on extended multi-step runs ([REQ-034](../knowledge/requirements.md#req-034-operational-modes-multi-phase-plan-lifecycle-tabbed-plan-artifacts-and-recursion-limit), [INV-041](../knowledge/invariants.md#inv-041-operational-mount-permissions-non-blocking-tabbed-plans-and-recursion-limit)).

As LLM horizons grow, even a 5,000-superstep cap can be reached legitimately during long autonomous tasks (for example, extended tool-use loops across large codebases). Simply doubling `recursion_limit` again is a temporary patch rather than a durable fix, and running thousands of supersteps in a single continuous Python generator invocation can accumulate uncollected objects in memory.

Meanwhile, Seamus already has dedicated loop, stall, pause, and spend guardrails ([0099-session-health-and-recovery.md](./0099-session-health-and-recovery.md), [0122-budgeting-and-spend-limits.md](./0122-budgeting-and-spend-limits.md)), so `recursion_limit` should act as a bounded execution slice rather than a fatal turn termination boundary.

## Decision

Wrap the LangGraph `astream_events` stream inside `SeamusLangGraphAgent.prepare_stream()` (`_wrap_stream_with_recursion_resume`) in `src/seamus/harness/runner.py`:

1. **Slice-level `recursion_limit` with checkpoint resumption**: When `astream_events` raises `GraphRecursionError`, `SeamusLangGraphAgent` closes and drops the exhausted stream, checks `self.graph.aget_state(config)` for pending `next` nodes, and—when pending nodes exist—resumes execution from the latest saved checkpoint by starting a new `astream_events` stream with `input=None` (via `get_stream_kwargs`).
2. **Garbage collection at the slice boundary**: Before resuming from the checkpoint, `SeamusLangGraphAgent` runs `gc.collect()` to reclaim objects accumulated over the completed recursion slice.
3. **Single-run AG-UI continuity**: Wrapping at the `prepare_stream` stream boundary keeps `LangGraphAgent._handle_stream_events` (`self.active_run`, `RUN_STARTED` / `RUN_FINISHED`, accumulated `usage`, active subagent tracking, and step/lane state) intact across slices without emitting duplicate `RUN_STARTED` or spurious `RUN_ERROR` events.
4. **Guardrails preserved**:
   - If `RunControl.is_draining` is set when `GraphRecursionError` is caught, resumption stops and raises `GraphDrained` cleanly.
   - If the graph has no checkpointer or `aget_state(config)` has no pending `next` nodes, `GraphRecursionError` is re-raised rather than looping.
   - `DEFAULT_RECURSION_LIMIT` (`5000`), `SEAMUS_RECURSION_LIMIT`, and `SystemSettings.recursion_limit` remain unchanged as the per-slice superstep limit.

## Consequences

- Long-running agent turns no longer fail with `GraphRecursionError` when they exceed `recursion_limit`; each slice checkpoints, runs `gc.collect()`, and continues seamlessly from the latest checkpoint.
- Unbounded/pathological loops continue to be governed by `HealthSupervisor` (stall/repeat detection), `BudgetEvaluator` (spend caps), and user pause (`RunControl`).
