# Persistence in Seamus

A comprehensive, one-stop guide to persistence, storage topology, and filesystem sandboxing in Seamus.

---

## 1. Core Philosophy: Never Mount Live Host Filesystems

The bedrock principle of Seamus is that **the developer's live host filesystem must never be mounted into the agent's execution environment**.

### Why Live Filesystem Mounting Is Prohibited

1. **Destructive Safety**: Language models generate commands autonomously. Giving an agent direct read/write access to a developer's workstation or active git working directory risks unintended file deletion (`rm -rf`), corrupted local git states, rogue process management, network socket manipulation, and accidental modification of non-versioned personal files.
2. **Reproducibility & Determinism**: If an agent operates on a live host tree, the state of the workspace depends on local developer environment quirks, untracked host tools, uncommitted files, and mutable filesystem paths. Work cannot be deterministically branched, replayed, or verified.
3. **Container Ephemerality**: Execution sandboxes are transient compute vessels, not the authoritative storage layer. If a sandbox breaks packages, fills the disk, crashes, or hangs, the container can be killed and recreated without losing a single line of deliverable code or conversational history.
4. **Auditability & Provenance**: Every state transition—whether an agent code edit, user review, artifact button click, or configuration update—is captured with durable provenance in SQL and Git. Mounting live host filesystems bypasses this audit trail.

---

## 2. Persistence Architecture Overview

Seamus uses a **two-tiered async SQL + Git/Gitea storage architecture** backed by PostgreSQL 16 (or SQLite via `aiosqlite` in local/in-memory runs), a self-hosted Gitea instance, and an OpenBao KV v2 secrets vault ([0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md), [0087-session-attempt-layer.md](../decisions/0087-session-attempt-layer.md)):

- **Operational SQL Tier (`seamus.persistence.db`)**: Eliminates synchronous Gitea HTTP and monolithic JSON rewrites from the inference, diff-polling, and hard-delete hot paths. Stores entities (`agents`, `sessions` with `head_attempt_id`, `attempts`, `threads` with `attempt_id` FK and partial unique index `ix_threads_single_open_per_session`), append-only `thread_events`, incremental LangGraph checkpoints (`AsyncSqlCheckpointSaver` over `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`), `git_sync_state`, `git_outbox` (transactional WAL with `PUSH_REF` tip pinning), `diff_cache`, and `system_state` (`BACKFILL_SCHEMA_VERSION = 2`).
- **Git / Gitea Tier (`seamus.persistence.workspace`, `seamus.persistence.external_repo`)**: Retains versioned workspace deliverables (`data/`, `artifacts/`), configuration (`agent/config/config.json` with dual-format single/multi-attempt hydration), turn-boundary state snapshots, outgoing attempt tip refs (`refs/seamus/attempts/{attempt_id}/tip`), monotonic `rewind:` commits on `main`, cross-fork Sync PRs, and dual-index external repository snapshots. Deferred pushes, ref pins, snapshots, archives, and hard deletes drain asynchronously via `GitOutboxWorker`.

```mermaid
flowchart TD
    subgraph Host["Host Infrastructure"]
        SQL[("Operational SQL\n(PostgreSQL 16 / SQLite)\n12 Tables + git_outbox WAL")]
        Gitea[("Internal Gitea\n(Organizations & Forks)")]
        OpenBao[("OpenBao Vault\n(KV v2 Secrets)")]
    end

    subgraph AgentOrg["Gitea Agent Org: agent-{agent_id.hex}"]
        BaselineRepo[("Baseline Repo: agent\n(main branch)")]
        SessionRepo[("Session Fork: session-{session_id}\n(main branch)")]
        AgentWS["Session Clone\n(data/, agent/state/, agent/config/, artifacts/)"]
    end

    subgraph ProjectRepos["External Mounted Repositories"]
        MirrorRepo[("mirrors/project-{name}-{hash8}\n(Read-Only Pull Mirror)")]
        SessionFork[("agent-{hex}/project-{name}-{hash8}-{session8}\n(Writable Session Fork)")]
        ProjectWS["Working Copy\n(/projects/{name}/ + .git/)"]
        AltIndex[("Alternate Index\n.seamus_indexes/{id}.idx")]
    end

    subgraph Sandbox["OpenSandbox Container (seamus-sandbox:latest)"]
        MountWS["/workspace (data/ only)"]
        MountProj["/projects/{name} (Full Git working copy)"]
        MountArt["/artifacts (Read-Only)"]
        MountSkills["/skills/bundled (Read-Only)"]
    end

    SQL -.->|GitOutboxWorker async push/delete/snapshot| Gitea
    BaselineRepo -->|Fork| SessionRepo
    SessionRepo --> AgentWS
    MirrorRepo -->|Fork| SessionFork
    SessionFork --> ProjectWS

    AgentWS -->|data/ only| MountWS
    ProjectWS --> MountProj
    AgentWS -->|artifacts/| MountArt
    OpenBao -.->|In-Memory Host Secret Resolution| ProjectWS
    ProjectWS -->|Out-of-tree snapshot| AltIndex
    AltIndex -->|Push Checkpoint Commits| SessionFork
```

