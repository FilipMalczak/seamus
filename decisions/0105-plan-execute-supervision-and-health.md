# 0105: Plan-Execute Dynamic Supervision & Session Health Grounding

## Context

Production runs of `plan/execute` against mounted external repositories (`git-sync-helper`, `chat-input-state-preservation`) exhibited repeated recovery-attempt churn and health pauses despite clean `plan/discuss` and `plan/make` phases. Root-cause analysis uncovered two compounding issues:

1. **Session Health false positives & ungrounded recovery**:
   - `SessionAgentRunner._compute_workspace_digest()` hashed only `/workspace`, ignoring mounted external repositories under `/projects/<name>` where all codebase edits occur. Every 8–10 consecutive edits/commands in a mounted repo tripped `WORKSPACE_STAGNATION`.
   - `_handle_health_tool_completed()` passed `self._current_workspace_sha` (40-char Git SHA) on `READ_ONLY_INSPECTION_TOOLS` instead of `None`, causing a format mismatch against the 32-char blake2b digest that spuriously flipped `workspace_changed = True` on `read_file`.
   - Consecutive successful `edit_file` calls to the same file returned identical confirmation boilerplate (`Successfully replaced 1 instance(s)...`), tripping `IDENTICAL_TOOL_OUTPUT` during healthy multi-hunk edits.
   - `_resolve_clean_reseed_target()` prioritized `last_user_id` even after extensive mutating tool calls in `plan/execute`, rewinding all the way back to the initial `"Proceed"` message (`cutoff=3`) while leaving mutated files on disk.
   - Tier-N `HealthJudge` received only truncated history and health incidents without the approved plan, repository status/diff, or todos, causing hallucinated or destructive directives.

2. **Lack of dynamic, plan-aware supervision in `plan/execute`**:
   - `PlanDiscussSupervisor` and `PlanMakeSupervisor` ([0102-agent-supervision-middleware.md](./0102-agent-supervision-middleware.md)) intentionally excluded `plan/execute`. Unlike `discuss` and `make`, `execute` progresses through heterogeneous stages (setup, multi-file edits, debugging, verification, docs/staging), so static reminders cannot tell whether the agent is on track or thrashing.

## Decision

### 1. Grounded Session Health & Non-Destructive Execute Recovery
- **Multi-root workspace digest**: Extend `SessionAgentRunner._compute_workspace_digest()` to hash `/workspace`, all mounted external repository working trees under `/projects/<name>` (skipping heavy/ephemeral directories such as `.git`, `node_modules`, `.venv`, `__pycache__`, `dist`, `build`), and lightweight Git metadata (`HEAD`, `index`, `MERGE_HEAD`, `REBASE_HEAD`, and the symbolic `HEAD` ref) so file edits and Git operations in mounted repos register as progress.
- **Read-only digest alignment**: Pass `workspace_sha=None` to `SessionHealthSupervisor.on_tool_call_completed()` for `READ_ONLY_INSPECTION_TOOLS`, preventing SHA-vs-blake2b format mismatches.
- **Distinct mutating file-edit exclusion**: Exclude consecutive non-error `MUTATING_FILE_TOOLS` (`edit_file`, `write_file`, `delete`) with distinct `(tool_name, args_hash)` pairs from `IDENTICAL_TOOL_OUTPUT` while keeping `IDENTICAL_TOOL_CALL` and error detectors intact.
- **Bounded execute reseed & ground-truth carryover**: In `plan/execute`, once mutating tool calls have occurred after the last user turn, `_resolve_clean_reseed_target()` cuts at `find_last_successful_bubble()` instead of rewinding to the initial `"Proceed"` turn. Reseed carryover notes append a compact ground-truth repository and todo snapshot (`format_ground_truth_summary()`).
- **Grounded `HealthJudge`**: Include `Execution Ground Truth` (active plan excerpt, `git branch`/`status --short`/`diff --stat`, todos, and latest `PlanExecuteSupervisor` record) in `format_health_judge_payload()`, and instruct the judge never to invent file paths or advise deleting completed work.

