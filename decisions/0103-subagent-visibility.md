# 0103: Subagent Visibility in the Harness and UI

## Context

DeepAgents ships a `SubAgentMiddleware` that exposes a `task` tool: the main agent can delegate a
self-contained sub-task to an ephemeral subagent (by default the stock `general-purpose` profile),
which runs its own inference/tool loop and returns a final report as the `task` tool result.

`SeamusLangGraphAgent` was constructed with `emit_raw_events=False` and no `subagent_visibility`
setting, so `SUBAGENT_*` events were never emitted. Even when they were, the AG-UI adapter marked
subagent traffic with `subagent_run_id` and Seamus' aggregation flattened those events into the
parent bubble by falling back to `messages[-1]`. The observed experience was therefore a `task`
tool card that appeared to run for a long time and then popped a result, with no trace of what the
delegate actually did.

Subagent delegation is central to autonomous harness scaling, so the delegated work has to be
auditable in the transcript while remaining clearly separated from the parent's own turns.

## Decision

### 1. Attribution is an adapter concern (`subagent_visibility`)

Pass `subagent_visibility="attributed"` to `SeamusLangGraphAgent` when
`AgentConfig.subagents == SubagentsImplementation.DEEPAGENTS` and `"hidden"` when `NONE`. Seamus
does **not** reimplement subagent event emission, and does not use the deprecated
`emit_subagent_events` alias (which raises `ValueError` when combined with a conflicting
`subagent_visibility`). `subgraphs=True` already flows through the adapter, so the delegated
`task` becomes an attributed AG-UI run with `parent_tool_call_id` / `parent_message_id` metadata.

Event contract used by everything downstream (verified against the pinned adapter):

- `SUBAGENT_STARTED` carries `subagent_run_id`, `name`, `description`, `parent_tool_call_id`,
  and sometimes `parent_message_id`.
- `SUBAGENT_FINISHED` carries only `subagent_run_id` and `result`.
- `SUBAGENT_ERROR` carries only `subagent_run_id` and **`message`** (not `error`).
- `outcome="suspended"` is unreachable (Seamus sets no `interrupt_on`), so every non-error
  terminal is `done`.
- Any lane event (text, reasoning, tool call, step) it emits during the delegated run carries
  `subagent_run_id`.

### 2. `subagents: "deepagents" | "none"` removes the tool for real

`SubAgentMiddleware` is listed in DeepAgents' `_REQUIRED_MIDDLEWARE`, and harness profiles are
global per model key, so there is no supported configuration switch that yields an agent without a
`task` tool. Rather than pre-filtering `tools` (which the middleware re-adds) or patching the
DeepAgents graph, Seamus defines a name-colliding no-op:

```python
class NoSubAgentMiddleware(AgentMiddleware[Any, Any, Any]):
    name = "SubAgentMiddleware"
    tools: list[Any] = []
```

`_apply_custom_middleware` replaces required middleware **in place** by name, so appending
`NoSubAgentMiddleware()` to `runner_middleware` removes `task` while leaving every harness tool
intact. Its base hooks are no-ops, and the system prompt section is not injected because the class
declares no prompt.

`AgentConfig.subagents` stays inside `execution_fingerprint()`: it changes the tool surface exactly
like `todo_implementation`, so switching it must fork a `RECONFIGURE` attempt rather than silently
altering a running attempt's capabilities.

### 3. Schema shape is nested inside the `task` tool record

`ToolCallRecordSchema.subagent: SubagentRunSchema | None`, where `SubagentRunSchema` holds
`subagentRunId`, `name`, `description`, `parentToolCallId`, `parentMessageId`, `status`
(`wip` | `done` | `error`), `result`, `error`, and `parts: list[MessagePartSchema]` (lane text,
reasoning, and child tool calls).

Rejected alternatives:

- A new `MessagePartSchema` type `"subagent"`. It would require touching
  `groupMessageParts`, `extractBubblesFromMessages`, `_extract_typed_bubbles`,
  `HiddenContentPixelKind`, `HiddenContentSummarySchema`, and the `include_*` query params, and
  would make compact-mode accounting and pagination reason about a new bubble class.
- A separate top-level thread/message stream per subagent. It would fragment `Attempt`/thread
  semantics and branching.

With the nested shape, the `task` card is already exactly one bubble and one hidden `tool` pixel;
adding nested content changes neither `total_bubbles` nor gap summaries by construction.

### 4. Never source subagent history from `MESSAGES_SNAPSHOT`

Seamus sends no message echo, so DeepAgents' `MESSAGES_SNAPSHOT` omits subagent messages from the
second turn of a run onward. Subagent state is therefore reconstructed **only** from the persisted
event log. The UI's `MESSAGES_SNAPSHOT` handler stays untouched.

### 5. Lane-scoped event handling (aggregation, guards, rewind)

Every consumer classifies an event as lane traffic first, before any `messages[-1]` or
`message_id` fallback:

