# Persistence in Seamus

A comprehensive reference for Seamus's Git vs. SQL storage architecture, deduplicated event & checkpoint storage, arbitrary-point time travel, sandbox isolation, and SQL/Gitea lifecycle management ([0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md), [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md), [0088-storage-split-and-event-dedup.md](../decisions/0088-storage-split-and-event-dedup.md)).

---

## 1. Core Philosophy: Never Mount Live Host Filesystems

The bedrock principle of Seamus is that **the developer's live host filesystem must never be mounted into the agent's execution environment**.

1. **Destructive Safety**: Language models generate shell commands autonomously. Isolating `/workspace` inside an ephemeral OpenSandbox container protects host filesystems, git histories, and credentials.
2. **Reproducibility & Determinism**: Execution state depends only on tracked deliverables in Git and durable state in SQL, enabling arbitrary-point session branching and Attempt retries.
3. **Container Ephemerality**: Sandboxes are disposable compute vessels. Killing or recreating a container preserves every file in `data/` / `artifacts/` and every checkpoint/event in SQL.
4. **Authoritative Separation of Concerns**: **Git/Gitea** stores deliverables and code (`data/`, `artifacts/`, `notes/`, `/projects/{name}/`, system templates/settings); **SQL** stores all harness configuration, execution metadata, streaming events, checkpoints, waits, and external checkpoint manifests.

---

## 2. Storage Split Overview: Git vs. SQL (`0088`)

| Concern | Authoritative Store | Details & Lifecycle |
| :--- | :--- | :--- |
| Agent & Session & Attempt metadata (`config_json`, slugs, `status`, `active_plan_id`, `credentials_snapshot_json`) | **SQL** (`agents`, `sessions`, `attempts`) | Stored exclusively in SQL (symbolic `${secret(...)}` expressions preserved; resolved secrets never persisted) |
| Thread metadata, open invariant, todos, `pending_wait_json`, zero-copy parent pointers | **SQL** (`threads`) | `ix_threads_single_open_per_session` (`INV-005`), `parent_thread_id`, `parent_event_cutoff`, `base_commit_sha`, `event_count`, `pending_wait_json` |
| Filtered, coalesced AG-UI events & time-travel anchors | **SQL** (`thread_events`) | Immutable append-only `(thread_id, seq)` rows carrying `git_commit_sha` & `checkpoint_id`; active streaming delta row upserts until `*_END` |
| LangGraph checkpoints, pending writes & binary channel blobs | **SQL** (`lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`, `lg_blob_data`) | O(1) per-superstep writes; binary channel payloads SHA-256 deduplicated in `lg_blob_data` |
| Mounted external repo per-checkpoint manifests | **SQL** (`thread_external_checkpoints`) | Stores `(thread_id, checkpoint_id) -> manifest_json` for exact historical `/projects/{name}` restore |
| Outbox WAL, remote sync cursor, local diff cache, migration version | **SQL** (`git_outbox`, `git_sync_state`, `diff_cache`, `system_state`) | Crash-safe deferred Git push/pin/archive/delete queue (`BACKFILL_SCHEMA_VERSION = 3`); `system_state` also caches OpenRouter `/models` pricing (`openrouter_pricing_catalog`) |
| LLM token usage & monetary cost ledger | **SQL** (`llm_usage`) | Append-only per-call rows (`role`, `daemon_kind`, `model`, `provider_format`, token counts, `cost_usd`, `cost_source`, `usage_source`, `provider_generation_id`); cascades on `agents`/`sessions` delete (`0097`) |
| Workspace deliverables, artifacts & notes | **Git / Gitea** (`agent-{hex}/session-{id}`, branch `main`) | `data/`, `artifacts/`, `notes/` only; pure chat turns produce **0 commits** and **0 outbox pushes** |
| Attempt history tip refs & monotonic rewinds | **Git / Gitea** (`session-{id}`) | Outgoing Attempt heads pinned at `refs/seamus/attempts/{id}/tip`; `rewind:` commits keep `main` fast-forward |
| Mounted external codebases | **Git / Gitea** (`mirrors/*`, `project-*-{session8}`) | Dual-index `.seamus_indexes/{id}.idx` checkpoint commits without touching agent `.git/index` or `HEAD` |
| Service-wide settings, default config template, credentials registry | **Git / Gitea** (`system` repo) | `settings.json`, `config-template.json`, `credentials.json` |

