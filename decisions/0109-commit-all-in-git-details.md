# 0109: Commit-All Action in GIT Details

## Context

Mounted external repositories (`/projects/<mount_name>`) accumulate uncommitted work while an agent
executes. The **GIT details** tab ([0080](./0080-git-details-tab.md),
[0081](./0081-git-details-tab-reorg.md), [0106](./0106-fetch-upstream-button.md)) could push, pull
and fetch between Original Upstream ↔ Gitea Mirror ↔ Gitea Session Fork ↔ Sandbox, but it had no way
to create a commit in the sandbox working copy. The **Changes** tab therefore reported divergence
that the user could inspect but not resolve from the UI: closing that gap required dropping into a
terminal and running Git by hand, and the in-sandbox `git` is an RPC shim
([0096](./0096-prompt-overhaul-and-rw-mounts.md), `src/seamus/harness/git_shim.py`) rather than a
general-purpose client.

The requested capability was deliberately minimal: a message field plus a button that commits
everything in that repository. Message generation, per-file selection and a file editor are recorded
as deferred work in [backlog.md](../knowledge/backlog.md) rather than implemented here.

## Decision

1. **Per repository card, not tab-wide.** GIT details iterates mounted repositories, so "the repo"
   is only unambiguous inside a card. Each card gets its own message field and **Commit all**
   button; there is no "commit every mounted repo" action, mirroring the per-card ownership of the
   existing push/pull/fetch controls.

2. **Owned by `ExternalRepositoryManager`, not the sandbox.** `commit_all()` lives next to
   `fetch_upstream()` / `push_to_gitea()` and runs entirely on the host-side working copy under
   `get_repo_lock()`, so it serializes with checkpoints, push/pull and matrix sync. It is not gated
   on `PersistenceSettings.enabled`: committing is a local Git operation and stays available with
   Gitea persistence disabled, exactly like `fetch_upstream()`.

3. **All-or-nothing semantics.** The implementation runs `git add -A -- .` followed by
   `git commit -m <message>` on the current branch. `-A` and the `.` pathspec match the checkpoint
   snapshot (`checkpoint_working_copy`), so both surfaces agree about what "the working copy" means:
   modifications, additions and deletions are all included. No reset, restore, stash or push is ever
   performed; the action only ever adds a commit.

4. **Rejections are authoritative in the backend.** Empty or whitespace-only messages, a clean
   working tree, and unresolved merge conflicts (`git ls-files -u`) raise `ValueError` and surface as
   HTTP 400, so the UI state can never authorize an unsafe commit. Conflict rejection in particular
   avoids committing conflict markers or silently concluding an in-progress merge.

5. **Author identity is inherited, with a fallback.** The working copy's configured
   `user.name`/`user.email` (set by `_configure_git_identity()`) is used unchanged. Only when either
   key is missing does `_ensure_commit_identity()` apply the harness fallback
   `Seamus Agent <agent@seamus.local>`, so committing never fails merely because a clone has no
   identity. Distinct per-user commit authorship remains out of scope, as already tracked by the
   backlog entry "Granular Gitea Commit Authors".

6. **No new response schema.** The route returns the same `{status, repo_id, output}` shape as the
   upstream push/fetch routes, where `output` is a one-line summary
   (`Committed N file(s): <short-sha> <subject>`). The UI then re-fetches `git-details`, so
   `head_commit`, `has_uncommitted_changes`, `uncommitted_files_count` and the branch matrix refresh
   through the existing path instead of duplicating state.

7. **Checkpoint orthogonality is preserved.** `checkpoint_working_copy()` snapshots through an
   out-of-tree alternate index (`GIT_INDEX_FILE=.../.seamus_indexes/<id>.idx`) plus `commit-tree`, so
   staging the real index in `commit_all()` does not corrupt checkpoint state or fight snapshot
   deduplication.

## Consequences

- The user can conclude an agent turn from the GIT details tab: type a message, commit, then push.
- Commit granularity is intentionally coarse (whole working copy). Users who need partial commits
  need the deferred **File Selection Tree**.
- Commit messages are authored by hand; the deferred **Commit Message Generation Daemon** and
  **Agent Tool to Propose a Commit Message** are the planned follow-ups.
- A commit never reaches Gitea or the external upstream by itself; publishing still requires the
  existing push controls.
