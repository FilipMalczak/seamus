"""Chat-mode intent supervision: prompt-prep and directive daemons."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from seamus.config.models import ChatSupervisionConfig
from seamus.domain.entities import Thread
from seamus.domain.modes import ModeName
from seamus.harness.execution_context import format_supervision_window
from seamus.harness.supervision import (
    ScheduleContext,
    ScheduleDefer,
    SupervisionContext,
    SupervisionResult,
    format_supervisory_directive,
)

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_VALID_ASSESSMENTS: frozenset[str] = frozenset({"on_track", "drifting", "reorient", "wrap_up"})
_DEFER_NEXT_USER_MESSAGE = "next_user_message"

CHAT_SUPERVISION_DIRECTIVE_HEADER = "**Supervision checkpoint (Chat):**"

CHAT_PROMPT_PREP_INSTRUCTIONS = (
    "You maintain the Supervisor Prompt for a long-running chat conversation with an "
    "autonomous software engineering agent. The chat does not auto-switch threads, so the "
    "user's real goal can drift; the Supervisor Prompt is the explicit goal anchor another "
    "supervisor daemon uses to detect drift.\n\n"
    "Read the full conversation transcript, the current Supervisor Prompt, and the previous "
    "prompt-prep checkpoint. Decide three joined things:\n"
    "1. What does the user actually want right now? Summarize it as `supervisor_prompt`: a "
    "short, imperative instruction addressed to the supervising agent (not to the user), "
    "grounded strictly in what the user said.\n"
    "2. Do you know enough to supervise? Use `needs_more_context` when no actionable goal has "
    "been stated yet (greetings, small talk, or the user is still asking questions). Use `ready` "
    "only when there is a concrete goal the agent should work toward.\n"
    "3. How often should this be re-checked? Set `next_check` to an integer number of completed "
    'agent inferences before the next prompt prep, or `"next_user_message"` to wait until the '
    "user speaks again. Set `supervision_adjustment_pct` to shift the supervisor's base cadence "
    "up or down, within the bounded percentage stated in the payload (negative = more "
    "frequent).\n\n"
    "Return ONLY a single strict JSON object with this schema:\n"
    "{\n"
    '  "status": "ready | needs_more_context",\n'
    '  "goal_summary": "<one sentence describing the current user goal>",\n'
    '  "supervisor_prompt": "<short imperative anchor or null>",\n'
    '  "change_reason": "<one sentence explaining what changed, or empty string>",\n'
    '  "next_check": "<integer or \\"next_user_message\\">",\n'
    '  "supervision_adjustment_pct": "<integer within the bounded percentage>"\n'
    "}\n\n"
    "Rules:\n"
    "- Never invent goals, files, or requirements the user did not state or clearly imply.\n"
    "- When in doubt, prefer `needs_more_context` over guessing.\n"
    "- Never silently widen or narrow the user's original request; record any change of intent "
    "in `change_reason`.\n"
    "- Keep `supervisor_prompt` under four sentences and free of conversational filler."
)

CHAT_SUPERVISOR_INSTRUCTIONS = (
    "You are the Chat Supervisor for an autonomous software engineering agent in a long-running "
    "chat conversation. The Supervisor Prompt states what the user actually wants and what must "
    "be protected.\n\n"
    "Review the activity since the previous checkpoint against the Supervisor Prompt and stay "
    "SILENT when the agent is following the user's intent. Intervene with one concise, concrete "
    "directive only when the agent is:\n"
    "- 'drifting': working on something the user did not ask for, or losing the stated goal.\n"
    "- 'reorient': the user changed direction and the work no longer matches the goal anchor.\n"
    "- 'wrap_up': the goal is met and the agent should stop, summarize, and confirm.\n\n"
    "Return ONLY a single strict JSON object with this schema:\n"
    "{\n"
    '  "assessment": "on_track | drifting | reorient | wrap_up",\n'
    '  "issue_summary": "<1-sentence factual summary or empty string>",\n'
    '  "directive": "<concise, actionable, goal-grounded directive or null>"\n'
    "}\n\n"
    "Rules:\n"
    '- Set "directive" to null whenever "assessment" is "on_track".\n'
    "- Never invent requirements the Supervisor Prompt does not contain.\n"
    "- Keep directives under 4 sentences and address the agent directly."
)


def is_chat_supervision_active(thread: Thread | None, config: ChatSupervisionConfig) -> bool:
    """Return True when Chat-mode intent supervision is active for ``thread``."""
    return thread is not None and thread.mode == ModeName.CHAT.value and config.enabled


def _extract_json_object(raw_output: str | None) -> dict[str, Any] | None:
    if not raw_output or not raw_output.strip():
        return None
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
        return None
    return parsed if isinstance(parsed, dict) else None


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_chat_prep_verdict(raw_output: str | None) -> dict[str, Any]:
    """Parse structured JSON from ``ChatPromptPrepSupervisor`` with safe fallback."""
    default: dict[str, Any] = {
        "status": "needs_more_context",
        "goal_summary": "",
        "supervisor_prompt": None,
        "change_reason": "",
        "next_check": None,
        "supervision_adjustment_pct": 0,
    }
    parsed = _extract_json_object(raw_output)
    if parsed is None:
        return default

    raw_status = str(parsed.get("status") or "").strip().lower()
    status = raw_status if raw_status in ("ready", "needs_more_context") else "needs_more_context"

    raw_prompt = parsed.get("supervisor_prompt")
    supervisor_prompt: str | None = (
        str(raw_prompt).strip() if raw_prompt is not None and str(raw_prompt).strip() else None
    )
    if status == "ready" and supervisor_prompt is None:
        status = "needs_more_context"

    goal_summary = str(parsed.get("goal_summary") or "").strip()
    change_reason = str(parsed.get("change_reason") or "").strip()

    raw_next_check = parsed.get("next_check")
    next_check: int | str | None = None
    if isinstance(raw_next_check, str):
        normalized = raw_next_check.strip().lower()
        if normalized == _DEFER_NEXT_USER_MESSAGE:
            next_check = _DEFER_NEXT_USER_MESSAGE
        else:
            coerced = _coerce_int(normalized)
            next_check = coerced if coerced is not None and coerced >= 1 else None
    else:
        coerced = _coerce_int(raw_next_check)
        next_check = coerced if coerced is not None and coerced >= 1 else None

    raw_pct = parsed.get("supervision_adjustment_pct")
    coerced_pct = _coerce_int(raw_pct)
    adjustment_pct = coerced_pct if coerced_pct is not None else 0

    return {
        "status": status,
        "goal_summary": goal_summary,
        "supervisor_prompt": supervisor_prompt,
        "change_reason": change_reason,
        "next_check": next_check,
        "supervision_adjustment_pct": adjustment_pct,
    }


def parse_chat_supervision_verdict(raw_output: str | None) -> dict[str, Any]:
    """Parse structured JSON from ``ChatSupervisionSupervisor`` with safe fallback."""
    default: dict[str, Any] = {
        "assessment": "on_track",
        "issue_summary": "",
        "directive": None,
    }
    parsed = _extract_json_object(raw_output)
    if parsed is None:
        return default

    raw_assessment = str(parsed.get("assessment") or "on_track").strip().lower()
    assessment = raw_assessment if raw_assessment in _VALID_ASSESSMENTS else "on_track"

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
        "issue_summary": issue_summary,
        "directive": directive,
    }


def _latest_record(results: tuple[SupervisionResult, ...], kind: str) -> dict[str, Any] | None:
    for res in reversed(results):
        if isinstance(res.record, dict) and res.record.get("kind") == kind:
            return res.record
    return None


def _chat_supervision_disabled(config: ChatSupervisionConfig) -> bool:
    return not config.enabled or not (config.model and config.model.strip())


class ChatPrepScheduler:
    """Schedules prompt prep on its own cadence, honouring explicit deferral."""

    def __init__(
        self,
        *,
        get_thread: Callable[[], Thread | None],
        get_config: Callable[[], ChatSupervisionConfig],
    ) -> None:
        self._get_thread = get_thread
        self._get_config = get_config

    def __call__(self, context: ScheduleContext, /) -> int | None | ScheduleDefer:
        thread = self._get_thread()
        if thread is None or thread.mode != ModeName.CHAT.value:
            return None
        cfg = self._get_config()
        if _chat_supervision_disabled(cfg):
            return None

        latest = _latest_record(context.previous_results, "chat_prep")
        if latest is None and context.inference_count == 0:
            return 0
        if latest is not None:
            next_check = latest.get("next_check")
            if next_check == _DEFER_NEXT_USER_MESSAGE:
                return ScheduleDefer.NEXT_USER_MESSAGE
            coerced = _coerce_int(next_check)
            if coerced is not None and coerced >= 1:
                return coerced
        return cfg.prep_interval


class ChatSupervisionScheduler:
    """Schedules the directive supervisor relative to the latest prompt-prep verdict."""

    def __init__(
        self,
        *,
        get_thread: Callable[[], Thread | None],
        get_config: Callable[[], ChatSupervisionConfig],
    ) -> None:
        self._get_thread = get_thread
        self._get_config = get_config

    def __call__(self, context: ScheduleContext, /) -> int | None | ScheduleDefer:
        thread = self._get_thread()
        if thread is None or thread.mode != ModeName.CHAT.value:
            return None
        cfg = self._get_config()
        if _chat_supervision_disabled(cfg):
            return None

        prep = _latest_record(context.previous_results, "chat_prep")
        prompt_ready = bool(
            prep is not None and prep.get("status") == "ready" and prep.get("supervisor_prompt")
        )
        base = cfg.interval
        if base is None:
            return None
        if not prompt_ready:
            # The supervisor itself short-circuits without an LLM call until a goal exists,
            # so polling keeps its cadence warm and lets it start as soon as prep is ready.
            return base
        assert prep is not None

        last_supervision = _latest_record(context.previous_results, "chat_supervisor")
        if last_supervision is None or last_supervision.get("supervisor_prompt") != prep.get(
            "supervisor_prompt"
        ):
            # Verify a freshly authored or changed goal anchor right away.
            return 1

        bound = cfg.max_adjustment_pct
        pct = _coerce_int(prep.get("supervision_adjustment_pct")) or 0
        pct = max(-bound, min(bound, pct))
        return max(1, round(base * (1 + pct / 100)))


class ChatPromptPrepSupervisor:
    """Daemon that keeps the chat Supervisor Prompt in sync with the user's intent."""

    def __init__(
        self,
        *,
        get_transcript: Callable[[], str],
        invoke_llm: Callable[[str, str], Awaitable[str]],
        get_config: Callable[[], ChatSupervisionConfig],
        is_active: Callable[[], bool] | None = None,
        on_record: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._get_transcript = get_transcript
        self._invoke_llm = invoke_llm
        self._get_config = get_config
        self._is_active = is_active
        self._on_record = on_record

    def _build_payload(self, context: SupervisionContext, prior: dict[str, Any] | None) -> str:
        transcript = self._get_transcript()
        window_text = format_supervision_window(context.messages)
        if prior is not None:
            prior_prompt = prior.get("supervisor_prompt") or "(none)"
            prior_status = prior.get("status") or "needs_more_context"
            prior_goal = prior.get("goal_summary") or "(none)"
        else:
            prior_prompt = "(none)"
            prior_status = "(none)"
            prior_goal = "(none)"
        cfg = self._get_config()
        return (
            f"Inference Count: {context.inference_count}\n\n"
            f"Max adjustment %: {cfg.max_adjustment_pct}\n\n"
            f"Current Supervisor Prompt:\n{prior_prompt}\n\n"
            f"Previous Status: {prior_status}\n"
            f"Previous Goal Summary: {prior_goal}\n\n"
            f"Conversation Transcript:\n{transcript}\n\n"
            f"Activity Since Previous Checkpoint:\n{window_text}"
        )

    async def __call__(self, context: SupervisionContext, /) -> SupervisionResult:
        if self._is_active is not None and not self._is_active():
            return SupervisionResult(
                directive=None,
                record={
                    "kind": "chat_prep",
                    "inference_count": context.inference_count,
                    "skipped": "inactive",
                },
            )

        prior = _latest_record(context.previous_results, "chat_prep")
        payload = await asyncio.to_thread(self._build_payload, context, prior)
        try:
            raw = await self._invoke_llm(CHAT_PROMPT_PREP_INSTRUCTIONS, payload)
        except Exception as exc:
            logger.warning("ChatPromptPrepSupervisor daemon call failed: %s", exc)
            record: dict[str, Any] = {
                "kind": "chat_prep",
                "inference_count": context.inference_count,
                # Carry the previous verdict forward so a transient failure cannot
                # disarm the directive supervisor or un-anchor the chat.
                "status": (prior or {}).get("status", "needs_more_context"),
                "error": str(exc)[:200],
                "supervisor_prompt": (prior or {}).get("supervisor_prompt"),
                "goal_summary": (prior or {}).get("goal_summary", ""),
                "change_reason": "",
                "next_check": (prior or {}).get("next_check"),
                "supervision_adjustment_pct": 0,
            }
            if self._on_record is not None:
                self._on_record(record)
            return SupervisionResult(directive=None, record=record)

        verdict = parse_chat_prep_verdict(raw)
        supervisor_prompt = verdict["supervisor_prompt"]
        if verdict["status"] != "ready":
            supervisor_prompt = (prior or {}).get("supervisor_prompt")

        record = {
            "kind": "chat_prep",
            "inference_count": context.inference_count,
            "status": verdict["status"],
            "goal_summary": verdict["goal_summary"] or (prior or {}).get("goal_summary", ""),
            "supervisor_prompt": supervisor_prompt,
            "change_reason": verdict["change_reason"],
            "next_check": verdict["next_check"],
            "supervision_adjustment_pct": verdict["supervision_adjustment_pct"],
        }
        if self._on_record is not None:
            self._on_record(record)
        return SupervisionResult(directive=None, record=record)


class ChatSupervisionSupervisor:
    """Daemon that emits a directive only when chat activity drifts from the goal anchor."""

    def __init__(
        self,
        *,
        invoke_llm: Callable[[str, str], Awaitable[str]],
        get_config: Callable[[], ChatSupervisionConfig],
        is_active: Callable[[], bool] | None = None,
        on_directive: Callable[[str], Awaitable[None]] | None = None,
        on_record: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._invoke_llm = invoke_llm
        self._get_config = get_config
        self._is_active = is_active
        self._on_directive = on_directive
        self._on_record = on_record

    def _build_payload(
        self, context: SupervisionContext, prep: dict[str, Any], prior: dict[str, Any] | None
    ) -> str:
        window_text = format_supervision_window(context.messages)
        prior_text = (
            json.dumps(
                {
                    "assessment": prior.get("assessment"),
                    "issue_summary": prior.get("issue_summary"),
                    "previous_directive": prior.get("directive"),
                },
                default=str,
            )
            if prior is not None
            else "(first checkpoint)"
        )
        return (
            f"Inference Count: {context.inference_count}\n\n"
            f"Supervisor Prompt:\n{prep.get('supervisor_prompt')}\n\n"
            f"Goal Summary: {prep.get('goal_summary') or '(none)'}\n\n"
            f"Previous Supervision Checkpoint:\n{prior_text}\n\n"
            f"Activity Since Previous Checkpoint:\n{window_text}"
        )

    async def __call__(self, context: SupervisionContext, /) -> SupervisionResult:
        prep = _latest_record(context.previous_results, "chat_prep")
        prompt_ready = bool(
            prep is not None and prep.get("status") == "ready" and prep.get("supervisor_prompt")
        )
        if (
            (self._is_active is not None and not self._is_active())
            or _chat_supervision_disabled(self._get_config())
            or not prompt_ready
            or not context.messages
        ):
            return SupervisionResult(directive=None, record=None)

        assert prep is not None
        prior = _latest_record(context.previous_results, "chat_supervisor")
        payload = await asyncio.to_thread(self._build_payload, context, prep, prior)
        try:
            raw = await self._invoke_llm(CHAT_SUPERVISOR_INSTRUCTIONS, payload)
        except Exception as exc:
            logger.warning("ChatSupervisionSupervisor daemon call failed: %s", exc)
            record: dict[str, Any] = {
                "kind": "chat_supervisor",
                "inference_count": context.inference_count,
                "assessment": "on_track",
                "issue_summary": "",
                "directive": None,
                "supervisor_prompt": prep.get("supervisor_prompt"),
                "goal_summary": prep.get("goal_summary", ""),
                "prep_inference_count": prep.get("inference_count"),
                "error": str(exc)[:200],
            }
            if self._on_record is not None:
                self._on_record(record)
            return SupervisionResult(directive=None, record=record)

        verdict = parse_chat_supervision_verdict(raw)
        raw_directive: str | None = verdict["directive"]
        directive: str | None = None
        if raw_directive:
            directive = format_supervisory_directive(
                raw_directive
                if raw_directive.startswith(CHAT_SUPERVISION_DIRECTIVE_HEADER)
                else f"{CHAT_SUPERVISION_DIRECTIVE_HEADER}\n{raw_directive}"
            )
            if self._on_directive is not None:
                await self._on_directive(directive)

        record = {
            "kind": "chat_supervisor",
            "inference_count": context.inference_count,
            "assessment": verdict["assessment"],
            "issue_summary": verdict["issue_summary"],
            "directive": directive,
            "supervisor_prompt": prep.get("supervisor_prompt"),
            "goal_summary": prep.get("goal_summary", ""),
            "prep_inference_count": prep.get("inference_count"),
        }
        if self._on_record is not None:
            self._on_record(record)
        return SupervisionResult(directive=directive, record=record)


__all__ = [
    "CHAT_PROMPT_PREP_INSTRUCTIONS",
    "CHAT_SUPERVISION_DIRECTIVE_HEADER",
    "CHAT_SUPERVISOR_INSTRUCTIONS",
    "ChatPrepScheduler",
    "ChatPromptPrepSupervisor",
    "ChatSupervisionScheduler",
    "ChatSupervisionSupervisor",
    "format_supervisory_directive",
    "is_chat_supervision_active",
    "parse_chat_prep_verdict",
    "parse_chat_supervision_verdict",
]