- Aggregation routes lane events into the owning `SubagentRunSchema` (parent record created on
  `SUBAGENT_STARTED` if its `TOOL_CALL_START` has not arrived yet, then updated in place).
- `TOOL_CALL_RESULT` correlates by `toolCallId` **within the correct lane scope** so a lane's tool
  result can never complete a parent call with the same id.
- Terminals correlate by `subagent_run_id` only.
- Lane text/reasoning never sets `saw_text_in_run`, never counts as a naming message, never flips
  `inferenceStopped`, and never influences exchange counting.
- `extract_branchable_bubbles` skips lane events, so branching before/after a `task` call slices at
  parent events and leaves no dangling subagent card.
- `GitCheckpointSaver._compute_rewind_plan` skips lane events before its accumulators, and
  `sanitize_dangling_stream_events` synthesizes `SUBAGENT_ERROR` + `STEP_FINISHED` for interrupted
  runs so a crashed session replays as an errored card instead of an eternal spinner.
- `reconstruct_agui_events_from_messages` does not treat lane tool calls as parent ones.
- The harness-store forward scan skips lane events when deriving message identity.

### 6. `STEP_STARTED`/`STEP_FINISHED` are structural flushes

Lane step events must be persisted in order relative to lane content, so
`STEP_STARTED`/`STEP_FINISHED` join `STRUCTURAL_FLUSH_TYPES` alongside `SUBAGENT_STARTED`,
`SUBAGENT_FINISHED`, and `SUBAGENT_ERROR`. Cost: roughly five step pairs per subagent run ⇒ about
ten additional SQL flushes per delegation. Accepted: subagent runs are coarse-grained, and the
alternative (coalescing lane deltas across a step boundary) risks reordering lane parts on crash
replay.

### 7. Presentation: nested card + explicit toggle

The nested card renders inside the existing `task` `ToolCallItem`: header (name, status badge,
timestamp), optional description, lane parts (text, child tool cards, collapsed reasoning), then
`result` (or `error`). It is gated by a new `showSubagents` stream toggle
(`seamus.chat.showSubagents`) that is independent of `showReasoning`/`showToolCalls`: with
`showSubagents=false` and `showToolCalls=true` the `task` card still shows its args and result, and
with both off it collapses to a single compact gap pixel. The toggle never enters
`extractBubblesFromMessages`/`computeCompactGaps`.

Only one nesting level is rendered (`showSubagents={false}` on nested cards): the stock
`general-purpose` subagent inherits the parent tool set minus `task`, so a subagent cannot delegate
further and `parent_subagent_run_id` is always `None`.

## Deferred Scope

Recorded in [../knowledge/backlog.md](../knowledge/backlog.md):
- Additional subagent types beyond the stock `general-purpose` profile, and any Seamus-specific
  prompt/rules/todo/skills/mode/health injection into subagents (scope boundary: adapter-only).
- Subagent sandbox/workspace isolation strategy and nested-delegation depth.

## Showcase Queues

`examples/steerable/subagents/` ships deterministic `steerable` queues demonstrating delegation
end-to-end: single delegation with a nested card, sequential child tool calls, parallel lanes, and
a failing subagent. The README records two behaviours that are properties of the runtime rather
than of the examples: parallel lanes share one scripted queue, so which lane consumes which
response is not deterministic, and a failure inside a subagent aborts the parent turn with
`RUN_ERROR` (no in-turn recovery).

## Consequences

- Delegated work is auditable end-to-end: live SSE, persisted events, REST `/messages` replay, and
  the compact stream all agree on one `task` bubble containing a nested subagent card.
- `subagents="none"` yields a genuinely smaller tool surface (`task` absent, harness tools
  unaffected) and is inspectable in the Agent Inspector and editable in the config modal.
- Correctness-critical accounting (naming, exchanges, `inferenceStopped`, branching/rewind,
  compact gaps) is lane-blind, so subagent traffic cannot perturb it.
- Subagent runs add a small, bounded number of structural SQL flushes per delegation.
- Subagent prompts and tool suites remain whatever DeepAgents provides by default; Seamus does not
  yet customize the roster.

## Cross-References
- [../knowledge/requirements.md](../knowledge/requirements.md) (REQ-068)
- [../knowledge/invariants.md](../knowledge/invariants.md) (INV-083)
- [../knowledge/vocabulary.md](../knowledge/vocabulary.md) (subagent lane, subagent card)
- [../knowledge/abstractions.md](../knowledge/abstractions.md)
- [../knowledge/architecture.md](../knowledge/architecture.md)
- [../knowledge/conventions.md](../knowledge/conventions.md)
- [../knowledge/backlog.md](../knowledge/backlog.md)
- [0055-artifacts-implementation-toggle.md](./0055-artifacts-implementation-toggle.md)
- [0102-agent-supervision-middleware.md](./0102-agent-supervision-middleware.md)
