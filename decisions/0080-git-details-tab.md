# 0080: Dedicated GIT Details Tab and Sandbox ↔ Gitea Sync Controls

## Context

Previously, all mounted external repository Git metadata (Gitea links, local branch strips, and the **Push to Git** upstream popover) lived inside the **Changes** tab (`ChangesViewer`). When a session had a large diff/changelog, loading `ChangesViewer` could freeze or crash the browser tab, blocking access to Git status and push controls. Additionally, operators had no visibility into the full remote topology (original upstream URL, Gitea mirror, Gitea session fork), Gitea-side branches, ahead/behind divergence between sandbox and Gitea branches, or explicit **Push/Pull** controls between the sandbox working copy and Gitea.

## Decision

1. **Dedicated `GIT details` Tab**:
   - Add a `GIT details` main tab (`tab=git-details`) next to `Changes` in the Web UI (`ui/src/App.tsx`, `ui/src/components/GitDetailsView.tsx`).
   - Move remote URLs (original upstream, Gitea mirror, Gitea session fork), Gitea comparison/branch links, sandbox & Gitea branch lists, ahead/behind counts, and push/pull controls out of `ChangesViewer` into `GitDetailsView`.
   - Keep `ChangesViewer` focused on file diffs, commit history, and Sync PR acceptance.

2. **Lightweight Git Details Backend Endpoint**:
   - Add `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/git-details` backed by `ExternalRepositoryManager.get_git_details(...)` so the tab loads without computing file-by-file diffs.
   - Fetch `origin` (when persistence is enabled) and report:
     - Remotes: original upstream URL + configured branch + credential presence, Gitea session fork URL (+ compare/semantic/checkpoint URLs), and Gitea mirror URL.
     - Sandbox local branches (`name`, `short_sha`, `is_current`, `ahead_of_gitea`, `behind_gitea`).
     - Gitea session-fork branches (`name`, `short_sha`, `is_internal`, `ahead_of_sandbox`, `behind_sandbox`).
     - Working tree status (`current_branch`, `branch_changed`, `base_commit`, `head_commit`, `has_uncommitted_changes`, `uncommitted_files_count`).

3. **Sandbox ↔ Gitea Push/Pull & Gitea → Upstream Push**:
   - Add `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/repositories/{repo_id}/gitea/push` (`push_to_gitea`) and `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/repositories/{repo_id}/gitea/pull` (`pull_from_gitea`) for bidirectional sync between the sandbox working copy and the Gitea session fork (including per-branch **Pull** buttons on non-internal Gitea branches in `GitDetailsView`).
   - Keep `POST .../repositories/{repo_id}/push` (`push_to_upstream`) for pushing from Gitea to the external upstream URL, and extend `list_local_branches` / `push_to_upstream` to include non-internal Gitea-only branches (`refs/remotes/origin/*`, excluding `seamus/*`) in addition to sandbox `refs/heads/*`.
   - Defer downstream **Upstream → Gitea** manual pull/mirror sync to [backlog.md](../knowledge/backlog.md).

4. **Git Shim & Checkpoint Reliability Fixes**:
   - Default `SEAMUS_GIT_RPC_URL` in `SeamusOpenSandboxBackend` to `http://host.docker.internal:{PORT}/api/v-alpha/internal/git-rpc` (instead of `seamus-harness`), mount the shim via the shared `workspace_volume` (`subPath="git_shim"`) when configured, and fall back to the container's default IPv4 gateway from `/proc/net/route` on DNS/connection errors in `GIT_SHIM_SCRIPT`.
   - Serialize `execute_git_rpc` and `checkpoint_working_copy` with `get_repo_lock`, clean `<session_dir>/.seamus_indexes/*.lock` in `clean_stale_locks`, and recover from corrupt/locked alternate index files on `git read-tree`.
   - Preserve `SteerableConfig` instances in `AgentConfig.copy_with_overrides` instead of coercing `inference.steerable` to a plain `dict`.

## Consequences

- Git inspection and push/pull operations remain fast and accessible even when the **Changes** diff is too large to render comfortably.
- Operators have explicit visibility into branch divergence between the sandbox and Gitea, and can push/pull between them or push upstream from one place.

