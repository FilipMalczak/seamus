# 0112 — Planning Tab and Plan-File Archival

## Context

Two gaps in the Plan workflow:

1. The Agent Inspector's **Todos** tab showed only the todo list. In sessions with
   `artifacts_implementation="none"` the approved plan exists only as `/workspace/plan.md`
   (written by the agent in `plan/make`), so the operator could not see the plan they approved
   without opening a terminal, and the tab name misrepresented its content.
2. When a plan workflow ended, `/workspace/plan.md` / `/workspace/plan.txt` stayed in the working
   tree. The next phase's `/workspace` was polluted, and both the agent and the Inspector could
   mistake the stale file for the current plan.

## Decision

### Inspector: Todos → Planning

The sub-tab is renamed **Planning** (internal id `planning`). It keeps the todo cards, compacted
via CSS only (id, advisory path, status and content are unchanged), and below them renders the
workspace plan document:

- `/workspace/plan.md` rendered as Markdown, `/workspace/plan.txt` rendered verbatim in a `<pre>`;
- `.md` wins when both exist;
- rendered whenever a file exists, regardless of thread mode.

The document is delivered by the existing inspection report as an optional
`plan_document: PlanDocumentInspectInfo | None` (`path`, `format`, `content`, `truncated`).
Reading is workspace-only (`data/plan.md`, then `data/plan.txt`) and deliberately independent of
`read_active_plan_text`, which prefers plan artifacts — the point is to show what the agent
actually wrote into `/workspace`. Content is capped at 24000 characters with a
`... [truncated]` marker. Because `GET .../inspect` and `PATCH .../inspector/tools` share
`build_agent_inspect_report`, no route changes were needed.

### Archival on leaving Plan mode

`GitWorkspaceManager.archive_session_plan_files()` moves `/workspace/plan.md` and
`/workspace/plan.txt` to `<data_dir>/past-plans/plan-<n>.<ext>`, where
`n = max(existing n) + 1` starting at `1`. Numbers are never reused, and both extensions archived
in one call share the same `n`. The helper is a pure filesystem move (no Git calls) and is
best-effort: failures are logged and swallowed so archival can never break discard, mode switching,
or thread acceptance.

Triggers, chosen to be exhaustive for "leaving Plan mode":

- `SessionAgentRunner.handle_discard()` — discard in any plan phase;
- `HarnessStore.switch_session_mode()` and `switch_session_mode_async()` — only when the outgoing
  thread is in `plan` and the target mode is not `plan`;
- `HarnessStore.accept_thread()` — only when the outgoing thread is in `plan`.

No archival happens on phase advance (`discuss → make → execute`), session archive/delete, or
thread creation: the plan is still the current plan in those cases.

Two implementation details matter:

- The mode-switch gate is computed from `old_thread.mode` **before** `session.create_thread()`,
  because `create_thread(reuse_empty=True)` mutates the reused thread's mode in place; reading it
  afterwards would always see the target mode.
- Archival runs **before** the outgoing checkpoint commit so the rename is captured by the existing
  `commit_local_data_changes` (which stages `data/` with `git add -A`). `accept_thread` performs its
  own guarded commit for the archival move, because it may have no open plan artifact to trigger
  the existing commit path (artifacts disabled).

## Consequences

- Operators can review the approved plan in the Inspector without a terminal, including in
  artifact-less sessions.
- `/workspace` no longer carries a stale plan into the next phase, and `past-plans/` preserves the
  history for later reference.
- Archival depends on the workspace file existing: plans that live only in plan artifacts are not
  archived (see [backlog.md](../knowledge/backlog.md)).

## References

- [REQ-029](../knowledge/requirements.md#req-029-task-planning-progress-tracking-and-todo-middleware-integration)
- [REQ-034](../knowledge/requirements.md#req-034-operational-modes-multi-phase-plan-lifecycle-tabbed-plan-artifacts-and-recursion-limit)
- [INV-088](../knowledge/invariants.md#inv-088-plan-documents-are-read-from-workspace-and-archived-out-of-it)
- [vocabulary.md — Past Plans](../knowledge/vocabulary.md#past-plans)
