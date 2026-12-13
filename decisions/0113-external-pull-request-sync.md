# 0113: External Pull Request Sync Across Upstream, Mirror, Fork, and Clone Layers

## Context

Session repositories already form a four-layer topology: **Original Upstream** (the user's forge
repository), **Gitea Mirror** (`mirrors/<name>`, a read-only downstream copy),
**Gitea Session Fork** (`agent-<hex>/<name>`, the session's writable copy), and the **Sandbox**
working copy under `/projects/<mount_name>`
([0068](./0068-organization-and-session-gitea-layers.md),
[0080](./0080-git-details-tab.md), [0081](./0081-git-details-tab-reorg.md)). Commits and branches
could be moved along those edges, but the *conversation* attached to a pull request — the
description, review comments and review threads — lived entirely outside the harness. An agent
working against an upstream repository could therefore not see reviewer feedback, and the user had
to relay it by hand. The backlog entry "Git Forge Credentials & Automated PR Creation / Review Thread
Interaction" recorded this gap.

Two constraints shaped the design. First, the four layers are not all the same forge: the upstream
layer may be GitHub or Gitea, while mirror and fork are always the harness's own Gitea. Second, an
external pull request's number is host-local: the *same* PR has one number on the upstream host and
a different one on the Gitea mirror/fork pair, and the sandbox has no PR at all.

## Decision

1. **`seamus.forge` is forge-neutral.** `Forge` (ABC) exposes `get_pull_request`,
   `create_pull_request`, `get_description`, `list_comments`, `create_comment` and, as
   default-raising operations gated by `ForgeCapabilities`, `list_threads`, `create_thread` and
   `reply_to_thread`. `ForgeCapabilities` is frozen data, not runtime probing, so callers can decide
   *before* calling whether a forge can express a thread. `GitHubForge` and `GiteaForge` are the two
   implementations; `find_pull_request` is a non-abstract convenience that returns `None` instead of
   raising when no PR matches a head branch.

2. **Host-based forge resolution with an explicit override.** `resolve_forge_for_url()` maps
   `github.com` to GitHub and any Gitea host configured in `PersistenceSettings` to Gitea; an
   explicit `kind=` always wins. `get_forge()` caches nothing, while
   `ExternalPullRequestManager._cached_forge` memoizes by `(url, token)` because `GitHubForge` owns a
   pooled `httpx` client and rebuilding it per operation would churn sockets on every sync.

3. **Four persistent layers, each owning its own pull request.** `PullRequestLayer` is
   `upstream | mirror | fork | clone`, `LAYER_ORDER` fixes their left-to-right order, and
   `PULL_REQUEST_EDGES` fixes `upstream_mirror`, `mirror_fork`, `fork_clone`. Mirror and fork are
   **distinct repositories** on the same Gitea instance, so each holds its own pull request with its
   own index; a number from one repository is meaningless in the other, and elements are
   layer-scoped rather than shared as twins. Every PR is scoped the same way: the session's feature
   branch into the configured base branch, inside that layer's own repository. The **clone** layer
   is virtual: it has elements but can never own a remote PR.

4. **Elements are the unit of divergence, not comments.** A `PullRequestElement` has a stable
   `lineage_id` (the identity used to recognize the same element on another layer), an optional
   forge `external_id`, a `kind` (`description | comment | thread | thread_message`), a `body`, and
   `updated_at`. Persisting `external_id` per layer is what lets a pushed element be recognized later
   instead of duplicated, and `parent_lineage_id` keeps thread replies attached across layers.
   Deleted elements are tombstoned rather than dropped.

5. **Counter semantics are deliberately write-ahead.** `compute_edge_counts(left, right)` returns
   `ahead` = elements only present on the right, `behind` = elements only present on the left *plus*
   every element whose `body` or `updated_at` differs. The asymmetry is intentional: the agent only
   ever writes new content on the rightmost layer, so right-side edits are not a workflow the
   counters need to express. Tombstones are excluded from both directions.

6. **Persistence is layered, not a copy of Gitea's model.** `external_pull_requests` holds one row
   per `(session, repo)` with a partial unique index enforcing a single *open* PR, plus per-layer
   `numbers`, `urls`, `head_refs` and state; `external_pr_elements` holds the flattened conversation
   keyed by `pr_id`. Both are created by `metadata.create_all`, so no additive migration entry is
   required.

7. **Sync is synchronous and per-layer failure-tolerant.** `sync()` walks the layers it knows a
   number for, flattens the remote conversation, merges by `lineage_id`, and records an error *per
   layer* in `PullRequestSyncResult.errors` instead of aborting: one unreachable forge must not make
   the GIT card unusable. Upstream discovery (`_promote_upstream`) is best effort and returns a
   warning when the working copy has no `.git`, recording that there is nothing to prove the head
   branch exists yet.

8. **Per-edge push/pull syncs one repository's PR with its neighbor's.** `sync_edge(session,
   repo_cfg, edge, direction)` copies writable elements (`comment`, `thread`, `thread_message`) from
   the source layer's pull request into the target layer's pull request, then moves the branch
   through the existing `ExternalRepositoryManager.sync_matrix_edge` mapping (`fork_clone →
   fork_sandbox`). Threads are written before their replies so parents always exist first. A number
   recorded for the wrong repository, or a deleted PR, is dropped and re-adopted by discovery
   instead of failing the layer forever.

9. **`api_token` credentials are dual-use.** `ApiTokenCredential` gained an optional
   `username: CredentialLeaf`. `resolve_git_credential_sync()` now accepts it and yields
   `{"type": "api_token", "username": <literal or "x-access-token">, "token": …}`, which
   `_run_git_with_credential` sends as HTTP Basic auth (`username:token`). One credential therefore
   authenticates both the forge REST API and Git-over-HTTPS against GitHub, instead of forcing the
   user to store a `login_password` duplicate. A blank username is rejected at validation time so the
   fallback stays meaningful.

10. **The prompt sees a snapshot, refreshed per turn and after mutations.** `SystemPromptDocument`
    gained `pull_requests`, rendered as a compact `<pull_requests>` section between `<plan>` and
    `<dynamic_context>`; each entry collapses bodies to one line and caps them (`_PULL_REQUEST_BODY_CAP`)
    so LMXML stays small. `SessionRunner` rebuilds the snapshot at the start of every turn and after
    each successful PR tool call, and clears it in the `finally` so a stale view cannot outlive the
    run. Empty snapshots omit the section entirely.

11. **Agent tools are registered for chat and every plan phase.** `pr_comment`,
    `pr_reply_thread`, `pr_start_thread` and `pr_list_elements` are added to `ALL_HARNESS_TOOLS`, and
    to `CHAT_MODE` plus all three Plan phases. They are *not* injected globally in
    `resolve_available_harness_tools`, because that broke the `artifacts_implementation=NONE`
    set-equality contract. Handlers gate on `ForgeCapabilities` and return actionable text (no PR, no
    credential) instead of raising.

12. **REST mirrors the matrix-sync route shape.** `git-details` gains `pull_request` (built with the
    existing `asyncio.to_thread` batch, degrading to `available=false` plus an error string so the
    panel always renders), and three routes — create, sync, and per-edge sync — resolve the
    session/repo like `matrix/sync`, map `ValueError` to 400 and forge/git failures to 502.

## Consequences

- The Pull Requests card lets a user create the cross-fork PR, refresh every layer's conversation,
  and push/pull elements along one edge, with branch movement reusing the existing matrix machinery.
- The agent can read reviewer feedback through `pr_list_elements` and answer it in-place; replies
  reach the real PR only when the user pushes the clone edge.
- Counters are directional in a way that does not model right-side edits; that is accepted because
  the agent is write-ahead only.
- Opening one PR per layer means the same change is represented by several PRs, one per repository;
  keeping them converged is explicit user work (the per-edge push/pull controls), not an invariant.
- The upstream layer is usually *discovered*, not created: a contributor normally opens that PR by
  hand, so creation adopts an existing matching PR and only fails when none exists.
- Scope deliberately left out and recorded in [backlog.md](../knowledge/backlog.md): labels and
  assignees, pushing an upstream element *toward* the mirror (cross-fork PR creation on the origin
  forge), a configurable default base branch, exposing the harness's own Sync PR in the same prompt
  section, and forge-write retries.
