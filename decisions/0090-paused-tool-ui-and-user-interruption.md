> Supersedes in part [0089-SUPERSEDED-session-pause-toggle.md](./0089-SUPERSEDED-session-pause-toggle.md).

# 0090: Paused Tool-Call UI & User-Message Interruption While Paused

## Context

In [0089-SUPERSEDED-session-pause-toggle.md](./0089-SUPERSEDED-session-pause-toggle.md), pause disallowed sending new user messages until Pause was turned off, and tool calls emitted just before pause kicked in (awaiting execution upon unpause, i.e., `TOOL_CALL_START` / `TOOL_CALL_END` emitted with no `TOOL_CALL_RESULT` yet) continued displaying as `WIP` in the chat stream:

1. **Misleading Tool Status Badge**: When a session finishes draining at a post-checkpointer boundary after the model emits tool calls (and before the `tools` node runs), showing those queued tools as spinning `WIP` misleads operators into thinking tools are still running.
2. **Steering / Redirecting a Paused Session via User Message**: Operators often pause precisely to inspect what tools the agent is about to run and immediately steer the conversation with a new user message instead of manually clicking unpause and letting the queued tools run first.
3. **Config-Independent Explanation of `<SYNTHETIC MESSAGE INDICATOR>`**: Previously, `<SYNTHETIC MESSAGE INDICATOR>` was only documented inside `build_user_inquiry()`, which is omitted whenever `artifacts_implementation=none`. Because cancelled tool results and other harness notifications use this prefix regardless of artifact configuration, its system prompt explanation must always be present.

## Decision

1. **Paused Tool-Call Presentation in Web UI**:
   - Extend `ToolCallStatus` (`ui/src/api/types.ts`) with `"paused"`.
   - When the active session is paused and no longer draining (`sessionStatus === "ACTIVE" && sessionPaused && !isBusy`), `ChatArea` passes `isSessionPaused={true}` through `MessageItem` to `ToolCallItem`.
   - `ToolCallItem` renders any unfinished (`"pending"` or `"wip"`) tool call with a blue `.badge-tool-paused` badge and `Pause` icon labeled `Paused` instead of the spinning `WIP` badge. While actively draining (`isBusy === true`), in-flight tools still display `WIP` until the superstep finishes draining.

2. **Reverting Disallowed User Messages While Paused (Cancel + Auto-Unpause)**:
   - Re-enable sending user messages when a session is paused and done draining (`dispatch_user_input` only rejects with `409 Conflict` / `SessionBusyError` while actively draining via `is_draining()`; `AttemptTrigger.RETRY` and non-unblocking `dispatch_artifact_click` actions remain blocked while paused).
   - When `dispatch_user_input` runs while `session.paused` is `True`:
     1. Inspect the open thread's checkpoint state (falling back to thread events if no graph state exists) for any pending `AIMessage.tool_calls` lacking a matching `ToolMessage`.
     2. For every pending tool call, inject `ToolMessage(content="<SYNTHETIC MESSAGE INDICATOR> Cancelled due to user interruption", ...)` into the LangGraph checkpoint via `graph.aupdate_state(..., {"messages": tool_msgs}, as_node="tools")`, append and SQL-flush matching AG-UI `TOOL_CALL_RESULT` events, and broadcast them over SSE.
     3. Auto-unpause the session (`session.paused = False`, clear `_pending_pause_wake`, persist `paused=False` in SQL, broadcast `SESSION_PAUSED(paused=False, draining=False)`, and flush deferred naming daemons).
     4. Persist, broadcast, and immediately run inference on the new user message.
   - In `ChatArea`, re-enable `.composer-send-btn` whenever the session is paused and idle (`!isBusy`), keeping send disabled only while draining, busy, closed, terminal, or blocked by an open blocking artifact.

3. **Config-Independent `<SYNTHETIC MESSAGE INDICATOR>` System Prompt Rule**:
   - Move/add the general explanation of `SYNTHETIC_MESSAGE_INDICATOR` (`<SYNTHETIC MESSAGE INDICATOR>`) into `build_communication_style()` in `src/seamus/harness/prompt.py` so every agent receives it regardless of `artifacts_implementation`, `mode`, or `phase`.

## Consequences

- **Positive**: Queued tool calls in a paused session clearly show a blue `Paused` state instead of `WIP`, operators can cancel pending tools and steer the agent in a single message send without dangling unresolved `tool_call_id`s in checkpoints, and models always understand `<SYNTHETIC MESSAGE INDICATOR>` even when `artifacts_implementation=none`.
- **Negative**: Sending a message while paused cancels queued unexecuted tool calls irreversibly on that thread (operators wanting those tools to run instead click the Pause toggle to unpause without sending a message).
- **Cross-References**: [0089-SUPERSEDED-session-pause-toggle.md](./0089-SUPERSEDED-session-pause-toggle.md), [requirements.md](../knowledge/requirements.md#req-061-single-session-pause-toggle--post-checkpointer-reconfiguration), [invariants.md](../knowledge/invariants.md#inv-075-post-checkpointer-pause-drain-input-gating--immediate-reconfiguration-resume), [architecture.md](../knowledge/architecture.md), [abstractions.md](../knowledge/abstractions.md).