```mermaid
flowchart TD
    subgraph SQL["Authoritative Harness State (PostgreSQL 16 / SQLite - 15 Tables)"]
        Entities["agents, sessions, attempts, threads\n(configs, slugs, todos, pending_wait_json,\nzero-copy parent_thread_id/cutoff)"]
        Events["thread_events\n(filtered + coalesced + batched;\ngit_commit_sha + checkpoint_id anchors)"]
        Usage["llm_usage\n(append-only per-call tokens & USD cost)"]
        ExtCP["thread_external_checkpoints\n(checkpoint_id -> repo manifest)"]
        CP["lg_checkpoints + lg_checkpoint_writes\n+ lg_checkpoint_blobs -> lg_blob_data (SHA-256)"]
        Outbox["git_outbox WAL + git_sync_state + diff_cache + system_state"]
    end

    subgraph Git["Authoritative Deliverables Store (Local Git + Gitea)"]
        AgentRepo[("agent-{hex}/agent\n(data/ deliverables only)")]
        SessionRepo[("agent-{hex}/session-{id}\n(data/, artifacts/, notes/ on main;\nrefs/seamus/attempts/{id}/tip)")]
        ProjectFork[("agent-{hex}/project-{name}-{h8}-{s8}\n(/projects/{name} + dual-index refs)")]
        SystemRepo[("system\n(settings.json, config-template.json, credentials.json)")]
    end

    subgraph Sandbox["OpenSandbox Container (seamus-sandbox:latest)"]
        MountWS["/workspace (<- session data/ RW or RO)"]
        MountArt["/artifacts (<- session artifacts/ RO)"]
        MountProj["/projects/{name} (<- project working copy RW)"]
        MountSkills["/skills/bundled & /skills/system/{idx} (RO)"]
    end

    Outbox -.->|GitOutboxWorker pushes dirty commits/refs/deletes| Git
    AgentRepo -->|Sync PR merge data/ -> main| SessionRepo
    SessionRepo -->|data/| MountWS
    SessionRepo -->|artifacts/| MountArt
    ProjectFork --> MountProj
```

---

## 3. SQL Schema & Persistence Tiers (`src/seamus/persistence/db/`)

`DatabaseManager` (`src/seamus/persistence/db/engine.py`) manages async SQLAlchemy 2.0 connections (`psycopg` v3 for PostgreSQL 16, `aiosqlite` + WAL + `NullPool` for local/in-memory SQLite) and applies idempotent additive migrations (`_apply_additive_migrations`) during `init_schema()`.

The **15 operational tables** (`src/seamus/persistence/db/tables.py`) are:

1. **Entities**:
   - `agents`: `id`, `custom_name`, `generated_name`, `config_json`, `credentials_snapshot_json`, `archived`, `created_at`, `updated_at`.
   - `sessions`: `id`, `agent_id` FK, `custom_name`, `daemon_name`, `head_attempt_id`, `config_json`, `status`, `active_plan_id`, `provenance_json`, `lineage_json`, `total_exchange_count`, `archived`, `created_at`, `touched_at`.
   - `attempts`: `id`, `session_id` FK, `index`, `parent_attempt_id`, `status`, `trigger`, `trigger_reason`, `failure_reason`, `config_json`, `active_plan_id`, `secret_versions_json`, `credentials_snapshot_json`, `provenance_json`, `tip_commit`, `created_at`, `touched_at`.
   - `threads`: `id`, `session_id` FK, `attempt_id` FK, `custom_name`, `daemon_name`, `mode`, `phase`, `status`, `is_open` (unique per session via `ix_threads_single_open_per_session` enforcing `INV-005`), `exchange_count`, `active_skills_json`, `todos_json`, `parent_thread_id`, `parent_event_cutoff`, `base_commit_sha`, `event_count`, `pending_wait_json`, `created_at`, `touched_at`.
2. **Event Stream & External Repo Snapshots**:
   - `thread_events`: `thread_id` FK + `seq` PK, `event_type`, `payload_json`, `git_commit_sha`, `checkpoint_id`, `created_at`.
   - `thread_external_checkpoints`: `thread_id` FK + `checkpoint_id` PK, `manifest_json`, `created_at`.
