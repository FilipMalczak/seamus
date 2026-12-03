> Superseded in part by [0074-SUPERSEDED-persistence-performance-and-wal](./0074-SUPERSEDED-persistence-performance-and-wal.md).

# 0073. Restartability, Atomic Persistence, and Multi-Container Resilience

Date: 2026-11-26

## Status

Accepted

## Context

In long-horizon production sessions (240–415+ LangGraph checkpoints, mounted external Git repositories on `master`, Lean 4 `.lake` build trees, and OpenBao-managed credentials), provider credit exhaustion (`402` / `429`) followed by manual branching attempts and container restarts exposed ten interacting failure modes across persistence, hydration, session branching, and container orchestration:

1. **Delayed & Non-Atomic `events.json` Persistence**: `GitCheckpointSaver.put()` wrote `checkpoints.json` on every super-step, whereas `events.json` and `config.json` were only written inside `SessionAgentRunner._run_loop`'s `finally:` block using `Path.write_text(..., "w")`. An abrupt `SIGKILL`, container restart, or out-of-band crash left `events.json` empty (`[]`) or half-written despite hundreds of intact checkpoints in `checkpoints.json`, and `O_TRUNC` risked `SIGBUS` against memory-mapped readers.
2. **Nested `.git` Subdirectory Commit Failure**: `git add -A` inside `GitWorkspaceManager.commit_state_changes` failed entirely (`fatal: adding embedded git repository`) whenever an agent created or fetched nested tool directories with unborn or broken `.git` trees under `data/` (such as Lean 4 `.lake/packages/*/.git`), preventing both `data/` deliverables and `agent/state/` from being committed or pushed to Gitea.
3. **LangGraph `_DeltaSnapshot` Channel Encoding**: Newer LangGraph `MemorySaver` versions store the `messages` channel after step 0 as `_DeltaSnapshot` + `writes` chains rather than plain lists inside `channel_values["messages"]`. Both `extract_readable_messages` (`messages.json`) and `branch_session` read raw `channel_values.get("messages")` directly, yielding empty or stale message lists on long sessions.
4. **Gitea Stale `repository.is_empty = true` Flag & Phantom Session Synthesis**: Direct Git pushes on freshly initialized Gitea repositories can leave `repository.is_empty = true` in PostgreSQL even when commits exist on `main`. Gitea's `/raw/` REST API then returns `404` (`repository is empty`), causing `hydrate_from_gitea` to skip hydrating existing sessions and instead synthesize a brand-new empty default session (`session-{new_uuid}`) alongside its forked project repositories, creating duplicate repos per agent and hiding historical sessions.
5. **Session Branching Ref, `asst-<N>` ID, & Multi-Fork Bugs**:
   - `HarnessStore.branch_session` fell back to the pre-0068 ref `origin/session/{parent_session.id}` instead of `origin/main` when commit trailers did not match.
   - `HarnessStore._find_assistant_turn` misparsed synthetic assistant wrapper IDs `"asst-<N>"` (produced by `aggregate_events_to_chat_messages` when a turn begins with reasoning or tool calls) as 1-digit millisecond timestamps (`float("3")`), falling back to `turns[-1]` instead of slicing before the failed turn.
   - `ExternalRepositoryManager.fork_repo` seeded 409 second-fork fallback repositories with `default_branch="main"`, failing `git checkout master` when branching a session with an external repository whose configured branch is `master`.
   - `ExternalRepositoryManager.restore_working_copy_checkpoint` did not forward `parent_session_id` when provisioning the child session's fork, missing checkpoints pushed only to the parent session fork.
