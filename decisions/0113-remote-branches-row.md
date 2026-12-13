# 0113: Remote Branches Row with Chained Push/Pull Matrix

## Context

The **GIT details** tab renders one cell per *adjacent* repository edge in its repo/branch matrix:
`upstream_mirror`, `mirror_fork`, and `fork_sandbox`. Moving a branch from the sandbox all the way
to the upstream (or pulling it back) therefore takes three separate clicks in a specific order, and
the required order was documented only in the matrix footer hint. The matrix also mixes per-edge
detail with the per-branch overview, so the multi-hop action had no dedicated home.

The four repository layers are `upstream` (world-most) → `mirror` → `fork` → `sandbox`
(agent-most). Pulling always moves world-ward → agent-ward along that axis; pushing is the reverse.

## Decision

Add a **Remote branches** section between the branch-list cards and the existing repo/branch
matrix. It has its own branch picker, a per-edge divergence summary row, and a four-column matrix in
which only the strictly world-ward triangle is actionable.

1. **One composite backend endpoint.** `POST .../repositories/{repo_id}/matrix/sync-chain` accepts
   `{branch, direction, from, to}` and runs every hop in a single request. The UI therefore has one
   busy state per cell, and the hop ordering lives in exactly one tested place
   (`ExternalRepositoryManager.sync_matrix_chain`).
2. **Reuse `sync_matrix_edge` per hop.** Each hop calls the existing single-edge method with
   `force=False`. `get_repo_lock` is a per-path `RLock`, so repeated acquisition under the same call
   is safe and needs no extra locking.
3. **Layer indexing.** `MATRIX_LAYERS = (upstream, mirror, fork, sandbox)`; hop `i` is the edge
   between layer `i` and layer `i + 1`, i.e. `MATRIX_HOP_EDGES = (upstream_mirror, mirror_fork,
   fork_sandbox)`. A chain is allowed only when `to_index < from_index`. Pull executes hops in
   ascending index order (`upstream_mirror` → `mirror_fork` → `fork_sandbox`); push executes the same
   hops in descending order.
4. **No force, ever.** Chains never pass `force=True`, so divergence surfaces as the hop's own
   `RuntimeError` and becomes HTTP 502. Deliberately deferred: see
   [backlog.md](../knowledge/backlog.md) "Divergence and Conflict Strategies for Chain Sync".
5. **Forward-only partial failure.** Hops already applied stay applied. The chain stops at the first
   failing hop and raises `RuntimeError` naming the hop index, the edge, and how many hops completed,
   preserving the original exception via `raise ... from exc`.
6. **Structural validation only on the backend (400).** Unknown layer name, `from == to`, a
   non-world-ward direction, an unsupported direction, and an internal `seamus/*` branch are rejected
   before any hop runs. Availability (`can_push`/`can_pull`) is *not* re-checked on the backend: the
   UI gates the buttons from `branch_matrix`, and a stale click simply fails on the hop and returns
   502 with the hop diagnostic.
7. **Internal branches are out of scope.** `seamus/*` branches never appear in this section and the
   endpoint rejects them, because chain sync is a user-facing operation on user branches.
8. **Additive UI.** `RemoteBranchesMatrix` and its `git-chain-*` classes are new; `BranchSyncMatrix`
   and `.git-matrix-*` are untouched so the existing per-edge matrix (and its tests) keep working.
9. **No schema change.** `GitDetailsMatrixRow.{upstream_mirror,mirror_fork,fork_sandbox}` already
   carries every `ahead`/`behind`/`can_push`/`can_pull` value the summary row and cell enablement
   need.
10. **Summary-row column mapping is cosmetic.** Column `upstream` shows the `upstream_mirror` edge,
    `mirror` shows `mirror_fork`, `fork` shows `fork_sandbox`, and `sandbox` shows `—`. The
    one-column offset is accepted: each cell's tooltip names the two layers it compares.

## Rejected Alternatives

- **Client-side hop loop.** Three sequential requests need three busy states, cannot report a partial
  result atomically, and would duplicate the ordering rules in TypeScript where the backend already
  owns direction semantics.
- **Reusing `BranchSyncMatrix`.** Its cells are documented as single adjacent edges, its columns are
  paired per edge, and its internal-branch toggle has no meaning for chains. Extending it would have
  broken its established contracts and tests.
- **Re-checking availability on the backend.** The `branch_matrix` snapshot is computed per
  `git-details` load and is already stale by the time a click arrives; a second opinion on the server
  would only add a second failure mode. Hop failures already carry enough context.
- **Rolling back completed hops on failure.** Rolling back would need a second, equally fallible
  write path per hop and would hide which legs succeeded. Forward-only progress is easier to reason
  about and matches how the operator would repair it manually.

## Correction: Availability Is First-Hop, Not All-Hop

The first implementation enabled a cell only when *every* hop reported
`can_push`/`can_pull`. That made the matrix useless for its primary purpose: a branch created in
the sandbox reports `mirror_fork.can_push = false` and `upstream_mirror.can_push = false`, because
`_build_matrix_edge` derives each edge's flags from that hop's own source (`can_push` needs the
branch on the edge's agent-ward side, `can_pull` on its world-ward side) — yet hop 1 creates the
branch on the fork and hop 2 on the mirror. Sandbox → upstream push was therefore always disabled,
as was pulling a branch that exists only upstream.

Availability is now taken from the chain's **first** hop only: `fork_sandbox` for a push from the
sandbox, `upstream_mirror` for a pull from upstream, and generally `HOP_EDGES[rowLayer.index - 1]`
for push and `HOP_EDGES[columnLayer.index]` for pull. That is the only hop whose source is the
chain's real source; every later hop is satisfied by the hop before it. One condition cannot be
expressed by the flags at all and is applied separately: a push chain that terminates at `upstream`
requires a configured credential, because upstream push goes to a network remote with the
repository's credentials. A stale availability snapshot still fails safely — the hop raises and the
chain returns 502 with the hop diagnostic.

## Consequences

- Crossing the whole topology is one click per direction, and the ordering is encoded in the UI plus
  one backend method instead of a footer hint.
- A chain can leave the topology half-synced; the error message states exactly which hops completed.
- The existing per-edge matrix remains the place for force-push and internal-branch operations.