3. **Content-Addressed LangGraph Checkpoints (`AsyncSqlCheckpointSaver`)**:
   - `lg_checkpoints`: `(thread_id, checkpoint_ns, checkpoint_id)` PK, `parent_checkpoint_id`, `checkpoint_type`, `checkpoint_blob`, `metadata_type`, `metadata_blob`, `git_commit_sha`, `created_at`.
   - `lg_checkpoint_writes`: `(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)` PK, `channel`, `val_type`, `val_blob`, `task_path`.
   - `lg_checkpoint_blobs`: `(thread_id, checkpoint_ns, channel, version)` PK, `blob_type`, `blob_hash` (indexed), `blob_data` (nullable inline fallback; `b""` on SQLite / `NULL` on Postgres when deduplicated).
   - `lg_blob_data`: `blob_hash` (SHA-256 hex) PK, `blob_type`, `blob_data` (`BYTEA` / `LargeBinary`).
4. **Git Outbox WAL, Sync State, Diff Cache & System State**:
   - `git_sync_state`: `repo_key` PK (`agent:{id}`, `session:{id}`), `repo_path`, `local_head_sha`, `remote_head_sha`, `dirty_local`, `last_synced_at`.
   - `git_outbox`: durable WAL queue (`PUSH_BRANCH`, `PUSH_REF`, `OPEN_SYNC_PR`, `MERGE_SYNC_PR`, `CLOSE_SYNC_PR`, `ARCHIVE_*_GITEA`, `DELETE_*_GITEA`, plus legacy no-op `COMMIT_*` op types for rolling upgrades) with `unpushed_bundle` recovery payloads.
   - `diff_cache`: `session_id` FK PK, `base_sha`, `head_sha`, `diff_text`, `computed_at`.
   - `system_state`: key-value table tracking `sql_backfill_status` (`BACKFILL_SCHEMA_VERSION = 3`) and cached OpenRouter catalog pricing (`openrouter_pricing_catalog`).
5. **LLM Usage & Cost Ledger**:
   - `llm_usage`: `id` PK, `agent_id` FK (`CASCADE`), `session_id` FK (`CASCADE`), `attempt_id` FK (`SET NULL`), `thread_id` FK (`SET NULL`), `role`, `daemon_kind`, `model`, `provider_format`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `reasoning_tokens`, `cost_usd` (`Numeric(18, 8)`), `cost_source`, `usage_source`, `provider_generation_id`, `created_at`, indexed on `(session_id, role)` and `(agent_id, created_at)` ([0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md)).

---

## 4. Event Filtering, Coalescing & Batched Persistence (`seamus.persistence.events`)

To eliminate redundant storage while retaining lossless conversation and tool history:

1. **Transport-Only Filtering**:
   - `SeamusLangGraphAgent(..., emit_raw_events=False)` suppresses `RAW` event generation from `ag_ui_langgraph`.
   - `is_persisted_event(event)` drops `RAW`, `STATE_SNAPSHOT`, `STATE_DELTA`, `MESSAGES_SNAPSHOT`, and `USAGE_UPDATED` (`NON_PERSISTED_EVENT_TYPES`). These events may still stream live over SSE (if ever emitted) without touching `thread.events` or `thread_events`.
   - `serialize_event_for_storage(event)` recursively strips `raw_event` and `rawEvent` keys.
2. **In-Memory & SQL Delta Coalescing**:
   - `Thread.append_event(event, coalesce=True)` merges consecutive streaming delta frames (`TEXT_MESSAGE_CONTENT`, `TEXT_MESSAGE_CHUNK`, `REASONING_MESSAGE_CONTENT`, `TOOL_CALL_ARGS`) sharing the same `message_id` or `tool_call_id` into the trailing tail event (`can_coalesce_events` / `coalesce_event_into`).
3. **Batched Write-Ahead Flushing (`SessionAgentRunner`)**:
   - `_run_loop()` flushes pending events inside `append_thread_events_batch()` only when:
     - a structural boundary arrives (`STRUCTURAL_FLUSH_TYPES`: `RUN_STARTED`, `RUN_FINISHED`, `RUN_ERROR`, `TEXT_MESSAGE_END`, `REASONING_END`, `REASONING_MESSAGE_END`, `TOOL_CALL_END`, `TOOL_CALL_RESULT`, `ARTIFACT_*`), OR
     - buffered delta bytes reach `>= 8192`, OR
     - `>= 0.5 s` elapsed since the last flush.
   - When an in-progress delta was coalesced onto an already-flushed `seq = start_seq - 1` row (`_sql_dirty_tail`), that single tail row is upserted in the batch; otherwise only `seq >= start_seq` rows are written.
   - Every row records both the current workspace `git_commit_sha` (`_current_workspace_sha`, updated locally whenever `TOOL_CALL_RESULT` or `aput` mutates `data/`/`artifacts/`) and the active LangGraph `checkpoint_id`.
   - Pure chat turns create **zero** Git commits and enqueue **zero** `PUSH_BRANCH` jobs in `_flush_run_final_state()`.