6. **`_run_loop` Error Ordering**: `SessionAgentRunner._run_loop` did not set `thread.status = AgentStatus.ERROR` in its outer `except Exception:` handler and invoked `execute_autocontinue` *before* flushing `events.json` and committing state changes in `finally:`.
7. **OpenBao Sealing Across Restarts**: `openbao` ran bare `openbao server` while initialization and unsealing lived in a one-shot `openbao-init` container (`restart: "no"`). Restarting `openbao` alone (or rebooting the Docker daemon) left OpenBao permanently sealed (`503`) until `openbao-init` was manually re-run.
8. **Frontend Nginx Static DNS Caching & IPv6 Healthcheck**: `ui/nginx.conf` resolved `http://backend:8000` once at Nginx startup and lacked `listen [::]:3000;`, causing `seamus-frontend-1` to report `unhealthy` when `wget localhost:3000` resolved `::1` and returning `502 Bad Gateway` whenever `backend` was recreated with a new container IP.
9. **OpenSandbox Dead-Proxy (`502/503/504`) Recovery**: When a sandbox container or `opensandbox` server restarted, `execd` proxy connections often returned `502/503/504` or `httpx.HTTPError` rather than `404/409/410`, bypassing `is_not_found_sandbox_error` auto-recreation.
10. **Single-Shot Startup Hydration**: Hydration ran once synchronously during `get_harness_store()`. If `backend` booted while `gitea` or `postgres` was still starting (staggered wakeup), hydration returned an empty store and never retried.

## Decision

### 1. Crash-Safe Atomic File Persistence & Workspace Git Hardening (`src/seamus/persistence/atomic.py`, `src/seamus/persistence/workspace.py`)

- Introduce `atomic_write_text` and `atomic_write_json`: write to a sibling `.seamus-tmp.{pid}.{tid}.{uuid}` file in the target directory, `flush()`, `os.fsync()`, and atomically swap directory entries via `os.replace()`. Readers never see truncated or partial JSON and memory-mapped files never receive `SIGBUS`.
- Sweep orphaned `*.seamus-tmp.*` files alongside stale `.git/*.lock` files on startup (`sweep_workspace_stale_locks`), and ignore `*.seamus-tmp.*`, `.lake/`, and `.elan/` in `DEFAULT_WORKSPACE_GITIGNORE`.
- Harden `GitWorkspaceManager.commit_state_changes` with `_collect_nested_git_exclusions` (`:(exclude)data/...`) and pathspec fallback staging so embedded or broken `.git` directories inside `data/` never block state or deliverable commits.
- Replace fatal `git push` failures during transient Gitea outages with `_push_branch_best_effort`, preserving local commits on the workspace volume and pushing lagging branches automatically via `sync_unpushed_local_commits()` when Gitea returns.

### 2. `_DeltaSnapshot`-Aware Checkpoint Decoding, Incremental Event Flushing & Checkpoint Rewind (`src/seamus/persistence/checkpointer.py`, `src/seamus/harness/runner.py`)

- Implement `resolve_checkpoint_messages` using `MemorySaver.get_tuple` and `get_delta_channel_history` + `add_messages` so historical and head checkpoints accurately reconstruct full message histories across arbitrary `_DeltaSnapshot` chains without spuriously applying child `writes` onto historical checkpoints.
- Serialize `GitCheckpointSaver` (`put`, `aput`, `put_writes`, `aput_writes`) under per-repo `get_repo_lock` and offload blocking I/O via `asyncio.to_thread`; flush `thread.events` (`events.json`) alongside `checkpoints.json` on every checkpoint commit.
- Add `reconstruct_agui_events_from_messages`, `sanitize_dangling_stream_events`, and `get_head_checkpoint_error` so missing or empty `events.json` streams self-heal deterministically from `checkpoints.json` (including reasoning blocks, tool calls/results, and terminal `__error__` diagnostics).
- Add `GitCheckpointSaver.rewind_thread_to_events`: when branching or rewinding a thread, prune checkpoints outside `{selected_cp_id} | strict_ancestors` and clear `writes` on `selected_cp_id` while preserving `writes` on `strict_ancestors` (required for `_DeltaSnapshot` reconstruction).
- Override `SeamusLangGraphAgent.prepare_stream` and `get_stream_kwargs` to pass `input=None` when resuming a checkpoint with non-empty `agent_state.next` and no new user messages, enabling true mid-turn resumption of interrupted `tools` and `model` nodes.
- Flush `events.json` and `config.json` incrementally on structural event boundaries (`RUN_STARTED`, `TOOL_CALL_END`, `TOOL_CALL_RESULT`, `TEXT_MESSAGE_END`, `REASONING_MESSAGE_END`, `RUN_ERROR`, `RUN_FINISHED`, `ARTIFACT_*`), set `thread.status = AgentStatus.ERROR` in `_run_loop`'s exception handler, and persist state *before* invoking `execute_autocontinue`.

