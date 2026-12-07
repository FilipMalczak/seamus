# 0096. Prompt Overhaul, Prefix-Cache Preservation, and Always-RW Mounts

Date: 2026-12-07

## Status

Accepted

## Context

Real-world Seamus sessions exhibited excessive token consumption, KV/prefix-cache misses, redundant exploratory tool loops (including repeated calls to the same tool and re-reading large portions of the codebase across `plan/discuss` -> `plan/make` -> `plan/execute`), and contradictions between the system prompt and runtime container mounts:

1. **Per-step cache invalidation**: `SystemPromptDocument` serialized `<dynamic_context>` (containing `datetime.now(UTC).isoformat()`) ahead of `<discovered_context>`, `<skills>`, `<toolchain_catalog>`, `<plan>`, and `<custom_instructions>`, busting provider prefix caches on every single model call inside a tool loop.
2. **Inverted & inconsistent read-only mounts**: `MountPolicy` mounted `/workspace` read-only in `plan/make` with a vestigial `/workspace/notes` overlay mount, while `/projects/*` external repositories remained read-write in all phases and `plan/execute` prompts failed to mention read-only `/workspace/notes`. Phase transitions also triggered unnecessary sandbox container recycles.
3. **Missing-plan search loop when `artifacts_implementation == "none"`**: `plan/make` had no writable workspace path to persist the plan, yet `plan/execute` instructed the agent to read the plan from `/workspace`.
4. **Prompt bloat & duplication**: Base prompt sections (`operating_environment`, `operational_mode`, `user_inquiry`, `toolchain_catalog`) repeated rules 3–4× across XML sub-elements and emitted Seamus todo/project prose unconditionally, while lacking anti-loop, think-before-act, output-bounding, and minimal-narration guidance.

## Decisions

### 1. Always Read-Write Operational Mounts & Removal of `MountPolicy`
- `/workspace` and `/projects/*` are mounted **read-write** across all current operational modes and phases (`chat`, `plan/discuss`, `plan/make`, `plan/execute`). Only harness-managed directories (`/artifacts`, `/skills/bundled`, `/skills/system/*`, and the Git RPC shim) remain read-only.
- Delete `MountPolicy`, `resolve_mount_policy()`, `SeamusOpenSandboxBackend.build_notes_volume()`, `SeamusOpenSandboxBackend.reconfigure_mounts()`, `SessionAgentRunner.sync_sandbox_mounts()`, and `GitWorkspaceManager.get_session_notes_dir()` (keeping legacy directory tuples in `workspace.py` git staging/checkout helpers for backward compatibility).
- Phase transitions no longer destroy and recreate sandbox containers. Non-mutation of project codebases during `plan/discuss` and `plan/make` is enforced by prompt boundaries; enforcing read-only `/projects/*` mounts during early planning phases is deferred in [backlog.md](../knowledge/backlog.md).

### 2. Prefix-Cache Preservation (`SystemPromptDocument` Ordering + Per-Turn Timestamp)
- Order `SystemPromptDocument` fields strictly from static to volatile:
  `identity` -> `operating_environment` -> `operational_mode` -> `engineering_discipline` -> `tool_usage` -> `user_inquiry` -> `communication_style` -> `toolchain_catalog` -> `discovered_context` -> `custom_instructions` -> `skills` -> `plan` -> `dynamic_context`.
- `SessionAgentRunner._run_loop()` freezes `self._turn_timestamp = datetime.now(UTC)` once per user turn / resume and passes it into `build_effective_system_prompt()`, keeping the entire system prompt + message prefix byte-identical across all inner tool-call supersteps of a turn.

