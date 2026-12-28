"""Plan-mode supervision implementations built on SupervisionMiddleware."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from seamus.config.models import ArtifactsImplementation, PlanExecuteSupervisionConfig
from seamus.domain.entities import Thread
from seamus.domain.modes import ModeName, PlanPhase
from seamus.harness.execution_context import format_supervision_window
from seamus.harness.supervision import (
    ScheduleContext,
    SupervisionContext,
    SupervisionResult,
    format_supervisory_directive,
)

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_VALID_EXECUTE_ASSESSMENTS: frozenset[str] = frozenset(
    {"on_track", "drifting", "thrashing", "scope_creep", "ready_to_finish"}
)

PLAN_EXECUTE_SUPERVISOR_INSTRUCTIONS = (
    "You are the Plan-Execute Supervisor for an autonomous software engineering agent.\n"
    "You periodically review the agent's recent execution activity against the approved "
    "implementation plan, current Git repository state, and todo list.\n\n"
    "Your job is to stay SILENT when the agent is making steady progress on the plan, and "
    "intervene with a concise, concrete, plan-grounded directive ONLY when the agent is:\n"
    "- 'thrashing': stuck in a debugging loop, repeatedly editing/running the same failing test "
    "with inline python/shell scripts or scratch/debug files instead of stepping back to read "
    "the root cause and use dedicated file tools.\n"
    "- 'drifting': missing planned components, files, docs, or Verification Plan commands, "
    "losing track of remaining plan items, or spending multiple consecutive turns purely reading, "
    "searching, or fetching documentation with zero production file mutations when no external "
    "blocker prevents starting edits.\n"
    "- 'scope_creep': the agent is spending turns investigating or flip-flopping on pre-existing "
    "unrelated lint/test failures, or pursuing unrelated work not explicitly requested by the user "
    "(advise keeping the diff surgical to the plan and user-requested follow-ups and reporting any "
    "pre-existing unrelated failure clearly).\n"
    "- 'ready_to_finish': all planned changes and Verification Plan checks appear complete, and no "
    "clear user-authored follow-up in the supplied activity window remains unanswered or "
    "unfinished; then the agent should stop polishing, ensure changes are staged/committed as "
    "deliver a concise summary.\n\n"
    "Review the latest user-authored messages in the supplied incremental activity window as "
    "updates to the active task. An explicit user-requested clarification or follow-up is not "
    "scope creep merely because it was absent from the approved plan; account for it when "
    "assessing progress and completion. Do not treat agent-initiated unrelated work as "
    "authorized.\n\n"
    "Return ONLY a single strict JSON object with this schema:\n"
    "{\n"
    '  "assessment": "on_track | drifting | thrashing | scope_creep | ready_to_finish",\n'
    '  "plan_progress": {\n'
    '    "completed": ["<short milestone>"],\n'
    '    "in_progress": ["<short milestone>"],\n'
    '    "remaining": ["<short milestone>"]\n'
    "  },\n"
    '  "issue_summary": "<1-sentence factual summary or empty string>",\n'
    '  "directive": "<concise, actionable, plan-grounded directive or null>"\n'
    "}\n\n"
    "Rules:\n"
    '- Set "directive" to null whenever "assessment" is "on_track".\n'
    "- Never invent file paths, symbols, or requirements not present in the plan or repo state.\n"
    "- Never tell the agent to delete or revert completed planned work.\n"
    "- Respect verified repository adaptations: if the agent adjusts a plan detail (such as a "
    "resource name, path, or identifier) to satisfy verified repository state or project rules "
    "proven by tool output in the activity window, treat that adaptation as valid and do not "
    "override it or flag it as 'drifting'.\n"
    "- When intervening on an exploration stall (zero file mutations across multiple turns), "
    "direct the agent to stop exploring and implement the first vertical slice (or surface the "
    "exact missing contract if genuinely blocked).\n"
    "- Keep directives under 6 sentences: cite exact plan sections, files, or verification "
    "commands the agent should focus on next."
)

PLAN_DISCUSS_DIRECTIVE = (
    "**Supervision checkpoint (Plan / Discuss):**\n"
    "Pause exploration and consolidate your progress before continuing:\n"
    "1. **Write down what you found out** — persist your verified findings in `/workspace` notes "
    "(requirements, decisions, exact file paths, symbols/signatures/line ranges, and constraints) "
    "so nothing discovered so far is lost.\n"
    "2. **Update your open questions file** in `/workspace` (e.g., `/workspace/open_questions.md`) "
    "— mark answered questions as resolved, add any newly discovered unknowns, and distinguish "
    "codebase-answerable questions from uninferable questions that require asking the user.\n"
    "3. **Work to answer the next open question** — pick the next unresolved codebase-answerable "
    "question and investigate it, repeating until none remain. Once all codebase-answerable "
    "questions are resolved, either ask the user any batched uninferable questions or finalize "
    "your `/workspace` notes and call `plan()`.\n\n"
    "*(Boundary reminder: stay in Discuss — do not edit project code or author the "
    "implementation plan yet.)*"
)

PLAN_MAKE_DIRECTIVE_ARTIFACTS = (
    "**Supervision checkpoint (Plan / Make):**\n"
    "Pause and consolidate your plan-authoring progress before continuing:\n"
    "1. **Write down what you found out** — incorporate any verified spot-check findings, exact "
    "file paths/signatures, and design decisions into your `/workspace` notes and the "
    "implementation plan (`make_plan` / `update_plan` / `edit_plan`).\n"
    "2. **Update your open questions file** in `/workspace` (e.g., `/workspace/open_questions.md`) "
    "— mark resolved planning checks and ambiguities as answered, and record any remaining gaps, "
    "edge cases, or unverified assumptions blocking a complete, self-sufficient plan.\n"
    "3. **Work to answer the next open question** — resolve the next unresolved planning check "
    "(using Discuss notes and narrow spot-checks rather than broad re-exploration) until no open "
    "questions remain. Once none remain, finalize and present the plan for user approval.\n\n"
    "*(Boundary reminder: stay in Make — do not edit project code or begin implementation.)*"
)

PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS = (
    "**Supervision checkpoint (Plan / Make):**\n"
    "Pause and consolidate your plan-authoring progress before continuing:\n"
    "1. **Write down what you found out** — incorporate any verified spot-check findings, exact "
    "file paths/signatures, and design decisions into your `/workspace` notes and "
    "`/workspace/plan.md`.\n"
    "2. **Update your open questions file** in `/workspace` (e.g., `/workspace/open_questions.md`) "
    "— mark resolved planning checks and ambiguities as answered, and record any remaining gaps, "
    "edge cases, or unverified assumptions blocking a complete, self-sufficient plan.\n"
    "3. **Work to answer the next open question** — resolve the next unresolved planning check "
    "(using Discuss notes and narrow spot-checks rather than broad re-exploration) until no open "
    "questions remain. Once none remain, finalize and present the plan for user approval.\n\n"
    "*(Boundary reminder: stay in Make — do not edit project code or begin implementation.)*"
)


def is_plan_supervision_active(
    thread: Thread | None,
    plan_supervision_interval: int | None,
    execute_supervision_config: PlanExecuteSupervisionConfig | None = None,
) -> bool:
    """Return True when Plan-mode periodic supervision is active for ``thread``."""
    if thread is None or thread.mode != ModeName.PLAN.value:
        return False
    if thread.phase in (PlanPhase.DISCUSS.value, PlanPhase.MAKE.value):
        return plan_supervision_interval is not None
    if thread.phase == PlanPhase.EXECUTE.value and execute_supervision_config is not None:
        effective_interval = (
            execute_supervision_config.interval
            if execute_supervision_config.interval is not None
            else plan_supervision_interval
        )
        return bool(
            execute_supervision_config.enabled
            and execute_supervision_config.model
            and effective_interval is not None
        )
    return False


class PlanPhaseScheduler:
    """Shared fixed-interval scheduler active only for a specific Plan mode phase.

    Fires every ``interval`` main-agent inferences (omitting inference ``0``) when the
    active thread is in ``plan/<target_phase>`` and ``interval`` is configured; returns
    ``None`` otherwise so supervision is disabled for other modes, phases (such as
    ``plan/execute``), or when disabled in config.
    """

    def __init__(
        self,
        *,
        target_phase: PlanPhase,
        get_thread: Callable[[], Thread | None],
        get_interval: Callable[[], int | None],
    ) -> None:
        self._target_phase = target_phase
        self._get_thread = get_thread
        self._get_interval = get_interval

    def __call__(self, _context: ScheduleContext, /) -> int | None:
        thread = self._get_thread()
        if thread is None:
            return None
        if thread.mode != ModeName.PLAN.value or thread.phase != self._target_phase.value:
            return None
        interval = self._get_interval()
        if interval is None:
            return None
        return interval


class PlanDiscussSupervisor:
    """Supervisor for the ``plan/discuss`` phase."""

    def __init__(
        self,
        *,
        is_transition_pending: Callable[[], bool] | None = None,
        on_directive: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._is_transition_pending = is_transition_pending
        self._on_directive = on_directive

    async def __call__(self, context: SupervisionContext, /) -> SupervisionResult:
        if self._is_transition_pending is not None and self._is_transition_pending():
            return SupervisionResult(
                directive=None,
                record={
                    "phase": PlanPhase.DISCUSS.value,
                    "inference_count": context.inference_count,
                    "skipped": "pending_phase_transition",
                },
            )
        directive = PLAN_DISCUSS_DIRECTIVE
        if self._on_directive is not None:
            await self._on_directive(directive)
        return SupervisionResult(
            directive=directive,
            record={
                "phase": PlanPhase.DISCUSS.value,
                "inference_count": context.inference_count,
            },
        )


class PlanMakeSupervisor:
    """Supervisor for the ``plan/make`` phase."""

    def __init__(
        self,
        *,
        get_artifacts_implementation: Callable[[], ArtifactsImplementation] | None = None,
        is_transition_pending: Callable[[], bool] | None = None,
        on_directive: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._get_artifacts_implementation = get_artifacts_implementation
        self._is_transition_pending = is_transition_pending
        self._on_directive = on_directive

    async def __call__(self, context: SupervisionContext, /) -> SupervisionResult:
        if self._is_transition_pending is not None and self._is_transition_pending():
            return SupervisionResult(
                directive=None,
                record={
                    "phase": PlanPhase.MAKE.value,
                    "inference_count": context.inference_count,
                    "skipped": "pending_phase_transition",
                },
            )
        artifacts_impl = (
            self._get_artifacts_implementation()
            if self._get_artifacts_implementation is not None
            else ArtifactsImplementation.SEAMUS
        )
        directive = (
            PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS
            if artifacts_impl == ArtifactsImplementation.NONE
            else PLAN_MAKE_DIRECTIVE_ARTIFACTS
        )
        if self._on_directive is not None:
            await self._on_directive(directive)
        return SupervisionResult(
            directive=directive,
            record={
                "phase": PlanPhase.MAKE.value,
                "inference_count": context.inference_count,
            },
        )


def parse_plan_execute_verdict(raw_output: str | None) -> dict[str, Any]:
    """Parse structured JSON output from ``PlanExecuteSupervisor`` with safe fallback."""
    default: dict[str, Any] = {
        "assessment": "on_track",
        "plan_progress": {"completed": [], "in_progress": [], "remaining": []},
        "issue_summary": "",
        "directive": None,
    }
    if not raw_output or not raw_output.strip():
        return default

    text = raw_output.strip()
    match = _FENCE_RE.search(text)
    candidate = match.group(1).strip() if match else text
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            candidate = candidate[start : end + 1]

    try:
        parsed = json.loads(candidate)
    except Exception:
        return default
    if not isinstance(parsed, dict):
        return default

    raw_assessment = str(parsed.get("assessment") or "on_track").strip().lower()
    assessment = raw_assessment if raw_assessment in _VALID_EXECUTE_ASSESSMENTS else "on_track"

    raw_progress = parsed.get("plan_progress")
    progress: dict[str, list[str]] = {"completed": [], "in_progress": [], "remaining": []}
    if isinstance(raw_progress, dict):
        for key in ("completed", "in_progress", "remaining"):
            vals = raw_progress.get(key)
            if isinstance(vals, list):
                progress[key] = [str(v).strip() for v in vals if str(v).strip()][:20]

    issue_summary = str(parsed.get("issue_summary") or "").strip()
    raw_directive = parsed.get("directive")
    directive: str | None = (
        str(raw_directive).strip()
        if raw_directive is not None and str(raw_directive).strip()
        else None
    )
    if assessment == "on_track":
        directive = None

    return {
        "assessment": assessment,
        "plan_progress": progress,
        "issue_summary": issue_summary,
        "directive": directive,
    }


class PlanExecuteScheduler:
    """Adaptive scheduler active only in ``plan/execute`` when execute supervision is enabled."""

    def __init__(
        self,
        *,
        get_thread: Callable[[], Thread | None],
        get_base_interval: Callable[[], int | None],
        get_execute_config: Callable[[], PlanExecuteSupervisionConfig],
    ) -> None:
        self._get_thread = get_thread
        self._get_base_interval = get_base_interval
        self._get_execute_config = get_execute_config

    def __call__(self, context: ScheduleContext, /) -> int | None:
        thread = self._get_thread()
        if (
            thread is None
            or thread.mode != ModeName.PLAN.value
            or thread.phase != PlanPhase.EXECUTE.value
        ):
            return None
        cfg = self._get_execute_config()
        if not cfg.enabled or not (cfg.model and cfg.model.strip()):
            return None
        base = cfg.interval if cfg.interval is not None else self._get_base_interval()
        if base is None:
            return None

        last_assessment: str | None = None
        for res in reversed(context.previous_results):
            rec = res.record
            if isinstance(rec, dict) and rec.get("phase") == PlanPhase.EXECUTE.value:
                val = rec.get("assessment")
                if isinstance(val, str):
                    last_assessment = val
                    break

        if last_assessment == "on_track":
            return max(base, min(round(base * 1.5), 15))
        if last_assessment in ("thrashing", "drifting", "scope_creep"):
            return max(1, min(base, max(4, base // 2)))
        if last_assessment == "ready_to_finish":
            return max(1, min(base, 4))
        return base


class PlanExecuteSupervisor:
    """Dynamic, plan-aware LLM supervisor for the ``plan/execute`` phase."""

    def __init__(
        self,
        *,
        get_plan_text: Callable[[], tuple[str | None, str | None]],
        get_repo_snapshot: Callable[[], str],
        get_todos_snapshot: Callable[[], str],
        invoke_llm: Callable[[str, str], Awaitable[str]],
        is_transition_pending: Callable[[], bool] | None = None,
        is_enabled: Callable[[], bool] | None = None,
        on_directive: Callable[[str], Awaitable[None]] | None = None,
        on_record: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._get_plan_text = get_plan_text
        self._get_repo_snapshot = get_repo_snapshot
        self._get_todos_snapshot = get_todos_snapshot
        self._invoke_llm = invoke_llm
        self._is_transition_pending = is_transition_pending
        self._is_enabled = is_enabled
        self._on_directive = on_directive
        self._on_record = on_record

    def _build_payload(self, context: SupervisionContext) -> str:
        plan_label, plan_text = self._get_plan_text()
        repo_snapshot = self._get_repo_snapshot()
        todos_snapshot = self._get_todos_snapshot()
        window_text = format_supervision_window(context.messages)

        prior_record: dict[str, Any] | None = None
        for res in reversed(context.previous_results):
            if isinstance(res.record, dict) and res.record.get("phase") == PlanPhase.EXECUTE.value:
                prior_record = res.record
                break

        prior_text = (
            json.dumps(
                {
                    "assessment": prior_record.get("assessment"),
                    "plan_progress": prior_record.get("plan_progress"),
                    "issue_summary": prior_record.get("issue_summary"),
                    "previous_directive": prior_record.get("directive"),
                },
                default=str,
            )
            if prior_record is not None
            else "(first checkpoint)"
        )
        plan_section = (
            f"Source: {plan_label}\n{plan_text}"
            if plan_label and plan_text
            else "(no plan document found)"
        )
        return (
            f"Inference Count: {context.inference_count}\n\n"
            f"Approved Plan:\n{plan_section}\n\n"
            f"Current Repository State:\n{repo_snapshot}\n\n"
            f"Current Todos:\n{todos_snapshot}\n\n"
            f"Previous Supervision Checkpoint:\n{prior_text}\n\n"
            f"Execution Activity Since Previous Checkpoint:\n{window_text}"
        )

    async def __call__(self, context: SupervisionContext, /) -> SupervisionResult:
        if self._is_transition_pending is not None and self._is_transition_pending():
            return SupervisionResult(
                directive=None,
                record={
                    "phase": PlanPhase.EXECUTE.value,
                    "inference_count": context.inference_count,
                    "skipped": "pending_phase_transition",
                },
            )
        if self._is_enabled is not None and not self._is_enabled():
            return SupervisionResult(
                directive=None,
                record={
                    "phase": PlanPhase.EXECUTE.value,
                    "inference_count": context.inference_count,
                    "skipped": "disabled",
                },
            )

        payload = await asyncio.to_thread(self._build_payload, context)
        try:
            raw = await self._invoke_llm(PLAN_EXECUTE_SUPERVISOR_INSTRUCTIONS, payload)
        except Exception as exc:
            logger.warning("PlanExecuteSupervisor daemon call failed: %s", exc)
            record: dict[str, Any] = {
                "phase": PlanPhase.EXECUTE.value,
                "inference_count": context.inference_count,
                "assessment": "on_track",
                "error": str(exc)[:200],
            }
            if self._on_record is not None:
                self._on_record(record)
            return SupervisionResult(directive=None, record=record)

        verdict = parse_plan_execute_verdict(raw)
        raw_directive: str | None = verdict["directive"]
        directive: str | None = None
        if raw_directive:
            header = "**Supervision checkpoint (Plan / Execute):**"
            directive = (
                raw_directive if raw_directive.startswith(header) else f"{header}\n{raw_directive}"
            )
            if self._on_directive is not None:
                await self._on_directive(directive)

        record = {
            "phase": PlanPhase.EXECUTE.value,
            "inference_count": context.inference_count,
            "assessment": verdict["assessment"],
            "plan_progress": verdict["plan_progress"],
            "issue_summary": verdict["issue_summary"],
            "directive": directive,
        }
        if self._on_record is not None:
            self._on_record(record)

        return SupervisionResult(directive=directive, record=record)


__all__ = [
    "PLAN_DISCUSS_DIRECTIVE",
    "PLAN_EXECUTE_SUPERVISOR_INSTRUCTIONS",
    "PLAN_MAKE_DIRECTIVE_ARTIFACTS",
    "PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS",
    "PlanDiscussSupervisor",
    "PlanExecuteScheduler",
    "PlanExecuteSupervisor",
    "PlanMakeSupervisor",
    "PlanPhaseScheduler",
    "format_supervisory_directive",
    "is_plan_supervision_active",
    "parse_plan_execute_verdict",
]
