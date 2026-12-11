# 0110: Chat-Mode Intent Supervision

## Context

`chat` is the only operational mode without a goal anchor. `plan/discuss` and `plan/make` carry static phase
directives ([0102](./0102-agent-supervision-middleware.md)), and `plan/execute` derives its supervision from the
approved plan ([0105](./0105-plan-execute-supervision-and-health.md)). A chat thread never auto-switches, so a real
goal introduced mid-conversation ("hi" → "hi" → "actually, add the export button") leaves `SupervisionMiddleware`
with nothing to supervise against, and the agent can drift into unrelated work without any correction.

## Decision

### 1. Two daemons instead of one

Chat supervision is split into two cooperating supervisors that run as two `SupervisionMiddleware` instances on the
same thread:

- **`ChatPromptPrepSupervisor`** (daemon A, middleware name `ChatPromptPrepSupervision`) owns the *goal anchor*. It
  reads the resolved thread transcript, the current Supervisor Prompt, and its previous checkpoint, and returns a
  strict-JSON verdict that joins three concerns: the goal (`supervisor_prompt`), readiness
  (`status ∈ {ready, needs_more_context}`), and its own cadence (`next_check`, `supervision_adjustment_pct`).
- **`ChatSupervisionSupervisor`** (daemon B, middleware name `ChatSupervision`) never sees the transcript. It reads
  only the latest Supervisor Prompt plus the incremental activity window and emits either silence or one
  `SUPERVISORY_MESSAGE_INDICATOR` directive.

Splitting them keeps daemon B's prompt small and stable (it is the daemon that fires repeatedly), and lets the
expensive full-transcript read happen on a slower cadence.

### 2. `ScheduleDefer.NEXT_USER_MESSAGE`

`Scheduler` previously expressed deferral as `None`, which means "never poll again". Reusing it for "not ready yet"
would permanently deadlock the greetings case. `ScheduleDefer.NEXT_USER_MESSAGE` is therefore an explicit enum value:

- The entry records `awaiting_user_message=True` and `countdown=None`, so `after_model` / `after_agent` never fire it.
- On the next step whose incremental window contains a non-directive `HumanMessage`, `before_model` re-arms and
  supervises immediately. The scheduler is not re-polled at that point because it cannot see the transcript and would
  replay the same deferral; it is polled again from inside the due-supervision loop.
- On first initialisation, a deferring scheduler anchors the cursor at the current transcript tail so pre-existing
  history does not count as a fresh user message.

The flag and cursor are serialized into `supervision_schedules`, so deferral survives restarts.

### 3. Per-entry cursors

Chat runs two supervision middleware on one thread, but `supervision_last_message_id` / `supervision_message_cursor`
are single-valued thread channels; whichever middleware fired first would swallow the window for the other. Cursors
therefore moved into `_ScheduleEntry` (`last_message_id`, `message_cursor`) and are persisted per entry. The
thread-level channels are still mirrored for older checkpoints. Entries written before this change (no cursor keys
but `initialized=True`) fall back to the thread-level values once.

### 4. Verified graph ordering

In `langchain/agents/factory.py`, each middleware's `before_model` is its own graph node chained by an edge, not a
same-superstep fan-out. A's prep record is therefore committed state before B's scheduler polls in the same turn, and
B may rely on it. `after_model` hooks chain in reverse order, so B's decrement runs before A's; this shifts decrement
timing by one inference and is deliberately not "fixed" by reordering the middleware list.

### 5. Cadence

- **A** starts at `0` (first inference), then honours its own `next_check` (an int, or `"next_user_message"`), and
  otherwise falls back to `prep_interval`. It never returns `0` twice in a row.
- **B** returns `1` when the Supervisor Prompt was authored or changed by the latest prep record (verify a new anchor
  immediately), and otherwise returns `clamp(round(base × (1 + pct/100)), 1)` where `base = interval` and `pct` is
  bounded by `max_adjustment_pct`. The adjustment is always relative to the configured base, never compounding. With
  no ready prompt yet, B still returns `base` so its cadence stays warm; the supervisor itself short-circuits with no
  LLM call until a prompt exists, which keeps greetings at zero daemon-B cost.

### 6. Failure handling

A daemon-A failure carries the previous verdict forward (status, prompt, goal, `next_check`) rather than recording
`status="error"`, so a transient provider error cannot disarm daemon B or un-anchor the chat. Daemon B degrades to
`directive=None` on malformed output or failure.

### 7. Configuration and surface

- `ChatSupervisionConfig(enabled=True, provider=None, model="openai/gpt-oss-120b", interval=10, prep_interval=10,
  max_adjustment_pct=10)` on `AgentConfig.chat_supervision`; nested `copy_with_overrides()`, excluded from
  `execution_fingerprint()`, rejecting `${` secret references.
- `DaemonKind` gains `"chat_prompt_prep"` and `"chat_supervisor"`; both are registered as steerable instances when the
  effective provider is steerable, and both count against `invoke_daemon` usage attribution.
- `is_chat_supervision_active()` gates the middleware, the transcript reader, and
  `_should_include_supervisory_prompt()` so the system prompt explains the marker in chat.
- `AgentInspectReport.chat_supervision` (`ChatSupervisorInspectInfo`) exposes the latest prompt, status, goal,
  cadence, directive, and counters from the runner's record caches. The UI renders it as a read-only inspector tab.

## Consequences

- A chat thread always has an explicit goal anchor, and corrections arrive as ordinary supervision directives instead
  of silent drift.
- Greetings cost zero daemon-B LLM calls and never deadlock.
- Two extra middleware add two graph nodes per inference; daemon calls are bounded by the two cadences.
- On the first deferral the cursor must anchor at the transcript tail; otherwise history re-arms immediately.

## Deferred

- Independent models/provider for daemons A and B (both share `chat_supervision.model` for now).
- Daemon B adapting its own cadence; only A adjusts it.

## Cross-References

- [0102-agent-supervision-middleware.md](./0102-agent-supervision-middleware.md)
- [0104-supervisory-message-marker-and-health-directives.md](./0104-supervisory-message-marker-and-health-directives.md)
- [0105-plan-execute-supervision-and-health.md](./0105-plan-execute-supervision-and-health.md)
- [../knowledge/requirements.md](../knowledge/requirements.md)
- [../knowledge/invariants.md](../knowledge/invariants.md)
- [../knowledge/abstractions.md](../knowledge/abstractions.md)
- [../knowledge/architecture.md](../knowledge/architecture.md)
- [../knowledge/backlog.md](../knowledge/backlog.md)
