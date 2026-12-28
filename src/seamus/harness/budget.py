"""Spend-budget accounting, threshold evaluation, and advisory middleware.

A budget rule expresses "you may spend at most X of Y" where ``Y`` is a usage scope
(``agent`` / ``session`` / ``thread`` / ``attempt`` / ``mode``) and ``X`` is either a USD
amount or one token metric.  The evaluator accumulates locally from the single LLM usage
choke point (``SessionAgentRunner._record_raw_usage``) and is seeded from SQL at run start,
so no per-rule SQL polling is required.

Two quantities are tracked per session:

* ``spend_total`` -- true cumulative spend; drives the inspector, chip and audit trail.
* ``allowance_offset`` -- cumulative spend at the last reset.  The enforced counter is
  ``spend_total - allowance_offset``, so a reset is a meter zero, never a limit change.

Exhaustion is *edge triggered*: crossing latches a rule so that a user unpause cannot
immediately re-pause the session, because ``dispatch_user_input`` auto-unpauses (see
decision 0122).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import AgentState
from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from seamus.config.models import BudgetConfig, BudgetRule
from seamus.harness.supervision import (
    SUPERVISION_DIRECTIVE_KWARG,
    format_supervisory_directive,
    has_pending_tool_calls,
)
from seamus.harness.usage import UsageRecord

logger = logging.getLogger(__name__)

USD_METRIC = "usd"
TOKEN_METRICS: tuple[str, ...] = ("total", "input", "cached_input", "uncached_input", "output")
METRIC_KEYS: tuple[str, ...] = (USD_METRIC, *TOKEN_METRICS)

_COST_BEARING_SOURCES = frozenset({"provider", "estimated"})

_PHASE_DIRECTIVES: dict[str, str] = {
    "discuss": "Consolidate what is established and call `plan()` before doing more work.",
    "make": "Finalize the implementation for approval; defer anything not already in progress.",
    "execute": (
        "Converge on the approved plan and explicit user-requested follow-ups, prioritize "
        "verification of what is already done, and report partial results instead of starting "
        "agent-initiated new scope. Explicit later user requests remain actionable."
    ),
    "chat": "Wrap up the current answer concisely.",
}

_DEFAULT_DIRECTIVE = (
    "Converge on the current goal, prioritize verification of what is already done, "
    "and report partial results instead of starting new scope."
)


def _token_metrics(
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
) -> dict[str, Decimal]:
    """Project raw token columns onto the five supported token metrics."""
    normalized_input = max(int(input_tokens), 0)
    normalized_output = max(int(output_tokens), 0)
    cached = min(max(int(cached_input_tokens), 0), normalized_input)
    return {
        "total": Decimal(normalized_input + normalized_output),
        "input": Decimal(normalized_input),
        "cached_input": Decimal(cached),
        "uncached_input": Decimal(normalized_input - cached),
        "output": Decimal(normalized_output),
    }


def record_metrics(record: UsageRecord) -> tuple[dict[str, Decimal], bool]:
    """Return ``(metric deltas, cost_unavailable)`` for one persisted usage record."""
    deltas = _token_metrics(
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        cached_input_tokens=record.cached_input_tokens,
    )
    cost_unavailable = False
    if record.cost_usd is not None and record.cost_source in _COST_BEARING_SOURCES:
        deltas[USD_METRIC] = record.cost_usd
    elif record.cost_source == "unavailable":
        cost_unavailable = True
    return deltas, cost_unavailable


def totals_metrics(totals: Mapping[str, Any]) -> dict[str, Decimal]:
    """Convert a ``get_budget_totals`` mapping into metric counters."""
    deltas = _token_metrics(
        input_tokens=int(totals.get("input_tokens") or 0),
        output_tokens=int(totals.get("output_tokens") or 0),
        cached_input_tokens=int(totals.get("cached_input_tokens") or 0),
    )
    cost = totals.get("cost_usd")
    if cost is not None:
        deltas[USD_METRIC] = cost if isinstance(cost, Decimal) else Decimal(str(cost))
    return deltas


def rule_unit(rule: BudgetRule) -> str:
    """Return the metric a rule is limited by (its unit label)."""
    return USD_METRIC if rule.usd_limit is not None else str(rule.token_kind)


def offset_key(rule: BudgetRule) -> str:
    """Return the allowance-offset identity for a rule.

    A reset is an operator action on the whole session, but rules measuring different scopes
    observe different counters.  Keying the offset by ``(scope, mode, metric)`` keeps one
    entry per allowance instead of letting the last rule silently win.
    """
    return f"{rule.scope}:{rule.mode or ''}:{rule_unit(rule)}"


class _ScopeCounter:
    """Per-metric accumulator holding both daemon-inclusive and agent-only views."""

    __slots__ = ("all", "no_daemons")

    def __init__(self) -> None:
        self.all: dict[str, Decimal] = {}
        self.no_daemons: dict[str, Decimal] = {}

    def add(self, deltas: Mapping[str, Decimal], *, is_daemon: bool) -> None:
        for key, value in deltas.items():
            self.all[key] = self.all.get(key, Decimal(0)) + value
            if not is_daemon:
                self.no_daemons[key] = self.no_daemons.get(key, Decimal(0)) + value

    def seed(self, deltas: Mapping[str, Decimal], *, exclude_daemons: bool) -> None:
        target = self.no_daemons if exclude_daemons else self.all
        for key in METRIC_KEYS:
            target[key] = deltas.get(key, Decimal(0))

    def get(self, key: str, *, include_daemons: bool) -> Decimal:
        source = self.all if include_daemons else self.no_daemons
        return source.get(key, Decimal(0))


@dataclass(slots=True)
class BudgetCheck:
    """Outcome of one evaluation pass."""

    advisories: list[str] = field(default_factory=list)
    newly_crossed: list[tuple[str, float]] = field(default_factory=list)
    exhausted: list[str] = field(default_factory=list)
    wrap_up: bool = False
    drain: bool = False
    warnings: list[str] = field(default_factory=list)


class BudgetRuleStatus(BaseModel):
    """Per-rule enforced counter and latch state."""

    rule_id: str
    scope: str
    mode: str | None = None
    unit: str
    limit: float
    counter: float
    fraction: float
    thresholds_fired: list[float] = Field(default_factory=list)
    latched: bool = False
    suspended: bool = False


class BudgetStatus(BaseModel):
    """Snapshot of budget evaluation state for the inspector and the top-bar chip."""

    rules: list[BudgetRuleStatus] = Field(default_factory=list)
    spend_total_usd: float | None = None
    allowance_offset_usd: float = 0.0
    exhausted: bool = False
    disabled: bool = False
    unavailable_cost_calls: int = 0
    on_exhausted: str = "pause"
    when_over_budget: str = "nothing"


class BudgetEvaluator:
    """Accumulates usage and evaluates spend-budget rules for one session."""

    def __init__(
        self,
        config: BudgetConfig,
        *,
        session_id: UUID,
        root_resolver: Callable[[UUID], UUID] | None = None,
        mode_of_thread: Callable[[UUID], str | None] | None = None,
    ) -> None:
        self._config = config
        self._session_id = session_id
        self._root_resolver = root_resolver or (lambda tid: tid)
        self._mode_of_thread = mode_of_thread or (lambda tid: None)

        self._session = _ScopeCounter()
        self._attempt = _ScopeCounter()
        self._threads: dict[UUID, _ScopeCounter] = {}
        self._modes: dict[str, _ScopeCounter] = {}
        self._agent = _ScopeCounter()

        self._offset: dict[str, Decimal] = {}
        self._last_reset_spend_usd = Decimal(0)
        self._fired: dict[str, set[float]] = {}
        self._latched: set[str] = set()
        self._suspended = False
        self._grace_remaining: int | None = None
        self._inferences_since_complaint = 0
        self._disabled = False
        self._unavailable_cost_calls = 0
        self._warned_usd_unavailable = False
        self._limit_overrides: dict[str, Decimal] = {}

        self._active_thread_id: UUID | None = None
        self._active_attempt_id: UUID | None = None
        self._active_phase: str | None = None
        self._pending_advisories: list[str] = []

    # ------------------------------------------------------------------ advisories

    def queue_advisory(self, text: str) -> None:
        """Queue one advisory for delivery at the next model step."""
        if text and text not in self._pending_advisories:
            self._pending_advisories.append(text)

    def drain_pending_advisories(self) -> list[str]:
        """Return and clear advisories queued since the last model step."""
        pending = self._pending_advisories
        self._pending_advisories = []
        return pending

    # ------------------------------------------------------------------ state

    @property
    def config(self) -> BudgetConfig:
        """Return the current budget configuration."""
        return self._config

    @property
    def has_rules(self) -> bool:
        """Return True if any enabled rule exists."""
        return bool(self._config.rules) and not self._disabled

    def set_config(self, config: BudgetConfig) -> None:
        """Replace the configuration, keeping the accumulated meter and offsets."""
        self._config = config
        known = {rule.id for rule in config.rules}
        self._fired = {k: v for k, v in self._fired.items() if k in known}
        self._latched &= known
        self._limit_overrides = {k: v for k, v in self._limit_overrides.items() if k in known}

    def set_active_context(
        self,
        *,
        thread_id: UUID | None,
        attempt_id: UUID | None,
        phase: str | None = None,
    ) -> None:
        """Record which thread/attempt subsequent usage increments belong to."""
        self._active_thread_id = thread_id
        self._active_attempt_id = attempt_id
        self._active_phase = phase

    # ------------------------------------------------------------------ seeding

    def seed(
        self,
        scope: str,
        totals: Mapping[str, Any],
        *,
        agent_only_totals: Mapping[str, Any] | None = None,
        thread_id: UUID | None = None,
        mode: str | None = None,
    ) -> None:
        """Seed one scope's counters from ``get_budget_totals`` mappings.

        ``totals`` must be daemon-inclusive; ``agent_only_totals`` is the same aggregate with
        ``role != 'daemon'`` applied and is only required when a rule of this scope excludes
        daemons.  Both views are seeded here so counters stay consistent regardless of when a
        rule was configured.
        """
        inclusive = totals_metrics(totals)
        agent_only = totals_metrics(agent_only_totals) if agent_only_totals is not None else None
        if agent_only is None:
            # Without a dedicated aggregate, fall back to the inclusive totals: a rule that
            # excludes daemons over-counts daemon spend rather than silently under-counting
            # everything, which keeps the limit conservative.
            agent_only = inclusive

        counter: _ScopeCounter | None
        if scope == "session":
            counter = self._session
        elif scope == "attempt":
            counter = self._attempt
        elif scope == "agent":
            counter = self._agent
        elif scope == "thread":
            if thread_id is None:
                return
            counter = self._threads.setdefault(thread_id, _ScopeCounter())
        elif scope == "mode":
            if mode is None:
                return
            counter = self._modes.setdefault(mode, _ScopeCounter())
        else:
            raise ValueError(f"Unknown budget scope '{scope}'.")

        counter.seed(inclusive, exclude_daemons=False)
        counter.seed(agent_only, exclude_daemons=True)

    def refresh_agent_scope(
        self,
        totals: Mapping[str, Any],
        *,
        agent_only_totals: Mapping[str, Any] | None = None,
    ) -> None:
        """Replace the agent-scope counters with a fresh SQL aggregate."""
        self.seed("agent", totals, agent_only_totals=agent_only_totals)

    def prime_after_seed(self) -> None:
        """Absorb already-reached thresholds silently after seeding.

        Spend that happened before this process observed the meter must not produce a burst
        of advisories for thresholds the operator already knew about, and must not pause the
        session on start-up: exhaustion stays edge-triggered from the moment of seeding.

        Pending advisories are deliberately preserved. The runner re-seeds the meter at the
        start of every turn, so clearing them here would silently swallow a threshold crossed
        by the previous turn's usage before any model step could report it.
        """
        self._fired = {}
        for rule in self._config.rules:
            self._fired[rule.id] = {
                threshold for threshold in rule.thresholds if self._fraction_of(rule) >= threshold
            }

    # ------------------------------------------------------------------ usage

    def on_usage(self, record: UsageRecord) -> BudgetCheck:
        """Accumulate one usage record and evaluate all rules synchronously."""
        deltas, cost_unavailable = record_metrics(record)
        is_daemon = record.role == "daemon"
        if cost_unavailable:
            self._unavailable_cost_calls += 1

        warnings: list[str] = []
        if self._unavailable_cost_calls and not self._warned_usd_unavailable:
            self._warned_usd_unavailable = True
            logger.warning(
                "USD budget rules for session %s are advisory-only: %d usage call(s) reported "
                "no resolvable cost.",
                self._session_id,
                self._unavailable_cost_calls,
            )
            warnings.append("usd_advisory_only")

        self._session.add(deltas, is_daemon=is_daemon)
        if self._active_attempt_id is not None and record.attempt_id == self._active_attempt_id:
            self._attempt.add(deltas, is_daemon=is_daemon)

        thread_id = record.thread_id
        if thread_id is not None:
            self._threads.setdefault(thread_id, _ScopeCounter()).add(deltas, is_daemon=is_daemon)
            thread_mode = self._mode_of_thread(thread_id)
            if thread_mode:
                self._modes.setdefault(thread_mode, _ScopeCounter()).add(
                    deltas, is_daemon=is_daemon
                )

        check = self._evaluate()
        check.warnings.extend(warnings)
        return check

    # ------------------------------------------------------------------ evaluation

    def _limit_of(self, rule: BudgetRule) -> Decimal:
        override = self._limit_overrides.get(rule.id)
        if override is not None:
            return override
        if rule.usd_limit is not None:
            return rule.usd_limit
        return Decimal(int(rule.token_limit or 0))

    def _counter_of(self, rule: BudgetRule) -> Decimal:
        key = rule_unit(rule)
        include_daemons = rule.include_daemons
        if rule.scope == "session":
            return self._session.get(key, include_daemons=include_daemons)
        if rule.scope == "attempt":
            return self._attempt.get(key, include_daemons=include_daemons)
        if rule.scope == "agent":
            return self._agent.get(key, include_daemons=include_daemons)
        if rule.scope == "mode":
            counter = self._modes.get(str(rule.mode or ""))
            return counter.get(key, include_daemons=include_daemons) if counter else Decimal(0)
        if rule.scope == "thread":
            if self._active_thread_id is None:
                return Decimal(0)
            if not rule.follow_forks:
                counter = self._threads.get(self._active_thread_id)
                return counter.get(key, include_daemons=include_daemons) if counter else Decimal(0)
            root = self._root_resolver(self._active_thread_id)
            total = Decimal(0)
            for thread_id, counter in self._threads.items():
                if self._root_resolver(thread_id) == root:
                    total += counter.get(key, include_daemons=include_daemons)
            return total
        return Decimal(0)

    def _enforced_of(self, rule: BudgetRule) -> Decimal:
        offset = self._offset.get(offset_key(rule), Decimal(0))
        enforced = self._counter_of(rule) - offset
        return enforced if enforced > 0 else Decimal(0)

    def _fraction_of(self, rule: BudgetRule) -> float:
        limit = self._limit_of(rule)
        if limit <= 0:
            return 0.0
        return float(self._enforced_of(rule)) / float(limit)

    def _is_over(self, rule: BudgetRule) -> bool:
        limit = self._limit_of(rule)
        return limit > 0 and self._enforced_of(rule) >= limit

    def _rearm_fired(self, rule: BudgetRule) -> None:
        """Recompute fired thresholds so an extension does not replay lower thresholds."""
        fraction = self._fraction_of(rule)
        self._fired[rule.id] = {t for t in rule.thresholds if fraction >= t}

    def _evaluate(self) -> BudgetCheck:
        check = BudgetCheck()
        if not self.has_rules:
            return check

        directive = _PHASE_DIRECTIVES.get(str(self._active_phase or ""), _DEFAULT_DIRECTIVE)
        advisory_lines: list[str] = []

        for rule in self._config.rules:
            fired = self._fired.setdefault(rule.id, set())
            limit = self._limit_of(rule)
            enforced = self._enforced_of(rule)
            fraction = float(enforced) / float(limit) if limit > 0 else 0.0

            for threshold in rule.thresholds:
                if threshold in fired or fraction < threshold:
                    continue
                fired.add(threshold)
                check.newly_crossed.append((rule.id, threshold))
                advisory_lines.append(self._describe_rule(rule, limit, enforced, fraction))

            if self._suspended or rule.id in self._latched or enforced < limit:
                continue

            self._latched.add(rule.id)
            check.exhausted.append(rule.id)

            if self._config.on_exhausted == "autoresume":
                if self._config.when_over_budget == "reset":
                    # A user-chosen unbounded meter: zero it at each crossing.
                    self._offset[offset_key(rule)] = self._counter_of(rule)
                    self._last_reset_spend_usd = self._session.get(USD_METRIC, include_daemons=True)
                    self._fired[rule.id] = set()
                    self._grace_remaining = None
                continue

            advisory_lines.append(self._describe_rule(rule, limit, enforced, fraction))

            if self._config.on_exhausted == "grace_then_pause":
                self._grace_remaining = self._config.grace_inferences
                check.wrap_up = True
            else:
                check.drain = True

        if advisory_lines:
            advisory = self._compose_advisory(advisory_lines, directive)
            check.advisories.append(advisory)
            self.queue_advisory(advisory)
        return check

    def _describe_rule(
        self,
        rule: BudgetRule,
        limit: Decimal,
        enforced: Decimal,
        fraction: float,
    ) -> str:
        percent = max(0, min(999, int(round(fraction * 100))))
        scope = self._describe_scope(rule)
        thresholds_note = ""
        if rule.thresholds:
            formatted = ", ".join(f"{int(round(t * 100))}%" for t in sorted(rule.thresholds))
            thresholds_note = f" (configured thresholds: {formatted})"
        if rule_unit(rule) == USD_METRIC:
            # Model-facing text never carries monetary amounts (decision 0122).
            return f"- {scope} cost allowance: {percent}% used{thresholds_note}."
        remaining = limit - enforced
        if remaining < 0:
            remaining = Decimal(0)
        unit = str(rule.token_kind).replace("_", " ")
        return (
            f"- {scope} {unit} token allowance: {percent}% used{thresholds_note}, "
            f"about {int(remaining):,} tokens remain."
        )

    @staticmethod
    def _describe_scope(rule: BudgetRule) -> str:
        if rule.scope == "mode":
            return f"'{rule.mode}' mode"
        return rule.scope

    def _compose_advisory(self, lines: Sequence[str], directive: str) -> str:
        body = "\n".join(lines)
        return (
            "Budget status:\n"
            f"{body}\n\n"
            f"{directive}\n"
            "Use the configured thresholds to gauge remaining runway: prioritize core planned "
            "deliverables over unrequested scope, and when near or at exhaustion, verify "
            "completed work and report partial progress."
        )

    def before_inference(self) -> BudgetCheck:
        """Advance the grace countdown and the nag cadence before the next inference."""
        check = BudgetCheck()
        if not self.has_rules:
            return check

        if self._grace_remaining is not None:
            # The grace call itself is allowed; the drain happens on the step after the last
            # one, so ``grace_inferences=1`` permits exactly one more inference.
            self._grace_remaining -= 1
            if self._grace_remaining <= 0:
                self._grace_remaining = None
                check.drain = True
                return check

        if self._config.when_over_budget == "complain" and any(
            self._is_over(rule) for rule in self._config.rules
        ):
            self._inferences_since_complaint += 1
            if self._inferences_since_complaint >= self._config.complaint_interval_inferences:
                self._inferences_since_complaint = 0
                directive = _PHASE_DIRECTIVES.get(str(self._active_phase or ""), _DEFAULT_DIRECTIVE)
                lines = [
                    self._describe_rule(
                        rule, self._limit_of(rule), self._enforced_of(rule), self._fraction_of(rule)
                    )
                    for rule in self._config.rules
                    if self._is_over(rule)
                ]
                if lines:
                    advisory = self._compose_advisory(lines, directive)
                    check.advisories.append(advisory)
                    self.queue_advisory(advisory)
        return check

    def on_unpause(self) -> BudgetCheck:
        """Apply the over-budget policy after a user resume."""
        check = BudgetCheck()
        if not self.has_rules or not self._latched:
            self._inferences_since_complaint = 0
            return check

        self._latched.clear()
        self._grace_remaining = None
        self._inferences_since_complaint = 0

        if self._config.on_exhausted == "autoresume":
            return check

        if self._config.when_over_budget == "reset":
            self.reset()
            return check

        # "nothing" / "complain": this allowance stays suspended so the session cannot
        # re-pause on the same spend (edge-triggered latch, decision 0122).
        self._suspended = True
        return check

    # ------------------------------------------------------------------ mutation

    def reset(self) -> None:
        """Zero every meter by moving the allowance offset to the current spend."""
        for rule in self._config.rules:
            self._offset[offset_key(rule)] = self._counter_of(rule)
        self._last_reset_spend_usd = self._session.get(USD_METRIC, include_daemons=True)
        self._fired.clear()
        self._latched.clear()
        self._suspended = False
        self._grace_remaining = None
        self._inferences_since_complaint = 0
        # Queued advisories describe the allowance as it was before the mutation; delivering
        # them after a reset would report a percentage the operator has just discarded.
        self._pending_advisories.clear()

    def extend(
        self,
        rule_id: str | None,
        *,
        usd_limit: Decimal | None = None,
        token_limit: int | None = None,
    ) -> None:
        """Raise a rule's limit, or every rule of the matching unit when ``rule_id`` is None."""
        for rule in self._config.rules:
            if rule_id is not None and rule.id != rule_id:
                continue
            if rule.usd_limit is not None and usd_limit is not None:
                self._limit_overrides[rule.id] = usd_limit
            elif rule.token_limit is not None and token_limit is not None:
                self._limit_overrides[rule.id] = Decimal(int(token_limit))
            else:
                continue
            self._latched.discard(rule.id)
            self._rearm_fired(rule)
        self._suspended = False
        self._grace_remaining = None
        self._inferences_since_complaint = 0
        # Percentages queued before the raise are now wrong; recomputed crossings re-queue.
        self._pending_advisories.clear()

    def disable(self) -> None:
        """Disarm all rules for this session without touching accumulated spend."""
        self._disabled = True
        self._latched.clear()
        self._suspended = False
        self._grace_remaining = None
        self._inferences_since_complaint = 0
        self._pending_advisories.clear()

    # ------------------------------------------------------------------ persistence

    def allowance_offset_payload(self) -> dict[str, Any]:
        """Return the allowance offsets as a JSON-serializable event payload fragment."""
        return {
            "allowance_offsets": {key: str(value) for key, value in self._offset.items()},
            "allowance_offset_usd": str(self._last_reset_spend_usd),
        }

    def rehydrate_from_events(self, events: Sequence[Any]) -> None:
        """Restore offsets, limit overrides and latch state from persisted budget events."""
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
            if ev_type == "BUDGET_RESET":
                self._offset = {}
                offsets = ev.get("allowance_offsets")
                if isinstance(offsets, Mapping):
                    for key, value in offsets.items():
                        try:
                            self._offset[str(key)] = Decimal(str(value))
                        except (ArithmeticError, ValueError, TypeError):
                            logger.debug(
                                "Ignoring malformed budget offset %s for session %s",
                                key,
                                self._session_id,
                            )
                self._last_reset_spend_usd = _to_decimal(ev.get("allowance_offset_usd"))
                self._fired.clear()
                self._latched.clear()
                self._suspended = False
                self._grace_remaining = None
                self._inferences_since_complaint = 0
            elif ev_type == "BUDGET_EXTENDED":
                rule_id = ev.get("rule_id")
                usd = ev.get("usd_limit")
                tokens = ev.get("token_limit")
                if rule_id is None and usd is None and tokens is None:
                    continue
                self.extend(
                    str(rule_id) if rule_id is not None else None,
                    usd_limit=_to_decimal(usd) if usd is not None else None,
                    token_limit=int(tokens) if tokens is not None else None,
                )
            elif ev_type == "BUDGET_EXHAUSTED":
                for rule_id in ev.get("rule_ids") or []:
                    self._latched.add(str(rule_id))
            elif ev_type == "BUDGET_DISABLED":
                self._disabled = True
                self._latched.clear()
                self._suspended = False

    # ------------------------------------------------------------------ reporting

    def exhausted_event_payload(self) -> dict[str, Any]:
        """Return the latch identity recorded on ``BUDGET_EXHAUSTED`` events."""
        return {
            "rule_ids": sorted(self._latched),
            "on_exhausted": self._config.on_exhausted,
            "spend_total_usd": str(self._session.get(USD_METRIC, include_daemons=True)),
        }

    def snapshot(self) -> BudgetStatus:
        """Return the current evaluation state as an inspectable snapshot."""
        rules = [
            BudgetRuleStatus(
                rule_id=rule.id,
                scope=rule.scope,
                mode=rule.mode,
                unit=rule_unit(rule),
                limit=float(self._limit_of(rule)),
                counter=float(self._enforced_of(rule)),
                fraction=self._fraction_of(rule),
                thresholds_fired=sorted(self._fired.get(rule.id, set())),
                latched=rule.id in self._latched,
                suspended=self._suspended,
            )
            for rule in self._config.rules
        ]
        return BudgetStatus(
            rules=rules,
            spend_total_usd=float(self._session.get(USD_METRIC, include_daemons=True)),
            allowance_offset_usd=float(self._last_reset_spend_usd),
            exhausted=bool(self._latched),
            disabled=self._disabled,
            unavailable_cost_calls=self._unavailable_cost_calls,
            on_exhausted=self._config.on_exhausted,
            when_over_budget=self._config.when_over_budget,
        )


