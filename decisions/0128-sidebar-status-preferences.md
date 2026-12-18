# 0128: Persist Sidebar Status Preferences

## Context

The Sidebar's status grouping toggle and status filter are global presentation controls used across Active, Archived, and Pinned modes. Their state previously reset on every Sidebar remount, even though the tree expansion preferences already use best-effort browser storage.

## Decision

1. Persist the grouping toggle and hidden status groups in browser `localStorage` using separate namespaced keys. Grouping defaults off, and no hidden groups means all status groups are visible.
2. The preferences remain global across Sidebar modes and affect presentation only; they do not change server/API state, session ordering, or status classification.
3. Validate stored values and handle malformed or inaccessible storage best-effort. Invalid or unavailable values fall back to the first-use defaults; storage write failures do not prevent UI interaction.
4. Do not add cross-tab synchronization, URL state, or server persistence.

This updates the local-state consequences recorded in [0117](./0117-session-status-grouping.md) and [0126-01](./0126-01-pinned-sessions-and-status-filter.md); those historical decisions remain unchanged.

## Consequences

- Grouping and filter selections survive reloads and Sidebar remounts in the same browser profile.
- Browser storage remains a client-side convenience, not an authoritative application record.

## Traceability

- [REQ-077: Opt-In Session Status Grouping in the Navigation Tree](../knowledge/requirements.md#req-077-opt-in-session-status-grouping-in-the-navigation-tree)
- [REQ-081: Pinned Sessions and Status Filter](../knowledge/requirements.md#req-081-pinned-sessions-and-status-filter)
- [INV-095: Pinned Visibility, Resolution, and Filter-Only Semantics](../knowledge/invariants.md#inv-095-pinned-visibility-resolution-and-filter-only-semantics)
