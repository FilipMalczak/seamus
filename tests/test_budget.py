"""Unit tests for the spend-budget evaluator and its middleware."""

from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from seamus.config.models import BudgetConfig, BudgetRule
from seamus.harness.budget import (
    _PHASE_DIRECTIVES,
    BudgetEvaluator,
    BudgetMiddleware,
    offset_key,
    record_metrics,
    rule_unit,
    totals_metrics,
)
from seamus.harness.supervision import SUPERVISION_DIRECTIVE_KWARG, SUPERVISORY_MESSAGE_INDICATOR
from seamus.harness.usage import UsageRecord


def _record(
    *,
    thread_id: UUID | None = None,
    attempt_id: UUID | None = None,
    role: str = "agent",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_input_tokens: int = 0,
    cost_usd: Decimal | None = None,
    cost_source: str = "provider",
) -> UsageRecord:
    return UsageRecord(
        agent_id=uuid4(),
        session_id=uuid4(),
        attempt_id=attempt_id,
        thread_id=thread_id,
        role=role,  # type: ignore[arg-type]
        model="openrouter/test-model",
        provider_format="openrouter",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        cost_usd=cost_usd,
        cost_source=cost_source,  # type: ignore[arg-type]
        usage_source="response",
    )


def _evaluator(
    config: BudgetConfig,
    *,
    root_resolver: Callable[[UUID], UUID] | None = None,
    mode_of_thread: Callable[[UUID], str | None] | None = None,
    session_id: UUID | None = None,
) -> BudgetEvaluator:
    return BudgetEvaluator(
        config,
        session_id=session_id or uuid4(),
        root_resolver=root_resolver,
        mode_of_thread=mode_of_thread,
    )


# ---------------------------------------------------------------- metric extraction


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("total", 250),
        ("input", 200),
        ("cached_input", 50),
        ("uncached_input", 150),
        ("output", 50),
    ],
)
def test_token_metric_projection(kind: str, expected: int) -> None:
    deltas, _ = record_metrics(_record(input_tokens=200, output_tokens=50, cached_input_tokens=50))
    assert deltas[kind] == Decimal(expected)


def test_reasoning_tokens_are_never_added_separately() -> None:
    rec = _record(input_tokens=10, output_tokens=20).model_copy(update={"reasoning_tokens": 15})
    deltas, _ = record_metrics(rec)
    assert deltas["output"] == Decimal(20)
    assert deltas["total"] == Decimal(30)


def test_unavailable_cost_is_excluded_and_counted(caplog: pytest.LogCaptureFixture) -> None:
    rule = BudgetRule(scope="session", usd_limit=Decimal("1.0"))
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="autoresume"))

    with caplog.at_level(logging.WARNING):
        check = evaluator.on_usage(
            _record(cost_usd=None, cost_source="unavailable", input_tokens=500)
        )

    assert "usd_advisory_only" in check.warnings
    assert evaluator.snapshot().unavailable_cost_calls == 1
    # No monetary spend was accumulated, so the USD rule stays at zero.
    assert evaluator.snapshot().rules[0].counter == 0.0
    assert any("advisory-only" in rec.getMessage() for rec in caplog.records)

    # Only warned once.
    second = evaluator.on_usage(_record(cost_usd=None, cost_source="unavailable"))
    assert "usd_advisory_only" not in second.warnings


def test_estimated_cost_counts_toward_usd_limit() -> None:
    rule = BudgetRule(scope="session", usd_limit=Decimal("1.0"))
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.on_usage(_record(cost_usd=Decimal("0.4"), cost_source="estimated"))
    assert evaluator.snapshot().rules[0].counter == pytest.approx(0.4)


# ---------------------------------------------------------------- thresholds & coalescing


def test_threshold_fires_once_and_coalesces_into_one_advisory() -> None:
    rules = [
        BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5]),
        BudgetRule(scope="attempt", token_limit=1000, token_kind="total", thresholds=[0.5]),
    ]
    attempt_id = uuid4()
    evaluator = _evaluator(BudgetConfig(rules=rules, on_exhausted="autoresume"))
    evaluator.set_active_context(thread_id=None, attempt_id=attempt_id)

    first = evaluator.on_usage(_record(attempt_id=attempt_id, input_tokens=300, output_tokens=200))
    assert len(first.advisories) == 1
    assert len(first.newly_crossed) == 2
    assert "Budget status:" in first.advisories[0]

    second = evaluator.on_usage(_record(attempt_id=attempt_id, input_tokens=300, output_tokens=200))
    assert second.advisories == []
    assert second.newly_crossed == []


