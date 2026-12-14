# 0113 — Daemon Answer Bubbles

## Context

Seamus runs five background daemons that consume model output on the user's behalf: thread/session
naming, chat prompt prep, chat supervisor, plan-execute supervisor, and the Tier-N health judge. Their
answers were parsed and discarded — a naming daemon's raw text, the prompt-prep verdict, and the health
judge's JSON were never visible anywhere in the UI. Only supervision *directives* reached chat, and those
arrive as violet supervisory cards, so an operator could see that the harness had intervened but not what
the daemon had actually said. Reports of daemon text surfacing as ordinary assistant bubbles were also
impossible to confirm or dismiss, because there was no structural marker distinguishing the two.

## Decision

### 1. Transport: `system` role plus a `metadata["daemon"]` payload

A daemon answer is emitted as three AG-UI events built by
`build_daemon_answer_events()` (`src/seamus/harness/daemon_messages.py`):

```
TEXT_MESSAGE_START  { message_id, role: "system", metadata: { daemon: {...} } }
TEXT_MESSAGE_CONTENT{ message_id, delta: <raw answer>,        metadata: {...} }
TEXT_MESSAGE_END    { message_id,                              metadata: {...} }
```

The `daemon` payload is `{kind, label, scope, name?, model?, prompt?}`, normalized into
`ChatMessageResponse.daemon` (`DaemonMessageInfoSchema`) during aggregation. `prompt` carries the exact
plain-prefill prompt (`Instructions:\n...\n\nInput:\n...\n\nOutput:\n`, built by
`format_daemon_prompt()` in `src/seamus/harness/daemons/engine.py`) sent to the daemon model.

The other two plausible roles are unusable:

- **`assistant`** — every "merge into the trailing assistant message" site
  (`aggregate_events_to_chat_messages`, `useThreadStream`) would swallow the answer, and the
  `saw_text_since_last_non_text` / `sawTextInRunRef` bookkeeping would suppress a genuine
  `inferenceStopped` marker on the next real turn.
- **`user`** — `_resolve_clean_reseed_target`, `format_thread_history`, and
  `find_last_successful_bubble` treat user-role text as human input, so a daemon answer would become a
  reseed target, a naming signal, and a recovery anchor.

`system` is a permitted AG-UI `TextMessageRole`, and every existing consumer ignores it. Nothing is
injected into LangGraph state or into `prompt.py`: daemon answers are transport-only, so inference is
byte-identical with and without the feature.

### 2. No text indicator prefix

Points of origin are carried structurally (`metadata` → `ChatMessageResponse.daemon`), never as a text
prefix such as `SUPERVISORY_MESSAGE_INDICATOR`. A prefix would leak into whatever consumes the text
(transcript, copy-to-clipboard, future search) and would have to be stripped by every reader. Structural
metadata also survives persistence and replay unchanged, because the events are ordinary AG-UI frames.

### 3. Emission is explicit at every call site

`Runner._emit_daemon_answer()` lazy-loads unhydrated thread events from SQL when
`not target_thread.events_loaded and target_thread.persisted_event_count > 0` (syncing `_sql_flushed_seq`),
appends the events, flushes them to SQL under a per-thread `asyncio.Lock` (`_sql_flush_locks`) so
concurrent background naming tasks and `_run_loop` cannot race on SQLite/sequence state, and broadcasts
them. Daemons call it explicitly after their model round-trip (`_invoke_chat_daemon`,
`_invoke_plan_execute_supervisor`, `invoke_health_judge`, both naming functions). `_ainvoke_isolated()` is
deliberately untouched: a callback inherited from the surrounding graph would attribute daemon text to the
main agent's run and reintroduce the assistant-stream leak this design exists to prevent. That contract is
recorded in [conventions.md](../knowledge/conventions.md).

### 4. One bubble, and a boundary

Aggregation (`_extract_typed_bubbles`) emits exactly one bubble per daemon message with kind `"daemon"`.
A daemon bubble is a *boundary* for compact-gap accounting and for sequence indexing: it resets
`_compute_hidden_before_map`'s pending counters and splits contiguous run streaks in
`ui/src/utils/sequence.ts`. This is what makes a daemon answer look like a deliberate interjection rather
than an extension of the assistant's thought.

Daemon bubbles are **not** conversation content, and three consumers skip them:

- `extract_branchable_bubbles` never emits a branch point for one, so branching at a daemon answer is
  impossible (and the UI renders no branch/retry actions).
- `find_last_successful_bubble` ignores them, so autocontinue reseeding cannot anchor on a daemon answer.
- `format_thread_history` ignores them, so daemon text never becomes prompt context for a later daemon.

`_update_status_from_event` also early-returns for daemon events: a background daemon's answer must never
flip thread status or trigger a status broadcast.

### 5. `showDaemons` is presentation-only

