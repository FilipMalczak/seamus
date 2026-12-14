# 0116: Opt-In Session Status Grouping

## Context

The navigation tree can contain many sessions with different lifecycle and thread states. The existing flat list preserves each agent's manual session order, but does not make it easy to identify sessions that need input, are running, have finished, or are in an error state. Grouping should help scan the tree without changing the default layout or conflating lifecycle status, thread status, and paused state.

## Decision

1. **Grouping is an opt-in UI presentation mode.** A local Sidebar toggle defaults off; it does not change persisted session state, API behavior, or the existing flat ordering.
2. **Groups represent the action/status scan categories `IDLE`, `WORKING`, `FINISHED`, and `ERROR`, in that order.** Only groups with sessions are rendered. `KILLED` and `FAILED` session lifecycle statuses take precedence and map to `FINISHED`. For other sessions, `AWAITING_USER` maps to `IDLE`, `AWAITING_LLM` or `EXECUTING_TOOL` maps to `WORKING`, and `ERROR` maps to `ERROR`. The selected session uses its current effective `activeStatus` override; other sessions use their open-thread status and existing `AWAITING_USER` fallback.
3. **Paused state is not a separate group.** A paused session remains in the group implied by its effective thread status; its existing paused badge and styling remain unchanged.
4. **Manual order is retained within each group.** Grouped sessions are partitioned from the existing `(position, created_at)` sorted sequence, without changing the underlying ordering.
5. **Same-agent sibling reorder is suppressed while grouped.** Reordering by row position would not describe a coherent change across status partitions. Cross-agent moves remain supported, and flat-mode drag behavior is unchanged.

## Consequences

- The grouping control's state resets when the Sidebar is remounted and is not synchronized across browser sessions.
- Grouping is independent of agent/session expansion state.
- Session lifecycle badges and drag-to-agent behavior are unchanged.

## Traceability

- [REQ-077: Opt-In Session Status Grouping in the Navigation Tree](../knowledge/requirements.md#req-077-opt-in-session-status-grouping-in-the-navigation-tree)
- [Session Status Group](../knowledge/vocabulary.md#session-status-group)