### 3. Multi-Source Hydration, Self-Healing Gitea Reconciliation & Startup Auto-Resume (`src/seamus/persistence/client.py`, `src/seamus/harness/store.py`, `src/seamus/server/app.py`)

- Add retry/backoff on transient HTTP/5xx errors and full pagination (`limit=50`) to `GiteaClient`.
- Add `GiteaClient.touch_repo_home` on `404` responses in `get_file_content` and `list_branches` to trigger Gitea's repository web route and clear stale `repository.is_empty = true` database flags automatically.
- Upgrade `HarnessStore.hydrate_from_gitea` to read session/agent configs through a three-tier fallback:
  1. Local persistent workspace clone (`<workspace_root>/{agent_id}/{session_id}`), preferring fresher local commits when ahead of Gitea.
  2. Gitea `/raw/` API (with `touch_repo_home` auto-reconciliation).
  3. Direct Git Smart HTTP clone (`ensure_local_repo_clone`) bypassing Gitea's web metadata cache.
- Never synthesize a phantom default session if unarchived `session-*` repositories already exist in the agent's Gitea organization.
- Reconstruct missing `events.json` from `checkpoints.json`, reconcile stale `AWAITING_LLM`/`EXECUTING_TOOLS` statuses against terminal `__error__` writes or `pending_wait.json`, and queue interrupted `ACTIVE` sessions for automatic background resumption (`resume_interrupted_sessions()`) inside FastAPI's `_app_lifespan` (with background retry loop via `ensure_hydrated()` when infrastructure wakes up out of order).
- Ensure steerable session routes (`/steerable/...`) eagerly initialize hydrated session runners (`_ensure_steerable_runner_initialized`) after restart.

### 4. Session Branching & External Multi-Fork Fixes (`src/seamus/harness/store.py`, `src/seamus/persistence/external_repo.py`)

- Fix `HarnessStore._find_assistant_turn` to resolve synthetic `"asst-<N>"` wrapper IDs through `aggregate_events_to_chat_messages` to their concrete constituent part IDs and require `>= 10` digits before treating numeric suffixes as millisecond timestamps.
- Replace legacy `origin/session/{parent_session.id}` fallback with `origin/main` in `branch_session`, load parent checkpoints from disk when branching after a server restart, rewind copied checkpoints via `rewind_thread_to_events`, and forward `parent_session_id` to `restore_working_copy_checkpoint`.
- Fix `ExternalRepositoryManager` 409 multi-fork fallback to pass `default_branch=repo_config.branch` and seed all branches + `refs/seamus/*` via `git fetch +refs/heads/*:refs/remotes/source/* +refs/seamus/*:refs/seamus/*` and `git checkout -B`.

### 5. Self-Unsealing OpenBao, Dynamic Nginx Upstream DNS & Resilient Sandbox Recovery (`openbao/`, `ui/nginx.conf`, `docker-compose.yml`, `src/seamus/vault/client.py`, `src/seamus/harness/sandbox.py`)

- Add `openbao/entrypoint.sh` (`dumb-init` wrapper) that starts `openbao server`, waits for PostgreSQL TCP readiness, and automatically initializes/unseals OpenBao from `/var/run/seamus-openbao/unseal_key` on every container start or restart without external intervention, paired with a `bao status` healthcheck ensuring `Sealed == false`.
- Add transient retry/backoff (`502/503/504`, `httpx.HTTPError`) and dynamic token-file reload to `VaultClient`.
- Update `ui/nginx.conf` to listen on both `3000` and `[::]:3000` and use Docker's embedded DNS resolver (`resolver 127.0.0.11 valid=5s ipv6=off;`) with a runtime `$backend_upstream` variable so recreating `backend` never causes sticky `502 Bad Gateway` errors.
- Add `restart: unless-stopped` and explicit `healthcheck` definitions across long-running services in `docker-compose.yml`.
- Broaden `SeamusOpenSandboxBackend` recovery (`is_recoverable_sandbox_error`) to detect `404`, `409`, `410`, `502/503/504` dead-`execd` proxy failures, stopped containers, and transport errors, destroying stale containers and transparently re-provisioning sandboxes against the intact `/workspace` and `/projects/*` host bind mounts.

