# 0106: Upstream Fetch Action & Directional Peer Counts in GIT Details

## Context

The **GIT details** tab ([0080](./0080-git-details-tab.md), [0081](./0081-git-details-tab-reorg.md))
compares four layers of a mounted repository: Original Upstream, Gitea Mirror, Gitea Session Fork,
and the Sandbox working copy. Two usability gaps existed:

1. **No way to refresh the external upstream.** `get_git_details` already fetched
   `refs/remotes/seamus_upstream/*` on every call, but wrapped it in a bare `except` logged at
   `debug` level. A private upstream without a credential, or an unreachable host, therefore left
   stale Upstream state with no UI signal at all, and there was no explicit control to retry.
2. **Opaque peer columns.** The U/M/F and U/M/S columns rendered only `ok | needs_sync | missing`
   icons. `needs_sync` collapsed *"the sandbox is ahead"* and *"upstream is ahead"* into the same
   amber dot, so the column answered "diverged" but never "am I behind, and by how much?".

## Decision

1. **Explicit upstream-only fetch.** Add `ExternalRepositoryManager.fetch_upstream()` backed by the
   existing `_fetch_upstream_refs()` and the re-entrant `get_repo_lock()`. It fetches only
   `+refs/heads/*:refs/remotes/seamus_upstream/*`: never `origin/*` (Gitea fork) and never
   `seamus_mirror/*`. It deliberately does not consult `PersistenceSettings.enabled`, so fetching
   still works with Gitea persistence disabled. Exposed as
   `POST /{session_identifier}/repositories/{repo_id}/fetch` (404 unknown repo, 400 `ValueError`,
   409 credential resolution failure, 502 generic Git failure), returning the same
   `{status, repo_id, output}` shape as upstream push.

2. **Dual placement, one semantics.** The action is available per repository card *and* tab-wide
   (`Promise.allSettled` across every mounted repo, one status message per card). A separate
   **Refresh** control keeps reloading the whole details payload; it is not overloaded to fetch, and
   its tooltip no longer claims to fetch from Gitea.

3. **Directional counts instead of new statuses.** Every peer column now receives explicit
   `(ahead, behind)` counts derived from the existing `_rev_list_ahead_behind()` primitive, rendered
   as compact `↑N` / `↓M` suffixes with full `"N ahead, M behind <peer>"` tooltips. Legacy
   `*_status` fields are retained unchanged, so old payloads and the `fallbackPeerStatus` path keep
   working.

4. **No duplicated payload fields.** Sandbox branches already carried `ahead_of_gitea` /
   `behind_gitea` (the **F** column) and Gitea branches already carried `ahead_of_sandbox` /
   `behind_sandbox` (the **S** column). Only the previously count-less **U** and **M** columns gain
   `upstream_ahead/behind` and `mirror_ahead/behind`. Counts are only computed when the peer ref
   exists, so a `missing` peer stays `(null, null)` with no subprocess.

5. **Best-effort tab, honest errors.** `get_git_details` remains best-effort: a failed upstream fetch
   no longer breaks the tab, but it is reported per repository as `upstream_fetch_error` and rendered
   inline (`.git-action-msg.err`). Errors are stripped, then passed through `_redact_url_userinfo()`
   so an inline `scheme://user:pass@host` can never leak into the payload or log line — consistent
   with [0078](./0078-credentials-layer.md), REQ-058, and INV-071.

## Consequences

- The peer columns answer "which direction, how far" without opening the branch matrix.
- Fetch failures are visible and retryable instead of silently stale.
- Mirror counts stay `null` whenever Gitea persistence is disabled, matching the existing
  `mirror_status == "missing"` rendering.
- No pull-from-upstream capability is introduced; that remains deferred in the backlog.
