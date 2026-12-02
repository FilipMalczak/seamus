# 0081: GIT Details Tab Reorganization

## Context

Following [0080-git-details-tab.md](./0080-git-details-tab.md), the initial `GIT details` tab (`ui/src/components/GitDetailsView.tsx`) exposed remote cards, quick sync pills, and sandbox/Gitea branch lists, but had several ergonomic issues:

1. The single header branch pill (`initial → current`) was hard to scan at a glance.
2. The remote cards were ordered `Original Upstream` → `Gitea Session Fork` → `Gitea Mirror`, mixing the topology direction instead of progressing monotonically from world-most (`Original Upstream`) to agent-most (`Gitea Session Fork`).
3. The right-hand branches card was labeled `Gitea Branches` rather than `Session Fork Branches`, and carried per-branch `Pull` buttons that represented pulling into the sandbox (which will be superseded by a unified push/pull matrix).
4. Per-repository cards and the upcoming repo/branch matrix needed explicit collapse/expand controls to keep multi-repository sessions manageable.

## Decision

1. **Dual Header Branch Pills**:
   - Replace the single combined branch badge in `.git-repo-card-header` with a pair of distinct pills: `initial` (blue/sky) and `current` (green), matching the `initial` / `current` badges in the Sandbox Branches list, each with explanatory `title` tooltips and `aria-label` attributes.

2. **Topology-Ordered Remote Cards**:
   - Order the `.git-remotes-grid` cards left-to-right from world-most to agent-most: `Original Upstream` → `Gitea Mirror` → `Gitea Session Fork`.

3. **Session Fork Branches & Removal of Per-Branch Pull Buttons**:
   - Rename `Gitea Branches` to `Session Fork Branches`.
   - Remove per-branch `Pull` buttons from `Session Fork Branches` in preparation for the unified repo/branch matrix push/pull controls, while keeping the quick-action sync row (`.git-sync-controls`) intact for now.

4. **Collapsible Repo Card & Branch Synchronization Matrix**:
   - Make each `.git-repo-card` collapsible from its header.
   - Implement the collapsible **Repo / Branch Matrix** (`ui/src/components/BranchSyncMatrix.tsx`) below `.git-branches-grid`, modeling the chain `Upstream ↔ Mirror ↔ Fork ↔ Sandbox`:
     - **Mirror provisioning**: Provision `mirrors/{mirror_name}` as a standard writable Gitea repository (`mirror=False`) rather than a read-only Gitea pull mirror, so Seamus can push from both Upstream and Fork.
     - **Row ordering**: `initial` branch → `current` branch → remaining non-internal Sandbox and Session Fork branches → Fork-internal (`seamus/*`) branches at the bottom behind a `Show internal` / `Hide internal` toggle.
     - **Cell layout & direction**: West `Push ↖` (Right → Left), Center (`ahead` / reserved / `behind` relative to the right-hand repo), East `↘ Pull` (Left → Right), backed by `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/repositories/{repo_id}/matrix/sync`.
     - **Internal branch policy**: Fork-internal (`seamus/*`) branches represent agent state and are never automatically pushed to Mirror/Upstream or checked out in Sandbox (`Fork ↔ Sandbox` is crossed out in the matrix), but human operators can manually push/pull them across `Fork ↔ Mirror ↔ Upstream` via the matrix.

## Consequences

- Operators can immediately distinguish the initial mounted branch from the current sandbox branch and read the remote topology left-to-right from upstream to agent.
- The layout is prepared for the upcoming repo/branch matrix UI without cluttering the existing branch comparison lists.

