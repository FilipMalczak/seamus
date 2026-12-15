# Plan Context Discovery — Steerable Showcase Queue

A ready-to-import `steerable` provider queue that puts a plan document in `/workspace` so you can
confirm the fixed, least-important plan fallback described in
[0121](../../../decisions/0121-plan-file-context-discovery.md): `/workspace/plan.md` (then
`/workspace/plan.txt`) is injected into `<discovered_context>` even when no `rules_patterns` entry
matches it.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`. No mounted
   repository is needed.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and pick `01-plan-context-discovery.json`. Use **replace**, not
   extend, when replaying.
4. Send any prompt (for example, `"Run demo"`).

The queue writes two files and then stops with plain text:

- `/workspace/plan.md` — the file that should be discovered.
- `/workspace/plan.txt` — a decoy whose content explicitly says it must not appear.

## Verifying

1. Open **Inspector → Prompt**. `<discovered_context>` contains exactly one plan item,
   `/workspace/plan.md`, placed after the `rules_patterns` matches (for a default configuration,
   that means after `/workspace/AGENTS.md` and the `.seamus/rules/**` files).
2. Continue the conversation. The item is recomputed each turn, so it stays present.
3. Delete `/workspace/plan.md` (the queue's third turn explains this, or use the `delete` tool /
   the workspace browser) and send another prompt. `/workspace/plan.txt` is injected instead.

## Caveats

- **Only one plan document is injected.** `plan.md` wins over `plan.txt`; a blank `plan.md` or one
  exceeding the 1 MB context limit (which logs a warning and is never truncated) falls through to
  `plan.txt`.
- **Workspace-only.** A mounted repository's own `plan.md` under `/projects/{mount_name}` is never
  picked up by this rule; it can still be discovered through an explicit `rules_patterns` entry.
- **Least important.** If a configured pattern already matches `/workspace/plan.md`, the file keeps
  the user-pattern position and the fallback does not duplicate it.
- **Plan archival still applies.** Leaving Plan mode archives `/workspace/plan.md` and
  `/workspace/plan.txt` ([0112](../../../decisions/0112-planning-tab-and-plan-archival.md)), so the
  fallback stops injecting them once the files are gone.
- **The queue dirties the workspace.** Delete the two files (or start a fresh session) to return to
  a clean state.
