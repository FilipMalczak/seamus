> Superseded in part by [0090-paused-tool-ui-and-user-interruption.md](./0090-paused-tool-ui-and-user-interruption.md) (reverts disallowing user messages while paused; pause toggle, post-checkpointer drain, and reconfiguration mechanics remain valid).
> Builds on [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md) and [0088-storage-split-and-event-dedup.md](./0088-storage-split-and-event-dedup.md).

# 0089: Session Pause Toggle & Post-Checkpointer Cooperative Drain

## Context

Operators need a single-session **Pause** toggle to safely suspend autonomous execution without destroying the session, closing its Sync PR, or discarding in-flight work:

1. **Graceful In-Flight Tool Completion**: Any tools (or in-flight model call) currently executing must finish and persist their outputs through the checkpointer before execution suspends.
2. **Hard Gate Before Next Step**: Once pause is enabled, the harness must not start new tools or send new inference requests (including background naming/autocontinue daemons), and must disallow sending new user messages until pause is turned off.
3. **Live Reconfiguration While Paused**: While paused, the user must be able to reconfigure the session (model, system prompt, tools, repositories, daemon configuration, etc.) and have those changes take effect immediately from that moment—including on the very next inference or deferred daemon turn when unpaused.
4. **UI Placement & Visual Language**: The Pause toggle sits directly to the left of the **Kill Session** button in the chat top bar, styled in blue with a pause icon mimicking **Kill Session**.

## Decision

1. **Orthogonal `paused: bool = False` State on `Session` & SQL**:
   - Add `paused: bool = False` to `Session` (rather than overloading `SessionStatus`) so active SSE streams remain connected (`SessionStatus.ACTIVE`), terminal transitions (`kill()`, `fail()`, `sync_status()`) clear `paused = False`, and `sessions.paused` persists across restarts in SQL (`sessions_table` + additive `ALTER TABLE sessions ADD COLUMN paused`).
   - `HarnessStore.resume_interrupted_sessions()` skips paused sessions on startup so a paused session stays suspended until explicitly unpaused.

2. **Post-Checkpointer Cooperative Drain (`RunControl` + `durability="sync"`)**:
   - `SeamusLangGraphAgent.get_stream_kwargs()` passes a per-run `langgraph.runtime.RunControl` and `durability="sync"` to `graph.astream_events(...)`.
   - Turning Pause ON (`SessionAgentRunner.request_pause()` / `pause()`) sets `session.paused = True` and calls `run_control.request_drain("paused")`.
   - LangGraph completes the active superstep (all currently executing tools or the in-flight LLM call), awaits `GitCheckpointSaver.aput()` synchronously (`durability="sync"`), and raises `GraphDrained("paused")` in the next `loop.tick()` **before** scheduling any new tool node or inference call.
   - `SeamusLangGraphAgent._handle_stream_events()` catches `GraphDrained` cleanly without emitting `RUN_ERROR` or `RUN_FINISHED`, and `_run_loop` transitions the thread to `AWAITING_USER` while broadcasting a non-persisted `SESSION_PAUSED` event (`paused=True, draining=False`). If pause is toggled back OFF before the active superstep finishes draining, `_run_loop` automatically resumes instead of stopping.

3. **Input Guards, Deferred Daemons, and Immediate Reconfiguration Effect**:
   - While `session.paused` is `True`, `dispatch_user_input`, idle/new `dispatch_artifact_click` actions (other than unblocking an already-running `wait_for_click`), and `AttemptTrigger.RETRY` forks raise `SessionBusyError` (`409 Conflict`).
   - Background naming (`_record_naming_message`) and failure autocontinue (`_run_loop` error handling) defer instead of firing while paused, and `transition_to_phase(..., auto_wake=True)` records `_pending_pause_wake` without starting inference.
   - Reconfiguring via `POST .../session/{id}` or `PATCH .../inspector/tools` remains enabled while paused:
     - Execution-relevant changes fork a `RECONFIGURE` `Attempt` (`auto_resume=False`), copy and rewind the checkpoint to the new attempt's open thread while preserving `target_thread.phase` when `mode` is unchanged, preserve `session.paused = True`, and destroy stale sandbox containers when `sandbox_image` or `repositories` change.
     - Daemon-only or non-execution changes update `session.config` in place and reload the runner.
   - Turning Pause OFF (`SessionAgentRunner.unpause()`) clears `session.paused`, broadcasts `SESSION_PAUSED(paused=False, draining=False)`, flushes deferred naming/autocontinue/phase wakes using the **current** (potentially reconfigured) config, and inspects `graph.aget_state(...)` to resume any checkpointed pending `state.next` nodes.

4. **REST API & Web UI**:
   - Add `POST /api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/pause` (`SessionPauseRequest(paused: bool | None = None)`) and expose `paused: bool` on `SessionSummaryResponse`, `SessionDetailResponse`, and `TreeSessionResponse`.
   - Render `.btn-pause-session` (blue, `Pause` icon, `aria-pressed`, labels `Pause` / `Pausing...` / `Paused`) directly to the left of `.btn-kill-session`, paired with blue `.status-paused` pills in `ChatArea` and `Sidebar`, a `.paused-session-notice` banner, and disabled composer send while paused.

## Consequences

- **Positive**: Operators can pause mid-turn cleanly at exact post-checkpointer boundaries, inspect or modify models, prompts, tools, sandboxes, or daemons mid-task, and resume without data loss, phantom errors, or orphaned tool states.
- **Negative**: Execution-relevant reconfiguration while tools are still draining returns `409 Conflict` until draining finishes (surface shows `Pausing...` until `Paused`).
- **Cross-References**: [requirements.md](../knowledge/requirements.md#req-061-single-session-pause-toggle--post-checkpointer-reconfiguration), [invariants.md](../knowledge/invariants.md#inv-075-post-checkpointer-pause-drain-input-gating--immediate-reconfiguration-resume), [architecture.md](../knowledge/architecture.md), [abstractions.md](../knowledge/abstractions.md), [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md), [0088-storage-split-and-event-dedup.md](./0088-storage-split-and-event-dedup.md).

