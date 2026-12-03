# 0085. Message-Based Stepback Counting for Naming Daemons

Date: 2026-12-03

## Status

Accepted

## Context

Under [0046-daemons-naming.md](./0046-daemons-naming.md), thread and session naming daemons used a geometric stepback schedule ($N \in \{2^k - 1 \mid k \ge 1\} = \{1, 3, 7, 15, \dots\}$) counted in full user/assistant turn pairs (`exchange_count` incremented only at the end of `_run_loop()`).

This meant that during the first turn—especially when the assistant performed many tool calls or exploration before producing its final text response—neither the thread nor the session received a generated slug until the entire first turn completed.

## Decision

1. **Count Individual Messages Instead of Turn Pairs (`src/seamus/harness/runner.py`)**:
   - Keep the existing `Thread.exchange_count` / `Session.total_exchange_count` fields and persistence columns for backward compatibility, now counting individual text messages rather than turn pairs.
   - Increment `thread.exchange_count` and evaluate `is_stepback_trigger` via `SessionAgentRunner._record_naming_message(thread)`:
     - Immediately after dispatching a user message in `dispatch_user_input()` (after appending `TextMessageEndEvent` for the user message, before `_run_loop()` starts).
     - Whenever an assistant text message completes in `_run_loop()` (`EventType.TEXT_MESSAGE_END`).
   - Remove the end-of-turn `thread.exchange_count += 1` and naming dispatch from the end of `_run_loop()`.

2. **Resulting Trigger Sequence**:
   - The geometric stepback function `is_stepback_trigger(count)` ($2^k - 1$: `1, 3, 7, 15, ...`) is unchanged.
   - In a standard alternating conversation:
     - 1st user message (message #1) → triggers naming immediately (before the 1st assistant response).
     - 1st assistant message (message #2) → does not trigger.
     - 2nd user message (message #3) → triggers naming.
     - 2nd assistant message (message #4) → does not trigger.
     - 3rd user message (message #5), 3rd assistant message (message #6) → do not trigger.
     - 4th user message (message #7) → triggers naming.

## Consequences

- Threads and single-thread sessions are named immediately upon the first user message rather than waiting for the first assistant turn to finish.
- Existing `exchange_count` / `total_exchange_count` SQLite columns and `config.json` fields require no schema migration.
- Supersedes the backlog item proposing a tool-call threshold workaround for delayed first-turn naming.

