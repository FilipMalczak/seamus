# Inference-Level Message History

Authoritative specification of the inference-level message sequence sent to the language model (`SystemMessage`, `HumanMessage`, `AIMessage` text/reasoning/`tool_calls`, `ToolMessage`) across normal turns, cross-session branching, in-session `Attempt` retries, operational mode/phase thread switches, and restart reconciliation.

---

## 1. Scope & Boundary: Inference History vs. Audit/Display Events

Seamus maintains two distinct representations of a thread's execution:

1. **Display & audit event stream (`thread.events` / `thread_events`)**: Filtered, coalesced AG-UI events (`TEXT_MESSAGE_*`, `REASONING_*`, `TOOL_CALL_*`, `ARTIFACT_*`, `ATTEMPT_TRANSITION`) used for SSE streaming, UI bubble pagination, and slice/commit lookup.
2. **Inference-level message history (`lg_checkpoints` `messages` channel + dynamic `SystemMessage`)**: The ordered LangChain `BaseMessage` list persisted in LangGraph checkpoints and passed to the chat model on every superstep alongside the freshly rendered dynamic `SystemMessage` (`DynamicSystemPromptMiddleware`).

Whenever a session branches, retries, switches threads, or recovers from a crash, **the kept inference history must remain intact and tool-call balanced**: every prior `user`, `assistant` (text, `reasoning_content`, and `tool_calls`), and `tool` message before the cut point is preserved verbatim, without silent truncation, duplicated overlap, or spurious synthetic resets. See [REQ-063](./requirements.md#req-063-inference-level-message-history-fidelity-across-branching-retries--thread-switches) and [INV-078](./invariants.md#inv-078-exact-inference-history-preservation-non-duplicated-overlap-seeding--rewind-non-truncation).

---

## 2. Cross-Session Branching (`branch_session`) Cut-Point Semantics

`HarnessStore.branch_session()` locates the cut point (`_locate_branch_target`) in the target thread's resolved events, materializes the sliced AG-UI events into the new session's thread (stripping `ATTEMPT_TRANSITION` markers), copies the source thread's checkpoints, and rewinds them via `GitCheckpointSaver.copy_and_rewind_thread()` / `_compute_rewind_plan()`.

The table below specifies the exact inference-level history and next LLM input payload for every branch target and position:

| Target & Position | Inference History Kept in Branched Thread | Thread Status & Resumption | Exact Next LLM Input (`[SystemMessage] + ...`) |
| :--- | :--- | :--- | :--- |
| **After `tool_call`** | Everything up through `AIMessage(tool_calls)` + matching `ToolMessage` | `AWAITING_LLM` (resumes immediately) | `[kept history ending with ToolMessage]` |
| **Before `tool_call`** | Everything up through `AIMessage(tool_calls)` (post-`AIMessage` `ToolMessage` dropped; pending LangGraph `tools` node intact) | `AWAITING_LLM` (resumes immediately) | Tool executes first (no LLM call); next LLM call receives `[kept history + new ToolMessage]` |
| **After `user_message` `U`** | Everything strictly before `U` (`U` excluded from checkpoint rewind) | `AWAITING_LLM` (resumes immediately dispatching `U`) | `[kept history + U]` (`U` appears exactly once) |
| **Before `user_message` `U`** | Everything strictly before `U` | `AWAITING_USER` (waits for user) | On next user message `U'`: `[kept history + U']` |
| **After final `bot_message` (no `tool_calls`)** | Everything up through and including that `AIMessage` | `AWAITING_USER` (waits for user) | On next user message `U'`: `[kept history + that AIMessage + U']` |
| **After `bot_message` that also emitted `tool_calls`** | Everything strictly **before** that `AIMessage` (see note below) | `AWAITING_LLM` (resumes immediately) | `[kept history up to preceding HumanMessage or ToolMessage]` |
| **Before `bot_message` / `bot_thinking`** | Everything strictly before that `AIMessage` | `AWAITING_LLM` (resumes immediately) | `[kept history up to preceding HumanMessage or ToolMessage]` |
| **Before the first item of an overlap-seeded thread (`sliced_events == []`)** | Leading overlap carryover messages from the predecessor thread (if present) | `AWAITING_LLM` (resumes immediately) | `[overlap carryover messages]` (auto-wake synthetic fallback fires only if overlap is absent) |

> **Atomic `AIMessage(tool_calls)` boundary**: In OpenAI/OpenRouter chat inference, an assistant turn's text and `tool_calls` belong to a single `AIMessage`, and providers reject an `AIMessage` with `tool_calls` unless every `tool_call_id` is immediately followed by a matching `ToolMessage`. Branching `after` a `bot_message` bubble that also issued `tool_calls` therefore rewinds to the checkpoint immediately preceding that `AIMessage` (preserving all prior turns and tool results) and re-runs inference cleanly; branching `after` the `tool_call` itself keeps both the `AIMessage` and its `ToolMessage`. When checking whether a `bot_message` issued `tool_calls`, `_find_branch_slice_point` scans only within the **current assistant turn** (stopping at `STEP_FINISHED(model)`, `RUN_FINISHED`, or the next turn/message boundary), so plain-text `bot_message` replies in earlier turns remain `AWAITING_USER` even when later turns invoke tools.

### Restart & Interrupted-Session Recovery (`resume_interrupted_sessions`)

When recovering an interrupted turn whose final user message `last_u` needs replay (`needs_user_replay`), `HarnessStore.resume_interrupted_sessions()` trims any partial assistant events after `last_u` and **unconditionally** rewinds the thread's checkpointer with `exclude_user_message_id=last_u.id` before calling `runner.resume_turn(thread, user_message=user_msg)`—even when no partial assistant events were flushed to `thread.events`. This prevents duplicate `HumanMessage`s or stale post-crash checkpoints while preserving prior turns and any overlap seed.

---

## 3. In-Session Retries (`fork_attempt` / `fork_attempt_async`)

For inference-level message history, an in-session `Attempt` fork (`RETRY`, `RECOVERY`, or `RECONFIGURE`) follows the **exact same cut-point matrix** as cross-session branching:

- The new `Attempt`'s open thread receives the copied and rewound LangGraph checkpoint state from `target_thread` (including any leading overlap carryover prefix `target_thread` received from an earlier phase/mode thread), and preserves every message up to the cut point verbatim.
- The difference between retry and branch is purely at the session/feed layer: earlier completed phase threads (`plan/discuss`, `plan/make`) remain visible in the session's resolved thread timeline ([INV-077](./invariants.md#inv-077-resolved-attempt-timeline-visibility--counting)), whereas a branched session starts with a single open thread containing the materialized slice.

---

## 4. Thread Switches & Overlap Seeding

Operational mode switches (`chat ↔ plan`) and Plan phase transitions (`discuss → make → execute`, or `resume_discussing()` → `discuss`, or `enter_plan_mode()` → `plan/discuss`) close the current thread and open a fresh successor thread `T_next` inside `session.head_attempt`.

### How Overlap Seeding Works

1. At the start of `T_next`'s first `_run_loop()` execution, `SessionAgentRunner._seed_thread_overlap(T_next)` checks whether `T_next`'s LangGraph state already has any messages (`if cur_messages: return`).
2. When `T_next` is genuinely empty and `AgentConfig.thread_message_overlap > 0` (default `5`), `_seed_thread_overlap` finds `T_next`'s immediate predecessor `T_prev` in `session.resolve_attempt_threads()`.
3. `select_message_overlap(prev_messages, overlap)` first trims any trailing unanswered or partially answered `AIMessage(tool_calls)` batch from the tail of `prev_messages`, then takes up to the trailing `overlap` messages and **expands backward** whenever `window[0]` is a `ToolMessage` (or drops leading `ToolMessage`s if no predecessor exists), guaranteeing balanced tool-call pairs at both ends of the overlap seed.
4. `_seed_thread_overlap` writes those carryover messages into `T_next`'s checkpoint via `graph.update_state(...)`, producing a root seed checkpoint (`parent_config = None`, `metadata["source"] == "update"`).
5. **Auto-wake trigger fallback (`_provide_messages_for_request`)**: Only when **both** the checkpoint history and seeded overlap are empty (for example, `thread_message_overlap == 0` or an empty predecessor thread) does `SessionAgentRunner._provide_messages_for_request()` supply the synthetic `HumanMessage("Begin execution for mode '<mode>' phase '<phase>'.")`.

### Composition Across Branching, Retries & Chained Switches

- **Branching or retrying inside `T_next` (`T_next → T_next'`)**: Because `T_next'` inherits `T_next`'s rewound checkpoints—which already contain `[T_prev overlap prefix]` at index `0..K-1`—`cur_messages` is non-empty when `_run_loop()` starts. `_seed_thread_overlap(T_next')` is therefore a **strict no-op**, so overlap is never re-seeded, never duplicated, and never overwrites `T_next`'s retained turns.
- **Switching threads *after* a branch or retry (`T_next' → T_after`)**: When `T_next'` later transitions to `T_after` (e.g. a retried `plan/make` transitions to `plan/execute`, or a branched `plan/execute` session switches mode to `chat`), `T_after` starts empty and `_seed_thread_overlap(T_after)` pulls the trailing `thread_message_overlap` messages from `T_next'` (its immediate predecessor in `session.resolve_attempt_threads()`).

