# 0102: Reusable Agent Supervision Middleware

## Context

Agents working on longer tasks (such as the `plan/discuss` exploration phase) can spend many inferences investigating a topic without consolidating findings, surfacing open questions, or shifting toward the next productive activity. Different operational modes and phases benefit from different supervision strategies, ranging from deterministic Python functions to LLM-powered evaluators or agents.

We want supervision to be an intrinsic part of a DeepAgent's execution graph so callers interact with a supervised agent as an ordinary DeepAgent without external orchestration loops.

## Decision

Introduce a standalone, reusable supervision framework in `src/seamus/harness/supervision.py` (re-exported from `seamus.harness`) built on LangChain/DeepAgents `AgentMiddleware`:

1. **Core Abstractions & Protocols**:
   - `SupervisionResult(directive: str | None = None, record: Any = None)` (frozen, slotted dataclass). `directive` and `record` are independent: `directive` optionally injects an instruction into the agent's conversation, while `record` is opaque supervisor state persisted by the runtime.
   - `SupervisionContext(messages, previous_results, inference_count, metadata)` (frozen, slotted dataclass). `messages` is an incremental window of non-directive conversation messages accumulated since the previous supervision, including tool calls and tool results.
   - `ScheduleContext(inference_count, previous_results, metadata)` (frozen, slotted dataclass).
   - `Supervisor` and `Scheduler` callable `Protocol`s accepting both synchronous and asynchronous implementations. `SupervisionMiddleware` always requires a `Scheduler` callable (no integer shorthand).

2. **Scheduling Semantics & Validation**:
   - The runtime owns the countdown and invokes `Scheduler` only (a) initially before the first main-agent inference and (b) after each completed supervision — never on intermediate inferences.
   - Valid returns are `0` (supervise immediately), positive `int` `N` (supervise after `N` completed main-agent inferences), and `None` (disable further scheduled supervision). Negative integers raise `ValueError`; `bool` and non-`int` values raise `TypeError`.
   - Returning `0` consecutively without an intervening main-agent inference raises `ValueError` immediately to catch buggy schedulers aggressively.
   - Only main-agent inferences (`model` node completions) increment `inference_count` and decrement the countdown; auxiliary LLM calls made by supervisors or schedulers do not count.

3. **LangGraph Hook Topology & Tool-Call Safety**:
   - `before_model` / `abefore_model`: initializes the schedule before the first inference and runs due supervisions (initial `0` or countdowns deferred past tool execution).
   - `after_model` / `aafter_model` (`@hook_config(can_jump_to=["model"])`): increments `inference_count`, decrements positive countdowns, and when countdown reaches `0`:
     - If the latest `AIMessage` has pending tool calls (without matching `ToolMessage`s), defers supervision so `tools` executes first and directives are never injected between an assistant tool-call message and its tool results.
     - Otherwise (no pending tool calls), runs supervision immediately; if a `directive` is returned, injects `HumanMessage(content=directive, additional_kwargs={"supervision_directive": True})` and sets `jump_to="model"` so the agent gets a turn to process it.
   - `after_agent` / `aafter_agent` (`@hook_config(can_jump_to=["model"])`): handles due supervision after `return_direct=True` tool completions, jumping back to `model` if a directive is injected.
   - Directives never appear in subsequent `SupervisionContext.messages`; they are exposed only through `previous_results`.

4. **Sync/Async Protocol Bridging**:
   - In async hooks (`abefore_model`, `aafter_model`, `aafter_agent`), coroutine callables are awaited directly on the event loop; synchronous callables run in a one-shot daemon thread preserving `contextvars` so blocking supervisors/schedulers do not stall the event loop (and if a sync wrapper returns an awaitable, it is awaited on the loop).
   - In sync hooks (`before_model`, `after_model`, `after_agent`), awaitable results are resolved via `asyncio.run` (offloaded to a one-shot thread if an event loop is already running in the calling thread).

5. **Thread-Scoped Persistence & Restart Determinism**:
   - `SupervisionState(AgentState)` registers `PrivateStateAttr`-annotated channels (`supervision_results`, `supervision_last_message_id`, `supervision_message_cursor`, `supervision_schedules`) so they are excluded from public input/output schemas and `SubAgentMiddleware` propagation.
   - `supervision_results` is stored as plain dicts (`[{"directive": ..., "record": ...}]`) rather than raw `SupervisionResult` dataclasses to avoid LangGraph `JsonPlusSerializer` unregistered-type warnings and maintain full compatibility with `LANGGRAPH_STRICT_MSGPACK=true`, `MemorySaver`, `AsyncSqlCheckpointSaver`, and `GitCheckpointSaver`.
   - `supervision_results` is shared across all `SupervisionMiddleware` instances operating on the same LangGraph Thread and isolated across Threads.
   - Per-middleware schedule state (`initialized`, `countdown`, `inference_count`, `last_schedule_was_zero`) is persisted in `supervision_schedules` keyed by `middleware.name`, keeping each middleware's countdown independent of `supervision_results` while ensuring deterministic resumption across turns and process restarts.

## Deferred Scope

Deliberately out of scope for this MVP and recorded under `## Deferred` in [../knowledge/backlog.md](../knowledge/backlog.md):
- Generalized Agent Runtime Control / Execution Graph, policy/trigger systems, arbitration, intervention lifetimes, reentrancy/cooldowns, and replay.
- Generalized context management (transformation, compaction, pruning, reset, reconstruction).
- Multi-supervisor orchestration, multi-step supervisory workflows, subflows, and detached execution.
- Named, hierarchical, or cross-Thread supervision histories and filtering.
- Unifying `SessionHealthSupervisor` into a broader runtime-control mechanism (existing health subsystem preserved as-is).
- Reflective agent capabilities (live introspection and self-modification).

## Consequences

- Any DeepAgent can adopt periodic supervision by passing `SupervisionMiddleware(supervisor=..., scheduler=...)` in `middleware=[...]` without changing caller invocation patterns.
- Deterministic supervisors and schedulers behave identically across multi-turn conversations and process restarts.
- Wiring concrete supervisors into `SessionAgentRunner` (e.g. for `plan/discuss`) can build directly on this tested framework without refactoring core mechanics.

## Cross-References
- [../knowledge/abstractions.md](../knowledge/abstractions.md)
- [../knowledge/requirements.md](../knowledge/requirements.md)
- [../knowledge/invariants.md](../knowledge/invariants.md)
- [../knowledge/vocabulary.md](../knowledge/vocabulary.md)
- [../knowledge/architecture.md](../knowledge/architecture.md)
- [../knowledge/backlog.md](../knowledge/backlog.md)

