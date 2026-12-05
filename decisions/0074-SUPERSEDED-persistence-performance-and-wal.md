> Superseded in part by [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md) and [0088-storage-split-and-event-dedup.md](./0088-storage-split-and-event-dedup.md).

# 0074: Persistence Performance Optimization, Two-Tiered SQL/Git Storage, and WAL Recovery

## Context

Seamus experienced severe latency when running more than one active agent or session. Profiling the persistence and runner paths revealed multiple compounding bottlenecks:

1. Synchronous local Git commits + Gitea HTTP pushes on every LangGraph superstep (`GitCheckpointSaver._persist_checkpoint_sync`), rewriting monolithic `checkpoints.json` and `events.json` files ($O(N^2)$ growth).
2. Unconditional `git pull --rebase` at the start of every turn and multiple commit+push cycles at turn end (`SessionAgentRunner._run_loop`).
3. UI `ChangesViewer` polling Gitea REST APIs (`list_pull_requests`, `get_pull_request_diff`) every 3 seconds.
4. Synchronous hard-delete endpoints (`DELETE /agent/...` and `DELETE .../session/...`) blocking the UI on Gitea repo/org deletion and recursive local workspace removal (`shutil.rmtree`).

## Decision

Combine **two-tiered SQL + Git storage** with **asynchronous WAL-backed workers restarted on startup** and **local caching** to eliminate Gitea/Git I/O from the synchronous hot path without sacrificing crash safety or time travel (`INV-030`):

1. **Two-Tiered Async SQL + Git Storage**:
   - **PostgreSQL 16** (via `SQLAlchemy 2.0` async + `psycopg` v3, with `aiosqlite` for `--in-memory` unit tests) serves as the authoritative operational store for `agents`, `sessions`, `threads` (enforcing `INV-005` via partial unique index), append-only `thread_events`, LangGraph checkpoints (`AsyncSqlCheckpointSaver`), `git_sync_state`, `diff_cache`, and `system_state`.
   - **Local Git + Gitea** retains workspace deliverables (`data/`, `artifacts/`, `notes/`), `agent/config/config.json`, turn-boundary snapshots (`events.json`, `checkpoints.json`), and Sync PRs (`INV-015`, `INV-022`). File-mutating `TOOL_CALL_RESULT` boundaries perform fast local-only `git commit`s (`commit_local_data_changes`) and record `git_commit_sha` on `thread_events` for exact `INV-030` time travel.
2. **Transactional Outbox WAL & Restarted Background Workers**:
   - `git_outbox` acts as a durable Write-Ahead Log (WAL) for deferred Git/Gitea mutations (`COMMIT_STATE_SNAPSHOT`, `PUSH_BRANCH`, `DELETE_AGENT_GITEA`, `DELETE_SESSION_GITEA`, etc.), storing an `unpushed_bundle` (`git bundle create - <remote_head_sha>..HEAD`) for unpushed local commits until `GitOutboxWorker` completes the push to Gitea.
   - `GitOutboxWorker` is started in FastAPI `_app_lifespan`, automatically resets any `IN_PROGRESS` jobs left by a prior crash back to `PENDING`, coalesces consecutive `PUSH_BRANCH` jobs per `repo_key`, and retries with exponential backoff.
   - Hard-delete routes (`delete_agent_async`, `delete_session_async`) kill active runners, remove entities from memory and SQL in one transaction, enqueue `DELETE_*_GITEA` in `git_outbox`, and return `204` immediately.
3. **Crash-Safe Startup Backfill & Fast Diffs / Reconciliation**:
   - `backfill_store_to_sql()` idempotently indexes existing Gitea/local conversations into PostgreSQL on startup, gated on `system_state["sql_backfill_status"]["completed"] == True` so mid-indexing outages automatically resume on the next restart.
   - `GitReconciler` uses `git ls-remote` against `git_sync_state.remote_head_sha` to skip unnecessary `git pull --rebase` calls.
   - `GET /diff` computes diffs locally (`get_local_sync_diff`) with SQL `diff_cache` instead of polling Gitea REST APIs.

## Consequences

- **Positive**: Hot-path supersteps, hard deletes, and `ChangesViewer` polling no longer block on Gitea HTTP or `git push`. Unpushed local work and pending deletions survive crashes and Gitea outages via the `git_outbox` WAL and worker restart recovery.
- **Negative**: Introduces PostgreSQL schema management (`seamus-db-init` in `docker-compose.yml`) and background worker/reconciler lifecycle management.
- **Cross-References**: [persistence.md](../knowledge/persistence.md), [architecture.md](../knowledge/architecture.md), [0008-SUPERSEDED-git-persistence.md](./0008-SUPERSEDED-git-persistence.md), [0073-SUPERSEDED-restartability-and-container-resilience.md](./0073-SUPERSEDED-restartability-and-container-resilience.md).