`showDaemons` (persisted at `seamus.chat.showDaemons`, default **on**) gates rendering only. It is
threaded into `ChatArea` and `ChatStreamToggles`, and deliberately *not* into
`extractBubblesFromMessages`, `_extract_typed_bubbles`, `computeCompactGaps`, or the
`useThreadStream` visibility object — the same invariant that governs `showSubagents`
([conventions.md](../knowledge/conventions.md), [INV-089](../knowledge/invariants.md#inv-089-daemon-answer-single-bubble-boundary-and-presentation-only-visibility)).
Hiding daemon answers therefore changes no bubble count, no `#N` sequence badge, and triggers no refetch,
and re-showing them renders instantly from memory.

Default-on is deliberate: daemon text was already partly visible through supervision directives, so hiding
is the opt-in action. It also means the emerald cards are discoverable in a transcript without a user
having to find the toggle first. In the UI, `.daemon-row` and `.daemon-bubble-row` align on the
**assistant (left)** side (`align-self: flex-start`, `justify-content: flex-start`), keeping violet
supervisory directive cards on the user (right) side. Inside an expanded `DaemonMessageBlock`, the
optional `Prompt (prefill)` card renders **before** the daemon's response and is collapsed by default. The
top-bar `.toggle-daemons` icon uses a slightly darker emerald shade (`#10b981`) than `.toggle-health`
(`#34d399`) so the two green toggles remain visually distinct.

### 6. Naming daemons keep their slug parsing

`invoke_daemon_slug()` previously returned the parsed slug and threw the raw model output away. Naming now
calls `invoke_daemon(..., raw=True)` and parses locally with
`parse_loose_slug(raw, occupied_slugs=...)`, so the accepted slug — including the occupied-slug fallback
behaviour — is unchanged, while the raw answer is available to display. Session naming emits on
`runner.session.get_open_thread()` (no bubble when there is no open thread), thread naming on the named
thread, with `scope` distinguishing the "Thread Naming" and "Session Naming" labels.

### 7. Labels

`DAEMON_LABELS` maps each `DaemonKind` (`harness/usage.py`) to a card label: `chat_prompt_prep` →
"Prompt Prep", `chat_supervisor` → "Chat Supervisor", `plan_execute_supervisor` → "Plan Execute
Supervisor", `health_judge` → "Health Judge", `naming` → "Thread Naming" / "Session Naming" by scope.
Labels live in the shared module rather than in the schema so the backend transport and the
`DaemonMessageBlock` card cannot drift apart, and usage attribution keeps using `DaemonKind` unchanged.

### 8. Everything else stays as it was

Supervision directives remain violet `SUPERVISORY_MESSAGE_INDICATOR` cards, and health
signal/intervention cards remain `HealthEventCard`s. A checkpoint can therefore show a daemon card *and* a
supervisor card, which is the truthful rendering: the daemon produced an answer, and the directive is a
separate decision derived from it. The health judge renders its raw JSON pretty-printed inside the daemon
card, and its structured signal still drives the intervention card as before.

### 9. Transcript export

`TranscriptOptions.include_daemons` (default `True`) renders a `_role_block("<Label> daemon", text, …)`.
The `pr` and `minimal` presets disable it because a PR description is about what the agent did, not what
its background daemons said; `showcase` and `audit` keep it. `GET /{session}/transcript` accepts
`include_daemons`, and the export modal exposes it as a "Daemon answers" flag.

## Consequences

- Daemon output is auditable end-to-end for the first time, which makes naming and health verdicts
  debuggable without server logs.
- Daemon answers cost one extra chat bubble each. That is bounded by the daemon cadences, and the toggle
  hides them without touching any accounting.
- The persisted event log grows slightly: three events per daemon answer instead of zero. This is
  accepted because the same events are what make replay, REST fetch, and export agree.
- `extract_branchable_bubbles`, `find_last_successful_bubble`, `format_thread_history`, and
  `_update_status_from_event` each gained a daemon guard. Missing any one of them would silently let a
  daemon answer act as conversation content, so they are asserted by tests rather than left implicit.
- The bubble is a single `system` message. Consumers that iterate bubbles and assume
  `user | assistant` must treat `daemon` as a third visible kind; `total_bubbles` counts it.

## Deferred

- Backend `include_daemons` fetch pruning: `/messages` always returns daemon bubbles, so the toggle is
  presentation-only rather than a bandwidth saver.
- Branchable daemon bubbles (branching directly off a daemon answer).
- Per-kind toggles (hiding health verdicts but keeping naming, for example).
- Retroactive backfill of answers produced before this decision; historical events carry no `daemon`
  metadata, so replaying old sessions shows no daemon cards.
- The residual `SteerableChatModel` callback-leak investigation: the cross-kind regression test asserts no
  `role="assistant"` daemon event is emitted, which covers the observed symptom but not the underlying
  callback plumbing.

These are recorded in [backlog.md](../knowledge/backlog.md).

## References

- [REQ-073](../knowledge/requirements.md#req-073-daemon-answer-visibility-in-chat)
- [INV-089](../knowledge/invariants.md#inv-089-daemon-answer-single-bubble-boundary-and-presentation-only-visibility)
- [vocabulary.md — Daemon Answer Bubble](../knowledge/vocabulary.md#daemon-answer-bubble)
- [0110-chat-mode-supervision.md](./0110-chat-mode-supervision.md) (the daemons whose answers are surfaced)
- [0105-plan-execute-supervision-and-health.md](./0105-plan-execute-supervision-and-health.md)
- [0111-session-transcript-export.md](./0111-session-transcript-export.md) (export flag)
