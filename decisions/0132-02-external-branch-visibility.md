# 0132-02: External Branch Visibility in GIT Details

## Context

The GIT Details branch lists exposed non-internal branches by default, while the Repo / Branch Matrix showed all non-internal branches by default. This made branches outside the mounted repository's initial and current branches difficult to distinguish from the primary working context, and branch visibility behavior differed between surfaces. Existing internal branches continue to represent Seamus state and need a separate operator-controlled visibility choice.

## Decision

Both Session Fork Branches and Repo / Branch Matrix keep the initial/configured and current branches visible by default. A separate **Show external** control reveals branches other than those two core branches. The existing **Show internal** control remains separately controllable and reveals internal (`seamus/*`) branches. Visibility is the union of these categories, so an internal branch that is not initial or current can appear when either Show external or Show internal is enabled.

Preserve the established matrix order of initial, current, remaining non-internal, then internal branches from [0081-git-details-tab-reorg.md](./0081-git-details-tab-reorg.md).

## Consequences

Operators can focus both branch surfaces on the initial/current working context, then independently include other external branches and Seamus internal branches. The controls do not change backend or API contracts.
