# 0119: Serve HTTP Immediately and Run Startup Recovery in Parallel


## Context


`_app_lifespan` performed *all* startup work before its `yield`: `init_schema()`,
`GitOutboxWorker.start()`, the SQL-first (or Gitea + backfill) hydration branch, and
`resume_interrupted_sessions()`. FastAPI/uvicorn does not accept a single request until the lifespan
startup phase completes, so the entire harness — `/health` included — was unavailable for the whole
recovery window. Users observed this as "Seamus processes the transactional outbox before it starts
serving".

Two operational consequences made this a defect rather than merely slow:

1. `docker-compose.yml` gates `frontend` on `frontend.depends_on.backend.service_healthy`, and the
   healthcheck probes `/health`. A slow backend recovery therefore also delays the UI container, and
   the browser sees nothing at all instead of a half-ready harness.
2. Nothing about hydration actually *needs* to precede HTTP serving. The outbox worker was already
   a background task; only `start()`'s stale `IN_PROGRESS` reset had to complete first.

The risk in simply moving the work into a `create_task` is that requests would observe a
half-hydrated `HarnessStore`. `get_harness_store()` (`src/seamus/harness/store.py`) calls
`ensure_hydrated()`, which runs `_run_coro_sync` (`src/seamus/persistence/sql_checkpointer.py`) —
a thread plus `asyncio.run`. A request that reached it during the SQL-first path would hydrate the
*old* singleton, which `reset_harness_store()` then replaces; on Postgres it would also use pooled
connections from a foreign loop. So recovery must run in parallel while requests that touch store
state are held back until it settles.


## Decision


### 1. Serve first, recover in the background — on the main loop


`_app_lifespan` arms a readiness gate, spawns `_startup_recovery()` with
`asyncio.create_task(...)`, and yields immediately. Shutdown cancels the startup task first, then
stops the outbox worker, then cancels the pricing warmup and any Gitea-retry task.

Recovery stays on the serving event loop; it is never moved to a second loop or thread. The SQL
pool's connections are loop-bound (`src/seamus/persistence/db/engine.py`), and
`DatabaseManager`'s schema init lock is keyed per loop.

### 2. Readiness defaults to READY


`src/seamus/startup.py` (top level, zero internal imports) owns a module-level
`asyncio.Event | None`, where `None` means ready:

| Function | Behavior |
| --- | --- |
| `begin_startup()` | installs a fresh `Event` (clears readiness); called from the lifespan, i.e. inside the serving loop |
| `mark_ready()` | `set()` when armed; idempotent, no-op when default-ready |
| `is_ready()` | `True` when default-ready or set |
| `wait_until_ready(timeout_s=60.0)` | returns immediately when default-ready/set; otherwise `asyncio.wait_for(...)` and swallows `TimeoutError` with a warning |
| `require_ready()` | zero-argument FastAPI dependency wrapping the default-timeout wait |
| `reset_startup_state()` | restores default-ready (test isolation) |

Default-ready matters: no existing test drives the lifespan (`TestClient(create_app())` without `with`,
`httpx.ASGITransport` in `tests/e2e/conftest.py`), so only the lifespan clears the gate.

The module is top-level rather than `seamus.server.startup` because
`seamus.persistence.outbox.default_outbox_executor` needs it and `persistence` must not import
`server` (`seamus/server/__init__.py` → `app` → `routes` → `persistence` would be a cycle).

### 3. Gate at the router


`api_router = APIRouter(prefix="/api/v-alpha", dependencies=[Depends(require_ready)])`
(`src/seamus/server/routes/__init__.py`). Every API route inherits the dependency; `/health`, `/`,
`/assets`, and `/docs` sit outside the router and are always served. A router-level dependency adds
no OpenAPI operations, so `tests/test_server.py::test_no_delete_invariant_on_routes` is unaffected.
The dependency must take no parameters: a bare `Depends(wait_until_ready)` would surface
`timeout_s` as an optional `?timeout_s=` query parameter on every API route.

The gate is `await`-based by design. Any blocking wait would stall the event loop that recovery
itself runs on, deadlocking startup against the very requests waiting for it.

### 4. Recovery ordering


`_startup_recovery()` runs:

1. `init_schema()` — idempotent and loop-bound.
2. Pricing warmup task (fire-and-forget, cancelled at shutdown).
3. `GitOutboxWorker.start()` — the outbox begins draining here, overlapping hydration.
4. SQL-first branch when `sql_backfill_status.completed` is `True`: optional
   `run_schema_v3_compaction_migration`, fresh `HarnessStore`, `hydrate_from_sql()`,
   `reset_harness_store(...)`, optional forced backfill below schema 2, `resume_interrupted_sessions()`.
5. Legacy branch: `mark_ready()` *before* the first `get_harness_store()`, then the previous logic —
   `_hydrated` means sync/backfill/resume inline, otherwise `_background_hydration_and_recovery()`
   retries every 2 s.
6. `finally: mark_ready()` — covers the SQL-first path and any exception, so a failed startup never
   holds the API for the full timeout.

The duplicate `sweep_workspace_stale_locks` call is dropped from the pipeline; the factory-time sweep
in `create_app()` stays (INV-064 and
`tests/test_git_lock_recovery.py::test_sse_session_stream_heals_stale_index_lock` depend on it).

The legacy branch releases the gate early on purpose: an unreachable Gitea must not make every API
request wait out the 60 s timeout.

### 5. Store-dependent outbox ops await the gate


Only `OPEN_SYNC_PR` and `CLOSE_SYNC_PR` in `default_outbox_executor` resolve a session from
`get_harness_store()`. Those two `await wait_until_ready()`; `PUSH_BRANCH`, `PUSH_REF`,
`ARCHIVE_*`, `DELETE_*`, and the `COMMIT_*` no-ops touch no in-memory store and drain immediately, so
the outbox drains concurrently with hydration instead of being serially blocked behind it.

Fail-open is deliberate: after a timeout the store may be stale, but the alternative — permanently
wedged API — is worse, and the residual hazard is recorded as technical debt.


## Consequences


- `/health` answers instantly and the compose healthcheck no longer couples UI startup to recovery.
  The UI loads while hydration runs; its first API call simply waits for the gate.
- Reads may block for a few seconds after a restart. That is the accepted trade: no 503 UX and no
  readiness endpoint to poll.
- The store-swap race is closed, and requests can no longer trigger a loop-blocking
  `ensure_hydrated()` (`thread` + `asyncio.run`) on the serving loop on the SQL-first path.
- Startup recovery failures degrade to "serving with a possibly stale store" plus a debug log, not to
  an unbootable harness.
- On pre-backfill installs (or after a readiness timeout) the legacy path can still reach the
  loop-unsafe `ensure_hydrated()`; that is recorded in the backlog as technical debt rather than
  fixed here, because the backfill migration retires the path for real deployments.
- Covered by `tests/test_startup_parallelism.py` (health served while recovery is blocked, API route
  blocks then resolves, `order == ["schema", "outbox", "hydrate", "resume"]`, fail-open on exception
  and timeout, default-ready without the lifespan).
- Related: [INV-093](../knowledge/invariants.md#inv-093-serve-first-startup-and-readiness-gated-api),
  [INV-070](../knowledge/invariants.md#inv-070-transactional-outbox-wal-durability-sql-first-hydration-and-single-open-thread-db-constraint),
  [REQ-057](../knowledge/requirements.md#req-057-two-tiered-async-sql--gitgitea-wal-persistence--local-diff-caching).
