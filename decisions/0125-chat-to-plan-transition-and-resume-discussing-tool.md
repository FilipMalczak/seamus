# 0125 — Chat-to-Plan Transition and the `resume_discussing()` Rename

## Context

Two gaps in the operational-mode tool set:

1. **Chat could never become Plan.** A session created in `chat` mode had no agent-driven way into
   the Plan workflow. `plan()` exists only in `plan/discuss`, so the only route into Plan mode was
   `HarnessStore.switch_session_mode*()` — a user action that also discarded the conversation
   context the user had just built up. The agent could recognize that the current request needed
   the phased explore → plan → execute workflow, but could not act on that recognition.
2. **`discard()` was named for a behaviour it did not have.** The tool never deleted anything: it
   closed the active plan artifact (archiving `/workspace/plan.md` on disk, per 0112) and returned
   the session to a fresh Discuss thread. The name suggested a destructive escape hatch, while the
   semantics are the positive "go back to discussing".

Investigating the transition path also exposed a real [INV-028](../knowledge/invariants.md#inv-028-mode-transition-thread-spawning-boundary)
violation: `SessionAgentRunner.transition_to_phase()` created the new thread but never wrote
`session.config.mode`, and never persisted the session row. Only
`HarnessStore.switch_session_mode*()` did that, so any agent-driven transition (including the
pre-existing `plan()` and `start_executing()`) left the persisted config disagreeing with the open
thread until the next store-level operation.

## Decision

### `enter_plan_mode()` — chat-only escalation

Add a new harness tool, bound and exposed **only** in `chat`:

- It reuses the `plan()` transition machinery exactly: it sets
  `_pending_phase_transition = ("plan", "discuss", True)` (auto-wake) and
  `_pending_retained_skills`, so at the end of the turn `transition_to_phase()` opens a new
  `plan/discuss` thread and `_seed_thread_overlap()` copies the trailing chat messages into it.
  The plan workflow therefore starts with the conversation that motivated it.
- It is chat-gated at call time (`ValueError` outside `chat`), mirroring `plan()`'s own gate.
- It must **not** close artifacts or plans and must **not** archive `/workspace/plan.md`. Archival
  stays exactly where [0112](./0112-planning-tab-and-plan-archival.md) put it — leaving Plan mode —
  which is why [INV-088](../knowledge/invariants.md#inv-088-plan-documents-are-read-from-workspace-and-archived-out-of-it)
  clause 4 now names `resume_discussing()` and explicitly excludes `enter_plan_mode()`.
- Because tool availability is resolved per request by
  `resolve_available_harness_tools()` / `get_active_tools_for_request()`, the tool must be *bound*
  in both `artifacts_implementation` branches of `_build_deep_agent`, even though it is never
  exposed in Plan phases. A consequence worth naming: `chat` + `artifacts_implementation="none"`
  now exposes `{"enter_plan_mode"}` instead of the empty set ([INV-061](../knowledge/invariants.md#inv-061-artifacts-implementation-capability-gating-and-prompt-sanitization)).

The prompt advertises the tool in chat's `phase_objectives` and `transition_rules`, framed as
"escalate when the work needs the phased workflow; stay in chat for direct answers and small
edits", so the agent does not push every trivial request through Plan mode.

### `discard()` → `resume_discussing()`

A mechanical rename with no behaviour change and no legacy alias:

- Tool name, `ResumeDiscussingInput` schema, description, `handle_resume_discussing()`, prompt
  rules, `tool_labeling.json`, the exempt-tool sets (`health.py`, `messages.py`,
  `useThreadStream.ts`), the inspector's dummy tool, and the UI empty-turn exemption.
- The handler body is verbatim `handle_discard`'s: close the active plan, close open artifacts,
  archive workspace plan files, queue `("plan", "discuss", False)`.
- The `OperationalModeSection.transition_and_discard_rules` field is renamed `transition_rules`,
  because "discard" no longer appears in it.

No alias is kept. Historical event streams and exported transcripts may contain a `discard` tool
call; those traces are accepted as non-reproducible, and the inspector/steerable examples were
updated instead.

### Persist `session.config.mode` in `transition_to_phase()`

`transition_to_phase()` now:

- assigns `self.session.config.mode = resolved_mode` and calls `self.session.touch()` after
  creating the new thread;
- persists the session row with `upsert_session()` **inside the same SQL transaction** that already
  writes the new thread, using the same argument shape as `_flush_run_final_state()`.

This makes the mode/config guarantee in INV-028 hold for every transition regardless of which tool
triggered it.

## Consequences

- Chat sessions can escalate into Plan mode, keeping the conversation that justified it.
- `chat` + `artifacts_implementation="none"` is no longer an empty tool set.
- The persisted `session.config.mode` can no longer disagree with the open thread after a
  transition.
- Traces recorded before this change that call `discard` cannot be replayed as-is.
- `transition_to_phase()` now touches two tables in one transaction; a failure there is logged by
  the existing `except Exception` path and does not abort the in-memory transition.

## References

- [REQ-034](../knowledge/requirements.md#req-034-operational-modes-multi-phase-plan-lifecycle-tabbed-plan-artifacts-and-recursion-limit)
- [INV-028](../knowledge/invariants.md#inv-028-mode-transition-thread-spawning-boundary)
- [INV-061](../knowledge/invariants.md#inv-061-artifacts-implementation-capability-gating-and-prompt-sanitization)
- [INV-088](../knowledge/invariants.md#inv-088-plan-documents-are-read-from-workspace-and-archived-out-of-it)
- [0112 — Planning Tab and Plan-File Archival](./0112-planning-tab-and-plan-archival.md)
- [vocabulary.md — Operational Mode](../knowledge/vocabulary.md#operational-mode)
- [modes_and_personas_breakdown.md](../knowledge/modes_and_personas_breakdown.md)