---

## 3. Operational SQL Tier & Transactional Outbox WAL (`0074` / `0087`)

### 3.1 Schema & Hot-Path Storage (`seamus.persistence.db`)
`DatabaseManager` (`src/seamus/persistence/db/engine.py`) manages async SQLAlchemy 2.0 connections configured via `DatabaseSettings` (`DATABASE_URL`, defaulting to `sqlite+aiosqlite:///.seamus/seamus.db` locally and PostgreSQL 16 via `seamus-db-init` in Docker Compose), and runs idempotent `ALTER TABLE ... ADD COLUMN` upgrades during `init_schema()` so pre-0087 databases migrate in place without data loss.

The 12 operational tables (`src/seamus/persistence/db/tables.py`) are:
- **Entities**: `agents`, `sessions` (with `head_attempt_id`), `attempts` (recording `index`, `status`, `trigger`, serialized `config`, `active_plan_id`, and `AttemptProvenance` DAG/slice/`commit_sha`), `threads` (`attempt_id` FK, enforcing [INV-005](./invariants.md#inv-005-single-open-thread-invariant) at the DB layer via partial unique index `ix_threads_single_open_per_session`).
- **Streaming & Checkpoints**: append-only `thread_events` (recording `git_commit_sha` at file-mutating tool boundaries for `INV-030` time travel and G1 attempt rewinds), `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs` (written incrementally in O(1) by `AsyncSqlCheckpointSaver`).
- **Git Synchronization & Caching**: `git_sync_state`, `git_outbox` (transactional WAL storing `unpushed_bundle` binary payloads for unpushed local commits and `PUSH_REF` tip pinning ops), `diff_cache` (caching local `get_local_sync_diff()` output), and `system_state` (tracking `sql_backfill_status` with `BACKFILL_SCHEMA_VERSION = 2`).

### 3.2 Transactional Outbox (`GitOutboxWorker`) & Reconciliation (`GitReconciler`)
- **Hot Path (`GitCheckpointSaver.aput` / `aput_writes`)**: Persists checkpoints incrementally via `AsyncSqlCheckpointSaver` and performs fast local-only Git commits (`GitWorkspaceManager.commit_local_data_changes`) for `data/`, `artifacts/`, `notes/`, and `external_checkpoints.json` without blocking on Gitea HTTP pushes or rewriting monolithic `checkpoints.json`. (Synchronous `put()` / `put_writes()` fallback still writes `checkpoints.json` and pushes directly.)
- **Async Background Worker (`GitOutboxWorker`)**: Started in FastAPI `_app_lifespan`. On startup, resets any stale `IN_PROGRESS` jobs left by a crash back to `PENDING`. Enforces per-repo head-of-line ordering, coalesces consecutive `PUSH_BRANCH` and `PUSH_REF` jobs per `repo_key`, restores missing local commits from `unpushed_bundle` via `apply_bundle_if_needed`, and retries with exponential backoff.
- **Non-Blocking Archive & Hard Delete**: `archive_agent_async`, `archive_session_async`, `delete_agent_async`, and `delete_session_async` kill active runners, remove entities from memory and SQL in one transaction, enqueue `ARCHIVE_*_GITEA` / `DELETE_*_GITEA` in `git_outbox`, and return immediately.
- **Startup Hydration & Backfill (`backfill_store_to_sql`)**: If `system_state["sql_backfill_status"]["completed"] == True` and `schema_version >= BACKFILL_SCHEMA_VERSION` (`2`), `_app_lifespan` hydrates directly from SQL (`hydrate_from_sql()`). Otherwise it hydrates from Gitea (supporting dual-format pre-0087 single-epoch `config.json` with deterministic `uuid5` Attempt #1 synthesis) and runs crash-safe idempotent `backfill_store_to_sql(store)` before marking backfill complete.
- **Reconciliation (`GitReconciler`)**: Uses `git ls-remote` against `git_sync_state.remote_head_sha` to skip unnecessary `git pull --rebase` calls.
- **Local Diff Caching**: `GET .../diff` computes diffs locally (`get_local_sync_diff()`) backed by `diff_cache`, falling back to Gitea REST only when local diff/head is unavailable.

---

## 4. Agent Organization & Session Repositories (`agent-{agent_id.hex}`)

Every agent owns a dedicated Gitea organization named `agent-{agent_id.hex}` ([0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md)):
- **Baseline Repository (`agent`)**: Tracks the agent's baseline configuration (`agent/config/config.json`) and merged deliverables (`data/`) on `main`.
- **Session Repositories (`session-{session_id}`)**: Each session is a dedicated Git repository forked from `agent` (or from the parent `session-{parent_id}` repository when branching), operating on `main`.

### Repository Layout

Inside `session-{session_id}` (cloned to `<workspace_root>/{agent_id}/{session_id}/`), the tree is strictly divided into harness metadata and user deliverables:

```text
session-{session_id}/
├── agent/
│   ├── config/
│   │   └── config.json                         # Session config (version-exploded secrets)
│   └── state/
│       └── threads/
│           └── {thread_id}/
│               ├── events.json                 # Turn-boundary AG-UI event snapshot
│               ├── checkpoints.json            # Turn-boundary LangGraph checkpoint snapshot
│               ├── messages.json               # Human-readable message transcript
│               ├── todos.json                  # Thread-scoped task checklist
│               └── external_checkpoints.json   # Dual-index checkpoint records for mounted repos
├── artifacts/
│   └── {family}/
│       └── {artifact_id}/
│           ├── manifest.json                   # A2UI declarative manifest and buttons
│           ├── body.json                       # A2UI v1.0 surface component tree
│           ├── state.json                      # Pretty-printed state (last_event, clicksLeft)
│           ├── closed.marker                   # Presence marks artifact closed
│           └── interactions/                   # Append-only click JSONL logs (<button_id>.jsonl)
└── data/                                       # Deliverables, code, notes, operational files
```

### The `/workspace` Mount & Harness Isolation

Only the `data/` subdirectory is mounted into the OpenSandbox container at `/workspace`:

- The agent **cannot access** `.git/`, `agent/config/`, or `agent/state/`.
- The agent cannot corrupt its own Git history, inspect raw prompt scaffolding, or manipulate turn states.
- The agent's tools observe `/workspace` as a clean, normal filesystem root.
- Mount permissions adapt dynamically across operational modes:
  - `chat` and `plan/discuss`: `/workspace` is mounted **Read-Write** (`notes_mounted=False`).
  - `plan/make`: `/workspace` and `/workspace/notes` are mounted strictly **Read-Only** to prevent code modifications while authoring implementation plans.
  - `plan/execute`: `/workspace` is **Read-Write**, while `/workspace/notes` is mounted **Read-Only** to safeguard historical requirements and research.

### Checkpoint Commits & Crash Safety

- Local deliverable commits use the prefix `checkpoint: [session={session_id} thread={thread_id}]` (with optional `Seamus-Op:` trailer); turn-completion state snapshots use `state:`; configuration updates use `config:`.
- The session working copy is persisted on a host-managed volume (`seamus-workspaces`), surviving container restarts and crashes.
- **Crash-Safe Atomic File Writes (`seamus.persistence.atomic`)**: Every JSON and text file written inside a workspace is written via `atomic_write_text` / `atomic_write_json` (`write -> flush -> os.fsync -> os.replace` using sibling `.seamus-tmp.*` files). Orphaned `.seamus-tmp.*` files and stale `.git/*.lock` files are swept on server startup (`seamus.persistence.git_lock`), and nested broken `.git` directories inside `data/` are excluded during staging so commits never stall.
- **`_DeltaSnapshot` Decoding & Event Stream Self-Healing**: `GitCheckpointSaver` decodes LangGraph `_DeltaSnapshot` channels via `resolve_checkpoint_messages`, prunes post-slice checkpoints and head `writes` on branch rewind (`rewind_thread_to_events`), and reconstructs missing or empty `events.json` streams from `checkpoints.json` (`reconstruct_agui_events_from_messages`) during Gitea hydration. `GiteaClient.touch_repo_home` + local workspace / Git Smart HTTP fallbacks reconcile stale Gitea `repository.is_empty = true` database flags.

### Cross-Fork Sync PRs and Atomic Thread Acceptance

1. When a session is created, Seamus automatically opens a cross-fork **Sync Pull Request** in Gitea from `agent-{hex}/session-{session_id}:main` targeting `agent-{hex}/agent:main`.
2. The Web UI "Changes" tab visualizes the live diff of `data/` and `artifacts/` (computed locally via `get_local_sync_diff()` with SQL `diff_cache`) via `@pierre/diffs`.
3. When the user reviews deliverables and clicks **Accept**:
   - The active thread is closed.
   - `GitWorkspaceManager.merge_sync_pr` executes an atomic, **data-scoped merge** into `agent:main`. Session-specific configuration and thread checkpoints are excluded, keeping `agent:main` clean.
   - A new thread is opened on the session repository, and a renewed cross-fork Sync PR to `agent:main` is created automatically.

### Attempt Forking & Monotonic Git Rewind (`G1`)

When `HarnessStore.fork_attempt()` / `fork_attempt_async()` forks a new execution epoch (`retry`, `reconfigure`, or `recovery`) inside an existing `Session` (`session-{session_id}` on `main`):
1. **Commit Lookup**: `find_event_git_commit_sha()` checks SQL `thread_events.git_commit_sha` first and falls back to `find_commit_for_event(..., ref=..., --invert-grep --grep=^rewind:)`, skipping prior synthetic rewind commits.
2. **Tip Ref Pinning**: `pin_attempt_tip_ref()` pins the outgoing Attempt's head commit under `refs/seamus/attempts/{old_attempt_id}/tip` locally and enqueues `OutboxOpType.PUSH_REF` to Gitea so historical attempt diffs remain inspectable without force-pushing `main`.
3. **Monotonic Tree-Restore Commit (`rewind:`)**: `rewind_workspace_to_commit()` restores `data/`, `artifacts/`, and `notes/` to the target `commit_sha` (or parent `sha~1` for `position="before"`) as a monotonic forward commit prefixed `rewind:` on `main`, preserving linear fast-forward history with `session:main` and the active Sync PR.

### Session Branching (Time-Travel)

Users can branch a session before or after any historical bubble (user prompt, synthetic event, assistant message, reasoning block, or tool call):
- Seamus resolves the exact commit SHA corresponding to the slice point (`git_commit_sha` on `thread_events` via SQL or `find_commit_for_event(before=..., ref=...)`), respecting historical `refs/seamus/attempts/{id}/tip` when branching from a non-head Attempt.
- A child session ($S_2$) forks a new `session-{new_id}` repository from the parent `session-{parent_id}` repository at that exact commit and records `parent_attempt_id` alongside `parent_session_id` (stripping synthetic `ATTEMPT_TRANSITION` events from copied checkpoints).
- $S_2$ opens its own cross-fork Sync PR to `agent:main`, records `provenance` and cumulative `lineage`, and leaves $S_1$ completely untouched.

---

## 5. External Mounted Repositories (`/projects/{mount_name}`)

While `/workspace` houses the agent's dedicated workspace deliverables, developers often need agents to inspect, refactor, or test existing codebases without treating those projects as agent harness deliverables.

Seamus supports mounting an arbitrary number of external Git repositories under `/projects/{mount_name}`.

### 5.1 Multi-Tier Mirroring & Session Forking in Gitea (`0068`)

Users configure external repositories in `AgentConfig.repositories` (or session overrides) using `ExternalRepositoryConfig`:
- `id`: 8-character attachment identifier (`uuid4().hex[:8]`).
- `url`: Remote Git repository URL (e.g. `https://github.com/FilipMalczak/seamus.git`).
- `branch`: Configured upstream branch to check out (e.g. `master` or `main`).
- `credentials`: Optional OpenBao symbolic secret reference (`${secret(path=...)}`).

```mermaid
sequenceDiagram
    participant User as Developer / UI
    participant Mgr as ExternalRepositoryManager
    participant Vault as OpenBao Vault
    participant Mirrors as Gitea mirrors/ Org
    participant AgentOrg as Gitea agent-{hex}/ Org
    participant Upstream as Remote Upstream Git

    User->>Mgr: Configure repo (url, branch, credentials)
    Mgr->>Mgr: Canonicalize URL -> url_hash_8 = sha256(url)[:8]
    Mgr->>Vault: Resolve credentials in-memory (if configured)
    Mgr->>Mirrors: Ensure pull mirror mirrors/project-{name}-{hash8} (10m interval)
    Mirrors-->>Upstream: Pull mirror sync
    Mgr->>AgentOrg: Fork writable session repo project-{name}-{hash8}-{session8}
    Mgr->>AgentOrg: Clone working copy to <workspaces>/{agent}/{session}/projects/{mount_name}
    Mgr->>Mgr: git checkout {branch} (tracking origin/{branch})
    Mgr->>User: Mounted under /projects/{mount_name}
```

1. **Deterministic Identifiers (8-Char Convention)**: `url_hash_8 = sha256(canonical_url)[:8]`, `project_id = f"proj-{url_hash_8}"`, `session_hash_8 = session_id.hex[:8]`.
2. **Read-Only Downstream Mirror (`mirrors` Org)**: Provisioned at `mirrors/project-{project_name}-{url_hash_8}` with automated upstream synchronization (`mirror_interval="10m"`).
3. **Writable Session Fork (`agent-{agent_id.hex}` Org)**: Forked from the mirror (or from the parent session's mount fork when branching) at `agent-{agent_id.hex}/project-{project_name}-{url_hash_8}-{session_hash_8}`.
4. **In-Memory Credential Safety**: Upstream credentials are resolved synchronously on the host from OpenBao and **never written to disk, committed to Git, or exposed in container environment variables**.

### 5.2 Deterministic Mount Naming & Collision Resolution

Mount names are derived deterministically from the trailing component of the repository URL (stripping `.git` and trailing slashes, normalized to alphanumeric + hyphen/underscore):
- `https://github.com/FilipMalczak/seamus.git` $\to$ `/projects/seamus`
- `https://github.com/example/payments-api` $\to$ `/projects/payments-api`

If multiple configured repositories produce the same base name, numeric suffixes are appended to **all** colliding entries (`_0`, `_1`, `_2`, ...). Unique repository names receive no numeric suffix.

### 5.3 Agent-Facing Git Environment

Inside `/projects/{mount_name}`:
- The directory contains a **fully functional, standard Git working tree**, including `.git/` and the ordinary Git index, checked out on `repo_config.branch` tracking `origin/{repo_config.branch}`.
- Agents run standard Git commands directly (`git status`, `git diff`, `git add`, `git commit`, `git log`, `git branch`, `git checkout`).

### 5.4 The Dual-Index Checkpoint Architecture

Seamus snapshots mounted repositories without polluting the project's semantic Git history or altering the agent's `.git/index`, `HEAD`, or working tree:

```mermaid
flowchart LR
    subgraph AgentSpace["Agent-Facing Git State"]
        WorkingTree["Working Tree\n(/projects/{name})"]
        AgentIndex[".git/index\n(Agent's staged files)"]
        AgentHEAD["HEAD\n(Semantic branch: master)"]
    end

    subgraph SeamusSpace["Seamus Checkpoint Pipeline"]
        AltIndex[".seamus_indexes/{id}.idx\n(GIT_INDEX_FILE)"]
        WriteTree1["git write-tree\n-> staged_tree"]
        ReadTree["git read-tree HEAD"]
        AddAll["git add -A -- ."]
        WriteTree2["git write-tree\n-> snapshot_tree"]
        CommitTree["git commit-tree\n-> checkpoint_sha"]
    end

    subgraph DurableStorage["Session Fork in Gitea"]
        GiteaRefs["refs/seamus/sessions/.../checkpoints/...\nrefs/seamus/snapshots/...\nrefs/heads/seamus/checkpoints/...\nrefs/heads/seamus/semantic/..."]
    end

    AgentIndex --> WriteTree1
    AgentHEAD --> ReadTree
    ReadTree --> AltIndex
    WorkingTree --> AddAll
    AddAll --> AltIndex
    AltIndex --> WriteTree2
    WriteTree2 --> CommitTree
    CommitTree --> GiteaRefs
```

#### Dual-Index Steps During Checkpoint

1. **Capture Ordinary Staged Index**: `git write-tree` against `.git/index` produces `staged_tree` without modifying `.git/index`.
2. **Alternate Checkpoint Index**: Targets `<workspace_root>/{agent_id}/{session_id}/.seamus_indexes/{attachment_id}.idx` via `GIT_INDEX_FILE`.
3. **Initialize & Stage**: `git read-tree HEAD` followed by `git add -A -- .` against the alternate index captures all modified and untracked files while respecting `.gitignore`.
4. **Write & Commit Snapshot**: `git write-tree` yields `snapshot_tree`, and `git commit-tree` creates an independent checkpoint commit (`checkpoint_sha`).
5. **Push to Session Fork in Gitea**:
   - Immutable checkpoint ref: `refs/seamus/sessions/{session_id}/attachments/{id}/checkpoints/{checkpoint_id}`
   - Latest snapshot ref: `refs/seamus/snapshots/{session_id}/{id}`
   - Visible inspection branch: `refs/heads/seamus/checkpoints/{session_id}/{mount_name}`
   - Semantic commits backup: `refs/heads/seamus/semantic/{session_id}/{mount_name}`

After snapshotting, `git status` observed by the agent is 100% identical to before the checkpoint.

### 5.5 Multi-Repository Checkpoint Ordering & Exact Historical Restoration

1. **Ordering Invariant**: All mounted external repositories are snapshotted and pushed to their session forks **before** committing the agent session checkpoint.
2. **Metadata Manifest**: `MountedRepositoryCheckpointRecord` entries are written to `agent/state/threads/{thread_id}/external_checkpoints.json` and committed to the session repository.
3. **Exact Restoration (`restore_working_copy_checkpoint`)**: Checks out `semantic_head` on `semantic_branch`, restores untracked/modified working-tree files from `snapshot_tree` via `git archive | tar -x`, and restores the agent's staged index via `git read-tree staged_tree`.

---

## 6. Configuration & Secrets Persistence

1. **Symbolic Expressions**: Configuration fields (e.g. `InferenceConfig.api_key`, `ExternalRepositoryConfig.credentials`) store symbolic expressions: `${secret('/path/to/key')}` or `${secret(path='/path/to/key', field='value')}`.
2. **In-Memory Interpolation**: Secret values are resolved strictly in memory from OpenBao and never persisted to disk or Git.
3. **Version Explosion at Checkpoint**: On disk (`agent/config/config.json`), unversioned references are exploded to `${secret(path='/path/to/key', field='value', version=N)}` while live in-memory session configs remain unversioned.

---

## 7. Summary Comparison: `/workspace` vs `/projects/{name}`

| Property | Agent Workspace (`/workspace`) | External Repositories (`/projects/{name}`) |
| :--- | :--- | :--- |
| **Source Authority** | Session repo `agent-{hex}/session-{session_id}` (forked from `agent`) | Read-only mirror `mirrors/project-{name}-{hash8}` $\to$ writable fork `agent-{hex}/project-{name}-{hash8}-{session8}` |
| **Container Path** | `/workspace` | `/projects/{mount_name}` |
| **Host Working Directory** | `<workspaces>/{agent_id}/{session_id}/data/` | `<workspaces>/{agent_id}/{session_id}/projects/{mount_name}/` |
| **Agent Git Access** | **No** (Harness controls Git; `.git/` is hidden) | **Yes** (Normal Git working copy with `.git/` and full Git CLI) |
| **Agent Branch** | N/A (operates on unversioned `data/` root; repo branch is `main`) | Configured branch (`repo_config.branch`, e.g. `master` or `main`) |
| **Checkpoint Strategy** | Local `data/`/`artifacts/` commit + SQL checkpoint + async `git_outbox` push | Dual-index snapshot (`GIT_INDEX_FILE` out-of-tree index) pushed to session fork |
| **Deliverable Merging** | Data-scoped cross-fork Sync PR merge into `agent:main` | Independent semantic commits or upstream PRs |
| **Unmount Semantics** | Retained in session repository | Working tree discarded; starts clean from configured branch on remount |

---

## Cross-References

- [architecture.md](./architecture.md) — System components, dependencies, and execution lifecycles.
- [abstractions.md](./abstractions.md) — Protocols, managers, and service contracts (`DatabaseManager`, `SqlPersistenceRepository`, `GitOutboxWorker`, `GitWorkspaceManager`, `ExternalRepositoryManager`).
- [invariants.md](./invariants.md) — Core invariants (`INV-007`, `INV-012`, `INV-018`, `INV-036`, `INV-042`, `INV-043`, `INV-044`, `INV-045`, `INV-064`, `INV-067`, `INV-068`, `INV-070`).
- [requirements.md](./requirements.md) — Stable requirements (`REQ-015`, `REQ-035`, `REQ-036`, `REQ-055`, `REQ-057`).
- [vocabulary.md](./vocabulary.md) — Canonical terminology (Agent Baseline Repository, Session Repository, Transactional Outbox, Dual-Index Checkpoint, Exploded Secret Reference).
- [0008-SUPERSEDED-git-persistence.md](../decisions/0008-SUPERSEDED-git-persistence.md) — Foundational Gitea persistence and Sync PR architecture.
- [0012-SUPERSEDED-sync-prs-and-thread-accept.md](../decisions/0012-SUPERSEDED-sync-prs-and-thread-accept.md) — Atomic thread acceptance and deliverable merge lifecycle.
- [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md) — OpenBao secrets vault, version explosion, and secret interpolation.
- [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md) — Initial architectural decision for mounting external Git repositories with dual-index persistence.
- [0067-stale-git-lock-recovery.md](../decisions/0067-stale-git-lock-recovery.md) — Stale `.git/*.lock` recovery and per-repository concurrency serialization.
- [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md) — Agent organizations, session repositories, and external mirror/fork layers.
- [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md) — Crash-safe atomic writes, `_DeltaSnapshot` checkpoint reconstruction, multi-source hydration, and multi-container restart resilience.
- [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md) — Persistence performance optimizations: two-tiered async PostgreSQL + Git/Gitea storage, `AsyncSqlCheckpointSaver`, `git_outbox` WAL (`unpushed_bundle`, async hard deletes, worker restart recovery), crash-safe backfill, `GitReconciler`, and local `diff_cache`.
- [0083-git-index-lock-race-and-checkpointer-resilience.md](../decisions/0083-git-index-lock-race-and-checkpointer-resilience.md) — Scoping `.seamus_indexes` lock cleanup to external-repo working copies, `/proc` re-check before unlinking, alternate-index retry in `checkpoint_working_copy`, and checkpointer `aput` error isolation.
- [0087-session-attempt-layer.md](../decisions/0087-session-attempt-layer.md) — Intermediate `Attempt` execution-epoch persistence (`attempts` table, `BACKFILL_SCHEMA_VERSION = 2`, dual-format `config.json`, `PUSH_REF` tip pinning, and G1 monotonic `rewind:` commits).
