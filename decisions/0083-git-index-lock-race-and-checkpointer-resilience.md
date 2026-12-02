# 0083. Fix Git Alternate-Index Lock Race and Checkpointer Resilience

Date: 2026-12-02

## Status

Accepted

## Context

In [0067-stale-git-lock-recovery.md](./0067-stale-git-lock-recovery.md), `clean_stale_locks(repo_dir)` was configured to sweep both `<repo_dir>/.git/` and `<repo_dir>/.seamus_indexes/` (or `<session_dir>/.seamus_indexes/` when called on a mounted working copy under `<session_dir>/projects/<mount>`).

In production runs with mounted external repositories, this caused a race condition:

1. **Cross-directory lock sweeping under separate mutexes**: Session-level Git operations (`GitWorkspaceManager`, `GitOutboxWorker`, `GitReconciler`) call `clean_stale_locks(session_dir)` under `get_repo_lock(session_dir)`, whereas `ExternalRepositoryManager.checkpoint_working_copy()` runs `git read-tree`, `git add -A -- .`, and `git write-tree` against `GIT_INDEX_FILE=<session_dir>/.seamus_indexes/<id>.idx` under `get_repo_lock(working_copy)`. Because `clean_stale_locks(session_dir)` also swept `<session_dir>/.seamus_indexes/`, it could unlink an active `<id>.idx.lock` file created by `checkpoint_working_copy()`.
2. **TOCTOU window in `clean_stale_locks`**: `is_git_process_running_in_repo()` was only checked once before globbing `.git/**/*.lock`. If a `git` process started during the directory scan, `clean_stale_locks` could still unlink its newly created `.lock` file (`max_age_seconds=0.0`), causing Git to fail with `fatal: unable to write new index file` (exit code 128).
3. **Unrecovered `git add` & deferred LangGraph crash**: While `git read-tree` in `checkpoint_working_copy()` had a retry-after-index-reset fallback, `git add -A -- .` and `git write-tree` did not. Additionally, `GitCheckpointSaver.aput()` did not isolate external-repository snapshot failures, so a single mid-run `CalledProcessError` poisoned LangGraph's `_checkpointer_put_after_previous` background task chain—preventing all subsequent checkpoints from being saved and surfacing as `RUN_ERROR` only at `AsyncPregelLoop.__aexit__` when the agent finished.

## Decision

1. **Scope `.seamus_indexes` cleanup to external-repo working copies (`src/seamus/persistence/git_lock.py`)**:
   - `clean_stale_locks(repo_dir)` only sweeps `<session_dir>/.seamus_indexes/` when `repo_dir.parent.name == "projects"` (an external-repo working copy), never when called on `session_dir` itself. Startup sweeping (`sweep_workspace_stale_locks`) continues to visit every `.git` directory, including `projects/<mount>`, so crash debris in `.seamus_indexes/` is still cleaned on startup.
   - Re-check `is_git_process_running_in_repo(repo_dir)` right before unlinking any discovered lock file when `force=False`.
2. **Full alternate-index retry in `checkpoint_working_copy` (`src/seamus/persistence/external_repo.py`)**:
   - Wrap the `read-tree` → `add -A -- .` → `write-tree` sequence in a single recovery block that unlinks `alt_index_lock` and `alt_index` and retries once on `subprocess.CalledProcessError`.
3. **Serialize and isolate external-repo checkpointing in `aput` (`src/seamus/persistence/checkpointer.py`)**:
   - Acquire `get_repo_lock(session_dir)` inside `_checkpoint_external_repositories()` (on the worker thread, never across `await`), matching `_persist_checkpoint_sync()`.
   - Catch and log exceptions from `_checkpoint_external_repositories()` in `aput()` (matching `_trigger_git_commit()`), so a transient external-repo Git failure cannot break LangGraph's checkpoint chain or crash a completed agent run.

## Consequences

- Session-level `clean_stale_locks(session_dir)` calls can no longer unlink active `.seamus_indexes/*.idx.lock` files owned by mounted external repositories.
- Transient alternate-index failures in `git add` or `git write-tree` self-heal identically to `git read-tree`.
- LangGraph's async checkpoint chain in `aput()` remains resilient even if an external-repo snapshot encounters an unexpected Git error.

