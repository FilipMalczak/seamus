# 0119: UI Design Rules Document & Branch-Name Copy Action




## Context




Branch names were rendered independently on every surface that showed one, and the results had drifted
apart. In the `GIT details` tab alone the same branch could appear as an icon + monospace token in a
branch row, a tinted pill in the repository card header, and plain text in the `Original Upstream`
card's `Branch:` line and in the `Push to Git` popover. None of them could be copied even though the
tab is exactly where an operator wants the branch name — to check it out locally, paste it into a
command, or compare it against another peer. The popover's branch rows were still carrying Tailwind
utility strings from before [0100](./0100-credentials-tab-visual-organization.md), which resolve to
nothing in this UI.

More generally, the project had no place to write down interface rules that are meant to be *repeated*.
`decisions/` documents one-off choices, `knowledge/conventions.md` covers tooling, and
`knowledge/abstractions.md` documents component contracts, so shared presentation rules had nowhere to
live and were re-litigated per feature.




## Decision




1. **`knowledge/design.md` is the durable UI rulebook.** It holds rules with stable identifiers
   (`UI-001` … `UI-007`) covering branch-name presentation, icon-only controls, styling (semantic CSS,
   no Tailwind, `:root` tokens), clipboard actions, status color semantics, browser state, and
   labels/typography. Authority is explicit: a change that must break a rule needs a decision entry;
   a non-compliant surface that is merely deferred belongs in `knowledge/backlog.md`. `AGENTS.md` lists
   the file, and `conventions.md`/`abstractions.md` point at it, so it is discoverable from the working
   rules rather than only from the decision log.

2. **One renderer, not per-site buttons.** `ui/src/components/BranchName.tsx` exports `BranchName`
   (plain token or `tone="initial" | "current"` pill) and `CopyBranchButton`. Every branch-name
   surface in the `GIT details` tab now goes through it: the repo-card `initial`/`current` pills, the
   `Original Upstream` `Branch:` line, the sandbox and session-fork branch rows, the matrix branch
   cells, and the `Push to Git` popover — replacing the icon+`<span>` pairs and the popover's dead
   utility strings. The existing class names (`.git-branch-pill-*`, `.git-branch-name`,
   `.git-badge-*`) and pill `title` text are preserved, so the established markup contract — and
   `ui/tests/gitDetailsView.test.mjs` — keep working unchanged.

3. **Scope is the tab, not the app.** Other surfaces (Sidebar, `ChangesViewer`, `ChatArea`, the
   inspectors, terminal) were left untouched. `UI-001` states the rule they should follow, and a
   `TODO` backlog entry whose deliverable is *a set of per-surface audit entries* tracks the
   realignment. That keeps this change reviewable instead of turning a quick-action feature into an
   application-wide re-skin.

4. **Copy feedback is local and honest.** `CopyBranchButton` writes through the existing `copyText`
   helper, swaps `Copy` for `Check` and sets `.copied` for 2000 ms (matching the bubble-copy
   convention), and sets a visible `.failed` state when the clipboard is unavailable rather than
   failing silently. It always calls `preventDefault()` and `stopPropagation()`, because the popover
   wraps each branch in a `<label>` with a checkbox — without that guard a copy click would also toggle
   the branch selection.

5. **Styling stays semantic.** New rules (`.git-branch-token`, `.git-branch-copy-btn` +
   `.copied`/`.failed`, `.git-remote-branch`, `.git-push-branch-row` + `.is-disabled`) are appended to
   the existing GIT Details section of `ui/src/App.css` and use `:root` tokens plus the section's
   established translucent tints. No utility framework is introduced
   ([0100](./0100-credentials-tab-visual-organization.md)).




## Consequences




- An operator can copy any branch name from the `GIT details` tab without selecting text, including
  from the popover, without accidentally changing the branch selection.
- A branch name now looks the same in a pill, a row, a matrix cell, and a popover row, and a future
  surface has one obvious way to render it.
- The rulebook exists and is referenced from `AGENTS.md`, so "how should this control look/behave?"
  has a written answer with citable IDs.
- The rest of the UI is knowingly non-compliant with `UI-001` … `UI-007`; that debt is recorded as a
  backlog audit rather than implied. The audit produces the per-surface entries, not the fixes.
- `BranchName`'s defaults (`showIcon`, `showCopy`) mean a future surface that needs a read-only token
  must opt out explicitly, which is deliberate: the copy action is the default.
- No backend, API, or persistence change; the tab's data flow is untouched.
- Covered by `ui/tests/branchName.test.mjs` (variants, clipboard write, label-activation guard, failed
  state) and `ui/tests/gitDetailsView.test.mjs` (every surface, including the popover's checkbox).




## Cross-References




- [design.md](../knowledge/design.md)
- [conventions.md](../knowledge/conventions.md#ui-design-rules)
- [abstractions.md](../knowledge/abstractions.md#web-ui-presentation-subsystem-uisrc)
- [requirements.md](../knowledge/requirements.md#req-078-ui-design-rules-and-branch-name-presentation)
- [backlog.md](../knowledge/backlog.md)
- [0100-credentials-tab-visual-organization.md](./0100-credentials-tab-visual-organization.md)