---

## 5. Arbitrary-Point Time Travel, Zero-Copy Attempt Slicing & Branching

Seamus guarantees exact rewind to **any point in history** (before/after any user message, reasoning block, tool call, or assistant reply), while avoiding event/blob duplication:

```mermaid
sequenceDiagram
    participant UI as User (Branch / Retry at bubble B)
    participant Store as HarnessStore
    participant SQL as SqlPersistenceRepository / Checkpointer
    participant Git as GitWorkspaceManager & ExternalRepoMgr

    UI->>Store: branch_session(...) or fork_attempt_async(target_id, position)
    Store->>Store: ensure_thread_events_loaded() -> session.resolve_thread_events()
    Store->>Store: _locate_branch_target() -> slice_index, cp_id resolution
    Store->>SQL: resolve_git_commit_sha_at_slice(thread_id, slice_index)
    Store->>SQL: resolve_checkpoint_id_at_slice(thread_id, slice_index)
    Store->>SQL: get_external_checkpoint(thread_id, selected_cp_id)

    alt Attempt Fork (same session)
        Store->>Store: Path compression: point parent_thread_id (+ cutoff=slice_index)
        Note over Store: Store ONLY [ATTEMPT_TRANSITION] in new_thread.events (zero-copy)
        Store->>SQL: acopy_and_rewind_thread(target_cp_id) + evict old thread LRU
    else Cross-Session Branch (new session)
        Store->>SQL: copy_resolved_events_to_thread() (materialized + anchors)
        Store->>SQL: copy_and_rewind_thread(target_checkpoint_id=selected_cp_id)
        Store->>Git: create_session_workspace(branch_from=branch_commit) + ensure Sync PR
    end

    Store->>Git: Restore /projects/{name} if ext_cp present
    Store->>Git: rewind_workspace_to_commit() ONLY if target_commit != current HEAD
```

### In-Session Attempt Fork vs. Cross-Session Branch

- **Attempt Fork (`fork_attempt` / `fork_attempt_async`)**:
  - Outgoing Attempt head ref is pinned under `refs/seamus/attempts/{old_id}/tip` when workspace commits exist.
  - `new_thread` sets `parent_thread_id`, `parent_event_cutoff = slice_index`, and `base_commit_sha = target_commit or head_sha`, storing **only** `[ATTEMPT_TRANSITION]` plus newly emitted post-fork events.
  - **Depth-1 Path Compression**: When forking inside an already-sliced Attempt thread with `slice_index <= parent_thread.parent_event_cutoff`, `new_thread.parent_thread_id` bypasses the intermediate thread and links directly to `parent_thread.parent_thread_id`.
  - Both `Session.resolve_thread_events()` and `SqlPersistenceRepository.get_thread_events_resolved()` walk parent chains identically for SSE replay, pagination (`build_attempt_chat_messages`), naming/autocontinue daemons, and future slice queries.
  - If `old_config.execution_fingerprint() == new_config.execution_fingerprint()`, `RunnerRegistry.reload_session_runner()` is skipped and the existing runner instance is reused.
- **Cross-Session Branch (`branch_session`)**:
  - Materializes compacted prefix events into the new session's thread via `copy_resolved_events_to_thread()` (stripping `ATTEMPT_TRANSITION` markers while keeping historical `git_commit_sha` and `checkpoint_id` anchors), forks the Git repo at `branch_commit`, and copies checkpoint pointers referencing shared SHA-256 `lg_blob_data` rows so deleting either session leaves the other intact.

---

## 6. Lazy Hydration, Content-Addressed Blobs & Full SQL Cleanup

