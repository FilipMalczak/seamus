> Extends and refines [0074-SUPERSEDED-persistence-performance-and-wal.md](./0074-SUPERSEDED-persistence-performance-and-wal.md) and [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md).

# 0088: Storage Architecture Split (Git vs. SQL) and State/Event Bloat Deduplication

## Context

In the prior two-tiered design ([0074-SUPERSEDED-persistence-performance-and-wal.md](./0074-SUPERSEDED-persistence-performance-and-wal.md)), DeepAgent execution internals were duplicated across both Git and PostgreSQL:

1. **Duplicate State in Git**: Every session repository (`session-{id}`) maintained `agent/config/` (`config.json`, `credentials.json`) and `agent/state/threads/{thread_id}/` (`events.json`, `checkpoints.json`, `messages.json`, `todos.json`, `pending_wait.json`, `external_checkpoints.json`). Turn boundaries rewrote multi-megabyte JSON files and created Git commits/bundles even on pure chat turns that produced zero code or artifact changes.
2. **Unfiltered & Uncoalesced Event Bloat**: `thread_events` persisted high-frequency transport frames (`RAW`, `STATE_SNAPSHOT`, `MESSAGES_SNAPSHOT`), embedded duplicated `raw_event` payloads, and stored every streaming token delta (`TEXT_MESSAGE_CONTENT`, `REASONING_MESSAGE_CONTENT`, `TOOL_CALL_ARGS`) as a separate SQL row with its own database transaction.
3. **Checkpoint Blob & Attempt Fork Duplication**: `lg_checkpoint_blobs` stored full inline `BYTEA` copies on every Attempt fork and cross-session branch, and `fork_attempt` copied entire `events` slices into child threads and eagerly kept all closed thread histories loaded in RAM.
4. **Incomplete SQL Lifecycle Cleanup**: Hard-deleting or archiving sessions/agents required care around un-FK'd LangGraph tables (`lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`), `git_sync_state`, and SQLite connections without persistent `PRAGMA foreign_keys=ON`.

## Decision

Establish a clean, non-overlapping split between **Git/Gitea** (deliverables) and **SQL** (all harness state), while preserving exact arbitrary-point branching and Attempt time-travel (`INV-030`, [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md)):

1. **Authoritative Boundary: Git for Deliverables Only, SQL for All Harness State**:
   - **Git / Gitea** stores *only* user-facing deliverables and code: `data/` (mounted into OpenSandbox at `/workspace`), `artifacts/`, `notes/`, mounted external project repositories (`/projects/<name>/`), historical Attempt tip refs (`refs/seamus/attempts/{attempt_id}/tip`), monotonic `rewind:` commits on `main`, and the `system` config repository (`settings.json`, `config-template.json`, `credentials.json`).
   - `agent/config/` and `agent/state/` are removed from newly initialized and updated agent/session Git repositories; no synthetic Git state files are generated. Pure chat turns create **zero** Git commits and enqueue **zero** `PUSH_BRANCH` outbox jobs.
   - OpenSandbox continues mounting `<session_workspace>/data` at `/workspace` (preserving `.git/` secret/ref isolation and read-only `/artifacts`).
   - Empty-diff Sync PRs (e.g. a newly created session whose `HEAD` matches `agent:main`) automatically create a lightweight `--allow-empty` marker commit via `GitWorkspaceManager.ensure_sync_pr_branch_commit()` so Gitea Sync PR creation succeeds without config files in Git.

2. **Filtered, Coalesced, Batched Append-Only `thread_events` (`seamus.persistence.events`)**:
   - Non-persisted transport/snapshot frames (`RAW`, `STATE_SNAPSHOT`, `MESSAGES_SNAPSHOT`) are broadcast live over SSE but never stored in `thread.events` or `thread_events`, with `emit_raw_events=False` configured on `SeamusLangGraphAgent`.
   - `raw_event` / `rawEvent` bloat keys are stripped on serialization (`serialize_event_for_storage`).
   - Adjacent delta frames (`TEXT_MESSAGE_CONTENT`, `TEXT_MESSAGE_CHUNK`, `REASONING_MESSAGE_CONTENT`, `TOOL_CALL_ARGS`) sharing the same correlation ID coalesce in place during streaming via `Thread.append_event(..., coalesce=True)`.
   - `SessionAgentRunner._run_loop()` batches SQL writes inside `append_thread_events_batch()`, flushing only on structural step boundaries (`STRUCTURAL_FLUSH_TYPES`), `>= 8 KiB` buffered deltas, or `>= 0.5 s` elapsed time, updating any coalesced tail row in place (`seq = start_seq - 1`).
   - Every immutable event row and LangGraph checkpoint retains its own write-ahead row plus workspace `git_commit_sha` and `checkpoint_id` time-travel anchors (`resolve_git_commit_sha_at_slice`, `resolve_checkpoint_id_at_slice`), alongside per-checkpoint external repository manifests in `thread_external_checkpoints`.