def test_execute_budget_advisory_preserves_explicit_follow_ups_boundary() -> None:
    directive = _PHASE_DIRECTIVES["execute"]
    assert "approved plan and explicit user-requested follow-ups" in directive
    assert "Explicit later user requests remain actionable" in directive
    assert "agent-initiated new scope" in directive

    rule = BudgetRule(scope="session", token_limit=10, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.set_active_context(thread_id=None, attempt_id=None, phase="execute")
    check = evaluator.on_usage(_record(input_tokens=5))
    assert directive in check.advisories[0]


def test_advisories_are_queued_not_recomputed() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.on_usage(_record(input_tokens=600))
    assert len(evaluator.drain_pending_advisories()) == 1
    assert evaluator.drain_pending_advisories() == []


def test_advisory_never_mentions_monetary_amounts() -> None:
    rule = BudgetRule(scope="session", usd_limit=Decimal("10.0"), thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    check = evaluator.on_usage(_record(cost_usd=Decimal("6.0")))
    text = check.advisories[0]
    assert "60%" in text
    assert "$" not in text
    assert "6.0" not in text


def test_daemon_rows_excluded_when_rule_says_so() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", include_daemons=False)
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="autoresume"))
    evaluator.on_usage(_record(role="daemon", input_tokens=400, output_tokens=400))
    assert evaluator.snapshot().rules[0].counter == 0.0
    evaluator.on_usage(_record(role="agent", input_tokens=100))
    assert evaluator.snapshot().rules[0].counter == 100.0


# ---------------------------------------------------------------- exhaustion latency


def test_latch_is_edge_triggered_and_does_not_repause() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))

    check = evaluator.on_usage(_record(input_tokens=1200))
    assert check.drain is True
    assert check.exhausted == [rule.id]

    # Repeated usage while latched must not request another drain.
    again = evaluator.on_usage(_record(input_tokens=500))
    assert again.drain is False
    assert again.exhausted == []

    evaluation = evaluator.on_unpause()
    assert evaluation.drain is False
    # Free-running afterwards: still no drain on the next crossing of the same spend.
    assert evaluator.on_usage(_record(input_tokens=500)).drain is False


def test_autoresume_never_pauses() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="autoresume"))
    check = evaluator.on_usage(_record(input_tokens=1200))
    assert check.drain is False
    assert check.exhausted == [rule.id]


def test_grace_then_pause_allows_configured_inferences() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(
        BudgetConfig(rules=[rule], on_exhausted="grace_then_pause", grace_inferences=2)
    )
    check = evaluator.on_usage(_record(input_tokens=1200))
    assert check.wrap_up is True
    assert check.drain is False

    assert evaluator.before_inference().drain is False
    assert evaluator.before_inference().drain is True
    assert evaluator.before_inference().drain is False


def test_reset_zeroes_meter_and_rearms_thresholds() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.drain_pending_advisories()

    evaluator.reset()
    snapshot = evaluator.snapshot()
    assert snapshot.rules[0].counter == 0.0
    assert snapshot.exhausted is False
    assert snapshot.allowance_offset_usd == 0.0

    check = evaluator.on_usage(_record(input_tokens=600))
    assert len(check.newly_crossed) == 1
    assert check.advisories != []


def test_unpause_with_reset_policy_buys_a_fresh_meter() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(
        BudgetConfig(rules=[rule], on_exhausted="pause", when_over_budget="reset")
    )
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.on_unpause()
    snapshot = evaluator.snapshot()
    assert snapshot.rules[0].counter == 0.0
    assert snapshot.exhausted is False


def test_complain_nags_on_cadence_after_unpause() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(
        BudgetConfig(
            rules=[rule],
            on_exhausted="pause",
            when_over_budget="complain",
            complaint_interval_inferences=2,
        )
    )
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.on_unpause()
    evaluator.drain_pending_advisories()

    assert evaluator.before_inference().advisories == []
    check = evaluator.before_inference()
    assert len(check.advisories) == 1


def test_extend_clears_latch_without_replaying_lower_thresholds() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5, 0.9])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.drain_pending_advisories()

    evaluator.extend(rule.id, token_limit=4000)
    snapshot = evaluator.snapshot()
    assert snapshot.rules[0].limit == 4000.0
    assert snapshot.rules[0].latched is False

    check = evaluator.on_usage(_record(input_tokens=100))
    assert check.newly_crossed == []
    assert check.advisories == []


