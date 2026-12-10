"""Plan-mode supervision implementations built on SupervisionMiddleware."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from seamus.config.models import ArtifactsImplementation
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import Thread
from seamus.domain.modes import ModeName, PlanPhase
from seamus.harness.supervision import (
    ScheduleContext,
    SupervisionContext,
    SupervisionResult,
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


def format_supervision_directive_for_transport(directive: str) -> str:
    """Prefix a supervision directive with ``SYNTHETIC_MESSAGE_INDICATOR`` for UI transport only.

    The directive injected into the LLM conversation remains plain text without the prefix.
    """
    if directive.startswith(SYNTHETIC_MESSAGE_INDICATOR):
        return directive
    return f"{SYNTHETIC_MESSAGE_INDICATOR} {directive}"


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


__all__ = [
    "PLAN_DISCUSS_DIRECTIVE",
    "PLAN_MAKE_DIRECTIVE_ARTIFACTS",
    "PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS",
    "PlanDiscussSupervisor",
    "PlanMakeSupervisor",
    "PlanPhaseScheduler",
    "format_supervision_directive_for_transport",
]
