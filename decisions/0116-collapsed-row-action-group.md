# 0116: Collapsed Row Action Group in the Navigation Tree


## Context


Every agent, session, and thread row in the sidebar rendered its gray action buttons
(`.icon-action-btn`) inline. Agent rows carry edit, archive, optional delete, and config; session rows
add move and delete; thread rows carry edit only. When a session row had all five actions and a row
also carried an attempts badge and status pill, the action buttons ate the horizontal space that the
node label needed, especially in narrow sidebars. The tree still had to keep those actions reachable
because they are the only place to rename an inline label or open a config modal.


## Decision


1. **All gray row actions collapse behind one right-aligned trigger.** Agent, session, and thread
   rows wrap their gray `.icon-action-btn` actions in `RowActionGroup`
   (`ui/src/components/RowActionGroup.tsx`). The trigger sits at the right end of the group and uses
   **Option D — sliders** (`Sliders` from `lucide-react`), `title`/`aria-label` `"Row actions"`, and
   `aria-expanded` reflecting the open state. The trigger stays visible without hovering the row and
   is the rightmost icon in every tree node: status pills, attempt badges, the agent row's
   `+ New Session` button, and the thread `Open`/`Closed` pill all sit to its left, so unfolding
   pushes them leftward.

2. **Unfold is inline and pushes sibling content left.** `.row-action-group-items` starts at
   `max-width: 0; opacity: 0; pointer-events: none` and opens to `max-width: 12rem` (thread rows use
   the compact variant capped at `2rem`). The label (`flex: 1; min-width: 0`) consumes free space
   before the encoded controls push anything, and the row reflows instead of using an overlay. The
   transition is `max-width`/`opacity` (~170ms ease-out) and is disabled under
   `prefers-reduced-motion: reduce`.

3. **Buttons stay mounted.** Collapsing is visual and ARIA-driven (`.row-action-group-items` gets
   `aria-hidden` and `inert` while closed) rather than conditional unmounting. Existing callers and
   tests query and click the buttons by title directly without a hover/layout pass, and jsdom does
   not apply CSS layout.

4. **Hover, focus, keyboard, and touch.** Hovering the group (trigger, unfolded icons, or pinned
   tick — they share one wrapper) opens it immediately; leaving schedules a short ~100ms close timer
   that re-entering cancels. Focus inside the group opens it, `Escape` closes it and returns focus to
   the trigger, and `blur` outside closes it. Tapping the trigger toggles open/closed. A synthesized
   hover immediately before a touch click is treated as part of the opening click rather than closing
   the group.

5. **Any gray action click collapses immediately.** A capture-phase click handler on the items
   container closes the group even for actions that only open a modal (config, archive/delete
   confirmation, move). While the pointer remains inside the group, hover suppression prevents the
   group from reopening until the pointer leaves and re-enters.

6. **The edit accept tick stays pinned outside the collapsed items.** While a row is in inline
   edit mode, the tick (`Check`, `title="Accept Name"`) renders in `.row-action-group-pinned`
   immediately left of the trigger and remains visible whether the group is collapsed or open.
   Remaining gray actions stay behind the trigger; Enter/Escape/tick behavior is unchanged.

7. **`+ New Session` is excluded from the group.** The agent row's `+` button (`New Session`) stays
   outside `RowActionGroup`, to the left of the group/trigger when `!readOnly`. The header
   `New Agent` button is untouched. Archived/read-only behavior is preserved: mutating actions are
   absent, and the non-mutating config action remains in the group where it was already available.

8. **Thread rows use the same component in compact form.** The thread `Edit Thread Name` action is
   wrapped in `RowActionGroup` (`compact`), with its tick pinned while editing; the attempts badge
   and `Open`/`Closed` status pill stay outside the group and to its left.


## Trigger icon alternatives (A–E)

The trigger icon is a single component choice in `RowActionGroup.tsx` (import and `<Sliders />`
in the trigger button). To replace **D (sliders)** with another option, swap the `lucide-react`
import and the JSX icon inside `.row-action-group-trigger`; no layout or state changes are needed.
The button keeps the same `title`/`aria-label`/`aria-expanded` contract in all variants.

| Option | Icon | Lucide import |
| --- | --- | --- |
| A | Horizontal ellipsis | `Ellipsis` (legacy `MoreHorizontal`) or inline SVG |
| B | Double chevron left | `ChevronsLeft` |
| C | Single chevron left | `ChevronLeft` |
| D | Sliders (current) | `Sliders` (or `SlidersHorizontal`) |
| E | Vertical ellipsis | `EllipsisVertical` (legacy `MoreVertical`) or inline SVG |

Trigger size follows the row icon scale (`.size-3.5` for agent/session rows, matching the existing
action buttons in the component). The compact thread variant can use `.size-3` if desired; the
button's accessible name remains `"Row actions"`.


## Consequences


- Rows stay compact until the operator hovers, focuses, or taps the trigger, and the unfolded group
  reflows rather than covering labels or status pills.
- Every gray action continues to exist in the DOM at all times, preserving direct-title interactions
  in existing tests and in the archived read-only view.
- Keyboard users reach the trigger directly; hidden action buttons are `inert` while collapsed, and
  `Escape` returns focus to the trigger.
- The decision deliberately keeps `+ New Session` outside the group because it is a primary
  content-creating action, not a secondary gray row action.
- Tests in `ui/tests/sidebar.test.mjs` cover collapsed defaults, hover open/close, immediate collapse
  on action click (including modal actions), the pinned edit tick, trigger toggle/Escape, session and
  thread groups, and read-only rows; existing rename/move/drag tests pass unchanged.


## Cross-References


- [0004-inline-tree-editing-session-status.md](./0004-inline-tree-editing-session-status.md)
- [0115-session-movability-and-manual-ordering.md](./0115-session-movability-and-manual-ordering.md)
- [abstractions.md](../knowledge/abstractions.md)
- [requirements.md](../knowledge/requirements.md)
- [invariants.md](../knowledge/invariants.md)
- [backlog.md](../knowledge/backlog.md)
