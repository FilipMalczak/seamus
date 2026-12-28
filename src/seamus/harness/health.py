"""Session health tracking, stall signal detectors, recovery ladder, and middleware."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.agents.middleware.types import AgentState, ToolCallRequest
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel, Field

from seamus.config.models import HealthMode, SessionHealthConfig
from seamus.domain.tool_events import ACTIVE_TOOL_EXECUTION, EARLY_TOOL_RESULT_EVENT
from seamus.harness.supervision import (
    SUPERVISION_DIRECTIVE_KWARG,
    format_supervisory_directive,
    has_pending_tool_calls,
)

logger = logging.getLogger(__name__)

# Pure read-only inspection tools do not advance workspace files and should not
# count toward workspace stagnation when an agent is legitimately reading context.
READ_ONLY_INSPECTION_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "ls",
        "glob",
        "grep",
        "web_search",
        "fetch_web_page",
        "load_skill",
        "unload_skill",
    }
)

# Successful mutating file tools return boilerplate confirmations (e.g. "Successfully
# replaced 1 instance(s)...") that look identical across distinct edits to the same file.
MUTATING_FILE_TOOLS: frozenset[str] = frozenset({"edit_file", "write_file", "delete"})

# Mode/artifact/planning control tools should never be temporarily banned by R6.
EXEMPT_FROM_TOOL_BAN: frozenset[str] = frozenset(
    {
        "make_questionnaire",
        "make_form",
        "make_plan",
        "update_plan",
        "edit_plan",
        "make_artifact",
        "wait_for_click",
        "plan",
        "start_executing",
        "resume_discussing",
        "enter_plan_mode",
        "create_todo_item",
        "edit_todo_item",
        "delete_todo_item",
        "write_todos",
    }
)

_EMPTY_TURN_EXEMPT_TOOLS: frozenset[str] = frozenset(
    {
        "make_questionnaire",
        "make_form",
        "make_plan",
        "make_artifact",
        "wait_for_click",
        "plan",
        "start_executing",
        "resume_discussing",
        "enter_plan_mode",
    }
)

_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_TMP_PATH_RE = re.compile(r"/tmp/[^\s\"']+")
_LINE_NUM_RE = re.compile(r":\d+(?::\d+)?")
_WS_RE = re.compile(r"\s+")

_QUOTA_TERMS = (
    "quota",
    "billing",
    "insufficient",
    "credit",
    "balance",
    "out of cash",
    "payment",
    "exceeded your current quota",
)

_TRANSIENT_CLASS_NAMES = frozenset(
    {
        "APITimeoutError",
        "APIConnectionError",
        "TimeoutError",
        "ConnectError",
        "ReadTimeout",
        "ConnectTimeout",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "BadGatewayError",
        "GatewayTimeoutError",
    }
)

_PERMANENT_CLASS_NAMES = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
        "BadRequestError",
        "UnprocessableEntityError",
        "NotFoundError",
        "SteerableQueueEmptyError",
    }
)


class ErrorDisposition(StrEnum):
    """Tri-state error disposition for runtime exceptions and provider failures."""

    TRANSIENT = "transient"
    PERMANENT = "permanent"
    AMBIGUOUS = "ambiguous"


class SignalFamily(StrEnum):
    """High-level stall and failure taxonomy."""

    INFRA_TRANSIENT = "infra_transient"
    MODEL_LOOP = "model_loop"
    PROGRESS_STAGNATION = "progress_stagnation"
    USER_INTENT_STALL = "user_intent_stall"


class SignalKind(StrEnum):
    """Specific deterministic detector signal identifiers."""

    TRANSIENT_PROVIDER_ERROR = "transient_provider_error"
    PERMANENT_PROVIDER_ERROR = "permanent_provider_error"
    AMBIGUOUS_EXECUTION_ERROR = "ambiguous_execution_error"
    IDENTICAL_TOOL_CALL = "identical_tool_call"
    IDENTICAL_TOOL_OUTPUT = "identical_tool_output"
    TOOL_ERROR_CLUSTER = "tool_error_cluster"
    SAME_MISTAKE_SIGNATURE = "same_mistake_signature"
    WORKSPACE_STAGNATION = "workspace_stagnation"
    CONTINUE_NEEDED = "continue_needed"


class ResponderKind(StrEnum):
    """Ordered recovery ladder responders."""

    BACKOFF_HOLD = "backoff_hold"
    EVIDENCE_NOTE = "evidence_note"
    TOOLKIT_SWAP = "toolkit_swap"
    CLEAN_POINT_RESEED = "clean_point_reseed"
    AUTO_CONTINUE = "auto_continue"
    PAUSE_CONSULT = "pause_consult"
    LLM_JUDGE = "llm_judge"


class HealthJudgeAction(StrEnum):
    """Structured actions returned by the Tier-N LLM Health Judge."""

    RETRY_CLEAN_POINT = "retry_clean_point"
    RETRY_WITH_RESEED = "retry_with_reseed"
    INJECT_GUIDANCE = "inject_guidance"
    PAUSE_CONSULT = "pause_consult"
    FAIL = "fail"


class HealthJudgeDecision(BaseModel):
    """Structured verdict produced by the Tier-N LLM Health Judge."""

    action: HealthJudgeAction
    reason: str = ""
    guidance_note: str | None = None
    delay_seconds: float = Field(default=0.0, ge=0.0, le=15.0)


class StallSignal(BaseModel):
    """Structured signal emitted when a detector trips."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    family: SignalFamily
    kind: SignalKind
    severity: Literal["info", "warning", "critical"] = "warning"
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class HealthIntervention(BaseModel):
    """Record of an action taken (or observed) in response to a StallSignal."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    signal_id: str
    responder: ResponderKind
    status: Literal[
        "applied",
        "succeeded",
        "failed",
        "observed_only",
        "skipped_budget",
    ]
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    resolved_at: str | None = None


@dataclass
class HealthActionDecision:
    """Output returned by SessionHealthSupervisor to the runner."""

    events: list[dict[str, Any]] = field(default_factory=list)
    request_drain: Literal["reseed", "pause", "judge"] | None = None
    drain_reason: str | None = None
    reseed_note: str | None = None
    auto_continue_message: str | None = None
    stall_signal: StallSignal | None = None


class HealthSnapshot(BaseModel):
    """Live session health snapshot exposed via SSE, API, and Inspector."""

    mode: HealthMode
    score: int
    status: Literal["healthy", "degraded", "intervening", "paused", "observe", "off"]
    resample_k: int = 0
    effective_seed: int | None = None
    seed_supported: bool = True
    active_guidance_notes: list[str] = Field(default_factory=list)
    temporary_disabled_tools: list[str] = Field(default_factory=list)
    interventions_this_attempt: int = 0
    max_interventions_per_attempt: int = 4
    reseed_forks_this_session: int = 0
    max_reseed_forks_per_session: int = 3
    transient_retries_this_session: int = 0
    max_transient_retries: int = 2
    judge_interventions_this_session: int = 0
    max_judge_interventions_per_session: int = 3
    active_signals_count: int = 0
    incidents: list[dict[str, Any]] = Field(default_factory=list)


def derive_session_seed(session_id: UUID, resample_k: int = 0) -> int:
    """Derive a deterministic 31-bit non-negative seed from session UUID and resample index."""
    k = max(0, int(resample_k))
    digest = hashlib.sha256(f"{session_id}:resample:{k}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def canonicalize_tool_args(args: Any) -> str:
    """Return a short deterministic SHA-256 hex digest for tool arguments."""
    try:
        serialized = json.dumps(args or {}, sort_keys=True, ensure_ascii=True, default=str)
    except Exception:
        serialized = str(args)
    return hashlib.sha256(serialized.encode("utf-8", errors="replace")).hexdigest()[:12]


def normalize_tool_output(text: Any) -> tuple[str, str]:
    """Normalize tool output by stripping volatile tokens; return ``(hash12, excerpt)``."""
    raw = str(text or "")
    cleaned = _ISO_TS_RE.sub("<TS>", raw)
    cleaned = _TMP_PATH_RE.sub("<TMP>", cleaned)
    cleaned = _HEX_ADDR_RE.sub("<HEX>", cleaned)
    cleaned = _LINE_NUM_RE.sub(":<N>", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    if len(cleaned) > 4000:
        cleaned = cleaned[:4000]
    digest = hashlib.sha256(cleaned.encode("utf-8", errors="replace")).hexdigest()[:12]
    excerpt = cleaned[:160] + ("..." if len(cleaned) > 160 else "")
    return digest, excerpt


def infer_tool_result_is_error(event: Any, result_text: str) -> bool:
    """Infer whether a TOOL_CALL_RESULT event represents a tool failure."""
    explicit = getattr(event, "is_error", None)
    if explicit is None and isinstance(event, Mapping):
        explicit = event.get("is_error")
    if explicit:
        return True
    status = getattr(event, "status", None)
    if status is None and isinstance(event, Mapping):
        status = event.get("status")
    if str(status or "").lower() == "error":
        return True
    stripped = result_text.lstrip()
    if stripped.startswith("Error:"):
        return True
    if "[Command failed with exit code " in result_text:
        return True
    return False


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int):
            return sc
    return None


def is_seed_unsupported_error(exc: BaseException) -> bool:
    """Return True if an upstream provider error explicitly rejects the ``seed`` parameter."""
    status = _extract_status_code(exc)
    cls_name = type(exc).__name__
    msg = str(exc).lower()
    if (status == 400 or cls_name == "BadRequestError") and "seed" in msg:
        return any(
            term in msg
            for term in (
                "unsupported",
                "unknown",
                "unexpected",
                "not supported",
                "not allowed",
                "unrecognized",
                "extra inputs are not permitted",
                "invalid",
            )
        )
    return False


def classify_provider_error(
    exc: BaseException | None,
    *,
    error_type: str | None = None,
    error_message: str | None = None,
    status_code: int | None = None,
) -> tuple[ErrorDisposition, str]:
    """Classify a model/runner failure into TRANSIENT, PERMANENT, or AMBIGUOUS."""
    cls_name = error_type or (type(exc).__name__ if exc is not None else "UnknownError")
    raw_msg = error_message if error_message is not None else (str(exc) if exc is not None else "")
    msg_lower = raw_msg.lower()
    status = (
        status_code if status_code is not None else (_extract_status_code(exc) if exc else None)
    )

    if any(term in msg_lower for term in _QUOTA_TERMS):
        return ErrorDisposition.PERMANENT, f"Quota/billing error ({cls_name})"

    if cls_name in _PERMANENT_CLASS_NAMES or status in (400, 401, 402, 403, 404, 422):
        return ErrorDisposition.PERMANENT, f"Non-transient error ({cls_name}, status={status})"

    if status in (408, 429, 500, 502, 503, 504):
        return ErrorDisposition.TRANSIENT, f"HTTP {status} ({cls_name})"

    if cls_name in _TRANSIENT_CLASS_NAMES or (exc is not None and isinstance(exc, TimeoutError)):
        return ErrorDisposition.TRANSIENT, f"Transient exception ({cls_name})"

    if any(
        term in msg_lower
        for term in (
            "rate limit",
            "timed out",
            "timeout",
            "connection reset",
            "temporarily unavailable",
            "service unavailable",
            "bad gateway",
        )
    ):
        return ErrorDisposition.TRANSIENT, f"Transient message ({cls_name})"

    return ErrorDisposition.AMBIGUOUS, f"Unclassified error ({cls_name})"


def classify_transient_provider_error(exc: BaseException) -> tuple[bool, str]:
    """Return ``(is_transient, short_reason)`` for a model invocation exception."""
    disp, reason = classify_provider_error(exc)
    return disp == ErrorDisposition.TRANSIENT, reason


@dataclass
class _ToolRecord:
    tool_name: str
    args_hash: str
    output_hash: str
    output_excerpt: str
    is_error: bool
    is_read_only: bool


class SessionHealthSupervisor:
    """Per-session deterministic stall detector, recovery ladder, and EWMA projector."""

    def __init__(
        self,
        *,
        session_id: UUID,
        config: SessionHealthConfig,
        resample_k: int = 0,
        reseed_forks_this_session: int = 0,
        transient_retries_this_session: int = 0,
        judge_interventions_this_session: int = 0,
    ) -> None:
        self.session_id = session_id
        self.config = config.model_copy(deep=True)
        self.resample_k = max(0, int(resample_k))
        self.score: float = 100.0
        self.seed_supported: bool = True

        self._tool_history: deque[_ToolRecord] = deque(maxlen=64)
        self._last_workspace_sha: str | None = None
        self._workspace_stagnation_turns: int = 0
        self._consecutive_empty_continues: int = 0
        self._calls_seen: int = 0

        self._active_guidance: dict[str, str] = {}
        self._pending_directives: deque[str] = deque()
        self._active_signal_ids: dict[str, str] = {}
        self._temporary_disabled_tools: dict[str, int] = {}
        self._escalation_stage: dict[str, int] = {}
        self._last_fired_call_index: dict[str, int] = {}

        self.interventions_this_attempt: int = 0
        self.reseed_forks_this_session: int = max(0, int(reseed_forks_this_session))
        self.transient_retries_this_session: int = max(0, int(transient_retries_this_session))
        self.judge_interventions_this_session: int = max(0, int(judge_interventions_this_session))
        self.paused_by_health: bool = False
        self._incidents: deque[dict[str, Any]] = deque(maxlen=100)

    def effective_seed(self) -> int | None:
        """Return the active deterministic seed if health tracking is enabled and supported."""
        if self.config.mode == HealthMode.OFF or not self.seed_supported:
            return None
        return derive_session_seed(self.session_id, self.resample_k)

    def update_config(
        self,
        config: SessionHealthConfig,
        *,
        resample_k: int | None = None,
    ) -> None:
        """Apply updated health configuration live without resetting attempt metrics."""
        self.config = config.model_copy(deep=True)
        if resample_k is not None:
            self.resample_k = max(0, int(resample_k))
        if self.config.mode != HealthMode.ACTIVE:
            self._temporary_disabled_tools.clear()
            self._active_guidance.clear()
            self._pending_directives.clear()
            self._active_signal_ids.clear()

    def reset_for_new_attempt(
        self,
        *,
        resample_k: int,
        reseed_forks_this_session: int | None = None,
        transient_retries_this_session: int | None = None,
        judge_interventions_this_session: int | None = None,
        initial_guidance: str | None = None,
    ) -> None:
        """Reset attempt-scoped counters when switching to a newly forked Attempt."""
        self.resample_k = max(0, int(resample_k))
        if reseed_forks_this_session is not None:
            self.reseed_forks_this_session = max(0, int(reseed_forks_this_session))
        if transient_retries_this_session is not None:
            self.transient_retries_this_session = max(0, int(transient_retries_this_session))
        if judge_interventions_this_session is not None:
            self.judge_interventions_this_session = max(0, int(judge_interventions_this_session))
        self.score = 100.0
        self._tool_history.clear()
        self._workspace_stagnation_turns = 0
        self._consecutive_empty_continues = 0
        self._calls_seen = 0
        self._active_guidance.clear()
        self._pending_directives.clear()
        self._active_signal_ids.clear()
        self._temporary_disabled_tools.clear()
        self._escalation_stage.clear()
        self._last_fired_call_index.clear()
        self.interventions_this_attempt = 0
        self.paused_by_health = False
        if initial_guidance:
            cleaned = initial_guidance.strip()
            if cleaned:
                self._active_guidance["reseed_carryover"] = cleaned
                self._enqueue_directive(
                    _format_health_directive_body("Recovery Carryover", cleaned)
                )

    def mark_seed_unsupported(self, reason: str) -> dict[str, Any]:
        """Disable upstream ``seed`` transmission after a provider 400 rejection."""
        self.seed_supported = False
        sig = StallSignal(
            family=SignalFamily.INFRA_TRANSIENT,
            kind=SignalKind.TRANSIENT_PROVIDER_ERROR,
            severity="info",
            summary="Provider rejected 'seed' parameter; disabled seed for this session.",
            evidence={"reason": reason},
        )
        ev = self._signal_to_event(sig)
        self._record_incident(ev)
        return ev

    def lift_tool_ban(self, tool_name: str) -> bool:
        """Manually remove a temporary tool ban."""
        existed = tool_name in self._temporary_disabled_tools
        self._temporary_disabled_tools.pop(tool_name, None)
        self._active_guidance.pop(f"ban:{tool_name}", None)
        return existed

    def clear_guidance(self) -> None:
        """Clear all active health guidance tracking and any undelivered directives."""
        self._active_guidance.clear()
        self._pending_directives.clear()
        self._active_signal_ids.clear()

    def apply_judge_guidance(self, note: str) -> None:
        """Queue Tier-N LLM Judge guidance as a supervision directive."""
        cleaned = note.strip()
        if cleaned:
            self._active_guidance["llm_judge"] = cleaned
            self._enqueue_directive(_format_health_directive_body("LLM Health Judge", cleaned))

    def _enqueue_directive(self, directive: str) -> None:
        """Queue a health directive for one-shot injection before the next model call."""
        cleaned = directive.strip()
        if cleaned and self.config.mode == HealthMode.ACTIVE:
            self._pending_directives.append(cleaned)

    def drain_pending_directives(self) -> list[str]:
        """Atomically drain queued health directives when in ACTIVE mode."""
        if self.config.mode != HealthMode.ACTIVE:
            self._pending_directives.clear()
            return []
        drained = list(self._pending_directives)
        self._pending_directives.clear()
        return drained

    def has_pending_directives(self) -> bool:
        """Return True if any health directives are queued for injection in ACTIVE mode."""
        return self.config.mode == HealthMode.ACTIVE and bool(self._pending_directives)

    def compute_backoff_delay(self, retry_index: int = 0) -> float:
        """Compute jittered exponential backoff delay in seconds for transient retry index."""
        base = max(0.0, float(self.config.backoff_base_seconds))
        return float(min(15.0, base * (2 ** max(0, retry_index)) * random.uniform(0.75, 1.25)))

    def get_active_guidance_notes(self) -> list[str]:
        """Return active guidance notes when in ACTIVE mode."""
        if self.config.mode != HealthMode.ACTIVE:
            return []
        return list(self._active_guidance.values())

    @property
    def temporary_disabled_tools(self) -> set[str]:
        """Return tool names currently under temporary attempt-scoped bans."""
        if self.config.mode != HealthMode.ACTIVE:
            return set()
        return set(self._temporary_disabled_tools.keys())

    def get_snapshot(self, *, is_session_paused: bool = False) -> HealthSnapshot:
        """Build a UI/API snapshot of current health state."""
        status: Literal["healthy", "degraded", "intervening", "paused", "observe", "off"]
        if self.config.mode == HealthMode.OFF:
            status = "off"
        elif self.paused_by_health or is_session_paused:
            status = "paused"
        elif self.config.mode == HealthMode.OBSERVE:
            status = "observe"
        elif self._active_guidance or self._temporary_disabled_tools:
            status = "intervening"
        elif self.score < 75.0:
            status = "degraded"
        else:
            status = "healthy"

        return HealthSnapshot(
            mode=self.config.mode,
            score=round(self.score),
            status=status,
            resample_k=self.resample_k,
            effective_seed=self.effective_seed(),
            seed_supported=self.seed_supported,
            active_guidance_notes=self.get_active_guidance_notes(),
            temporary_disabled_tools=sorted(self.temporary_disabled_tools),
            interventions_this_attempt=self.interventions_this_attempt,
            max_interventions_per_attempt=self.config.max_interventions_per_attempt,
            reseed_forks_this_session=self.reseed_forks_this_session,
            max_reseed_forks_per_session=self.config.max_reseed_forks_per_session,
            transient_retries_this_session=self.transient_retries_this_session,
            max_transient_retries=self.config.max_transient_retries,
            judge_interventions_this_session=self.judge_interventions_this_session,
            max_judge_interventions_per_session=self.config.judge.max_judge_interventions_per_session,
            active_signals_count=len(self._active_guidance) + len(self._temporary_disabled_tools),
            incidents=list(self._incidents),
        )

    def rehydrate_from_events(
        self,
        events: Sequence[Any],
        *,
        prior_reseed_count: int = 0,
        prior_transient_retries: int = 0,
        prior_judge_interventions: int = 0,
    ) -> None:
        """Restore score, budgets, and incident ledger from persisted thread events."""
        self.reseed_forks_this_session = max(self.reseed_forks_this_session, prior_reseed_count)
        self.transient_retries_this_session = max(
            self.transient_retries_this_session, prior_transient_retries
        )
        self.judge_interventions_this_session = max(
            self.judge_interventions_this_session, prior_judge_interventions
        )
        self.score = 100.0
        self.interventions_this_attempt = 0
        self._incidents.clear()
        seen_backoff = 0
        seen_judge = 0
        for raw_ev in events:
            ev = (
                raw_ev.model_dump(mode="json")
                if hasattr(raw_ev, "model_dump")
                else (dict(raw_ev) if isinstance(raw_ev, Mapping) else None)
            )
            if not ev:
                continue
            ev_type = str(ev.get("type") or "").upper()
            if ev_type.startswith("EVENTTYPE."):
                ev_type = ev_type[len("EVENTTYPE.") :]
            if ev_type == "HEALTH_SIGNAL":
                sev = str(ev.get("severity") or "warning")
                self._apply_score_penalty(sev)
                self._record_incident(ev)
            elif ev_type == "HEALTH_INTERVENTION":
                status = str(ev.get("status") or "")
                responder = str(ev.get("responder") or "")
                if status == "applied":
                    self.interventions_this_attempt += 1
                    if responder == ResponderKind.BACKOFF_HOLD.value:
                        seen_backoff += 1
                    elif responder == ResponderKind.LLM_JUDGE.value:
                        seen_judge += 1
                elif status == "succeeded":
                    self._apply_score_recovery()
                    if responder == ResponderKind.LLM_JUDGE.value:
                        seen_judge += 1
                self._record_incident(ev)
        self.transient_retries_this_session = max(self.transient_retries_this_session, seen_backoff)
        self.judge_interventions_this_session = max(
            self.judge_interventions_this_session, seen_judge
        )

    def _apply_score_penalty(self, severity: str) -> None:
        delta = 30.0 if severity == "critical" else (15.0 if severity == "warning" else 5.0)
        self.score = max(0.0, self.score - delta)

    def _apply_score_recovery(self) -> None:
        self.score = min(100.0, self.score + 0.08 * (100.0 - self.score))

    def _record_incident(self, ev: dict[str, Any]) -> None:
        self._incidents.append(ev)

    def _signal_to_event(self, signal: StallSignal) -> dict[str, Any]:
        return {
            "type": "HEALTH_SIGNAL",
            "id": f"hsig-{signal.id}",
            "signal_id": signal.id,
            "family": signal.family.value,
            "kind": signal.kind.value,
            "severity": signal.severity,
            "summary": signal.summary,
            "evidence": signal.evidence,
            "score": round(self.score),
            "mode": self.config.mode.value,
            "timestamp": signal.timestamp,
        }

    def _intervention_to_event(self, intervention: HealthIntervention) -> dict[str, Any]:
        return {
            "type": "HEALTH_INTERVENTION",
            "id": f"hint-{intervention.id}",
            "intervention_id": intervention.id,
            "signal_id": intervention.signal_id,
            "responder": intervention.responder.value,
            "status": intervention.status,
            "summary": intervention.summary,
            "details": intervention.details,
            "score": round(self.score),
            "mode": self.config.mode.value,
            "timestamp": intervention.timestamp,
            "resolved_at": intervention.resolved_at,
        }

    def _build_evidence_note(
        self,
        signal: StallSignal,
        *,
        available_tool_schemas: Mapping[str, Any] | None = None,
    ) -> str:
        ev = signal.evidence
        tool_name = ev.get("tool_name")
        facts = signal.summary
        constraint = "Do NOT repeat the exact same failing or unproductive invocation."
        options = "Inspect the failure evidence, adjust parameters, or try an alternative tool."

        if signal.kind == SignalKind.IDENTICAL_TOOL_CALL and tool_name:
            count = ev.get("count", 3)
            facts = f"Tool '{tool_name}' was called {count} times with identical arguments."
            constraint = (
                f"Do not call '{tool_name}' again with the same arguments; change parameters or "
                "choose a different approach."
            )
            schema_hint = _format_schema_options_hint(tool_name, available_tool_schemas)
            if schema_hint:
                options = schema_hint
        elif signal.kind == SignalKind.IDENTICAL_TOOL_OUTPUT:
            facts = f"The last {ev.get('count', 3)} tool calls produced identical output."
            constraint = "Stop repeating calls that yield the same unchanged output."
            options = "Change the target path, command arguments, or summarize what is blocked."
        elif signal.kind == SignalKind.SAME_MISTAKE_SIGNATURE:
            excerpt = ev.get("excerpt") or "identical failure"
            facts = f"The same error signature recurred {ev.get('count', 3)} times: {excerpt}"
            constraint = "Do not re-run the same failing command without modifying code or inputs."
            schema_hint = (
                _format_schema_options_hint(tool_name, available_tool_schemas)
                if isinstance(tool_name, str)
                else None
            )
            options = (
                schema_hint or "Read the failing line/module, fix the root cause, or ask the user."
            )
        elif signal.kind == SignalKind.TOOL_ERROR_CLUSTER:
            facts = (
                f"{ev.get('error_count', 4)} of the last {ev.get('window', 6)} tool calls failed."
            )
            constraint = "Pause rapid trial-and-error tool calls."
            options = "Verify paths, permissions, and tool schemas before the next call."
        elif signal.kind == SignalKind.WORKSPACE_STAGNATION:
            facts = (
                f"{ev.get('turns', 8)} consecutive execution/edit turns produced no workspace diff."
            )
            constraint = "Avoid further no-op cycles."
            options = (
                "Either apply concrete edits to the target files, verify why writes are not "
                "persisting, or conclude with a clear status report."
            )

        return f"FACTS: {facts} CONSTRAINT: {constraint} OPTIONS: {options}"

    def _resolve_recovered_interventions(
        self,
        *,
        rec: _ToolRecord,
        workspace_changed: bool,
        events: list[dict[str, Any]],
    ) -> None:
        if rec.is_error:
            return
        # Clean non-error progress tick: gently recover score and countdown temporary tool bans.
        self._apply_score_recovery()

        for banned_tool in list(self._temporary_disabled_tools.keys()):
            if banned_tool == rec.tool_name:
                continue
            remaining = self._temporary_disabled_tools[banned_tool] - 1
            if remaining <= 0:
                self._temporary_disabled_tools.pop(banned_tool, None)
                self._active_guidance.pop(f"ban:{banned_tool}", None)
                sig_id = self._active_signal_ids.pop(f"ban:{banned_tool}", None)
                if sig_id:
                    interv = HealthIntervention(
                        signal_id=sig_id,
                        responder=ResponderKind.TOOLKIT_SWAP,
                        status="succeeded",
                        summary=f"Restored '{banned_tool}' after clean progress.",
                        details={"tool_name": banned_tool},
                        resolved_at=datetime.now(UTC).isoformat(),
                    )
                    ev = self._intervention_to_event(interv)
                    events.append(ev)
                    self._record_incident(ev)
            else:
                self._temporary_disabled_tools[banned_tool] = remaining

        # Resolve active guidance if the agent used a genuinely different call.
        for key in list(self._active_guidance.keys()):
            if key in ("reseed_carryover", "llm_judge"):
                self._active_guidance.pop(key, None)
                continue
            if key.startswith("identical_call:"):
                parts = key.split(":", 2)
                if len(parts) == 3 and (parts[1] != rec.tool_name or parts[2] != rec.args_hash):
                    self._active_guidance.pop(key, None)
                    sig_id = self._active_signal_ids.pop(key, None)
                    self._escalation_stage.pop(key, None)
                    if sig_id:
                        interv = HealthIntervention(
                            signal_id=sig_id,
                            responder=ResponderKind.EVIDENCE_NOTE,
                            status="succeeded",
                            summary="Agent switched away from repeated call.",
                            resolved_at=datetime.now(UTC).isoformat(),
                        )
                        ev = self._intervention_to_event(interv)
                        events.append(ev)
                        self._record_incident(ev)
            elif key == SignalKind.WORKSPACE_STAGNATION.value and workspace_changed:
                self._active_guidance.pop(key, None)
                sig_id = self._active_signal_ids.pop(key, None)
                self._escalation_stage.pop(key, None)
                if sig_id:
                    interv = HealthIntervention(
                        signal_id=sig_id,
                        responder=ResponderKind.EVIDENCE_NOTE,
                        status="succeeded",
                        summary="Workspace changes resumed.",
                        resolved_at=datetime.now(UTC).isoformat(),
                    )
                    ev = self._intervention_to_event(interv)
                    events.append(ev)
                    self._record_incident(ev)
            elif key in (
                SignalKind.TOOL_ERROR_CLUSTER.value,
                SignalKind.SAME_MISTAKE_SIGNATURE.value,
                SignalKind.IDENTICAL_TOOL_OUTPUT.value,
            ):
                # Current tool call succeeded without error and didn't match previous output.
                if len(self._tool_history) >= 2:
                    prev = self._tool_history[-2]
                    if prev.output_hash != rec.output_hash:
                        self._active_guidance.pop(key, None)
                        sig_id = self._active_signal_ids.pop(key, None)
                        self._escalation_stage.pop(key, None)
                        if sig_id:
                            interv = HealthIntervention(
                                signal_id=sig_id,
                                responder=ResponderKind.EVIDENCE_NOTE,
                                status="succeeded",
                                summary="Tool execution recovered without repeating error/output.",
                                resolved_at=datetime.now(UTC).isoformat(),
                            )
                            ev = self._intervention_to_event(interv)
                            events.append(ev)
                            self._record_incident(ev)

    def on_tool_call_completed(
        self,
        *,
        tool_name: str,
        args: Any,
        result_text: str,
        is_error: bool,
        workspace_sha: str | None,
        mode: str,
        phase: str | None,
        available_tool_schemas: Mapping[str, Any] | None = None,
    ) -> HealthActionDecision:
        """Evaluate completed tool execution for loops, error clusters, and stagnation."""
        if self.config.mode == HealthMode.OFF:
            return HealthActionDecision()

        self._calls_seen += 1
        args_hash = canonicalize_tool_args(args)
        output_hash, output_excerpt = normalize_tool_output(result_text)
        is_read_only = tool_name in READ_ONLY_INSPECTION_TOOLS

        rec = _ToolRecord(
            tool_name=tool_name,
            args_hash=args_hash,
            output_hash=output_hash,
            output_excerpt=output_excerpt,
            is_error=is_error,
            is_read_only=is_read_only,
        )
        self._tool_history.append(rec)

        workspace_changed = False
        if workspace_sha is not None:
            if self._last_workspace_sha is None:
                self._last_workspace_sha = workspace_sha
            elif workspace_sha != self._last_workspace_sha:
                workspace_changed = True
                self._last_workspace_sha = workspace_sha
                self._workspace_stagnation_turns = 0

        if not is_read_only and tool_name not in EXEMPT_FROM_TOOL_BAN:
            if not workspace_changed:
                self._workspace_stagnation_turns += 1
        elif workspace_changed:
            self._workspace_stagnation_turns = 0

        decision = HealthActionDecision()
        self._resolve_recovered_interventions(
            rec=rec,
            workspace_changed=workspace_changed,
            events=decision.events,
        )

        # Evaluate detectors and pick the highest-priority newly tripped signal.
        candidates: list[tuple[int, str, StallSignal]] = []

        if self.config.loop_detection:
            # 1. Identical tool calls in sliding window
            win = list(self._tool_history)[-self.config.identical_call_window :]
            same_calls = [r for r in win if r.tool_name == tool_name and r.args_hash == args_hash]
            if len(same_calls) >= self.config.identical_call_threshold:
                stall_key = f"identical_call:{tool_name}:{args_hash}"
                candidates.append(
                    (
                        3,
                        stall_key,
                        StallSignal(
                            family=SignalFamily.MODEL_LOOP,
                            kind=SignalKind.IDENTICAL_TOOL_CALL,
                            severity="warning" if len(same_calls) < 5 else "critical",
                            summary=(
                                f"Repeated identical '{tool_name}' call "
                                f"({len(same_calls)}x in last {len(win)} calls)"
                            ),
                            evidence={
                                "tool_name": tool_name,
                                "args_hash": args_hash,
                                "count": len(same_calls),
                                "window": len(win),
                            },
                        ),
                    )
                )

            # 2. Identical consecutive tool outputs
            recent_outs = list(self._tool_history)[-self.config.identical_output_threshold :]
            distinct_successful_file_edits = (
                all(not r.is_error and r.tool_name in MUTATING_FILE_TOOLS for r in recent_outs)
                and len({(r.tool_name, r.args_hash) for r in recent_outs}) > 1
            )
            if (
                len(recent_outs) >= self.config.identical_output_threshold
                and output_excerpt
                and not distinct_successful_file_edits
                and all(r.output_hash == output_hash for r in recent_outs)
            ):
                stall_key = f"identical_output:{output_hash}"
                candidates.append(
                    (
                        2,
                        stall_key,
                        StallSignal(
                            family=SignalFamily.MODEL_LOOP,
                            kind=SignalKind.IDENTICAL_TOOL_OUTPUT,
                            severity="warning",
                            summary=(
                                f"Identical tool output repeated {len(recent_outs)}x consecutively"
                            ),
                            evidence={
                                "tool_name": tool_name,
                                "output_hash": output_hash,
                                "excerpt": output_excerpt,
                                "count": len(recent_outs),
                            },
                        ),
                    )
                )

            # 3. Tool error cluster in sliding window
            err_win = list(self._tool_history)[-self.config.tool_error_cluster_window :]
            err_count = sum(1 for r in err_win if r.is_error)
            if is_error and err_count >= self.config.tool_error_cluster_threshold:
                candidates.append(
                    (
                        2,
                        SignalKind.TOOL_ERROR_CLUSTER.value,
                        StallSignal(
                            family=SignalFamily.MODEL_LOOP,
                            kind=SignalKind.TOOL_ERROR_CLUSTER,
                            severity="critical" if err_count >= len(err_win) else "warning",
                            summary=(
                                f"Tool error cluster: {err_count}/{len(err_win)} "
                                "recent calls failed"
                            ),
                            evidence={
                                "tool_name": tool_name,
                                "error_count": err_count,
                                "window": len(err_win),
                            },
                        ),
                    )
                )

        if self.config.stagnation_detection:
            # 4. Same mistake signature across failing tool calls
            if is_error and output_excerpt:
                err_win = list(self._tool_history)[-10:]
                same_err = [r for r in err_win if r.is_error and r.output_hash == output_hash]
                if len(same_err) >= self.config.same_mistake_threshold:
                    stall_key = f"same_mistake:{output_hash}"
                    candidates.append(
                        (
                            3,
                            stall_key,
                            StallSignal(
                                family=SignalFamily.PROGRESS_STAGNATION,
                                kind=SignalKind.SAME_MISTAKE_SIGNATURE,
                                severity="critical" if len(same_err) >= 4 else "warning",
                                summary=(
                                    f"Same error signature repeated {len(same_err)}x "
                                    f"on '{tool_name}'"
                                ),
                                evidence={
                                    "tool_name": tool_name,
                                    "output_hash": output_hash,
                                    "excerpt": output_excerpt,
                                    "count": len(same_err),
                                },
                            ),
                        )
                    )

            # 5. Workspace stagnation (suppressed in plan/discuss and plan/make)
            planning_non_exec = mode == "plan" and phase in ("discuss", "make")
            if (
                not planning_non_exec
                and not is_read_only
                and self._workspace_stagnation_turns >= self.config.workspace_stagnation_turns
            ):
                candidates.append(
                    (
                        1,
                        SignalKind.WORKSPACE_STAGNATION.value,
                        StallSignal(
                            family=SignalFamily.PROGRESS_STAGNATION,
                            kind=SignalKind.WORKSPACE_STAGNATION,
                            severity="warning",
                            summary=(
                                f"Workspace unchanged across {self._workspace_stagnation_turns} "
                                "execution/edit turns"
                            ),
                            evidence={
                                "turns": self._workspace_stagnation_turns,
                                "workspace_sha": self._last_workspace_sha,
                            },
                        ),
                    )
                )

        if not candidates:
            return decision

        # Highest priority first
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, stall_key, signal = candidates[0]

        # Cooldown check: avoid firing on every single consecutive call for the same stall key
        cooldown = 2 if self.config.mode == HealthMode.ACTIVE else 3
        last_fired = self._last_fired_call_index.get(stall_key)
        if last_fired is not None and (self._calls_seen - last_fired) < cooldown:
            return decision
        self._last_fired_call_index[stall_key] = self._calls_seen

        self._apply_score_penalty(signal.severity)
        sig_ev = self._signal_to_event(signal)
        decision.events.append(sig_ev)
        self._record_incident(sig_ev)

        if self.config.mode == HealthMode.OBSERVE:
            would_responder = self._peek_next_responder(
                signal=signal,
                stall_key=stall_key,
                mode=mode,
                phase=phase,
            )
            interv = HealthIntervention(
                signal_id=signal.id,
                responder=would_responder,
                status="observed_only",
                summary=f"Observe mode: would trigger {would_responder.value}",
                details={"would_responder": would_responder.value},
            )
            int_ev = self._intervention_to_event(interv)
            decision.events.append(int_ev)
            self._record_incident(int_ev)
            return decision

        # ACTIVE mode triage ladder
        self._apply_ladder_responder(
            signal=signal,
            stall_key=stall_key,
            mode=mode,
            phase=phase,
            available_tool_schemas=available_tool_schemas,
            decision=decision,
        )
        return decision

    def _peek_next_responder(
        self,
        *,
        signal: StallSignal,
        stall_key: str,
        mode: str,
        phase: str | None,
    ) -> ResponderKind:
        stage = self._escalation_stage.get(stall_key, 0)
        if stage == 0 and self.config.allow_evidence_notes:
            return ResponderKind.EVIDENCE_NOTE
        tool_name = signal.evidence.get("tool_name")
        if (
            stage <= 1
            and self.config.allow_toolkit_swap
            and isinstance(tool_name, str)
            and tool_name not in EXEMPT_FROM_TOOL_BAN
            and signal.kind in (SignalKind.IDENTICAL_TOOL_CALL, SignalKind.TOOL_ERROR_CLUSTER)
        ):
            return ResponderKind.TOOLKIT_SWAP
        planning_non_exec = mode == "plan" and phase in ("discuss", "make")
        if (
            stage <= 2
            and not planning_non_exec
            and self.config.allow_clean_point_reseed
            and self.reseed_forks_this_session < self.config.max_reseed_forks_per_session
        ):
            return ResponderKind.CLEAN_POINT_RESEED
        return ResponderKind.PAUSE_CONSULT

    def _apply_ladder_responder(
        self,
        *,
        signal: StallSignal,
        stall_key: str,
        mode: str,
        phase: str | None,
        available_tool_schemas: Mapping[str, Any] | None,
        decision: HealthActionDecision,
    ) -> None:
        stage = self._escalation_stage.get(stall_key, 0)
        budget_left = self.interventions_this_attempt < self.config.max_interventions_per_attempt
        planning_non_exec = mode == "plan" and phase in ("discuss", "make")
        tool_name = signal.evidence.get("tool_name")

        # Stage 0: R2 EvidenceNote
        if stage == 0 and self.config.allow_evidence_notes and budget_left:
            note = self._build_evidence_note(signal, available_tool_schemas=available_tool_schemas)
            self._active_guidance[stall_key] = note
            self._enqueue_directive(
                _format_health_directive_body(_signal_directive_label(signal.kind), note)
            )
            self._active_signal_ids[stall_key] = signal.id
            self._escalation_stage[stall_key] = 1
            self.interventions_this_attempt += 1
            interv = HealthIntervention(
                signal_id=signal.id,
                responder=ResponderKind.EVIDENCE_NOTE,
                status="applied",
                summary="Queued corrective supervision directive",
                details={"guidance_note": note},
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            return

        # Stage 1: R6 ToolkitSwap (temporary tool ban for single offending non-exempt tool)
        can_ban_tool = (
            isinstance(tool_name, str)
            and tool_name not in EXEMPT_FROM_TOOL_BAN
            and tool_name not in self._temporary_disabled_tools
            and signal.kind
            in (
                SignalKind.IDENTICAL_TOOL_CALL,
                SignalKind.TOOL_ERROR_CLUSTER,
                SignalKind.SAME_MISTAKE_SIGNATURE,
            )
        )
        if stage <= 1 and self.config.allow_toolkit_swap and can_ban_tool and budget_left:
            assert isinstance(tool_name, str)
            self._temporary_disabled_tools[tool_name] = 2
            ban_note = (
                f"FACTS: Tool '{tool_name}' continued looping/failing after guidance. "
                f"CONSTRAINT: '{tool_name}' is temporarily disabled for the next 2 steps. "
                "OPTIONS: Use an alternative tool or report the blocker directly."
            )
            self._active_guidance[f"ban:{tool_name}"] = ban_note
            self._enqueue_directive(
                _format_health_directive_body(f"Temporary Tool Restriction: {tool_name}", ban_note)
            )
            self._active_signal_ids[f"ban:{tool_name}"] = signal.id
            self._escalation_stage[stall_key] = 2
            self.interventions_this_attempt += 1
            interv = HealthIntervention(
                signal_id=signal.id,
                responder=ResponderKind.TOOLKIT_SWAP,
                status="applied",
                summary=f"Temporarily disabled '{tool_name}' (2 clean steps)",
                details={"tool_name": tool_name, "guidance_note": ban_note},
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            return

        # Stage 2: R4-B + R5 CleanPointRetry + ResampleKick
        can_reseed = (
            not planning_non_exec
            and self.config.allow_clean_point_reseed
            and self.reseed_forks_this_session < self.config.max_reseed_forks_per_session
            and budget_left
        )
        if stage <= 2 and can_reseed:
            next_k = self.resample_k + 1
            next_seed = derive_session_seed(self.session_id, next_k)
            self._escalation_stage[stall_key] = 3
            self.interventions_this_attempt += 1
            carryover_note = self._build_evidence_note(
                signal, available_tool_schemas=available_tool_schemas
            )
            interv = HealthIntervention(
                signal_id=signal.id,
                responder=ResponderKind.CLEAN_POINT_RESEED,
                status="applied",
                summary=f"Forking clean-point retry with reseed k={next_k}",
                details={
                    "next_resample_k": next_k,
                    "next_seed": next_seed,
                    "guidance_note": carryover_note,
                },
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            decision.request_drain = "reseed"
            decision.drain_reason = signal.summary
            decision.reseed_note = carryover_note
            return

        # Stage 3 / Budget exhausted: consult Tier-N LLM Judge if enabled before pausing
        judge_cfg = self.config.judge
        if (
            judge_cfg.enabled
            and judge_cfg.invoke_before_pause
            and judge_cfg.model
            and self.judge_interventions_this_session
            < judge_cfg.max_judge_interventions_per_session
        ):
            self._escalation_stage[stall_key] = 4
            decision.request_drain = "judge"
            decision.drain_reason = signal.summary
            decision.stall_signal = signal
            return

        # Final deterministic safety stop: R7 PauseConsult
        if self.config.pause_on_exhausted:
            self.paused_by_health = True
            self._escalation_stage[stall_key] = 4
            interv = HealthIntervention(
                signal_id=signal.id,
                responder=ResponderKind.PAUSE_CONSULT,
                status="applied",
                summary="Paused session for operator review after intervention budget exhausted",
                details={
                    "interventions_this_attempt": self.interventions_this_attempt,
                    "reseed_forks_this_session": self.reseed_forks_this_session,
                },
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            decision.request_drain = "pause"
            decision.drain_reason = signal.summary
            return

        interv = HealthIntervention(
            signal_id=signal.id,
            responder=ResponderKind.PAUSE_CONSULT,
            status="skipped_budget",
            summary="Intervention budget exhausted (pause_on_exhausted disabled)",
        )
        ev = self._intervention_to_event(interv)
        decision.events.append(ev)
        self._record_incident(ev)

    def on_run_finished(
        self,
        *,
        had_error: bool,
        saw_text_since_last_non_text: bool,
        saw_artifact_since_last_non_text: bool,
        last_non_text_kind: str,
        last_tool_name: str | None,
        is_paused: bool,
        has_pending_transition: bool,
        has_pending_wait: bool,
    ) -> HealthActionDecision:
        """Detect F4 empty terminal turns and emit ContinueNeeded / AutoContinue."""
        if saw_text_since_last_non_text:
            self._consecutive_empty_continues = 0
            return HealthActionDecision()

        if self.config.mode == HealthMode.OFF or not self.config.auto_continue_empty_turn:
            return HealthActionDecision()

        if (
            had_error
            or is_paused
            or has_pending_transition
            or has_pending_wait
            or saw_artifact_since_last_non_text
            or last_non_text_kind == "none"
            or last_tool_name in _EMPTY_TURN_EXEMPT_TOOLS
        ):
            return HealthActionDecision()

        sig = StallSignal(
            family=SignalFamily.USER_INTENT_STALL,
            kind=SignalKind.CONTINUE_NEEDED,
            severity="warning",
            summary=(
                f"Inference ended without assistant text after {last_non_text_kind}"
                + (f" ({last_tool_name})" if last_tool_name else "")
            ),
            evidence={
                "last_non_text_kind": last_non_text_kind,
                "last_tool_name": last_tool_name,
                "consecutive_empty_continues": self._consecutive_empty_continues,
            },
        )
        self._apply_score_penalty(sig.severity)
        sig_ev = self._signal_to_event(sig)
        decision = HealthActionDecision(events=[sig_ev])
        self._record_incident(sig_ev)

        if self.config.mode == HealthMode.OBSERVE:
            interv = HealthIntervention(
                signal_id=sig.id,
                responder=ResponderKind.AUTO_CONTINUE,
                status="observed_only",
                summary="Observe mode: would send automatic continuation prompt",
                details={"would_responder": ResponderKind.AUTO_CONTINUE.value},
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            return decision

        if (
            self._consecutive_empty_continues < self.config.max_empty_continues
            and self.interventions_this_attempt < self.config.max_interventions_per_attempt
        ):
            self._consecutive_empty_continues += 1
            self.interventions_this_attempt += 1
            interv = HealthIntervention(
                signal_id=sig.id,
                responder=ResponderKind.AUTO_CONTINUE,
                status="applied",
                summary=(
                    f"Auto-continued empty terminal turn "
                    f"({self._consecutive_empty_continues}/{self.config.max_empty_continues})"
                ),
                details={"attempt_number": self._consecutive_empty_continues},
            )
            ev = self._intervention_to_event(interv)
            decision.events.append(ev)
            self._record_incident(ev)
            decision.auto_continue_message = format_supervisory_directive(
                _format_health_directive_body(
                    "Continue",
                    "Your previous turn ended without a final response after completing "
                    "tool/reasoning steps. Continue from where you left off and provide a "
                    "complete response or next action.",
                )
            )
            return decision

        interv = HealthIntervention(
            signal_id=sig.id,
            responder=ResponderKind.AUTO_CONTINUE,
            status="skipped_budget",
            summary="Auto-continue limit reached for consecutive empty turns",
            details={"max_empty_continues": self.config.max_empty_continues},
        )
        ev = self._intervention_to_event(interv)
        decision.events.append(ev)
        self._record_incident(ev)
        return decision

    def record_error_signal(
        self,
        disposition: ErrorDisposition,
        reason: str,
        *,
        status_code: int | None = None,
        error_type: str | None = None,
    ) -> StallSignal:
        """Create and record an F1 runtime/provider error signal across dispositions."""
        if disposition == ErrorDisposition.TRANSIENT:
            kind = SignalKind.TRANSIENT_PROVIDER_ERROR
            severity: Literal["info", "warning", "critical"] = "warning"
            summary = f"Transient provider failure: {reason}"
        elif disposition == ErrorDisposition.PERMANENT:
            kind = SignalKind.PERMANENT_PROVIDER_ERROR
            severity = "critical"
            summary = f"Permanent provider failure: {reason}"
        else:
            kind = SignalKind.AMBIGUOUS_EXECUTION_ERROR
            severity = "warning"
            summary = f"Unclassified execution failure: {reason}"
        sig = StallSignal(
            family=SignalFamily.INFRA_TRANSIENT,
            kind=kind,
            severity=severity,
            summary=summary,
            evidence={
                "disposition": disposition.value,
                "reason": reason,
                "status_code": status_code,
                "error_type": error_type,
            },
        )
        self._apply_score_penalty(sig.severity)
        self._record_incident(self._signal_to_event(sig))
        return sig

    def make_judge_intervention_event(
        self,
        signal: StallSignal,
        *,
        status: Literal["applied", "succeeded", "failed", "observed_only", "skipped_budget"],
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create, record, and return a HEALTH_INTERVENTION event for Tier-N LLM Judge."""
        if status == "applied":
            self.interventions_this_attempt += 1
        elif status == "succeeded":
            self._apply_score_recovery()
        interv = HealthIntervention(
            signal_id=signal.id,
            responder=ResponderKind.LLM_JUDGE,
            status=status,
            summary=summary,
            details=details or {},
            resolved_at=datetime.now(UTC).isoformat() if status == "succeeded" else None,
        )
        ev = self._intervention_to_event(interv)
        self._record_incident(ev)
        return ev

    def record_transient_signal(
        self,
        reason: str,
        *,
        status_code: int | None = None,
    ) -> StallSignal:
        """Create and record an F1 transient provider error signal."""
        return self.record_error_signal(ErrorDisposition.TRANSIENT, reason, status_code=status_code)

    def make_transient_intervention_event(
        self,
        signal: StallSignal,
        *,
        status: Literal["applied", "succeeded", "failed", "observed_only", "skipped_budget"],
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create, record, and return a HEALTH_INTERVENTION event for F1 backoff."""
        if status == "applied":
            self.interventions_this_attempt += 1
        elif status == "succeeded":
            self._apply_score_recovery()
        interv = HealthIntervention(
            signal_id=signal.id,
            responder=ResponderKind.BACKOFF_HOLD,
            status=status,
            summary=summary,
            details=details or {},
            resolved_at=datetime.now(UTC).isoformat() if status == "succeeded" else None,
        )
        ev = self._intervention_to_event(interv)
        self._record_incident(ev)
        return ev


_SIGNAL_DIRECTIVE_LABELS: Mapping[SignalKind, str] = {
    SignalKind.IDENTICAL_TOOL_CALL: "Repeated Tool Call",
    SignalKind.IDENTICAL_TOOL_OUTPUT: "Repeated Tool Output",
    SignalKind.TOOL_ERROR_CLUSTER: "Tool Error Cluster",
    SignalKind.SAME_MISTAKE_SIGNATURE: "Repeated Error Signature",
    SignalKind.WORKSPACE_STAGNATION: "Unchanged Workspace",
    SignalKind.CONTINUE_NEEDED: "Continue",
}


def _signal_directive_label(kind: SignalKind) -> str:
    return _SIGNAL_DIRECTIVE_LABELS.get(kind, kind.value.replace("_", " ").title())


def _format_health_directive_body(title: str, body: str) -> str:
    cleaned = body.strip()
    return f"**Session health directive ({title}):**\n{cleaned}"


def _format_schema_options_hint(
    tool_name: str,
    available_tool_schemas: Mapping[str, Any] | None,
) -> str | None:
    if not available_tool_schemas or tool_name not in available_tool_schemas:
        return None
    schema = available_tool_schemas[tool_name]
    if not isinstance(schema, Mapping):
        return None
    props = schema.get("properties")
    if not isinstance(props, Mapping) or not props:
        return None
    param_names = ", ".join(sorted(str(k) for k in props.keys())[:8])
    return f"Review available parameters on '{tool_name}' ({param_names}) or switch tools."


class SessionHealthMiddleware(AgentMiddleware):
    """Middleware for transient retries, seed fallback, tool health hooks, and directives."""

    def __init__(
        self,
        *,
        get_supervisor: Callable[[], SessionHealthSupervisor],
        emit_events: Callable[[Sequence[dict[str, Any]]], Awaitable[None]],
        is_aborting: Callable[[], bool],
        on_seed_unsupported: Callable[[str], None] | None = None,
        on_tool_completed: Callable[[str, Any, str, bool, str | None], Awaitable[None]]
        | None = None,
        on_directive: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self._get_supervisor = get_supervisor
        self._emit_events = emit_events
        self._is_aborting = is_aborting
        self._on_seed_unsupported = on_seed_unsupported
        self._on_tool_completed = on_tool_completed
        self._on_directive = on_directive

    def _build_pending_directive_messages(
        self,
        state: AgentState[Any],
    ) -> list[HumanMessage]:
        sup = self._get_supervisor()
        if sup.config.mode != HealthMode.ACTIVE:
            return []
        messages: Sequence[BaseMessage] = state.get("messages", [])
        if has_pending_tool_calls(messages):
            return []
        pending = sup.drain_pending_directives()
        if not pending:
            return []
        return [
            HumanMessage(
                content=format_supervisory_directive(raw),
                id=str(uuid4()),
                additional_kwargs={SUPERVISION_DIRECTIVE_KWARG: True},
            )
            for raw in pending
        ]

    def before_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        del runtime
        injected = self._build_pending_directive_messages(state)
        if not injected:
            return None
        return {"messages": injected}

    async def abefore_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        del runtime
        injected = self._build_pending_directive_messages(state)
        if not injected:
            return None
        if self._on_directive is not None:
            for msg in injected:
                await self._on_directive(str(msg.content), str(msg.id or uuid4()))
        return {"messages": injected}

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        raw_tc = getattr(request, "tool_call", None)
        tool_call: Mapping[str, Any] = raw_tc if isinstance(raw_tc, Mapping) else {}
        raw_id = tool_call.get("id") or getattr(request.runtime, "tool_call_id", None)
        tc_id = str(raw_id) if raw_id else None
        execution_token = (
            ACTIVE_TOOL_EXECUTION.set((tc_id, request.runtime.config)) if tc_id else None
        )
        try:
            tool_result = await handler(request)
        finally:
            if execution_token is not None:
                ACTIVE_TOOL_EXECUTION.reset(execution_token)

        res_text = ""
        is_err = False
        if isinstance(tool_result, ToolMessage):
            res_text = str(tool_result.content)
            is_err = getattr(tool_result, "status", None) == "error" or (
                infer_tool_result_is_error(tool_result, res_text)
            )
        elif isinstance(tool_result, Command):
            update = tool_result.update
            picked_msg: ToolMessage | None = None
            if isinstance(update, Mapping):
                msgs = update.get("messages")
                if isinstance(msgs, Sequence) and not isinstance(msgs, str | bytes):
                    for msg in reversed(msgs):
                        if isinstance(msg, ToolMessage):
                            picked_msg = msg
                            break
            if picked_msg is not None:
                res_text = str(picked_msg.content)
                is_err = getattr(picked_msg, "status", None) == "error" or (
                    infer_tool_result_is_error(picked_msg, res_text)
                )
            else:
                res_text = str(tool_result)
                is_err = infer_tool_result_is_error(tool_result, res_text)
        else:
            res_text = str(tool_result)
            is_err = infer_tool_result_is_error(tool_result, res_text)

        if tc_id:
            await adispatch_custom_event(
                EARLY_TOOL_RESULT_EVENT,
                {"tool_call_id": tc_id, "result": res_text, "is_error": is_err},
                config=request.runtime.config,
            )

        if (
            self._on_tool_completed is not None
            and self._get_supervisor().config.mode != HealthMode.OFF
        ):
            tool_name = str(tool_call.get("name") or "tool")
            args: Any = tool_call.get("args")
            if args is None:
                args = {}
            await self._on_tool_completed(tool_name, args, res_text, is_err, tc_id)
        return tool_result

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        return handler(request)

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        sup = self._get_supervisor()
        if sup.config.mode == HealthMode.OFF:
            return await handler(request)

        try:
            return await handler(request)
        except Exception as exc:
            if is_seed_unsupported_error(exc):
                reason = str(exc)[:240]
                if self._on_seed_unsupported is not None:
                    self._on_seed_unsupported(reason)
                diag_ev = sup.mark_seed_unsupported(reason)
                await self._emit_events([diag_ev])
                return await handler(request)
            raise
