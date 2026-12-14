# Commit-All Demo — Steerable Showcase Queue

A ready-to-import `steerable` provider queue that leaves the mounted `seamus` repository **dirty without committing**, so the **Commit all** action in the GIT details tab ([0109](../../../decisions/0109-commit-all-in-git-details.md)) can be exercised by hand.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`, and mount the `seamus` repository so it appears under `/projects/seamus`.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and pick `01-commit-all-changes.json`. Use **replace**, not extend, when replaying.
4. Send any prompt (for example, `"Run demo"`).

The scripted turns `ls` the examples directory, then `write_file` two new files:

- `examples/steerable/commit-demo/demo-output/change-notes.md`
- `examples/steerable/commit-demo/demo-output/extra-note.md`

The final turn is plain text — no tool calls — so the run ends with the changes still uncommitted.

## Committing Through the UI

Open the **GIT details** tab and locate the `seamus` repository card. The commit panel sits between the action message and the branch lists:

1. Type a message into the **Commit all** field.
2. Click **Commit all** (or press Enter).

The panel stages everything with `git add -A`, commits on the current branch, and refreshes the tab. It never pushes: publishing still needs the existing **Push** controls. A clean working copy or an empty message disables the button; the backend rejects both with HTTP 400 regardless of UI state.

## Checking the Branch-Name Copy Actions


The same dirty working copy gives the tab every branch-name surface, so the copy quick action ([0119](../../../decisions/0119-ui-design-rules-and-branch-name-copy.md)) can be verified without extra setup. Every branch name in the tab has a small copy icon immediately to its right:


1. **Header pills** — hover the `initial` and `current` pills on the repository card header. The copy icon sits inside the pill; clicking it copies `initial`'s configured branch and `current`'s checked-out branch respectively. A fresh branch (one created through the UI) makes the two values differ, which makes the distinction obvious.
2. **Original Upstream card** — the `Branch:` line renders the configured branch with the same copy icon.
3. **Branch rows** — the `Sandbox Branches` and `Session Fork Branches` lists each carry a copy icon per row, including the row badges.
4. **Matrix cells** — the `Repo / Branch Matrix` branch column has one per row.
5. **Push to Git popover** — click **Push to Git**; each branch row has a copy icon. Clicking copy must copy the name and leave the row's checkbox state untouched (the button cancels the event, so the `<label>` does not toggle).


All of them show a check mark for two seconds and a `Copied!` tooltip; a blocked clipboard (for example a non-secure context with no `execCommand` fallback) shows `Copy failed` instead of silently doing nothing.


## Caveats

- **The queue dirties only.** Steerable drives in-sandbox tools, while `commit_all` runs host-side through `ExternalRepositoryManager`, so the queue can create uncommitted work but cannot itself call the commit path. Clicking the button is the point of the demo.
- **It writes into the repository it is demoing.** The output lands in `examples/steerable/commit-demo/demo-output/`, next to this file. Delete that directory instead of committing it if you only wanted to see the dirty state.
- **New paths only, no deletions.** The demo exercises untracked additions. Deletions and modifications are covered by `tests/test_git_shim_and_push.py::test_commit_all_stages_commits_and_reports_errors`.
- **One mount at a time.** The panel is per repository card; there is no tab-wide "commit everything" action.