def _to_decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return Decimal(0)


class BudgetMiddleware(AgentMiddleware):
    """Injects coalesced budget advisories and triggers the exhaustion drain."""

    def __init__(
        self,
        *,
        get_evaluator: Callable[[], BudgetEvaluator],
        on_directive: Callable[[str, str], Awaitable[None]] | None = None,
        request_drain: Callable[[str], None] | None = None,
        refresh_agent_scope: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self._get_evaluator = get_evaluator
        self._on_directive = on_directive
        self._request_drain = request_drain
        self._refresh_agent_scope = refresh_agent_scope

    def _build_pending_directives(self, state: AgentState[Any]) -> list[HumanMessage]:
        evaluator = self._get_evaluator()
        if not evaluator.has_rules:
            return []
        messages: Sequence[BaseMessage] = state.get("messages", [])
        if has_pending_tool_calls(messages):
            # Advisories stay queued: injecting one between a tool call and its result would
            # break the tool-call protocol.
            return []
        # The nag cadence and the grace countdown advance exactly once per inference step;
        # advisories already queued by ``on_usage`` are then delivered unchanged.
        tick = evaluator.before_inference()
        if tick.drain and self._request_drain is not None:
            self._request_drain("budget_exhausted")
        return [
            HumanMessage(
                content=format_supervisory_directive(text),
                id=str(uuid4()),
                additional_kwargs={SUPERVISION_DIRECTIVE_KWARG: True},
            )
            for text in evaluator.drain_pending_advisories()
        ]

    def before_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        del runtime
        injected = self._build_pending_directives(state)
        if not injected:
            return None
        return {"messages": injected}

    async def abefore_model(
        self,
        state: AgentState[Any],
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        del runtime
        if self._refresh_agent_scope is not None:
            try:
                await self._refresh_agent_scope()
            except Exception:
                logger.debug("Budget agent-scope refresh failed", exc_info=True)
        injected = self._build_pending_directives(state)
        if not injected:
            return None
        if self._on_directive is not None:
            for msg in injected:
                await self._on_directive(str(msg.content), str(msg.id or uuid4()))
        return {"messages": injected}