### 2. Dynamic, Plan-Aware `PlanExecuteSupervisor` & Adaptive `PlanExecuteScheduler`
- **Shared execution context helpers (`src/seamus/harness/execution_context.py`)**: Provide `read_active_plan_text()`, `collect_repo_git_snapshot()`, `format_todos_snapshot()`, `format_ground_truth_summary()`, and `format_supervision_window()` shared by `PlanExecuteSupervisor`, `HealthJudge`, and reseed carryover.
- **Configuration & usage attribution**:
  - Add `PlanExecuteSupervisionConfig(enabled=True, provider=None, model="openai/gpt-oss-120b", interval=None)` to `AgentConfig.plan_execute_supervision` (nested `copy_with_overrides()`, excluded from `execution_fingerprint()`, rejecting `${` secret refs, exposed in `HarnessBehaviorSection.tsx` with draft validation in `validation.ts`).
  - Extend `DaemonKind` in `src/seamus/harness/usage.py` with `"plan_execute_supervisor"` and register steerable daemon instances for `"plan_execute_supervisor"`.
- **Silent-when-on-track LLM supervisor (`PlanExecuteSupervisor`)**:
  - Wired into `SessionAgentRunner._build_agent()` as `SupervisionMiddleware(name="PlanExecuteSupervision", ..., directive_formatter=format_supervisory_directive)`.
  - Invokes the daemon engine (`invoke_daemon` + `flush_runner_usage`) with the approved plan (`/artifacts/plans/<id>/plan.md` or `/workspace/plan.md`), repo Git snapshot, todos, prior checkpoint record, and incremental `SupervisionContext.messages` window.
  - Parses strict JSON verdicts (`assessment` in `on_track | drifting | thrashing | scope_creep | ready_to_finish`, `plan_progress`, `issue_summary`, `directive`). Forces `directive=None` when `assessment == "on_track"` so smooth execution is never interrupted; degrades gracefully to `directive=None` on malformed output or daemon failure.
  - Persists structured `plan_progress` and `assessment` in `SupervisionResult.record` (plain JSON-serializable dict) and caches the latest record on `SessionAgentRunner._last_execute_supervision_record` for `HealthJudge`.
- **Adaptive scheduling (`PlanExecuteScheduler`)**:
  - Active strictly in `plan/execute` when enabled and configured with a model and effective interval (`plan_execute_supervision.interval` or `plan_supervision_interval`).
  - Adapts cadence from the latest execute supervision record: backs off on `on_track` (`min(round(base * 1.5), 15)`), tightens on `thrashing` / `drifting` / `scope_creep` (`max(4, base // 2)`), and checks closely on `ready_to_finish` (`min(base, 4)`).
- **Supervisory prompt gating**: `is_plan_supervision_active()` and `SessionAgentRunner._should_include_supervisory_prompt()` include `plan/execute` when execute supervision is active.

## Consequences

- Mounted external repositories no longer trigger false `workspace_stagnation` loops or `identical_tool_output` penalties on normal multi-hunk edits.
- Recovery reseeds and Tier-N `HealthJudge` interventions remain grounded in actual on-disk Git state, todos, and the approved plan.
- `plan/execute` gains proactive, plan-aware coaching that stays silent during healthy execution and intervenes concisely on debugging thrash, plan drift, or scope creep without forking `Attempt`s on config changes.

## Cross-References
- [0099-session-health-and-recovery.md](./0099-session-health-and-recovery.md)
- [0102-agent-supervision-middleware.md](./0102-agent-supervision-middleware.md)
- [0104-supervisory-message-marker-and-health-directives.md](./0104-supervisory-message-marker-and-health-directives.md)
- [../knowledge/requirements.md](../knowledge/requirements.md)
- [../knowledge/invariants.md](../knowledge/invariants.md)
- [../knowledge/abstractions.md](../knowledge/abstractions.md)
- [../knowledge/architecture.md](../knowledge/architecture.md)
- [../knowledge/backlog.md](../knowledge/backlog.md)

