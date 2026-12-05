> Superseded in part by [0092-dynamic-attempt-thread-resolution.md](./0092-dynamic-attempt-thread-resolution.md) (resolved-timeline thread visibility and counting replace the head-attempt-only feed; the `Attempt` execution-epoch layer between session and thread remains valid).

# 0087. Intermediate `Attempt` Execution-Epoch Layer Between Session and Thread

Date: 2026-12-03

## Status

Accepted

> [!IMPORTANT]
> **Iteration Status — Expect Rapid Refinement:** This decision captures the **first iteration** of the `Attempt` layer. We are shipping this structure to dogfood it in real workflows and learn what is genuinely useful and usable vs. what adds friction. **Exact behavioral details**—such as automatic reconfiguration triggers (`execution_fingerprint()` sensitivity), retry ergonomics, feed presentation, and UI controls—**are explicitly expected to shift soon** in follow-up iterations.

## Context

Prior to this decision, Seamus organized execution into a three-layer hierarchy (`Agent → Session → Thread`), where a `Session` owned both user-intent resources (human-readable slug, dedicated Gitea repository `session-{id}`, cross-fork Sync PR to `agent:main`, mounted external repository forks, OpenSandbox container mount key, and sidebar tree node) and execution-epoch state (`AgentConfig` snapshot, active plan id, failure state, and ordered `Thread` history).

Conflating those two responsibilities caused concrete architectural failures:
1. **Transient autocontinue retries forked full Sessions** ([0070-SUPERSEDED-autocontinue-daemon.md](./0070-SUPERSEDED-autocontinue-daemon.md)): Every transient timeout or rate limit called `HarnessStore.branch_session()`, which tore down the live OpenSandbox container, closed the active Sync PR, forked new Gitea repositories, allocated new slugs, and cluttered the navigation tree with `FAILED` sibling sessions.
2. **Mid-session reconfiguration erased epoch provenance**: Updating `session.config` in place ([0025-SUPERSEDED-todo-list-middleware.md](./0025-SUPERSEDED-todo-list-middleware.md)) discarded which model, prompt, or toolset produced earlier turns, and could not revive a `FAILED` session because `SessionStatus.FAILED` was terminal (`INV-029`).
3. **Failure-path ordering wasted containers and PR numbers**: `SessionAgentRunner._run_loop()` marked the session `FAILED`, destroyed its sandbox, and closed its Sync PR *before* consulting the autocontinue daemon.

## Decision

Introduce **`Attempt`** as an ordered, parent-linked revision/execution-epoch layer between `Session` and `Thread`:

```text
Agent  (identity, baseline config, Gitea org agent-{hex})
└── Session  (user intent: name, repo session-{id}, Sync PR, mounted repo forks, sandbox key)  ← sidebar node
    └── Attempt  (execution epoch: config, active_plan_id, status, trigger, provenance)      ← hidden from tree
        └── Thread  (mode/phase boundary, checkpoints, AG-UI events, todos, active_skills)    ← sidebar node
            └── Turn  (transient AG-UI run_id)
```

### 1. The Discrimination Rule & Ownership Boundary

> **A change of intent creates a Session. A change of execution epoch creates an `Attempt`. A change of operational mode/phase or Sync PR acceptance creates a Thread.**

- **User explores an alternative branch** (bubble "Branch before/after") or restarts the task → **new `Session`** (own repo, Sync PR, name, sidebar node).
- **Autocontinue retries a transient failure**, **user triggers "Retry this turn"**, **user reconfigures execution-relevant configuration**, or **system performs crash/state recovery** → **new `Attempt`** inside the existing `Session`.
- **Operational mode/phase switch (`plan` ↔ `chat`, `discuss → make → execute`) or Sync PR Accept** → **new `Thread`** inside the head `Attempt` (`INV-028`, `INV-022`).

### 2. Naming Choice (`Attempt` vs. `Run`)

