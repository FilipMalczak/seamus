# 0101. TODO Preservation Across Forks/Branches and Deterministic Ordering

Date: 2026-12-08

## Status

Accepted

## Context

Two bugs affected Seamus's native task planning (`todo_implementation = TodoImplementation.SEAMUS`, introduced in [0049-native-lmxml-todo-planning.md](./0049-native-lmxml-todo-planning.md)):

1. **TODOs dropped on branching, attempt forks, retries, reconfigures, and recoveries**:
   - `HarnessStore.branch_session()` (`src/seamus/harness/store.py`) and `HarnessStore._apply_attempt_fork()` (`src/seamus/harness/store.py`, backing `fork_attempt`, `fork_attempt_async`, `RETRY`, `RECONFIGURE`, and `RECOVERY`) constructed the new `Thread` without populating `todos`, resetting `todos` to `[]` whenever a session branched or forked a new `Attempt`.
   - When a branch or retry slices history back to a historical `slice_index` (or `HarnessStore.resume_interrupted_sessions()` trims uncheckpointed partial tail events), copying end-of-thread `target_thread.todos` would leak mutations from *after* the slice point.
   - `SeamusTodoMiddleware._persist_and_notify()` scheduled SQL writes as unawaited `loop.create_task()` background tasks, allowing out-of-order SQL writes to overwrite newer `todos_json`, and `SessionAgentRunner._flush_run_final_state()` did not flush `todos_json`.

2. **TODO entry ordering broken on parallel tool calls**:
   - `SeamusTodoMiddleware` registered `create_todo_item`, `edit_todo_item`, and `delete_todo_item` with synchronous `func=` handlers only.
   - When an LLM emitted multiple todo tool calls in one `AIMessage` (e.g. `create_todo_item("a")` through `create_todo_item("e")`), LangGraph's `ToolNode._afunc` executed all tool calls concurrently via `asyncio.gather()`, dispatching sync-only tools to concurrent executor threads without locking, and `BaseTool.arun` awaited `on_tool_start` callbacks before entering tool bodies. This allowed later calls (`b..e`) to overtake `a` (yielding `b c d e a`).
   - Additionally, `position` was computed as `len(siblings) + 1`, which could collide if sibling positions had gaps.

## Decision

1. **Serialize Todo Tool Execution & Await SQL Persistence (`src/seamus/harness/todos.py`)**:
   - Provide native async `coroutine=` handlers (`ahandle_create_todo_item`, `ahandle_edit_todo_item`, `ahandle_delete_todo_item`) alongside sync handlers, sharing pure in-memory mutation helpers (`_apply_create_todo`, `_apply_edit_todo`, `_apply_delete_todo`) and computing sibling position as `max((t.position for t in siblings), default=0) + 1`.
   - Implement `SeamusTodoMiddleware.awrap_tool_call` (per-event-loop `asyncio.Lock` with a `ContextVar` guard to prevent re-entrant deadlock, plus `AIMessage.tool_calls`-order batch gating via `request.state["messages"]` so concurrent LangGraph `Send("tools", [tc])` tasks that enter outer middleware out of order still execute in exact `AIMessage.tool_calls` order) and `wrap_tool_call` (`threading.RLock`) so todo tool calls execute deterministically in call order before handlers run.
   - Replace fire-and-forget `loop.create_task()` todo persistence in `_apersist_and_notify` with directly awaited SQL transactions inside the serialized lock, and flush `todos_json` in `SessionAgentRunner._flush_run_final_state()`.

2. **Reconstruct and Preserve Slice-Accurate TODOs (`reconstruct_todos_at_slice`)**:
   - Extract `reconstruct_todos_at_slice(target_thread, resolved_events, slice_index)` in `src/seamus/harness/todos.py`. When `slice_index >= len(resolved_events)` or no successful todo tool calls appear at or after `slice_index`, it returns deep-copied `TodoItem` instances from `target_thread.todos`. Otherwise, it replays successful todo tool-call events strictly prior to `slice_index`, preserving exact 4-hex IDs, hierarchy, statuses, positions, and timestamps while excluding error results.
   - Populate `new_thread.todos` via `reconstruct_todos_at_slice` in `HarnessStore.branch_session()`, `HarnessStore._apply_attempt_fork()`, and `HarnessStore.resume_interrupted_sessions()` (persisting updated `todos_json` to SQL when trimming partial tail events).

3. **Resilient Alias Normalization (`src/seamus/harness/todos.py`)**:
   - Normalize common LLM argument aliases via `@model_validator(mode="before")` on `CreateTodoItemInput`, `EditTodoItemInput` (e.g. `status` -> `new_status`, `content`/`text`/`title`/`task`/`description` -> `new_content`, `parent_id`/`parent` -> `new_parent`, `position` -> `new_position`, `todo_id`/`item_id` -> `id`, plus integer-to-string ID coercion), and `DeleteTodoItemInput`, while keeping the advertised JSON schemas canonical.
   - Normalize hyphenated/spaced status variants (`in-progress`, `in progress`) in `normalize_status()` and apply the same alias normalization during `reconstruct_todos_at_slice()` event replay.

## Consequences

### Positive
- Parallel `create_todo_item` calls in a single model turn deterministically preserve exact tool-call order and SQL persistence order.
- Session branches, attempt retries, reconfigures, recoveries, and interrupted-turn trims retain the exact todo tree valid at the fork/slice point without mutating parent threads.

### Negative / Trade-offs
- Todo tool calls within a single `AIMessage` batch execute sequentially rather than concurrently, which is negligible since todo mutations are fast in-memory + single-row SQL updates.

