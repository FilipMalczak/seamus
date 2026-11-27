# 0074: Two-Tiered Async SQL + Git/Gitea Persistence

## Context

Seamus previously persisted all runtime state synchronously to local Git and Gitea on every LangGraph superstep (`GitCheckpointSaver._persist_checkpoint_sync`), rewrote monolithic `checkpoints.json` and `events.json` files on every step and structural event, ran `git pull --rebase` at the start of every turn, pushed two additional commits at turn end, and polled Gitea REST APIs every 3 seconds for `ChangesViewer` diffs. With more than one active agent or session, Gitea HTTP round-trips, `get_repo_lock` serialization, and $O(N^2)$ JSON rewrites caused severe latency.

## Decision

Adopt a **two-tiered, async-first persistence architecture** splitting operational state from durable workspace deliverables:

1. **PostgreSQL 16 (Authoritative Operational Store & Recovery WAL)**:
   - Managed via `SQLAlchemy 2.0` async (`create_async_engine`) + `psycopg` v3 (`postgresql+psycopg://...`), with `aiosqlite` for `--in-memory` unit tests.
   - Stores `agents`, `sessions`, `threads` (enforcing `INV-005` single open thread via partial unique index), append-only `thread_events` (with `seq` and `git_commit_sha`), LangGraph `lg_checkpoints` / `lg_checkpoint_writes` / `lg_checkpoint_blobs` (`AsyncSqlCheckpointSaver`), `git_sync_state`, `git_outbox`, `diff_cache`, and `system_state`.
   - `git_outbox` stores an `unpushed_bundle` (`git bundle create - <remote_head_sha>..HEAD`) as a WAL backup for unpushed local commits, cleared (`NULL`) once `GitOutboxWorker` pushes to Gitea.
2. **Local Git + Gitea (Time-Travel & Forge Archive)**:
   - File-mutating `TOOL_CALL_RESULT` boundaries perform a fast local-only `git commit` (`commit_local_data_changes`, no push) and record `git_commit_sha` on `thread_events` for exact `INV-030` time travel.
   - At turn boundaries, `events.json` and `config.json` are written locally and `COMMIT_STATE_SNAPSHOT` + `PUSH_BRANCH` jobs are enqueued into `git_outbox`, drained asynchronously and coalesced per `repo_key` by `GitOutboxWorker`.
   - `GitReconciler` uses a fast `git ls-remote` check against `git_sync_state.remote_head_sha` before pulling external Gitea commits (`INV-036`).
   - `GET /api/v-alpha/agent/{agent}/session/{session}/diff` computes diffs locally (`get_local_sync_diff`) with SQL `diff_cache` instead of polling Gitea REST APIs.

## Consequences

- **Positive**: Hot-path supersteps and UI diff polling no longer block on Gitea HTTP or `git push`. Unpushed local work is crash-safe in PostgreSQL via `unpushed_bundle`, while Gitea retains full `events.json`, `checkpoints.json`, and Sync PRs (`INV-015`, `INV-022`).
- **Negative**: Introduces PostgreSQL schema management (`seamus-db-init` in `docker-compose.yml`) and an outbox/reconciler lifecycle.
- **Cross-References**: [persistence.md](../knowledge/persistence.md), [architecture.md](../knowledge/architecture.md), [0008-git-persistence.md](./0008-git-persistence.md), [0073-restartability-and-container-resilience.md](./0073-restartability-and-container-resilience.md).