---

## 5. Non-Event & Synthetic Messages in Checkpoints

Several valid `BaseMessage`s inside LangGraph checkpoints have no 1-to-1 AG-UI event in `thread_events` (or carry different identifiers):

| Checkpoint Message | Origin | Rewind (`_compute_rewind_plan`) Handling | Restart Reconciliation Handling |
| :--- | :--- | :--- | :--- |
| **Overlap seed prefix** | `_seed_thread_overlap` root checkpoint (`parent_config=None`, `source="update"`) | Detected via `get_thread_seed_messages()`, stripped from the prefix before validation via `strip_seed_prefix()`; seeded `HumanMessage` IDs excluded from `allowed_user_count`; empty `sliced_events` still preserves the seed checkpoint | Stripped via `strip_seed_prefix()` before `reconstruct_agui_events_from_messages()` so predecessor-phase messages never leak into `thread.events` |
| **Empty short-circuit `AIMessage(content="")`** | `DynamicSystemPromptMiddleware` short-circuit on `plan()` / `start_executing()` / `resume_discussing()` / `enter_plan_mode()` | Skipped (no text, no `reasoning_content`, no `tool_calls` emits no AG-UI event) | Ignored by `reconstruct_agui_events_from_messages()` (no text/reasoning/tool calls) |
| **Reasoning-only `AIMessage`** | Model step emitting `reasoning_content` with empty `content` and no `tool_calls` | Matched by `m_id` / `f"reasoning-{m_id}"`, or by accumulated `REASONING_MESSAGE_CONTENT`/`REASONING_MESSAGE_CHUNK` text when `ag_ui_langgraph` generated a random reasoning UUID | Reconstructed cleanly as `REASONING_MESSAGE_*` events if missing |
| **Summarization `HumanMessage`** | DeepAgents `SummarizationMiddleware` (`additional_kwargs["lc_source"] == "summarization"`) | Skipped during `human_seen` counting so context compaction does not trip `human_seen > allowed_user_count` | Internal context compaction artifact |
| **Pause-cancellation `ToolMessage`** | `SessionAgentRunner._cancel_pending_tool_calls_for_interruption()` | Matched via `TOOL_CALL_RESULT` `tool_call_id` in `completed_tool_results` | Matched via `TOOL_CALL_RESULT` `tool_call_id` |
| **Unemitted tool-error `ToolMessage` (`status="error"`)** | LangGraph `ToolNode` argument validation failures or `FilesystemMiddleware` parallel-mutation rejections where `ag_ui_langgraph` emits `TOOL_CALL_START`/`END` and completes the `tools` step without emitting `TOOL_CALL_RESULT` | Accepted in `effective_tool_results` once `STEP_FINISHED(tools)`, `RUN_FINISHED`, or a subsequent turn (`TEXT_MESSAGE_START`, `REASONING_*_START`, `USER_*`, or a new `AIMessage`'s `TOOL_CALL_START`) appears in `sliced_events`; still rejected when cutting `before tool_call` or after `RUN_ERROR` | Reconstructed with `TOOL_CALL_RESULT` on restart reconciliation if missing from `thread_events` |

---

## Cross-References

- [requirements.md](./requirements.md) — `REQ-063` (Inference-Level Message History Fidelity).
- [invariants.md](./invariants.md) — `INV-078` (Exact Inference History Preservation & Non-Duplicated Overlap Seeding), `INV-028`, `INV-030`, `INV-067`, `INV-077`.
- [threads_modes_personas.md](./threads_modes_personas.md) — `Agent → Session → Attempt → Thread` execution hierarchy and mode/phase transitions.
- [persistence.md](./persistence.md) — Checkpoints, zero-copy attempt slicing, and cross-session branching persistence.
- [abstractions.md](./abstractions.md) — `GitCheckpointSaver`, `get_thread_seed_messages`, `strip_seed_prefix`, `select_message_overlap`, `SessionAgentRunner`.
- [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md)
- [0022-SUPERSEDED-branching-out-and-session-lifecycle.md](../decisions/0022-SUPERSEDED-branching-out-and-session-lifecycle.md)
- [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md)
- [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md)
- [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md)
- [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md)
- [0088-storage-split-and-event-dedup.md](../decisions/0088-storage-split-and-event-dedup.md)
- [0092-dynamic-attempt-thread-resolution.md](../decisions/0092-dynamic-attempt-thread-resolution.md)