`Run` already carries three load-bearing meanings: `vocabulary.md` ("execution instance ... consisting of prompts, tool calls, results, and state transitions"), the AG-UI protocol (`RunAgentInput`, `RUN_STARTED`/`RUN_FINISHED`/`RUN_ERROR`, per-turn `run_id`), and `SessionAgentRunner._run_loop`. To avoid permanent collision inside the runner call stack, the new persistent layer is named **`Attempt`** (`attempts` table, `attempt_id` FK, `ATTEMPT_TRANSITION` stream event, `refs/seamus/attempts/{id}/tip` Git ref).

### 3. Domain Model & Compatibility Seam (`src/seamus/domain/entities.py`)

- `AttemptStatus`: `ACTIVE`, `RETRYING` (transient while autocontinue decides), `FAILED`, `SUPERSEDED`, `COMPLETED`, `ABANDONED`.
- `AttemptTrigger`: `initial`, `retry`, `reconfigure`, `recovery`.
- `AttemptProvenance`: `parent_attempt_id`, `parent_thread_id`, `parent_target_id`, `parent_slice_index`, `position`, `item_type`, `commit_sha`.
- `Attempt`: `id`, `session_id`, `index` (1-based), `parent_attempt_id` (explicit parent pointer DAG, not `index - 1`, so retries can walk back to an ancestor attempt if the head attempt failed before completing any bubble), `created_at`, `last_touched_at`, `status`, `trigger`, `trigger_reason`, `failure_reason`, `config`, `active_plan_id`, `secret_versions`, `provenance`, `tip_commit`, `threads`.
- `Session` holds `attempts: dict[UUID, Attempt]` and `head_attempt_id`, exposes delegating properties (`config`, `active_plan_id`, `secret_versions`, `threads` → head attempt's threads, `total_exchange_count` → head attempt's count, `create_thread()`, `get_open_thread()`) plus `all_threads()`, and derives `SessionStatus` (`KILLED` if killed; `FAILED` if head attempt is `FAILED`; `ACTIVE` when head is `ACTIVE` or `RETRYING` so the sidebar never flashes `FAILED` during autocontinue evaluation).
- `INV-005` (Single Open Thread Invariant) remains enforced across the entire `Session` (`ix_threads_single_open_per_session`).
- `SessionBranchProvenance` adds `parent_attempt_id` for cross-session user forks; within-session `AttemptProvenance` never leaks into a child session's `Session.lineage`.

### 4. Approach A: Single Session Repo + Monotonic Tree-Restore Commits (`G1`)

Attempt boundaries do **not** create Gitea repositories, Sync PRs, mounted-repo forks, container mounts, or slug allocations. Instead, all attempts share `session-{session_id}` on `main`:

1. Before rewinding for a new attempt, pin the outgoing tip to `refs/seamus/attempts/{old_id}/tip` and enqueue `OutboxOpType.PUSH_REF` so historical commits remain reachable on Gitea.
2. Restore deliverable directories (`data/`, `artifacts/`, `notes/`) from the target slice commit as a **monotonic forward commit** (`rewind: fork attempt {N} from {sha}`) on `main`, leaving `agent/state/threads/{old_thread_id}/` intact on disk.
3. Keeping `main` strictly fast-forward guarantees compatibility with `GitOutboxWorker` (`PUSH_BRANCH`), `GitReconciler` (`git pull --rebase`), WAL `create_delta_bundle`, and Gitea Sync PR diffs without force-push or pull-rebase resurrection hazards.
4. `find_commit_for_event` checks SQL `thread_events.git_commit_sha` first and falls back to `git log -S` scoped to the target attempt's ref while ignoring `rewind:` commits.
5. Mounted external repositories (`/projects/{mount_name}`) restore in place via `restore_working_copy_checkpoint` on the existing session fork.
6. Approach B (dedicated per-attempt Gitea repos/workspaces) is deferred to the backlog until concurrent execution of multiple attempts inside one session is required.

### 5. Failure-Path Reordering, Auto-Reconfiguration (`D3-A`), and Manual Retry (`D4`)

