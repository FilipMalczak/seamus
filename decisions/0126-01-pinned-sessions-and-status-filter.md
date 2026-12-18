# 0126-01: Pinned Sessions Sidebar View and Status Filter


## Context


Operators repeatedly shuttle between a handful of sessions across many agents; the navigation tree lists sessions per agent and the Active/Archived toggle ([0114](0114-archived-agents-and-sessions-browser.md)) only splits by lifecycle, so frequently used sessions still sink below newer ones. A **Pinned** mode gives a flat, cross-agent roster of the sessions the operator cares about, without changing any persisted ordering ([REQ-081](../knowledge/requirements.md#req-081-pinned-sessions-and-status-filter)).


Separately, [0117](0117-session-status-grouping.md) groups sessions by status but offers no way to *hide* groups: an operator uninterested in `WORKING` noise must collapse each agent's group individually. A status-filter dropdown composes over every tree view instead.


## Decision


1. **`pinned` is a server-persisted session flag.** `Session.pinned: bool = False` on the domain entity, `pinned BOOLEAN NOT NULL DEFAULT FALSE` on `sessions`, an idempotent additive migration for legacy databases, and both `upsert_session` write paths carry `pinned` in the insert values *and* the conflict set — mirroring `paused` exactly, because any upsert site that forgets the field would silently reset the flag.
2. **Pin updates reuse the pause-route shape.** `POST /agent/{a}/session/{s}/pin` with body `{pinned: bool}` calls `HarnessStore.set_session_pinned_async`, which resolves the agent/session through the store and persists via `update_session_pinned`. Archived sessions are not held by the store, so resolving one raises `EntityNotFoundError` → **404** — no special guard is needed (D2). `SessionDetail`, `SessionSummary`, and `TreeSessionResponse` all echo `pinned`.
3. **Archive does not clear `pinned` (D1).** `archive_session_sql` sets `archived` and leaves `pinned` untouched, and the pinned view only ever sources from the *active* tree (`GET /tree`), filtering client-side. The combination means "archived ⇒ never shown as pinned" holds by construction while a future unarchive would recover the operator's pin.
4. **The Pinned view is a flat roster (D3).** In `mode === "pinned"` the Sidebar skips the agent-group loop and renders `pinnedRows` — agents in persisted order, sessions in `(position, created_at)` order, filtered to `session.pinned` — as one flat list. Each row carries a small `tree-session-agent-chip` with the owning agent's name so cross-agent rows stay attributable. Session rows are produced by the same `renderSessionRow(agent, session, opts)` closure used by the hierarchical tree, so Active/Archived behavior is byte-identical to before the extraction.
5. **Drag, cross-agent moves, and mutation affordances are disabled in pinned mode (D4).** Pinned mode is a reading/selection surface: `draggable` is off, drag handlers bail early, and **Move to agent…** is hidden. The pin toggle itself renders in Active and Pinned modes (it is a mutation, so Archived/read-only hides it) as a normal item in the session `RowActionGroup` `actions` fragment — deliberately *not* the group's existing `pinned` prop, which means the inline-edit accept tick.
6. **Expansion state reuses the active-mode keys in pinned mode (D5).** The pinned roster has no agent/session wrappers of its own, so reusing the Active keys keeps behavior simple and predictable; status-group collapse inside the pinned roster is scoped through `statusGroupExpansionId("__pinned__", group)` so it cannot collide with any real agent id.
7. **The status filter is a local, unpersisted `Set<StatusGroup>`.** The header dropdown (`role="menu"` / `role="menuitemcheckbox"`, outside-click and Escape to close) toggles membership of `IDLE`/`WORKING`/`FINISHED`/`ERROR`. Filtering is applied to the session list *before* grouping, in both the per-agent path and the flat pinned path, so it composes over every view: all three modes, grouped and ungrouped, and — in the Pinned tab — on top of the pin filter. Grouping computes groups from the already-filtered list, so hidden groups simply produce no rows. Like **Group by status**, the filter resets on remount; `sessionStatusGroup` maps every session into exactly one of the four groups, so no extra bucket is needed.
8. **URL sync is `?pinned=1`, mutually exclusive with `archive=1`.** `App.tsx` replaced the `archiveMode` boolean with `sidebarMode: "active" | "archived" | "pinned"`; `archiveMode` remains a derived `sidebarMode === "archived"` so every downstream "live vs archived" surface (terminal, GIT details, read-only chat) keeps its exact meaning — pinned mode behaves as live.


## Consequences


- Pin state survives reloads and restarts (SQL column) and is visible on `/tree`, the session detail response, and (echoed, UI-ignored) `/archive/tree`.
- Archive preserves the flag while archived sessions can never appear pinned, because the pinned roster reads only the active tree.
- Sidebar header now hosts three controls (mode tabs, Group by status, Status filter); the segmented control fits three tabs at its existing `inline-flex` sizing.
- One new route and one new store mutation method, mirroring pause; no runner/busy-state involvement (pinning never changes execution).


## No Steerable Example (D6)


No `examples/steerable/` scenario is prepared for this feature: pinning is pure UI + persistence CRUD with no runner, LLM, or checkpoint interaction. Manual verification recipe:


1. Toggle `[Pinned | Active | Archived]`; pinned starts empty ("No pinned sessions yet.").
2. In **Active**, open a session row's actions and click **Pin session** → switch to **Pinned**: the row appears as a flat entry with an agent chip; header badge shows `1`.
3. Click the pin again (now amber/filled) → row leaves the roster.
4. Enable **Group by status** in Pinned → `IDLE/WORKING/FINISHED/ERROR` headings at top level; collapse one (scope `__pinned__`), switch away and back — state persists.
5. In **Archived**, verify no pin button exists and no drag/move affordances work in Pinned.
6. Reload the page with `?pinned=1` → Pinned tab restored; pin flag intact after restart.
7. Pin a session, then archive it → it leaves Pinned; SQL still has `pinned=1` (future unarchive recovery).
8. Open **Status**, uncheck `WORKING` → working sessions vanish (grouping on and off); re-check restores. In the Pinned tab uncheck a group → pinned sessions of that status hide *on top of* the pin filter; reload → filter resets (unpersisted).


## Deferred Scope


- **No global pin ordering / drag-and-drop reordering inside the Pinned roster** (D4): rows follow agent order then manual session order. A dedicated pin-order column would touch the persisted ordering machinery for little gain; revisit only if operators ask to rank pins themselves.
- **No "pinned" indicator chip in the Active tree** — the pin button's filled state is the indicator.


## Traceability


- [REQ-081: Pinned Sessions and Status Filter](../knowledge/requirements.md#req-081-pinned-sessions-and-status-filter)
- [INV-095: Pinned Visibility, Resolution, and Filter-Only Semantics](../knowledge/invariants.md#inv-095-pinned-visibility-resolution-and-filter-only-semantics)
- [0117: Opt-In Session Status Grouping](0117-session-status-grouping.md)
- [0120: Collapsible Session Status Groups](0120-collapsible-status-groups.md)
- [0114: Archived Agents and Sessions Browser](0114-archived-agents-and-sessions-browser.md)
- [Session Status Group](../knowledge/vocabulary.md#session-status-group)
- [Pinned Session](../knowledge/vocabulary.md#pinned-session)