1. **Lazy Thread Loading & Bounded Caches**:
   - `HarnessStore.hydrate_from_sql()` eagerly loads events only for open threads of `ACTIVE` sessions' head Attempts (plus any `parent_thread_id` ancestors). Cold/closed threads start with `events_loaded = False` and hydrate on demand (`ensure_thread_events_loaded()`), capped by a `64`-thread LRU cache (`_cold_loaded_threads`).
   - `AsyncSqlCheckpointSaver` holds at most `max_cached_threads = 8` threads in RAM and hydrates cold checkpoints lazily on `get_tuple`/`aget_tuple`/`list`/`alist`.
2. **Soft Archive (`archive_session_sql`, `archive_agent_sql`)**:
   - Sets `archived = True`, closes open threads (`is_open = False`), clears `diff_cache`, drops pending non-archive `git_outbox` jobs, and lets `GitOutboxWorker` execute `CLOSE_SYNC_PR` + `ARCHIVE_*_GITEA` + local clone removal asynchronously.
3. **Hard Delete & Blob Garbage Collection (`purge_session_sql`, `purge_agent_sql`)**:
   - Explicitly deletes un-FK'd `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`, `git_sync_state`, `diff_cache`, `thread_events`, `thread_external_checkpoints`, `threads`, `attempts`, `sessions` (and `agents`), leaving `DELETE_*_GITEA` in `git_outbox` until remote deletion succeeds, then calls `purge_outbox_for_repo()`.
   - Calls `_sweep_unreferenced_blobs()` to delete only `lg_blob_data` hashes no longer referenced by any surviving `lg_checkpoint_blobs` row.