- **Failure-path reordering (`SessionAgentRunner._run_loop`)**: On unhandled exception or `RUN_ERROR`, mark the head attempt `RETRYING` (keeping `SessionStatus.ACTIVE`, the OpenSandbox container alive, and the Sync PR open) and consult `execute_autocontinue`. If autocontinue returns a fork target, call `HarnessStore.fork_attempt()`, broadcast `ATTEMPT_TRANSITION`, and spawn the next `_run_loop()` directly. Only when autocontinue declines, is disabled, or cannot recover do we transition the attempt and session to `FAILED`, destroy the sandbox, and close the Sync PR.
- **Auto-reconfiguration & `FAILED` revival (`D3-A`)**: `AgentConfig.execution_fingerprint()` captures execution-affecting settings (model, provider, credential, reasoning effort, persona, prompt, middleware toggles, overlap, repositories, sandbox image, rules patterns, disabled tools) while excluding `mode` (handled by thread transitions) and `daemons`. Saving an execution-relevant change on a non-empty active attempt supersedes it and creates a `reconfigure` Attempt; saving one on a `FAILED` session forks a `reconfigure` Attempt and revives the session to `ACTIVE` (reopening its Sync PR).
- **Manual user retry (`D4`)**: `POST /api/v-alpha/agent/{agent}/session/{session}/attempts/retry` forks a `retry` Attempt inside the same session; bubble "Branch before/after" (`POST .../branch`) continues creating a new `Session`.

### 6. Unified Feed (`F3`), UI, and Telemetry (`D8`)

- **Feed (`F3`)**: `GET .../messages` and `GET .../stream` default to `head_attempt_id` (or accept `?attempt_id=...` for read-only historical inspection), replaying only that attempt's threads chronologically without duplicating sliced prefixes, and emitting `ATTEMPT_TRANSITION` at the fork point.
- **UI**: The navigation sidebar remains strictly `Agent → Session → Thread` (with a compact `#N` badge when `attempt_count > 1`). `ChatArea` displays a compact attempts strip, inline `AttemptTransitionSeparator` with `[View #N]`, and a read-only historical banner when inspecting prior attempts.
- **Telemetry (`D8`)**: Keep the 3-level `agent → session → thread` Logfire span hierarchy (`INV-014`) unchanged for now, adding `attempt_id`, `attempt_index`, and `attempt_trigger` attributes on `session` and `thread` spans; track removing the synthetic 3-level span wrapper in `knowledge/backlog.md`.

### 7. Zero-Data-Loss In-Place Migration (`D6` & `D7`)

- **SQL (`src/seamus/persistence/db/`)**: Add `attempts` table plus nullable `sessions.head_attempt_id` and `threads.attempt_id`. `DatabaseManager.init_schema()` executes idempotent `_apply_additive_migrations` (`ALTER TABLE ... ADD COLUMN`) for SQLite and PostgreSQL. `BACKFILL_SCHEMA_VERSION = 2` triggers an automatic idempotent backfill on upgrade.
- **Git `config.json`**: `write_session_config_file` writes nested `attempts[]` (with nested `threads[]`) alongside mirrored head fields. Hydration reads both nested `attempts[]` and legacy flat `threads[]`, synthesizing implicit Attempt #1 with deterministic `uuid5(SEAMUS_LEGACY_ATTEMPT_NS, str(session.id))`.

## Consequences

### Positive
- Autocontinue retries keep one `Session`, one Gitea repo, one Sync PR, one OpenSandbox container, and one clean sidebar entry.
- Config epochs and failure reasons are preserved cleanly per `Attempt`, and `FAILED` sessions can be revived by fixing configuration.
- Zero-data-loss upgrade path for existing SQLite, PostgreSQL, and Gitea workspaces.

### Trade-offs & Follow-Up Expectations
- Monotonic `rewind:` commits leave chronological rewind markers in `git log main` (trade-off chosen over force-pushing `main`).
- As noted above, exact behaviors around `D3-A` auto-reconfigure sensitivity, retry ergonomics, and attempt UI affordances will be revisited after initial dogfooding.

