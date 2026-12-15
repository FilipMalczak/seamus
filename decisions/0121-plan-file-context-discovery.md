# 0121 — Workspace Plan Document in Discovered Context

Date: 2026-12-14

## Status

Accepted

## Context

`<discovered_context>` is assembled on every inference turn by
`discover_context_files` (`src/seamus/harness/prompt.py`) from `rules_patterns`
(default `["AGENTS.md", ".seamus/rules/**"]`), evaluated across `/workspace` and each mounted
`/projects/{mount_name}`. The active Plan-mode document lives at `/workspace/plan.md`
(or `/workspace/plan.txt`), but it is not covered by the default patterns, so the agent only saw
it through the dedicated `<plan>` prompt section from `read_active_plan_text`
([0112](./0112-planning-tab-and-plan-archival.md)) and never as discovered context. Inspector
rendering already understood the two filenames; the discovery path did not.

## Decision

Add a fixed, least-important discovery step for the workspace plan document, implemented inside
`discover_context_files` rather than as a `rules_patterns` entry.

- **Ordering**: evaluated after every configured pattern. A user pattern that already matches
  `plan.md` keeps the file in the pattern's position; `seen_sandbox_paths` deduplication prevents
  a second copy.
- **Workspace-only**: only the `/workspace` root is consulted. Mounted repositories' own `plan.md`
  files are never injected. Expressing the rule as a pattern would have evaluated it per root and
  leaked exactly those files.
- **Single file, fixed precedence**: `PLAN_CONTEXT_FILENAMES = ("plan.md", "plan.txt")`, mirroring
  the Inspector Planning tab precedence (`_read_plan_document`). At most one candidate is injected.
- **Fall-through guards**: a candidate that is missing, not a regular file, oversized
  (`> max_file_size_bytes`, warning logged, no truncation), undecodable, or blank after `.strip()`
  is skipped and the next candidate is tried. Guards and warning messages are shared with the
  pattern path through `_read_context_file`.
- **Applies with empty `rules_patterns`**: an explicit empty list disables pattern matching only;
  the plan fallback still runs. `discover_context_files` now returns `[]` only when no root exists
  at all.
- **No mode/phase gate**: archival on leaving Plan mode
  ([0112](./0112-planning-tab-and-plan-archival.md)) already removes stale plan files, so a mode
  check would only add coupling. `read_active_plan_text` keeps its own precedence (artifacts
  first) and is untouched.

## Consequences

### Positive

- The active plan reaches the model as ordinary discovered context with its sandbox path, without
  changing configuration, schema, or UI.
- Precedence is explicit and testable: user patterns win, `plan.md` beats `plan.txt`, mounted
  repositories cannot inject plans.

### Neutral / Technical Debt

- `/workspace/plan.txt` is still unknown to `read_active_plan_text`, which only reads
  `plan.md`. Discovery now covers it; the supervision/plan section does not.
- A plan file that clears discovery's 1 MB limit is skipped like any other oversized context file,
  even though the Inspector would report it as oversized.

## References

- [0047 — Dynamic Context Discovery (rules_patterns)](./0047-discovered-context-and-project-skills.md)
- [0112 — Planning Tab and Plan-File Archival](./0112-planning-tab-and-plan-archival.md)
- [REQ-042](../knowledge/requirements.md#req-042-dynamic-workspace-and-project-context-discovery-and-lmxml-prompt-injection)
- [INV-052](../knowledge/invariants.md#inv-052-dynamic-workspace-and-project-context-discovery-and-lmxml-injection)
- [examples/steerable/plan-context](../examples/steerable/plan-context/README.md)
