# 0120: Collapsible Session Status Groups

## Context

[0117](0117-session-status-grouping.md) introduced opt-in status grouping: when the local **Group by status** toggle is on, sessions of an agent are partitioned under non-empty `IDLE`, `WORKING`, `FINISHED` and `ERROR` headings ([REQ-077](../knowledge/requirements.md#req-077-opt-in-session-status-grouping-in-the-navigation-tree)). Those headings were inert text. An agent with a large session list therefore still had to render every session row even when the operator only cared about one status, and the only way to shorten the tree was to collapse each session individually.

Agent and session collapse already persist through [0107](0107-composer-drafts-and-tree-expansion-persistence.md): `ui/src/utils/treeExpansion.ts` stores a `Record<string, boolean>` per entity id in `localStorage`, ids absent from the map render expanded, corrupt or blocked storage degrades silently, and writes only happen in `useEffect` ([INV-085](../knowledge/invariants.md#inv-085-draft-space-scoping-single-write-path-clearing--idempotent-expansion-persistence)). Group collapse is the same kind of browser-local presentation state and should behave identically.

## Decision

1. **Status headings are collapse toggles.** In grouped mode each heading renders a chevron button (`tree-group-expand-btn`) with `aria-expanded` and a `Collapse <GROUP> group` / `Expand <GROUP> group` title. The heading keeps `role="heading"` / `aria-level={3}` and its `textContent` stays the bare group label, so the label remains a first-class heading while the control is separately addressable. The button deliberately does **not** reuse the `tree-expand-btn` class: agent and session toggles are resolved by that class inside `.tree-session-group`, and a heading toggle sharing it would be ambiguous.
2. **Collapse state reuses the existing expansion mechanism.** The new map lives under its own `TREE_EXPANDED_STATUS_GROUPS_KEY` (`seamus.tree.expandedStatusGroups`) and goes through the unchanged `readExpansionMap` / `writeExpansionMap` / `toggleExpansion` helpers. A dedicated key — rather than namespaced entries inside the agent or session maps — keeps the per-id semantics, absent-means-expanded default, corrupt-value handling, and any future pruning trivially correct, and keeps group state from being mistaken for an entity id.
3. **Group identity is agent-scoped.** The same four groups repeat under every agent, so the persisted id is `${agentId}:${group}`, produced by `statusGroupExpansionId(agentId, group)`. Collapsing `IDLE` under one agent never affects another agent's `IDLE` group.
4. **Mode scoping matches the existing maps.** The archived tree uses `${TREE_EXPANDED_STATUS_GROUPS_KEY}.archived`, so Active and Archived never share group collapse state, mirroring agent and session expansion.
5. **Grouping itself stays unpersisted.** The **Group by status** toggle still resets on remount ([0117](0117-session-status-grouping.md) consequence unchanged); only collapse state persists. No cross-tab `storage` listener is added, matching the other expansion maps.
6. **Collapse is presentation-only.** A collapsed group renders a heading-only wrapper and omits its session rows; it does not change classification, group order, manual session order, drag-and-drop eligibility, selection, session-level collapse, or read-only behaviour. Archived/read-only trees can collapse groups because expansion is local UI state, as with agent and session collapse.
7. **The flat tree is untouched.** With grouping off, no heading or toggle is rendered and the new key has no effect.

## Consequences

- Collapsing a status group stays collapsed across reloads and browser restarts, independently per agent and per Active/Archived mode; new agents' groups start expanded.
- Three expansion maps now grow monotonically instead of two; the existing unpruned-expansion backlog entry covers all of them.
- The session rendering path keeps its flat `sessionsToRender` partition: the first session of a collapsed group returns the heading-only wrapper and its siblings return `null`, so the `previousGroup` heading rule did not need restructuring.

## Deferred Scope

- **No collapse-all / expand-all shortcut.** The per-heading toggle is enough for the current tree sizes; a bulk control would need its own affordance in the sidebar header.
- **No transient "N sessions" count on a collapsed heading.** Showing it would change the heading's text and the assertions that treat headings as bare labels.

## Traceability

- [REQ-077: Opt-In Session Status Grouping in the Navigation Tree](../knowledge/requirements.md#req-077-opt-in-session-status-grouping-in-the-navigation-tree)
- [INV-085: Draft Space Scoping, Single-Write-Path Clearing & Idempotent Expansion Persistence](../knowledge/invariants.md#inv-085-draft-space-scoping-single-write-path-clearing--idempotent-expansion-persistence)
- [0117: Opt-In Session Status Grouping](0117-session-status-grouping.md)
- [0107: Per-Entity Composer Drafts & Persisted Navigation-Tree Expansion](0107-composer-drafts-and-tree-expansion-persistence.md)
- [Session Status Group](../knowledge/vocabulary.md#session-status-group)