def test_disable_disarms_rules_but_keeps_spend() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.on_usage(_record(input_tokens=1200, cost_usd=Decimal("0.5")))
    evaluator.disable()

    assert evaluator.has_rules is False
    assert evaluator.snapshot().disabled is True
    assert evaluator.snapshot().spend_total_usd == pytest.approx(0.5)
    assert evaluator.on_usage(_record(input_tokens=1200)).drain is False


# ---------------------------------------------------------------- scopes


def test_thread_scope_follows_forks_by_root() -> None:
    root = uuid4()
    phase_a = uuid4()
    phase_b = uuid4()
    other_root = uuid4()
    roots = {phase_a: root, phase_b: root, other_root: other_root}

    rule = BudgetRule(
        scope="thread", token_limit=1000, token_kind="total", follow_forks=True, thresholds=[0.5]
    )
    evaluator = _evaluator(BudgetConfig(rules=[rule]), root_resolver=lambda tid: roots[tid])
    evaluator.set_active_context(thread_id=phase_b, attempt_id=None)

    evaluator.on_usage(_record(thread_id=phase_a, input_tokens=300))
    evaluator.on_usage(_record(thread_id=phase_b, input_tokens=300))
    evaluator.on_usage(_record(thread_id=other_root, input_tokens=300))

    # Both phase_a and phase_b share the active root; other_root is excluded.
    assert evaluator.snapshot().rules[0].counter == 600.0


def test_thread_scope_can_ignore_forks() -> None:
    root = uuid4()
    phase_a = uuid4()
    phase_b = uuid4()
    roots = {phase_a: root, phase_b: root}

    rule = BudgetRule(
        scope="thread", token_limit=1000, token_kind="total", follow_forks=False, thresholds=[0.5]
    )
    evaluator = _evaluator(BudgetConfig(rules=[rule]), root_resolver=lambda tid: roots[tid])
    evaluator.set_active_context(thread_id=phase_b, attempt_id=None)

    evaluator.on_usage(_record(thread_id=phase_a, input_tokens=300))
    evaluator.on_usage(_record(thread_id=phase_b, input_tokens=200))
    assert evaluator.snapshot().rules[0].counter == 200.0


def test_mode_scope_accumulates_across_threads() -> None:
    planning_thread = uuid4()
    chat_thread = uuid4()
    modes = {planning_thread: "plan", chat_thread: "chat"}
    rule = BudgetRule(
        scope="mode", mode="plan", token_limit=1000, token_kind="total", thresholds=[0.5]
    )
    evaluator = _evaluator(BudgetConfig(rules=[rule]), mode_of_thread=modes.get)
    evaluator.on_usage(_record(thread_id=planning_thread, input_tokens=300))
    evaluator.on_usage(_record(thread_id=chat_thread, input_tokens=300))
    assert evaluator.snapshot().rules[0].counter == 300.0


def test_threadless_daemon_rows_never_join_thread_or_mode_scopes() -> None:
    rule_thread = BudgetRule(scope="thread", token_limit=1000, token_kind="total", thresholds=[0.5])
    rule_mode = BudgetRule(
        scope="mode", mode="plan", token_limit=1000, token_kind="total", thresholds=[0.5]
    )
    active = uuid4()
    evaluator = _evaluator(
        BudgetConfig(rules=[rule_thread, rule_mode]), mode_of_thread=lambda _: "plan"
    )
    evaluator.set_active_context(thread_id=active, attempt_id=None)

    evaluator.on_usage(_record(thread_id=None, role="daemon", input_tokens=900))
    evaluator.on_usage(_record(thread_id=active, input_tokens=100))

    counters = {rule.rule_id: rule.counter for rule in evaluator.snapshot().rules}
    assert counters[rule_thread.id] == 100.0
    assert counters[rule_mode.id] == 100.0


