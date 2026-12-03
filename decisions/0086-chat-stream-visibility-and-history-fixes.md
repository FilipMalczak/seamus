# 0086. Chat Stream Visibility Toggles, SQL User-Event Persistence, and Bubble Rendering Fixes

Date: 2026-12-03

## Status

Accepted

## Context

Three related issues surfaced in long-horizon chat streams:

1. **Orphaned branch buttons & sequence gaps**: Empty non-streaming `reasoning` parts (e.g., `REASONING_START` emitted before a tool call without reasoning text) caused `ReasoningBlock` to return `null` while leaving its sibling `<BubbleBranchActions>` rendered as free-floating fork icons in the stream. Both `sequence.ts` and `messages.py` also counted empty non-streaming reasoning parts as bubbles, producing sequence number gaps.
2. **Missing historical user messages across backend restarts**: `SessionAgentRunner.dispatch_user_input()`, `dispatch_artifact_click()`, `kill()`, and synchronous tool-emitted `ARTIFACT_*` events appended events to in-memory `thread.events` and `events.json` without writing them to PostgreSQL `thread_events`. On restart, `HarnessStore.hydrate_from_sql()` hydrated `thread.events` solely from SQL (starting at `seq = 3` `RUN_STARTED`), dropping initial and subsequent user messages. Additionally, `ChatArea.tsx` cleared `pendingScrollAdjustRef` during unrelated in-flight renders, could match outer `data-bubble-id={msg.id}` wrappers instead of inner part IDs, and `paginate_chat_messages` fell back to `tail` when `before_id` was not found.
3. **Filtered stream viewing**: Users reviewing long autonomous runs want compact top-bar toggles to hide/show reasoning blocks and tool calls—controlling both rendering and HTTP pagination so disabled bubble types are not fetched, while re-enabling a toggle upfetches missing bubbles around the current viewport position without disconnecting SSE or collapsing sequential tool calls into a parallel group.

## Decision

1. **Suppress Empty Bubbles & Orphaned Branch Actions**:
   - `MessageItem.tsx` checks for non-empty reasoning (`part.content?.trim() || part.isStreaming`) and non-empty text (`part.content?.trim()`) before rendering `.bubble-row` and `<BubbleBranchActions>`.
   - `extractBubblesFromMessages` (`ui/src/utils/sequence.ts`) and `_extract_typed_bubbles` / `extract_bubbles_from_messages` (`src/seamus/harness/messages.py`) exclude empty non-streaming reasoning spans.

2. **Complete SQL `thread_events` Persistence & Retroactive Recovery**:
   - `SessionAgentRunner` tracks `_sql_flushed_seq: dict[UUID, int]` and flushes all unpersisted `thread.events` slices to `thread_events` via `_flush_unpersisted_events_to_sql()` in `dispatch_user_input()`, `dispatch_artifact_click()`, `kill()` (and `HarnessStore.kill_session_async()`), `_run_loop()` steps, and `_run_loop()` error handling.
   - `HarnessStore.hydrate_from_sql()` detects leading `seq` gaps (`ev_rows[0]["seq"] > 0`) and recovers the missing prefix from on-disk `events.json` when available (backfilling SQL).
   - `aggregate_events_to_chat_messages()` recovers missing user messages from `RAW` (`LangGraph` `on_chain_start`) `input.messages[-1]` human/user entries when not already present in the aggregated message list.
   - `ChatArea.tsx` keeps `pendingScrollAdjustRef` intact until `loadingOlder` completes, restricts outer `data-bubble-id={msg.id}` to `user` messages (adding matching `data-bubble-id` attributes on legacy assistant bubbles), provides a `"Load older messages"` fallback button when `hasMoreBefore && !loadingOlder`, and `paginate_chat_messages` returns from the beginning (`start_idx = 0`) when `before_id` is unrecognized.

3. **Top-Bar Reasoning & Tool Call Toggles with Filtered Pagination & `around_id` Upfetching**:
   - Add two bordered icon toggles (`Brain` for reasoning, `Wrench` for tool calls; colorful when active, muted/grayed when off, persisted in `localStorage`) right-aligned in `.main-panel-tabs` (`ui/src/App.tsx`).
   - Extend `GET /.../messages` (`sessions.py`, `threads.py`) and `paginate_chat_messages()` (`messages.py`) with `include_reasoning: bool = True`, `include_tool_calls: bool = True`, and `around_id: str | None = None`. Cursors (`before_id`, `after_id`, `around_id`) resolve against the full bubble sequence first and then project onto the filtered visible bubble sequence.
   - When toggling visibility OFF in `ChatArea.tsx` / `useThreadStream.ts`, keep already-fetched reasoning/tool bubbles in memory (hiding them only in the DOM and omitting disabled types from subsequent `/messages` pagination fetches). Track per-category omission (`hasOmittedReasoningRef` / `hasOmittedToolCallsRef`) so re-enabling a toggle renders immediately from memory with zero network traffic when nothing was omitted, and upfetches the active window (`tail: true` at bottom, `around_id` when scrolled up with anchor viewport-offset restoration) without disconnecting SSE only when prior fetches omitted that category.
   - Tag contiguous parallel `TOOL_CALL_START` batches with `groupId` (`ToolCallRecordSchema` / `ToolCallRecord`, reset on `TOOL_CALL_RESULT`, `REASONING_*`, `TEXT_MESSAGE_*`, `USER_MESSAGE`, and `STEP_STARTED`) so hiding reasoning parts never falsely merges sequential tool calls into a `.tool-group-brace`.

## Consequences

- Initial and subsequent user messages persist reliably to SQL across container restarts, and pre-existing SQL-only threads recover their user prompts automatically from `RAW` `on_chain_start` payloads or disk prefixes.
- Users can toggle reasoning and tool call visibility in one click without wasted network payloads when off or missing historical bubbles when re-enabled.
- Related: [0054-granular-bidirectional-session-branching.md](./0054-granular-bidirectional-session-branching.md), [0071-paginated-chat-scroll-and-memory-limits.md](./0071-paginated-chat-scroll-and-memory-limits.md), [0074-persistence-performance-and-wal.md](./0074-persistence-performance-and-wal.md).