3. **Content-Addressed Checkpoint Blobs & Lazy LRU Hydration**:
   - Channel binary payloads in `lg_checkpoint_blobs` are deduplicated by SHA-256 into `lg_blob_data(blob_hash PK, blob_type, blob_data)` with dual-read compatibility for legacy inline rows (using empty `b""` placeholder inline bytes on SQLite when `blob_hash` is set).
   - `AsyncSqlCheckpointSaver` caches up to `max_cached_threads = 8` threads in an LRU `MemorySaver`, lazily hydrating cold threads on `get_tuple`/`aget_tuple`/`list`/`alist`.
   - `HarnessStore.hydrate_from_sql()` eagerly loads events only for open head-attempt threads of `ACTIVE` sessions (plus their `parent_thread_id` ancestors), hydrating closed/historical threads lazily via `ensure_thread_events_loaded()` with a bounded `64`-thread cold LRU cache.

4. **Zero-Copy Attempt Slicing vs. Independent Session Branching**:
   - In-session `Attempt` forks (`fork_attempt` / `fork_attempt_async`) link `threads.parent_thread_id`, `threads.parent_event_cutoff`, and `threads.base_commit_sha` (with depth-1 path compression when slicing within a parent's inherited prefix) and store only `[ATTEMPT_TRANSITION]` + new events in the forked thread (`Session.resolve_thread_events()`, `SqlPersistenceRepository.get_thread_events_resolved()`).
   - Cross-session branching (`branch_session`) materializes the compacted prefix into the child session (`copy_resolved_events_to_thread`) and copies checkpoint metadata referencing shared `lg_blob_data` hashes so parent and child sessions remain independently deletable.
   - Attempt forks skip unnecessary `RunnerRegistry.reload_session_runner()` rebuilds when `AgentConfig.execution_fingerprint()` is unchanged.

5. **Complete SQL Soft-Archive & Hard-Delete Lifecycle + `schema_version = 3` Compaction Migration**:
   - `archive_session_sql` / `archive_agent_sql` mark entities archived, close open threads, clear `diff_cache`, and cancel pending non-archive outbox jobs.
   - `purge_session_sql` / `purge_agent_sql` delete all un-FK'd `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`, child `thread_events`, `thread_external_checkpoints`, `diff_cache`, `threads`, `attempts`, `git_sync_state`, `git_outbox` (and `purge_outbox_for_repo` after Gitea cleanup), followed by `lg_blob_data` reference-counting GC (`_sweep_unreferenced_blobs`) that preserves blobs shared by surviving sessions/forks.
   - `BACKFILL_SCHEMA_VERSION = 3` introduces idempotent startup `run_schema_v3_compaction_migration()` (triggered from `_app_lifespan`) to compact existing uncoalesced `thread_events`, promote legacy `RAW` `on_chain_start` human messages, import legacy `pending_wait.json` / `external_checkpoints.json`, and deduplicate inline `lg_checkpoint_blobs` into `lg_blob_data`.

## Consequences

- **Positive**: Eliminates multi-hundred-megabyte Git/JSON state bloat, stops spurious Git commits/pushes on chat turns, shrinks SQL event & blob storage by orders of magnitude, eliminates eager cold-thread RAM bloat, speeds up Attempt forks, and guarantees zero SQL orphans across soft-archive and hard-delete.
- **Negative**: Legacy Gitea repositories that lack SQL backfill rows are no longer continuously written back with `agent/config/` or `agent/state/`; read-only fallback helpers remain solely for migrating pre-v3 repositories.
- **Cross-References**: [persistence.md](../knowledge/persistence.md), [architecture.md](../knowledge/architecture.md), [abstractions.md](../knowledge/abstractions.md), [invariants.md](../knowledge/invariants.md), [0074-SUPERSEDED-persistence-performance-and-wal.md](./0074-SUPERSEDED-persistence-performance-and-wal.md), [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md).