def test_attempt_scope_ignores_other_attempts() -> None:
    current = uuid4()
    other = uuid4()
    rule = BudgetRule(scope="attempt", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.set_active_context(thread_id=None, attempt_id=current)

    evaluator.on_usage(_record(attempt_id=other, input_tokens=400))
    evaluator.on_usage(_record(attempt_id=current, input_tokens=250))
    assert evaluator.snapshot().rules[0].counter == 250.0


def test_agent_scope_uses_refreshed_sql_totals() -> None:
    rule = BudgetRule(scope="agent", usd_limit=Decimal("10.0"), thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.refresh_agent_scope({"input_tokens": 0, "cost_usd": Decimal("6.0")})
    assert evaluator.snapshot().rules[0].counter == pytest.approx(6.0)
    assert evaluator.snapshot().rules[0].fraction == pytest.approx(0.6)


def test_seeding_both_daemon_views_keeps_exclusion_correct() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", include_daemons=False)
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.seed(
        "session",
        {"input_tokens": 600, "output_tokens": 200},
        agent_only_totals={"input_tokens": 300, "output_tokens": 100},
    )
    assert evaluator.snapshot().rules[0].counter == 400.0
    evaluator.on_usage(_record(role="agent", input_tokens=100))
    assert evaluator.snapshot().rules[0].counter == 500.0


def test_reseeding_between_turns_preserves_queued_advisories() -> None:
    """A crossing is reported on the next model step, so re-seeding must keep its advisory."""
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.set_active_context(thread_id=uuid4(), attempt_id=None)

    check = evaluator.on_usage(_record(input_tokens=600))
    assert len(check.advisories) == 1
    assert check.newly_crossed == [(rule.id, 0.5)]

    # Start of the following turn: the runner rebuilds counters from persisted usage and
    # absorbs the already-crossed threshold. The advisory queued by that crossing must
    # still be deliverable, or the operator never hears about it.
    evaluator.seed("session", {"input_tokens": 600, "output_tokens": 0})
    evaluator.prime_after_seed()

    assert evaluator.drain_pending_advisories() == check.advisories


@pytest.mark.parametrize("mutation", ["reset", "extend", "disable"])
def test_mutation_clears_advisories_queued_before_it(mutation: str) -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.set_active_context(thread_id=uuid4(), attempt_id=None)
    evaluator.on_usage(_record(input_tokens=800))
    assert len(evaluator._pending_advisories) == 1

    if mutation == "reset":
        evaluator.reset()
    elif mutation == "extend":
        evaluator.extend(rule.id, token_limit=5000)
    else:
        evaluator.disable()

    # Reporting "80% used" of a limit the operator has just zeroed, raised, or disarmed would
    # be actively misleading, so the queued advisory must be dropped.
    assert evaluator.drain_pending_advisories() == []


def test_prime_after_seed_suppresses_startup_replay() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5, 0.9])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.seed("session", {"input_tokens": 950, "output_tokens": 0})
    evaluator.prime_after_seed()

    check = evaluator.on_usage(_record(input_tokens=10))
    assert check.newly_crossed == []
    assert check.drain is False


# ---------------------------------------------------------------- rehydration


def test_rehydrate_restores_reset_offsets_and_latch() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.seed("session", {"input_tokens": 1500, "output_tokens": 0})

    evaluator.rehydrate_from_events(
        [
            {"type": "BUDGET_RESET", "allowance_offsets": {offset_key(rule): "1500"}},
            {"type": "BUDGET_EXHAUSTED", "rule_ids": [rule.id]},
        ]
    )
    snapshot = evaluator.snapshot()
    assert snapshot.rules[0].counter == 0.0
    assert snapshot.exhausted is True

    # Latched from the persisted event: a further crossing must not re-pause.
    assert evaluator.on_usage(_record(input_tokens=1200)).drain is False


def test_rehydrate_restores_limit_extensions() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.rehydrate_from_events(
        [{"type": "BUDGET_EXTENDED", "rule_id": rule.id, "token_limit": 5000}]
    )
    assert evaluator.snapshot().rules[0].limit == 5000.0


def test_rehydrate_ignores_malformed_offsets() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total")
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.rehydrate_from_events(
        [{"type": "BUDGET_RESET", "allowance_offsets": {offset_key(rule): "not-a-number"}}]
    )
    assert evaluator.snapshot().rules[0].counter == 0.0


# ---------------------------------------------------------------- helpers


def test_offset_key_distinguishes_scopes_and_metrics() -> None:
    session_usd = BudgetRule(scope="session", usd_limit=Decimal("1"))
    session_total = BudgetRule(scope="session", token_limit=10, token_kind="total")
    mode_usd = BudgetRule(scope="mode", mode="plan", usd_limit=Decimal("1"))
    assert offset_key(session_usd) != offset_key(session_total)
    assert offset_key(session_usd) != offset_key(mode_usd)


def test_rule_unit_and_totals_metrics() -> None:
    assert rule_unit(BudgetRule(scope="session", usd_limit=Decimal("1"))) == "usd"
    assert rule_unit(BudgetRule(scope="session", token_limit=1, token_kind="output")) == "output"
    metrics = totals_metrics(
        {
            "input_tokens": 10,
            "output_tokens": 5,
            "cached_input_tokens": 4,
            "cost_usd": Decimal("0.5"),
        }
    )
    assert metrics["total"] == Decimal(15)
    assert metrics["uncached_input"] == Decimal(6)
    assert metrics["usd"] == Decimal("0.5")


