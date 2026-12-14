# Design Rules

Durable UI rules for the Seamus Web UI (`ui/src/`). Each rule has a stable identifier (`UI-NNN`) so
code, tests, decisions, and backlog entries can cite it.

## Purpose & Authority

This document holds **repeated** interface rules — the ones that apply to every surface and every
future change. It is deliberately narrow about what it is *not*:

- **`./decisions/`** records one-off architectural or project-direction choices (why a feature exists,
  why one design was picked). A decision that *introduces* a rule adds one here and cites it.
- **`./abstractions.md`** records component contracts — props, state, side effects, extension points.
- **`./conventions.md`** records tooling and implementation conventions that are mostly mechanical.

Rules are binding for new and changed UI. A change that cannot follow a rule either adopts the rule
(then this file is unchanged) or needs an explicit decision entry that records the divergence and
supersedes/amends the rule. Non-compliant surfaces that are simply *not yet fixed* belong in
`./backlog.md` — never silently tolerated.

## UI-001 Branch names

A branch name is never rendered as bare text when it identifies a specific branch on a surface. It is
rendered through the shared `BranchName` component (`ui/src/components/BranchName.tsx`,
[abstractions.md](./abstractions.md#web-ui-presentation-subsystem-uisrc)):

1. the lucide `GitBranch` icon, then
2. the name in the monospace token (`.git-branch-name`, or `.git-branch-pill-value` inside a pill), then
3. a copy quick action (`CopyBranchButton`) that writes the exact branch name through `copyText`.

Details that follow from this rule:

- The copy action shows the established 2 s feedback — `Copy` swaps to `Check`, `title`/`aria-label`
  become `Copied!` — and a blocked or rejected clipboard write sets the visible `.failed` state
  (`Copy failed`). See [UI-004](#ui-004-clipboard-actions).
- A copy click never activates the surrounding control: `CopyBranchButton` calls `preventDefault()`
  and `stopPropagation()` before writing, so it can live inside the `Push to Git` popover's `<label>`
  rows or any future clickable row without toggling a checkbox or navigating.
- The pill variant exists for compact headers (`tone="initial" | "current"`): it keeps
  `.git-branch-pill`, `.git-branch-pill-{tone}`, `.git-branch-pill-label`, `.git-branch-pill-value`
  and the explanatory `title`, and adds the copy button inside the pill.
- The rule covers *branch-name tokens*. Branch names that are part of a sentence or a button label
  (``Push 'feature/x' from Sandbox to Fork``, "Current branch is …") stay inline text.
- Every branch-name surface in the `GIT details` tab complies: the repo-card `initial`/`current`
  pills, the `Original Upstream` `Branch:` line, the sandbox and session-fork branch rows, the
  `Repo / Branch Matrix` branch cells, and the `Push to Git` popover's branch list. Reference
  implementation: [0119](../decisions/0119-ui-design-rules-and-branch-name-copy.md).
- Composition sites must not re-create the icon+name+copy trio by hand; extend `BranchName` instead
  (`showIcon`, `showCopy`, `iconClassName` exist for the rare variant that needs it).

## UI-002 Icon-only controls

- An icon-only control is a real `<button type="button">`, never a `div`/`span` with an `onClick`.
- It carries **both** `title` (tooltip) and `aria-label` (accessible name), phrased as an action
  ("Copy branch name: main", "Collapse repository details").
- Icon sizing comes from the shared `git-icon-xs` / `git-icon-sm` / `git-icon-md` scaling used in the
  tab; no ad-hoc pixel font sizes.
- Disabled state uses the `disabled` attribute (plus the matching CSS), not a swallowed handler.
- A control that only appears on hover must still be reachable by keyboard focus.

## UI-003 Styling

- The UI ships **no utility CSS framework**; Tailwind class strings are dead markup
  ([0100](../decisions/0100-credentials-tab-visual-organization.md)). Never add utility classes to new
  or touched markup.
- Each area owns a semantic class prefix (`credentials-*`, `git-*`, `sidebar-*`, …) in one banner-delimited
  section of `ui/src/App.css`. New rules go into the owning section; a new area opens a new section.
- Colors come from the `:root` custom properties (`--bg-*`, `--text-*`, `--border-color`,
  `--accent-*`, `--success-color`, `--warning-color`, `--error-color`, `--font-mono`) plus the
  established translucent status tints. No new hard-coded palette unless the tint is a one-off shade
  already used in the same section.
- Inline `style` is reserved for dynamic geometry (measured heights, computed grid columns). Static
  appearance belongs in CSS.

## UI-004 Clipboard actions

- There is exactly one clipboard helper: `copyText` in `ui/src/utils/clipboard.ts`. It returns a
  boolean instead of throwing; callers must render the failure, not log-and-forget.
- Feedback is local and transient: swap the icon to `Check`, set a `.copied` class, and reset after
  **2000 ms**. No toast, no global banner, no permanent state change.
- A failed write shows a visible `.failed` state (`Copy failed`) so a dead button is impossible.
- Copying never mutates server state, never navigates, and never opens a surrounding control.
- Give the control actionable text: while idle use ``Copy <what>: <value>``, and update
  `title`/`aria-label` alongside the visual state.

## UI-005 Status color semantics

Colors are consistent across surfaces so a status reads the same everywhere:

| Meaning | Treatment |
| --- | --- |
| ok / current / healthy | emerald (`#6ee7b7` on `rgba(16, 185, 129, …)`) |
| needs attention / diverged / force push | amber (`#fde68a` / `#fbbf24`) |
| error / failed / blocked | rose (`#fda4af` / `#fb7185`) |
| informational / initial / upstream | sky (`#7dd3fc` / `#38bdf8`) |
| supervisor / delegated work | violet |
| disabled / absent / muted | `--text-muted` |

Status must never be conveyed by color alone: pair it with a label, badge text, icon, or `title`
explaining what the state means and, where relevant, the counts behind it.

## UI-006 Browser state

- `localStorage` keys are namespaced `seamus.*` and read through a guarded helper (never a raw
  `JSON.parse(localStorage.getItem(...))`), so blocked storage degrades silently to the default.
- Storage holds presentation preferences only (expansion, toggles, drafts, presets). Fetched data,
  derived statuses, and server state are never persisted.
- Presentation state never feeds request payloads or filters the data that gets fetched.

## UI-007 Labels & typography

- Micro-labels on pills and badges are lowercase, `text-transform: uppercase`, letter-spaced
  (`initial`, `current`, `internal`, `archived`).
- Identifiers — branch names, short SHAs, paths, model ids, secret expressions — use `--font-mono`.
- Statuses are humanized for display and keep the raw machine value in a `title` (for example
  `missing_secret` renders as "Missing secret" with the raw status in the tooltip).
- Time, counts, and units follow the existing formats: `↑3`/`↓1` for ahead/behind, `3 commits ahead`,
  `2 commits behind`.

## Applying the rules

1. Read the rule that covers the surface you are changing; if none does, follow the closest one and
   consider whether a new rule is warranted.
2. Reuse the existing component or helper before writing a local copy (for branch names that is
   `BranchName`).
3. When a change must break a rule, write a decision entry that says why and link it here.
4. When a surface is non-compliant but out of scope, add a backlog entry naming the rule and the
   surface rather than leaving the gap implicit.

## Cross-References

- [conventions.md](./conventions.md#ui-design-rules)
- [abstractions.md](./abstractions.md#web-ui-presentation-subsystem-uisrc)
- [requirements.md](./requirements.md#req-078-ui-design-rules-and-branch-name-presentation)
- [backlog.md](./backlog.md)
- [0100-credentials-tab-visual-organization.md](../decisions/0100-credentials-tab-visual-organization.md)
- [0119-ui-design-rules-and-branch-name-copy.md](../decisions/0119-ui-design-rules-and-branch-name-copy.md)
