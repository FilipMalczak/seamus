# 0115: Session Movability Between Agents & Manual Session Ordering


## Context


A `Session` was historically pinned to the `Agent` that created it. Session identity is a tuple,
not a single foreign key: `sessions.agent_id` in SQL, `{workspace_root}/{agent_id}/{session_id}` on
disk, the Gitea organization `agent-{agent_id.hex}` holding the `session-{id}` repository and every
`project-*` mount fork, the sandbox `subPath` derived from that path, the `llm_usage` ledger rows,
`git_sync_state.repo_path`, and the pending `git_outbox` payloads that name both an agent and a
`repo_path` ([REQ-057](../knowledge/requirements.md#req-057-two-tiered-async-sql--gitgitea-wal-persistence--local-diff-caching)).
Anything that changes one of those five facets without the others desynchronizes the model: a session
whose SQL row says agent *B* but whose repo still lives in `agent-A` cannot push, cannot reopen a
Sync PR, and silently writes its spend to the wrong agent.

Two operational gaps motivated this change:

1. Work sometimes starts under the wrong agent (an incorrectly chosen persona, a scratch agent that
   turned into real work) and the only remedy was to re-do it or to leave the wrong ownership
   forever. Branching was also a dead end: the new session landed under the parent's agent with no
   way out.
2. Session list order was `last_touched_at` implicitly, via map insertion order in the UI. Operators
   could not pin the sessions that matter to the top; any refresh reshuffled the tree.


## Decision


1. **A move is a six-facet transaction, not a rename.** `HarnessStore.move_session_async` performs, in
   order: busy refusal, outbox flush, runner eviction, name uniquification, workspace/repo relocation,
   then a single SQL transaction that rewrites `sessions.agent_id`, `sessions.custom_name`,
   `sessions.position`, `llm_usage.agent_id`, `git_sync_state.repo_path` (and clears
   `sync_pr_number`), plus pending `git_outbox.payload_json` `agent_id`/`repo_path`. Only after that
   does it enqueue `OPEN_SYNC_PR` for the target agent and update the in-memory tree. A partially
   applied move is strictly worse than a refused one, so every step either completes or rolls back.

2. **Gitea relocation uses the transfer API with a create/push/delete fallback.** `POST
   /api/v1/repos/{owner}/{repo}/transfer` moves the `session-{id}` repo and every `project-*` fork into
   the target org in one call, and 200/201/202/409 all count as success (409 means the target org
   already owns a repo of that name, which is the desired end state). Gitea, unlike GitHub, does not
   guarantee fork relationships survive a cross-org transfer, so the fallback is explicit: create an
   empty repo in the target org, push every ref from the local clone, delete the source repo. Remotes
   in the relocated clone are rewritten to the new org afterwards.

3. **The Sync PR is closed, not moved.** A PR's head and base both encode an organization, so it
   cannot be reused across orgs. `move_session_between_agents` closes the source PR, then
   `OPEN_SYNC_PR` opens a fresh one from the target org, and `git_sync_state.sync_pr_number` is reset
   to NULL so no stale number survives. If relocation fails after the PR was closed, the store
   re-enqueues `OPEN_SYNC_PR` under the *old* agent — the session stays where it was, with its PR
   restored.

4. **`llm_usage` is reattributed *and* aggregation follows `sessions.agent_id`.** Reattribution keeps
   exported ledgers honest. The `get_agent_cost_totals` join keeps spend attached to the session even
   if a row was written by a stale writer between the move's transaction and the query. Either
   mechanism alone leaves a hole; together they are belt-and-braces.

5. **`upsert_session` never writes `agent_id` on conflict, and only writes `position` when told to.**
   Ownership is changed exclusively by the dedicated move UPDATE. Adding `agent_id` to the conflict
   `set_` would let any stale writer resurrect the session under its previous agent — exactly the
   failure mode this feature exists to avoid. `position` is omitted from the update when `None` so
   that routine checkpoint writers cannot silently reset a user-chosen order; callers that own the
   field pass it explicitly.

6. **A busy session is refused (HTTP 409), an idle or paused one moves.** Busy means the runner has
   an unfinished `_active_task`, or the session is unpaused and an open thread is `AWAITING_LLM` or
   `EXECUTING_TOOL`. Paused sessions legitimately retain those thread statuses after the drain
   finished, and moving them is safe because turn state lives in SQL plus LangGraph checkpoints —
   the next turn re-provisions a sandbox under the new path. The error text is fixed
   (`Session is busy — pause or kill it first.`) so the UI can surface it verbatim.

7. **A move evicts the runner; it never kills it.** `runner.kill()` writes a `RUN_ERROR` and marks the
   thread `ERROR`, which would turn a harmless relocation into a failed session. Instead the runner is
   popped from `RunnerRegistry` and `release_for_relocation()` detaches and destroys its sandbox
   without emitting events. Popping is also a correctness requirement:
   `SessionAgentRunner` binds `agent_id=self.session.agent_id` into `GitCheckpointSaver` at build
   time, so a cached runner would keep writing subPaths and artifacts under the old agent id.

8. **Name collisions are resolved, never rejected.** If the target agent already has a session whose
   `custom_name` matches, the mover appends `1`, `2`, … (`foo`, `foo1`, `foo2`). Refusing the move for
   a cosmetic clash would defeat the feature's purpose. Uniquification writes `custom_name` (not
   `name`) so `daemon_name` history survives and the unique identity stays explicit.

9. **`position` is authoritative for non-archived sessions only.** `sessions.position INTEGER NOT NULL
   DEFAULT 0` orders an agent's sessions by `(position, created_at, str(id))` — deterministic even if a
   backfill ever produces duplicates. New and branched sessions append at `max(position) + 1`.
   Archiving a session drops it out of the ordering and leaves a gap; nothing compacts. Gaps are
   harmless because the key is a sort order, not an index, and compaction would rewrite every row on
   every archive.

10. **A reorder must match the agent's current session id set exactly.** `reorder_sessions_async`
    rejects duplicates and any set difference. A stale UI that has not seen a newly created session
    would otherwise silently drop it out of the order; refusing the request and letting the UI resync
    is the truth-preserving choice.

11. **`SessionBranchProvenance` gains an optional `parent_agent_id`.** Before the move feature, a
    branch's parent was always reachable through the branch's own agent. Now the parent may have moved
    away, so the provenance record carries the parent's agent explicitly and the UI navigates through
    it (`onNavigateToSession(sessionId, parentAgentId)`). The field is optional so existing persisted
    provenance stays valid.

12. **The migration is additive and backfills once.** `engine.py` adds `position` when absent and, on
    that branch only, backfills existing rows from creation order. Re-running the migration is a no-op
    and never re-derives an order the user has since chosen.

13. **The UI exposes both affordances.** HTML5 drag-and-drop (session onto a sibling to reorder,
    session onto an agent header to move) plus an explicit **Move to agent…** action in the session's
    action row, listing every other agent. Drag payloads live in React state rather than
    `DataTransfer` because jsdom has no `DragEvent`, which keeps the interaction testable. Reordering
    is optimistic in the hook and rolls back to the server state on rejection.

    The drag edge is computed from `event.clientY` against the row's vertical midpoint; a downward
    drag therefore lands *after* the hovered row, which is what the pointer suggests.


## Consequences


- Operators can fix a wrongly-owned session instead of abandoning it, and can branch a session out of
  an agent whose config no longer fits.
- Cost reporting is correct per agent after a move, both for newly written rows and for previously
  booked spend.
- A moved session's Sync PR is a *different* PR with a new number; anything that cached the old
  number (bookmarks, external automation) goes stale. Accepted: the alternative is a PR pointing at
  an organization the session no longer belongs to.
- A branch taken from a moved parent loses the "fork from the parent's fork" optimization: the parent
  session repo now lives in another organization, so the child is forked from the agent baseline and
  the parent's history is not directly inherited. Accepted for now and recorded in the backlog.
- A moved session keeps the Git history of its source baseline, so a reopened Sync PR diffs against
  that baseline until the next accept reconciles it. Accepted; the alternative (rewriting history on
  move) would destroy the session's own record.
- Moving is not free: a large workspace is copied/relocated on disk and every ref is pushed in the
  fallback path. It is an explicit operator action, so the cost is bounded and expected.
- The in-memory tree is the only thing that can observe a move mid-flight; a UI that mutates while a
  move is in progress can see a stale tree until the next `/tree` refresh. The hook refreshes on both
  success and failure for that reason.
- Ordering is per agent and purely presentational: `last_touched_at` still drives default selection
  and the URL hydration fallback. Manual order never reorders an agent list or a thread list.
- Covered by `tests/test_entities.py` (append + ordering), `tests/test_sql_persistence.py`
  (additive migration and backfill-once, `position` round-trip and default guard),
  `tests/test_usage_persistence.py` (agent totals follow session ownership),
  `tests/test_workspace_session_move.py` (transfer, fallback, remote rewrite, rollback),
  `tests/test_session_moves.py` (busy refusal, rename, ledger/outbox/sync-state rewrite, reorder
  validation), `tests/test_server.py` (move and order endpoints), `ui/tests/sidebar.test.mjs`
  (position ordering, move dialog, error surfacing, both drop targets) and
  `ui/tests/useAgentsTree.test.mjs` (re-selection under the target, optimistic reorder and rollback).


## Cross-References


- [REQ-057](../knowledge/requirements.md#req-057-two-tiered-async-sql--gitgitea-wal-persistence--local-diff-caching)
- [REQ-075](../knowledge/requirements.md#req-075-session-movability-between-agents)
- [REQ-076](../knowledge/requirements.md#req-076-manual-session-ordering)
- [INV-091](../knowledge/invariants.md#inv-091-session-ownership-is-a-single-replicated-fact)
- [INV-092](../knowledge/invariants.md#inv-092-ordering-participation-and-reorder-exactness)
- [persistence.md](../knowledge/persistence.md)
- [abstractions.md](../knowledge/abstractions.md)
- [architecture.md](../knowledge/architecture.md)
- [backlog.md](../knowledge/backlog.md)
- [0097-llm-usage-and-cost-tracking.md](./0097-llm-usage-and-cost-tracking.md)
- [0103-subagent-visibility.md](./0103-subagent-visibility.md)
- [0111-session-transcript-export.md](./0111-session-transcript-export.md)