4. **Read-Only Archive Reads (`load_archived_entities`)**:
   - Archived agents, archived sessions, and archived sessions of active agents are projected read-only from `agents`/`sessions`/`attempts`/`threads` in one query (`load_archived_entities`, plus `load_attempts_for_sessions` for the session-detail path). Nothing is written and nothing is registered in `HarnessStore`, so the 64-thread LRU and the open-thread invariant are untouched.
   - Event hydration for archived threads goes through `get_thread_events` + `parse_stored_event` rather than `ensure_thread_events_loaded`, precisely because the latter would insert the frozen thread into the cold-thread LRU ([0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md), [INV-090](./invariants.md#inv-090-archived-state-isolation-read-only-surface-and-fabrication-free-thread-resolution)).

---

## 7. Startup Upgrade Migration (`BACKFILL_SCHEMA_VERSION = 3`)

When the background `_startup_recovery` task sees `system_state["sql_backfill_status"]["completed"] == True` and `schema_version < 3`, it invokes `run_schema_v3_compaction_migration()` before `hydrate_from_sql()`:
1. Compacts historical `thread_events` per thread via `compact_event_list()` (dropping `RAW`/`STATE_SNAPSHOT`/`MESSAGES_SNAPSHOT`, promoting legacy `RAW` `on_chain_start` human messages, coalescing deltas while preserving `git_commit_sha` & `checkpoint_id`).
2. Imports any legacy on-disk `agent/state/threads/{tid}/pending_wait.json` and `external_checkpoints.json` into SQL if not already present.
3. Deduplicates legacy inline `lg_checkpoint_blobs` (`blob_hash IS NULL`) into `lg_blob_data`.
4. Updates `system_state["sql_backfill_status"]["schema_version"] = 3`.

---

## 8. Git Repository Layouts & External `/projects/{name}` Mounts

### Agent & Session Repo Trees

```text
session-{session_id}/
├── .gitignore
├── artifacts/
│   └── {family}/{artifact_id}/
│       ├── manifest.json
│       ├── body.json
│       ├── state.json
│       ├── closed.marker
│       └── interactions/<button_id>.jsonl
└── data/                                       # Mounted at /workspace inside OpenSandbox
    ├── .gitkeep
    ├── skills/
    ├── .skills/
    └── notes/
```

Only `data/` is mounted at `/workspace` (preventing `.git/` tampering and enforcing read-only `/workspace` in `plan/make` and `/workspace/notes` read-only in `plan/make` & `plan/execute`). When `accept_thread` merges a session's Sync PR into `agent:main` or a newly branched/created session opens a Sync PR with zero `data/`/`artifacts/` diffs against `agent:main`, `GitWorkspaceManager.ensure_sync_pr_branch_commit()` creates an `--allow-empty` marker commit on `session-{id}:main` so Gitea accepts the PR cleanly.

### External Mounted Repositories (`/projects/{name}`)

External repositories follow the two-tier `mirrors/project-{name}-{hash8}` $\to$ `agent-{hex}/project-{name}-{hash8}-{session8}` model using alternate index `.seamus_indexes/{attachment_id}.idx` so dual-index checkpoint commits never alter the agent's `.git/index` or `HEAD`. Per-checkpoint `MountedRepositoryCheckpointRecord` manifests are stored in SQL `thread_external_checkpoints` (and committed/pushed to Gitea session fork refs `refs/seamus/...`), enabling exact restoration of working tree + staged index at any historical branch point.

---

### Archived Clone Cache (`_archive/`)


Archived repositories are restored lazily by `ArchiveWorkspaceCache` into a cache that is **three** path levels below the workspace root:

```text
<workspace_root>/_archive/
├── {agent_hex}/
│   ├── _agent/                 # archived copy of the agent baseline repo
│   └── {session_id}/           # archived copy of the session repo
│       ├── artifacts/
│       └── data/
└── ...
```


Depth matters: `sync_unpushed_local_commits` only walks depth <= 2 under the workspace root, so an archived clone is structurally unreachable by the push path and can never publish stale deliverables back to Gitea. The owning organization follows the entity: sessions of an archived agent clone from `archived-agent-{hex}`, archived sessions of an active agent from `agent-{hex}`. Clones are read-only in intent — nothing in the archive router writes to them, and the single `POST .../refresh` merely re-runs `ensure_local_repo_clone` (which prunes nothing).


---

## 9. Summary Comparison: `/workspace` vs `/projects/{name}` vs SQL

| Property | Agent Workspace (`/workspace`) | External Repositories (`/projects/{name}`) | Harness State (SQL) |
| :--- | :--- | :--- | :--- |
| **Authority** | `agent-{hex}/session-{id}` (`data/`, `artifacts/`) | `mirrors/*` $\to$ `agent-{hex}/project-*-{s8}` | PostgreSQL 16 / SQLite (`15` tables) |
| **Agent Access** | `/workspace` (no `.git/`) & `/artifacts` (RO) | `/projects/{mount}` (full `.git/` + CLI) | Host-only; never mounted |
| **Write Strategy** | Local commit on `TOOL_CALL_RESULT` / artifacts + async outbox push | Dual-index (`GIT_INDEX_FILE`) push to fork refs | Incremental batched SQL transactions + SHA-256 `lg_blob_data` |
| **Chat-Only Turns** | **0 commits / 0 pushes** | Unchanged | Filtered, coalesced, batched events |
| **Rewind / Branching** | Monotonic `rewind:` commit or repo fork at `git_commit_sha` | Restore `semantic_head` + `snapshot_tree` + `staged_tree` | Zero-copy parent slice (`Attempt`) or materialized copy (`Session`) |

---

## Cross-References

- [architecture.md](./architecture.md) — System components, dependencies, and execution lifecycles.
- [abstractions.md](./abstractions.md) — Persistence contracts (`DatabaseManager`, `SqlPersistenceRepository`, `AsyncSqlCheckpointSaver`, `GitWorkspaceManager`, `GitCheckpointSaver`, `get_thread_seed_messages`, `strip_seed_prefix`).
- [inference_history.md](./inference_history.md) — Exact inference message history behavior across rewind, branching, retries, overlap seeding, and restart reconciliation (`REQ-063`, `INV-078`).
- [invariants.md](./invariants.md) — Enforced invariants (`INV-005`, `INV-017`, `INV-018`, `INV-022`, `INV-025`, `INV-030`, `INV-032`, `INV-078`, `INV-089`, `INV-090`, `INV-093`).
- [0119-parallel-startup-and-outbox-drain.md](../decisions/0119-parallel-startup-and-outbox-drain.md) — Serve-first lifespan, readiness-gated API, and concurrent outbox drain.
- [0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md) — Read-only archived reads and the `_archive/` clone cache depth rule.
- [0088-storage-split-and-event-dedup.md](../decisions/0088-storage-split-and-event-dedup.md) — Canonical decision record for the Git vs. SQL storage split and deduplication.
- [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md) — Attempt epoch model and G1 monotonic workspace rewind.
- [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md) — Transactional outbox WAL and async SQL foundations.
- [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md) — Append-only `llm_usage` table, SQL cost aggregations, and `system_state` pricing cache.