def test_totals_metrics_skips_missing_cost() -> None:
    assert "usd" not in totals_metrics({"input_tokens": 10, "cost_usd": None})


# ---------------------------------------------------------------- middleware


class _State(dict[str, Any]):
    """Minimal AgentState stand-in for middleware tests."""


def test_middleware_injects_directive_with_supervisory_prefix() -> None:
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.on_usage(_record(input_tokens=600))

    middleware = BudgetMiddleware(get_evaluator=lambda: evaluator)
    result = middleware.before_model(_State(messages=[]), None)  # type: ignore[arg-type]

    assert result is not None
    messages = result["messages"]
    assert len(messages) == 1
    assert str(messages[0].content).startswith(SUPERVISORY_MESSAGE_INDICATOR)
    assert messages[0].additional_kwargs[SUPERVISION_DIRECTIVE_KWARG] is True


def test_middleware_defers_directive_while_tool_calls_are_pending() -> None:
    from langchain_core.messages import AIMessage

    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    evaluator.on_usage(_record(input_tokens=600))

    middleware = BudgetMiddleware(get_evaluator=lambda: evaluator)
    pending = _State(
        messages=[AIMessage(content="", tool_calls=[{"id": "t1", "name": "read", "args": {}}])]
    )
    assert middleware.before_model(pending, None) is None  # type: ignore[arg-type]
    # Still queued, so the next clean step delivers it.
    clean = _State(messages=[])
    result = middleware.before_model(clean, None)  # type: ignore[arg-type]
    assert result is not None
    assert len(result["messages"]) == 1


def test_middleware_is_inert_without_rules() -> None:
    evaluator = _evaluator(BudgetConfig())
    evaluator.on_usage(_record(input_tokens=600))
    middleware = BudgetMiddleware(get_evaluator=lambda: evaluator)
    assert middleware.before_model(_State(messages=[]), None) is None  # type: ignore[arg-type]


async def test_middleware_requests_drain_on_exhaustion() -> None:
    calls: list[str] = []
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule], on_exhausted="pause"))
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.drain_pending_advisories()

    middleware = BudgetMiddleware(
        get_evaluator=lambda: evaluator,
        request_drain=calls.append,
    )
    # Drain is requested by ``on_usage``'s check; the middleware re-asserts on the tick.
    await middleware.abefore_model(_State(messages=[]), None)  # type: ignore[arg-type]
    assert calls == []  # latched already, so no second drain


async def test_middleware_drains_on_grace_expiry() -> None:
    calls: list[str] = []
    rule = BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(
        BudgetConfig(rules=[rule], on_exhausted="grace_then_pause", grace_inferences=1)
    )
    evaluator.on_usage(_record(input_tokens=1200))
    evaluator.drain_pending_advisories()

    middleware = BudgetMiddleware(get_evaluator=lambda: evaluator, request_drain=calls.append)
    await middleware.abefore_model(_State(messages=[]), None)  # type: ignore[arg-type]
    assert calls == ["budget_exhausted"]


async def test_middleware_refreshes_agent_scope_in_async_hook() -> None:
    rule = BudgetRule(scope="agent", token_limit=1000, token_kind="total", thresholds=[0.5])
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    refreshed: list[bool] = []

    async def _refresh() -> None:
        refreshed.append(True)
        evaluator.refresh_agent_scope({"input_tokens": 600, "output_tokens": 0})

    middleware = BudgetMiddleware(get_evaluator=lambda: evaluator, refresh_agent_scope=_refresh)
    await middleware.abefore_model(_State(messages=[]), None)  # type: ignore[arg-type]
    assert refreshed == [True]
    assert evaluator.snapshot().rules[0].counter == 600.0


def test_budget_advisory_includes_configured_thresholds() -> None:
    rule = BudgetRule(
        scope="session",
        usd_limit=Decimal("1.00"),
        thresholds=[0.5, 0.8, 0.95],
    )
    evaluator = _evaluator(BudgetConfig(rules=[rule]))
    check = evaluator.on_usage(_record(cost_usd=Decimal("0.80")))
    assert check.advisories
    advisory = check.advisories[0]
    assert "80% used" in advisory
    assert "configured thresholds: 50%, 80%, 95%" in advisory
