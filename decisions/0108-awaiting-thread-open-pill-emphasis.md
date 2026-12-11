# 0108: Awaiting-Interaction Emphasis on the Navigation Tree Thread Pill

## Context

Every thread node in the navigation tree renders a green `OPEN` pill (`.badge-status.badge-open`) or a
grey `CLOSED` pill, next to the operational status icon introduced for session nodes
([0004](./0004-inline-tree-editing-session-status.md), [REQ-011](../knowledge/requirements.md#req-011-inline-tree-node-renaming-and-session-node-status-visibility)).
In a long tree the pill is the only per-thread state cue, and `AWAITING_USER` ("needs my input") looked
identical to `AWAITING_LLM` / `EXECUTING_TOOL` ("still spinning").

## Decision

1. **A derived modifier class, applied at render time.** `Sidebar.tsx` computes
   `isAwaitingUser = thread.is_open && thread.status === "AWAITING_USER"` in the thread row and appends
   `.badge-open-awaiting` to the pill class only in that case. The closed pill and `.badge-open` itself
   are untouched, so the established green OPEN pill ("known and trusted") keeps its exact colors.

2. **Weight-only emphasis.** `.badge-open-awaiting { font-weight: 700; }` changes nothing but the label
   weight — no color, background, or padding overrides. `.badge-status` sets no weight, so non-awaiting
   open and closed pills keep the default.

3. **Strictly `AWAITING_USER`.** `ERROR` threads deliberately keep the normal open pill; they are
   already surfaced by the session status icon and the inline `RUN_ERROR` diagnostics. `activeStatus`
   (the session-level override for the status icon only) never influences the pill — the pill reads the
   thread's stored `status`.

4. **Best-effort freshness, no new plumbing.** Thread statuses refresh on turn settle and by a 4 s poll
   only while the *selected* thread is busy. The pill therefore has the same staleness characteristics
   as the existing per-session status icon, which is accepted: a stale emphasis is cosmetic and cannot
   mislead about execution.

## Consequences

- "Needs my input" threads are visually separable from running threads at a glance, with no color
  semantics disturbed.
- Emphasis lags reality until the next tree refresh for non-selected threads; no backend or stream
  change is introduced.
- Pure presentation: no prop, API, or event-contract changes. Covered by additive
  `ui/tests/sidebar.test.mjs` cases.