### 6. Container-Lifecycle Restartability Test Leg (`./test.sh --restart`, `tests/restart/`, `.github/workflows/ci.yml`)

- Add a dedicated shell-orchestrated container-chaos test suite invoked via `./test.sh --restart` (`tests/restart/run_restart_suite.sh` + `tests/restart/driver.py` + `tests/restart/docker-compose.restart.yml`) and wired into GitHub Actions CI (`test-restart` job).
- Spin up a fully isolated Compose stack (ephemeral ports, isolated project name and volumes, real OpenSandbox, real OpenBao, real Gitea + Postgres, and Nginx frontend) and drive 6 failure/recovery scenarios end to end with `steerable` models:
  1. Multi-turn real OpenSandbox file writes + OpenBao secret resolution + external `master` repo mount + simulated `402` out-of-cash failure + `SIGKILL backend` + historical session branching.
  2. Mid-turn `SIGKILL backend` during active tool execution -> automatic startup recovery (`resume_interrupted_sessions`).
  3. Standalone `SIGKILL openbao` & restart without `openbao-init` -> automatic self-unseal & secret rotation.
  4. `SIGKILL postgres` + `gitea` + injected `UPDATE repository SET is_empty = true;` corruption -> zero phantom sessions, zero duplicate repos, intact history.
  5. `SIGKILL opensandbox` + `docker rm -f` of live sandbox containers -> transparent sandbox recreation across both `/terminal/stream` and agent tools.
  6. Full-stack stop + staggered out-of-order wakeup (`backend` & `frontend` before `postgres` -> `openbao` -> `gitea` -> `opensandbox`) + `backend` `--force-recreate` IP change behind `frontend` Nginx.

## Consequences

- Agent deliverables, conversation histories, checkpoints, external repository snapshots, and secrets survive arbitrary single-container or full-stack restarts, prolonged downtime, and out-of-order container wakeups without data loss or phantom duplicate repositories.
- Historical sessions with hundreds of `_DeltaSnapshot` checkpoints decode and paginate cleanly and can be branched before or after any bubble across server restarts.
- Every container-restart invariant is continuously verified in CI via `./test.sh --restart`, complemented by fast unit (`tests/test_restartability.py`) and E2E (`tests/e2e/test_restartability_e2e.py`) suites.

## Cross-References

- [0008-SUPERSEDED-git-persistence.md](./0008-SUPERSEDED-git-persistence.md)
- [0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md](./0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md)
- [0022-SUPERSEDED-branching-out-and-session-lifecycle.md](./0022-SUPERSEDED-branching-out-and-session-lifecycle.md)
- [0041-SUPERSEDED-openbao-secrets-vault-integration.md](./0041-SUPERSEDED-openbao-secrets-vault-integration.md)
- [0042-SUPERSEDED-mount-external-git-repositories.md](./0042-SUPERSEDED-mount-external-git-repositories.md)
- [0065-SUPERSEDED-sandbox-recovery.md](./0065-SUPERSEDED-sandbox-recovery.md)
- [0067-stale-git-lock-recovery.md](./0067-stale-git-lock-recovery.md)
- [0068-organization-and-session-gitea-layers.md](./0068-organization-and-session-gitea-layers.md)
- [0070-autocontinue-daemon.md](./0070-autocontinue-daemon.md)
- [0072-steerable-model-error-fixtures.md](./0072-steerable-model-error-fixtures.md)
- [requirements.md](../knowledge/requirements.md)
- [invariants.md](../knowledge/invariants.md)
- [persistence.md](../knowledge/persistence.md)
- [test_coverage.md](../knowledge/test_coverage.md)

