# 0114 — Archived Agents and Sessions Browser


## Context


Archiving is a soft delete: the SQL rows stay, the Gitea organization is renamed to
`archived-agent-{hex}`, and the local clone is deleted. `load_all_active_entities` filters
`archived` rows out, so `HarnessStore` never sees them and every existing route 404s. Finished work
was therefore unreachable through the UI even though nothing was purged.


## Decision


Add a strictly **read-only** browsing surface: a sidebar `Active | Archived` toggle, the transcript,
the Inspector, rendered artifacts/plans, and a best-effort changes diff. No branch, retry, unarchive,
move, terminal, GIT details, pause/kill, mode switch, or artifact persistence exists there.


### Archived state never enters the live store


Archived entities are rebuilt as frozen `Agent`/`Session`/`Attempt`/`Thread` graphs from SQL per
request by a new catalog module (`src/seamus/harness/archive.py`). They are never inserted into
`HarnessStore._agents`, never passed to `ensure_thread_events_loaded` (which touches the cold-thread
LRU), and never given to the runner registry, the steerable registry, the credential resolver, or any
health-supervisor mutation path. Costs are read straight from the existing aggregate queries.

Because the graphs are frozen, the archive module hydrates events itself from `thread_events` via
`get_thread_events` + `parse_stored_event`, setting `events_loaded` and keeping
`persisted_event_count` at `max(count, event_count)`. Parent slicing still runs through the existing
zero-copy `Session.resolve_thread_events`.


### Never fabricate a display thread


`Session.get_open_thread()` *creates* a thread when an `ACTIVE` session has none
([0087-session-attempt-layer.md](./0087-session-attempt-layer.md) semantics). Archived sessions can
legitimately have no open thread, so the catalog resolves the display thread explicitly through
`resolve_display_thread`: the explicit identifier if given, else the head attempt's most recent
thread by `created_at`, else the session's most recent thread, else `None`.


### Workspace materialization is a shallow read-only clone cache


Archived workspace files are restored lazily into a cache **three path levels below the workspace
root**: `<workspace_root>/_archive/<agent.hex>/<session.id>` (session repo) and
`<workspace_root>/_archive/<agent.hex>/_agent` (agent baseline). Depth > 2 is deliberate:
`sync_unpushed_local_commits` only walks depth <= 2, so these clones can never be pushed. Clones are
created through `GitWorkspaceManager.ensure_local_repo_clone` (blocking, so `asyncio.to_thread`)
serialized per path by an `asyncio.Lock`. With Git persistence disabled, or a failed clone, the SQL
views still work and workspace views degrade with an explicit reason.

Owner resolution is per entity: sessions of an archived agent live under `archived-agent-{hex}`,
while archived sessions of an active agent stay under `agent-{hex}`
([0068-organization-and-session-gitea-layers.md](./0068-organization-and-session-gitea-layers.md)).
`get_agent_org_name` always returns `agent-{hex}`, so the archive module computes the owner itself.


### Identifier resolution


UUID first, then a unique archived slug. The unique index only covers non-archived rows
([0001-project-initialization.md](./0001-project-initialization.md) schema lineage), so two archived
agents or sessions can share a slug; an ambiguous archived slug therefore answers **409** instead of
silently picking one.


### Read-only inspector seam


`build_inspect_report(*, agent, session, thread, usage=None, read_only=False, dirs=None,
git_meta=None, gitea_org=None)` is the new entry point. Live callers keep
`build_agent_inspect_report`, which resolves through the store and delegates with no overrides, so
live behavior is unchanged. `read_only=True` skips runner-registry instantiation, credential status
resolution, and the steerable registry; credential status becomes `"unknown"` with an explicit
`"Not resolved for archived sessions."` reason. `InspectDirs` carries the restored directories, and
an optional `gitea_org` overrides link composition so archived links point at the renamed org.

For the same reason, `get_git_info_at(repo_dir)` and `get_diff_between(session_dir, agent_dir)` are
extracted from `get_session_git_info` / `get_local_sync_diff`; the originals delegate verbatim, and
`settings.enabled` stays at the caller so live behavior is preserved exactly.


### Best-effort diff


The archived diff compares the restored session clone to the restored agent baseline over `data/`
and `artifacts/`. When either clone is missing the response is `available=false` with a `note`
instead of an error; the agent baseline `main` may legitimately have advanced since archiving, which
is accepted and labelled.


### GET-only surface, one cache refresh


No `/archive` endpoint mutates entity state. The single `POST .../refresh` re-runs the clone cache
(`ensure`) so the operator can re-fetch restored files; it changes no persisted data.


### UI is read-only by construction


The sidebar segmented control switches `useAgentsTree` between `getAgentsTree()` and
`getArchiveTree()`, keeps separate expansion-state keys per mode, hides every mutating affordance,
and links Gitea using the owning agent's archived flag. `archive=1` carries through the existing deep
links; `terminal` and `git-details` remain live-only tabs. `ChatArea` forces `isOpen=false`, so the
composer never opens, and nothing registers an SSE stream or status poll. `AgentInspector`,
`ChangesViewer`, `TranscriptExportModal`, and the artifact renderers read from `/archive` and hide
accept/toggle/reseed/submit controls. As defense in depth, `useThreadStream` also drops user input,
artifact clicks, and artifact submits when `archived` is set, so a future refactor cannot silently
re-enable writes.


## Consequences


- Archived work is fully inspectable with Gitea disabled; only workspace-file views need clones.
- The archive cache is never pruned (recorded as technical debt in
  [backlog.md](../knowledge/backlog.md)); it is bounded in practice by how many archived sessions an
  operator opens.
- Unarchiving remains unimplemented; the archive browser makes archived work reachable, not mutable.


## Alternatives considered


- **Rehydrate archived entities into `HarnessStore`.** Rejected: it would expose archived sessions to
  runners, steerable registration, and the cold-thread LRU, and would blur the archived/live boundary
  the rest of the system relies on.
- **Serve archived views from purge-time snapshots.** Rejected: nothing is snapshotted today and SQL
  remains authoritative.
- **Mutation-capable archive surface.** Rejected: out of scope and unnecessary for the goal.


## References


- [0111-session-transcript-export.md](./0111-session-transcript-export.md) — transcript rendering reused for archived exports.
- [0099-session-health-and-recovery.md](./0099-session-health-and-recovery.md) — Inspector/health surfaces rendered read-only here.
- [knowledge/persistence.md](../knowledge/persistence.md), [knowledge/abstractions.md](../knowledge/abstractions.md), [knowledge/vocabulary.md](../knowledge/vocabulary.md)