### 3. Concise Prompt Architecture, Anti-Loop Guardrails, and Persona Separation
- **Base prompt & tool tightening**:
  - `<operating_environment>`: omits `/projects` prose/fields when no external repos are mounted, resolves `/workspace` (scratchpad) vs. `/projects/<name>/` (canonical codebase) cleanly, and states Git rules once.
  - `<engineering_discipline>` / `build_persona_discipline(persona)`: separates `coder` engineering rules from domain-neutral non-coder persona discipline, and adds explicit **think-before-acting**, **break loops & same-tool streaks (pause/pivot after 2 failures or narrow probes)**, **proportional verification**, and **clean stop** directives.
  - `<tool_usage>`: adds **batch & avoid redundant calls**, **bound output**, and gates todo guidance on `todo_implementation == SEAMUS` (moving the 3 auto-state propagation rules into `edit_todo_item`'s tool description in `src/seamus/harness/todos.py`).
  - `<communication_style>`: adds **minimal narration** and gates `path/to/file:line` citations on the `coder` persona.
  - `<user_inquiry>`, `<skills>`, `<toolchain_catalog>`, bundled `SKILL.md` frontmatter, and `describe_git_shim()`: remove duplicated JSON schema / A2UI internal prose and tighten catalog tool descriptions.
- **Self-sufficient Plan phase handoffs**:
  - `plan/discuss`: batches clarifying questions into one focused inquiry and writes self-sufficient notes in `/workspace` (including explicit remaining checks if any) so `plan/make` rarely re-reads the codebase.
  - `plan/make`: enforces an exploration cap (rely on Discuss notes; spot-check flagged items only). When `artifacts_implementation == "none"`, saves the canonical plan to `/workspace/plan.md` **and** presents it in chat before `start_executing()`. (Automatically mirroring plans to `/workspace/plan.md` when artifacts are enabled is recorded as **Deferred** in [backlog.md](../knowledge/backlog.md).)
  - `plan/execute`: enforces an exploration cap (follow the approved plan directly from `/artifacts/plans/<id>/plan.md` or `/workspace/plan.md`, reading only files being modified and immediate call-sites/tests).
  - `SessionAgentRunner._provide_messages_for_request()` auto-wakes fresh threads with `"Begin mode '<mode>' phase '<phase>'."` (avoiding `"Begin execution..."` in read-only/planning phases).

### Prompt Size Impact (Declarative Toolchain Catalog, Default Persona, `skills=None`)

| Mode / Phase (`artifacts_implementation`) | Before (chars / ~tok) | After (chars / ~tok) | Reduction |
| :--- | ---: | ---: | ---: |
| `chat` (`seamus`) | 16,516 (~4,129) | 10,817 (~2,704) | -34.5% |
| `chat` (`none`) | 13,261 (~3,315) | 9,633 (~2,408) | -27.4% |
| `plan/discuss` (`seamus`) | 19,989 (~4,997) | 12,123 (~3,030) | -39.4% |
| `plan/discuss` (`none`) | 15,902 (~3,975) | 10,877 (~2,719) | -31.6% |
| `plan/make` (`seamus`) | 18,213 (~4,553) | 12,008 (~3,002) | -34.1% |
| `plan/make` (`none`) | 17,887 (~4,471) | 11,968 (~2,992) | -33.1% |
| `plan/execute` (`seamus`) | 16,015 (~4,003) | 10,986 (~2,746) | -31.4% |
| `plan/execute` (`none`) | 14,948 (~3,737) | 10,771 (~2,692) | -27.9% |

## Consequences

- **Positive**: Multi-step tool loops retain prefix/KV cache hits, base system prompts are 27–39% shorter without losing behavioral contracts, phase transitions no longer recycle containers, and all modes/phases have unambiguous workspace and plan file paths.
- **Trade-offs**: During `plan/discuss` and `plan/make`, codebase non-mutation relies on prompt discipline rather than container-enforced read-only mounts until the deferred read-only `/projects/*` enhancement is implemented.

## Cross-References

- [0030-SUPERSEDED-operational-modes-and-plan-mode.md](./0030-SUPERSEDED-operational-modes-and-plan-mode.md)
- [0064-SUPERSEDED-start-executing-tool-for-no-artifacts.md](./0064-SUPERSEDED-start-executing-tool-for-no-artifacts.md)
- [invariants.md](../knowledge/invariants.md) (`INV-027`, `INV-041`)
- [requirements.md](../knowledge/requirements.md) (`REQ-023`, `REQ-024`, `REQ-034`, `REQ-050`)
- [modes_and_personas_breakdown.md](../knowledge/modes_and_personas_breakdown.md)
- [backlog.md](../knowledge/backlog.md)

