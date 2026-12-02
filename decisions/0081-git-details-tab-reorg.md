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

4. **Collapsible Repo Card & Repo/Branch Matrix Placeholder**:
   - Make each `.git-repo-card` collapsible from its header.
   - Add a collapsible `Repo / Branch Matrix` placeholder section below `.git-branches-grid` for the upcoming cross-repo push/pull matrix.

## Consequences

- Operators can immediately distinguish the initial mounted branch from the current sandbox branch and read the remote topology left-to-right from upstream to agent.
- The layout is prepared for the upcoming repo/branch matrix UI without cluttering the existing branch comparison lists.

