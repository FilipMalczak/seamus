"""Comprehensive tests for SupervisionMiddleware and core supervision abstractions."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver

from seamus.config.models import SteerableConfig, SteerableEmptyQueueStrategy
from seamus.harness.steerable import (
    SteerableChatModel,
    SteerableResponse,
    SteerableToolCall,
    get_steerable_registry,
)
from seamus.harness.supervision import (
    SUPERVISION_DIRECTIVE_KWARG,
    ScheduleContext,
    ScheduleDefer,
    SupervisionContext,
    SupervisionMiddleware,
    SupervisionResult,
    _ScheduleEntry,
)
from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver


def _make_steerable_model(responses: Sequence[SteerableResponse]) -> SteerableChatModel:
    """Create an isolated SteerableChatModel pre-loaded with scripted responses."""
    instance_id = f"test-supervision-{uuid4().hex}"
    instance = get_steerable_registry().get_or_create(
        instance_id,
        "agent",
        SteerableConfig(empty_queue_strategy=SteerableEmptyQueueStrategy.ERROR),
    )
    instance.replace(list(responses))
    return SteerableChatModel(instance_id=instance_id, role="agent")


def _make_echo_tool(*, name: str = "echo_tool", return_direct: bool = False) -> StructuredTool:
    def _echo(text: str) -> str:
        return f"echo:{text}"

    return StructuredTool.from_function(
        name=name,
        description="Echo back the provided text.",
        func=_echo,
        return_direct=return_direct,
    )


def _thread_config(thread_id: str | None = None) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id or f"thread-{uuid4().hex}"}}


def _assert_no_directive_between_tool_call_and_result(messages: Sequence[BaseMessage]) -> None:
    """Verify no directive sits between an AIMessage(tool_calls) and its ToolMessages."""
    pending_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            pending_ids = {str(tc["id"]) for tc in msg.tool_calls if tc.get("id")}
        elif isinstance(msg, ToolMessage):
            pending_ids.discard(msg.tool_call_id)
        else:
            is_directive = bool(
                getattr(msg, "additional_kwargs", {}).get(SUPERVISION_DIRECTIVE_KWARG)
            )
            if is_directive and pending_ids:
                pytest.fail(
                    f"Directive message injected while tool calls {pending_ids} were pending: {msg}"
                )


# ---------------------------------------------------------------------------
# 1. Construction & Validation
# ---------------------------------------------------------------------------


def test_constructor_rejects_non_callable_scheduler_and_supervisor() -> None:
    with pytest.raises(TypeError, match="scheduler must be a callable"):
        SupervisionMiddleware(
            supervisor=lambda _ctx: SupervisionResult(),
            scheduler=3,  # type: ignore[arg-type]
        )

    with pytest.raises(TypeError, match="supervisor must be a callable"):
        SupervisionMiddleware(
            supervisor="not-callable",  # type: ignore[arg-type]
            scheduler=lambda _ctx: 1,
        )


@pytest.mark.parametrize(
    ("bad_value", "exc_type"),
    [
        (-1, ValueError),
        (-100, ValueError),
        (True, TypeError),
        (False, TypeError),
        ("2", TypeError),
        (1.5, TypeError),
    ],
)
@pytest.mark.asyncio
async def test_scheduler_invalid_return_values_raise(
    bad_value: Any,
    exc_type: type[Exception],
) -> None:
    model = _make_steerable_model([SteerableResponse(text="ok")])
    mw = SupervisionMiddleware(
        supervisor=lambda _ctx: SupervisionResult(),
        scheduler=lambda _ctx: bad_value,
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(exc_type):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hello")]},
            config=_thread_config(),
        )


@pytest.mark.asyncio
async def test_supervisor_invalid_return_raises_type_error() -> None:
    model = _make_steerable_model([SteerableResponse(text="ok")])
    calls = 0

    def scheduler(_ctx: ScheduleContext) -> int | None:
        nonlocal calls
        calls += 1
        return 0 if calls == 1 else None

    mw = SupervisionMiddleware(
        supervisor=lambda _ctx: "not-a-result",  # type: ignore[arg-type]
        scheduler=scheduler,
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(TypeError, match="SupervisionResult"):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hello")]},
            config=_thread_config(),
        )


@pytest.mark.asyncio
async def test_repeated_zero_initial_raises_value_error() -> None:
    model = _make_steerable_model([SteerableResponse(text="ok")])
    mw = SupervisionMiddleware(
        supervisor=lambda _ctx: SupervisionResult(record="r"),
        scheduler=lambda _ctx: 0,
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(ValueError, match="returned 0 consecutively"):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hello")]},
            config=_thread_config(),
        )


@pytest.mark.asyncio
async def test_repeated_zero_after_positive_interval_raises_value_error() -> None:
    model = _make_steerable_model([SteerableResponse(text="done")])
    schedule_returns = iter([1, 0, 0])
    mw = SupervisionMiddleware(
        supervisor=lambda _ctx: SupervisionResult(record="r"),
        scheduler=lambda _ctx: next(schedule_returns),
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(ValueError, match="returned 0 consecutively"):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hello")]},
            config=_thread_config(),
        )


# ---------------------------------------------------------------------------
# 2. Scheduling Semantics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fixed_schedule_fires_at_exact_intervals_and_scheduler_not_polled() -> None:
    """Scheduler is called only initially and after each supervision, not on every inference."""
    tool = _make_echo_tool()
    model = _make_steerable_model(
        [
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "1"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "2"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "3"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "4"})]),
            SteerableResponse(text="all done"),
        ]
    )

    schedule_calls: list[ScheduleContext] = []
    supervision_calls: list[SupervisionContext] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        schedule_calls.append(ctx)
        return 2

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        supervision_calls.append(ctx)
        return SupervisionResult(
            directive=f"directive-{len(supervision_calls)}",
            record={"step": ctx.inference_count},
        )

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(
        model=model,
        tools=[tool],
        middleware=[mw],
        checkpointer=MemorySaver(),
    )

    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="start")]},
        config=_thread_config(),
    )

    # 5 inferences total -> supervision at inference 2 and inference 4.
    assert [c.inference_count for c in supervision_calls] == [2, 4]
    # Scheduler called 3 times: initial (0), after sup #1 (2), after sup #2 (4).
    assert [c.inference_count for c in schedule_calls] == [0, 2, 4]
    assert [len(c.previous_results) for c in schedule_calls] == [0, 1, 2]
    assert result["messages"][-1].content == "all done"
    _assert_no_directive_between_tool_call_and_result(result["messages"])


@pytest.mark.asyncio
async def test_adaptive_scheduling_and_disabling_with_none() -> None:
    tool = _make_echo_tool()
    model = _make_steerable_model(
        [
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "a"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "b"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "c"})]),
            SteerableResponse(text="final"),
        ]
    )

    supervision_counts: list[int] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        if not ctx.previous_results:
            return 1
        last_record = ctx.previous_results[-1].record
        if last_record == "go-again":
            return 1
        return None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        supervision_counts.append(ctx.inference_count)
        rec = "go-again" if len(ctx.previous_results) == 0 else "stop"
        return SupervisionResult(directive=None, record=rec)

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(
        model=model,
        tools=[tool],
        middleware=[mw],
        checkpointer=MemorySaver(),
    )
    await agent.ainvoke(
        {"messages": [HumanMessage(content="go")]},
        config=_thread_config(),
    )
    # Supervised at inference 1, then inference 2, then disabled (None) so 3 & 4 not supervised.
    assert supervision_counts == [1, 2]


@pytest.mark.asyncio
async def test_initial_zero_supervises_before_first_inference() -> None:
    model = _make_steerable_model([SteerableResponse(text="acknowledged")])
    seen_contexts: list[SupervisionContext] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 0 if not ctx.previous_results else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen_contexts.append(ctx)
        return SupervisionResult(directive="Initial guidance", record="init")

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    await agent.ainvoke(
        {"messages": [HumanMessage(content="hello")]},
        config=_thread_config(),
    )

    assert len(seen_contexts) == 1
    assert seen_contexts[0].inference_count == 0
    assert seen_contexts[0].previous_results == ()
    assert [m.content for m in seen_contexts[0].messages] == ["hello"]
    # The first (and only) model invocation must see the injected initial directive.
    assert len(model.instance.invocations) == 1
    first_prompt_contents = [m.content for m in model.instance.invocations[0]]
    assert "Initial guidance" in first_prompt_contents


@pytest.mark.asyncio
async def test_initial_none_disables_supervision_entirely() -> None:
    model = _make_steerable_model([SteerableResponse(text="plain")])
    sched_calls = 0
    sup_calls = 0

    def scheduler(_ctx: ScheduleContext) -> int | None:
        nonlocal sched_calls
        sched_calls += 1
        return None

    def supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        nonlocal sup_calls
        sup_calls += 1
        return SupervisionResult()

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        config=_thread_config(),
    )
    assert sched_calls == 1
    assert sup_calls == 0
    assert result["messages"][-1].content == "plain"


@pytest.mark.asyncio
async def test_single_post_supervision_zero_runs_one_followup_supervision() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="first answer"),
            SteerableResponse(text="second answer"),
        ]
    )
    seen: list[SupervisionContext] = []
    returns = iter([1, 0, None])

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen.append(ctx)
        if len(seen) == 1:
            return SupervisionResult(directive="first directive", record="r1")
        return SupervisionResult(directive="second directive", record="r2")

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=lambda _ctx: next(returns))
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        config=_thread_config(),
    )

    assert len(seen) == 2
    assert seen[0].inference_count == 1
    assert seen[1].inference_count == 1
    assert seen[1].previous_results == (
        SupervisionResult(directive="first directive", record="r1"),
    )
    # Directives do not show in messages, and no new agent messages arrived between the two.
    assert seen[1].messages == ()
    assert result["messages"][-1].content == "second answer"


# ---------------------------------------------------------------------------
# 3. Tool-Call Lifecycle, Final-Response Re-Entry & return_direct
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_parallel_tool_calls_complete_before_supervision_and_directive_injection() -> None:
    tool = _make_echo_tool()
    model = _make_steerable_model(
        [
            SteerableResponse(
                tool_calls=[
                    SteerableToolCall(name="echo_tool", args={"text": "x"}),
                    SteerableToolCall(name="echo_tool", args={"text": "y"}),
                ]
            ),
            SteerableResponse(text="after directive"),
        ]
    )

    seen_windows: list[tuple[BaseMessage, ...]] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 1 if not ctx.previous_results else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen_windows.append(ctx.messages)
        return SupervisionResult(directive="Synthesize x and y", record="ok")

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(
        model=model,
        tools=[tool],
        middleware=[mw],
        checkpointer=MemorySaver(),
    )
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="run two tools")]},
        config=_thread_config(),
    )

    assert len(seen_windows) == 1
    tool_msgs = [m for m in seen_windows[0] if isinstance(m, ToolMessage)]
    assert {m.content for m in tool_msgs} == {"echo:x", "echo:y"}
    _assert_no_directive_between_tool_call_and_result(result["messages"])
    # Second model call sees both tool results and the directive after them.
    second_prompt = model.instance.invocations[1]
    assert second_prompt[-1].content == "Synthesize x and y"
    assert isinstance(second_prompt[-2], ToolMessage)


@pytest.mark.asyncio
async def test_final_response_with_directive_reenters_model() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="draft answer"),
            SteerableResponse(text="revised answer"),
        ]
    )

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 1 if not ctx.previous_results else None

    def supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        return SupervisionResult(directive="Please revise your answer.", record={"rev": 1})

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="question")]},
        config=_thread_config(),
    )

    assert len(model.instance.invocations) == 2
    assert model.instance.invocations[1][-1].content == "Please revise your answer."
    assert result["messages"][-1].content == "revised answer"


@pytest.mark.asyncio
async def test_final_response_without_directive_exits_without_extra_inference() -> None:
    model = _make_steerable_model([SteerableResponse(text="final answer")])
    sup_calls = 0

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 1 if not ctx.previous_results else None

    def supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        nonlocal sup_calls
        sup_calls += 1
        return SupervisionResult(directive=None, record={"checked": True})

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="question")]},
        config=_thread_config(),
    )

    assert sup_calls == 1
    assert len(model.instance.invocations) == 1
    assert result["messages"][-1].content == "final answer"


@pytest.mark.asyncio
async def test_return_direct_tool_still_runs_due_supervision_and_reenters_on_directive() -> None:
    direct_tool = _make_echo_tool(name="direct_echo", return_direct=True)
    model = _make_steerable_model(
        [
            SteerableResponse(
                tool_calls=[SteerableToolCall(name="direct_echo", args={"text": "raw"})]
            ),
            SteerableResponse(text="post-direct synthesis"),
        ]
    )
    seen: list[SupervisionContext] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 1 if not ctx.previous_results else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen.append(ctx)
        return SupervisionResult(directive="Summarize the tool output.", record="after-direct")

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(
        model=model,
        tools=[direct_tool],
        middleware=[mw],
        checkpointer=MemorySaver(),
    )
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="do direct")]},
        config=_thread_config(),
    )

    assert len(seen) == 1
    assert any(isinstance(m, ToolMessage) and m.content == "echo:raw" for m in seen[0].messages)
    assert len(model.instance.invocations) == 2
    assert result["messages"][-1].content == "post-direct synthesis"
    _assert_no_directive_between_tool_call_and_result(result["messages"])


# ---------------------------------------------------------------------------
# 4. Incremental Message Window & Directive Exclusion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_incremental_messages_window_excludes_prior_history_and_directives() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="resp-1"),
            SteerableResponse(text="resp-2"),
            SteerableResponse(text="resp-3"),
        ]
    )
    seen_windows: list[list[str]] = []
    seen_prev_results: list[tuple[SupervisionResult, ...]] = []

    def scheduler(ctx: ScheduleContext) -> int | None:
        return 1 if len(ctx.previous_results) < 2 else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen_windows.append([str(m.content) for m in ctx.messages])
        seen_prev_results.append(ctx.previous_results)
        idx = len(ctx.previous_results) + 1
        return SupervisionResult(directive=f"DIR-{idx}", record=idx)

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    await agent.ainvoke(
        {"messages": [HumanMessage(content="user-1")]},
        config=_thread_config(),
    )

    assert seen_windows == [
        ["user-1", "resp-1"],
        ["resp-2"],
    ]
    # Directives never appear in messages; DIR-1 appears only in previous_results.
    for window in seen_windows:
        assert all(not item.startswith("DIR-") for item in window)
    assert seen_prev_results[0] == ()
    assert seen_prev_results[1] == (SupervisionResult(directive="DIR-1", record=1),)


# ---------------------------------------------------------------------------
# 5. Sync / Async Protocol Bridging
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_context_runs_sync_protocols_in_oneshot_thread_preserving_contextvars() -> None:
    model = _make_steerable_model([SteerableResponse(text="a"), SteerableResponse(text="b")])
    main_thread_id = threading.get_ident()
    ctx_var: contextvars.ContextVar[str] = contextvars.ContextVar("sup_test_var", default="unset")
    sched_threads: list[int] = []
    sup_threads: list[int] = []
    observed_ctx_vals: list[str] = []

    def sync_scheduler(ctx: ScheduleContext) -> int | None:
        sched_threads.append(threading.get_ident())
        observed_ctx_vals.append(ctx_var.get())
        return 1 if not ctx.previous_results else None

    def sync_supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        sup_threads.append(threading.get_ident())
        observed_ctx_vals.append(ctx_var.get())
        return SupervisionResult(directive="keep going", record="sync-in-async")

    mw = SupervisionMiddleware(supervisor=sync_supervisor, scheduler=sync_scheduler)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())

    token = ctx_var.set("propagated-value")
    try:
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hi")]},
            config=_thread_config(),
        )
    finally:
        ctx_var.reset(token)

    assert sched_threads and all(tid != main_thread_id for tid in sched_threads)
    assert sup_threads and all(tid != main_thread_id for tid in sup_threads)
    assert observed_ctx_vals and all(v == "propagated-value" for v in observed_ctx_vals)


@pytest.mark.asyncio
async def test_async_context_with_async_protocols_and_mixed_awaitable_lambda() -> None:
    model = _make_steerable_model([SteerableResponse(text="a"), SteerableResponse(text="b")])
    main_thread_id = threading.get_ident()
    sup_thread_ids: list[int] = []

    async def _async_sched(ctx: ScheduleContext) -> int | None:
        await asyncio.sleep(0)
        return 1 if not ctx.previous_results else None

    async def async_supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        sup_thread_ids.append(threading.get_ident())
        await asyncio.sleep(0)
        return SupervisionResult(directive="next", record="async-ok")

    # Mix: sync lambda returning an awaitable for scheduler + async def for supervisor.
    mw = SupervisionMiddleware(
        supervisor=async_supervisor,
        scheduler=lambda ctx: _async_sched(ctx),
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        config=_thread_config(),
    )
    assert sup_thread_ids == [main_thread_id]
    assert result["messages"][-1].content == "b"


def test_sync_invoke_supports_both_sync_and_async_protocols() -> None:
    # 1. Sync protocols under sync invoke()
    model_sync = _make_steerable_model([SteerableResponse(text="1"), SteerableResponse(text="2")])
    mw_sync = SupervisionMiddleware(
        supervisor=lambda _ctx: SupervisionResult(directive="again", record="s"),
        scheduler=lambda ctx: 1 if not ctx.previous_results else None,
    )
    agent_sync = create_deep_agent(
        model=model_sync, middleware=[mw_sync], checkpointer=MemorySaver()
    )
    res_sync = agent_sync.invoke(
        {"messages": [HumanMessage(content="go")]},
        config=_thread_config(),
    )
    assert res_sync["messages"][-1].content == "2"

    # 2. Async protocols under sync invoke() (bridged via asyncio.run)
    model_async = _make_steerable_model([SteerableResponse(text="1"), SteerableResponse(text="2")])

    async def async_sched(ctx: ScheduleContext) -> int | None:
        await asyncio.sleep(0)
        return 1 if not ctx.previous_results else None

    async def async_sup(_ctx: SupervisionContext) -> SupervisionResult:
        await asyncio.sleep(0)
        return SupervisionResult(directive="again-async", record="a")

    mw_async = SupervisionMiddleware(supervisor=async_sup, scheduler=async_sched)
    agent_async = create_deep_agent(
        model=model_async, middleware=[mw_async], checkpointer=MemorySaver()
    )
    res_async = agent_async.invoke(
        {"messages": [HumanMessage(content="go")]},
        config=_thread_config(),
    )
    assert res_async["messages"][-1].content == "2"


# ---------------------------------------------------------------------------
# 6. Auxiliary LLM Calls Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auxiliary_llm_calls_do_not_count_toward_schedule() -> None:
    main_model = _make_steerable_model(
        [
            SteerableResponse(text="main-1"),
            SteerableResponse(text="main-2"),
            SteerableResponse(text="main-3"),
        ]
    )
    aux_model = _make_steerable_model(
        [
            SteerableResponse(text="sched-aux-1"),
            SteerableResponse(text="sup-aux-1"),
            SteerableResponse(text="sched-aux-2"),
        ]
    )
    seen_counts: list[int] = []

    async def scheduler(ctx: ScheduleContext) -> int | None:
        await aux_model.ainvoke([HumanMessage(content="decide schedule")])
        return 1 if not ctx.previous_results else None

    async def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        seen_counts.append(ctx.inference_count)
        aux_reply = await aux_model.ainvoke([HumanMessage(content="evaluate")])
        return SupervisionResult(directive=f"aux:{aux_reply.content}", record="aux")

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler)
    agent = create_deep_agent(model=main_model, middleware=[mw], checkpointer=MemorySaver())
    await agent.ainvoke(
        {"messages": [HumanMessage(content="hello")]},
        config=_thread_config(),
    )

    assert seen_counts == [1]
    assert len(main_model.instance.invocations) == 2
    assert len(aux_model.instance.invocations) == 3


# ---------------------------------------------------------------------------
# 7. Thread Scope, Sharing, Multi-Turn & Restart Persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_thread_isolation_and_metadata_propagation() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="t1-resp"),
            SteerableResponse(text="t2-resp"),
        ]
    )
    seen_by_thread: dict[str, list[SupervisionContext]] = {}

    def scheduler(ctx: ScheduleContext) -> int | None:
        assert ctx.metadata["env"] == "test"
        assert "thread_id" in ctx.metadata
        return 1 if not ctx.previous_results else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        tid = str(ctx.metadata["thread_id"])
        seen_by_thread.setdefault(tid, []).append(ctx)
        return SupervisionResult(directive=None, record={"tid": tid})

    mw = SupervisionMiddleware(
        supervisor=supervisor,
        scheduler=scheduler,
        metadata={"env": "test"},
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())

    await agent.ainvoke({"messages": [HumanMessage(content="m1")]}, config=_thread_config("t-1"))
    await agent.ainvoke({"messages": [HumanMessage(content="m2")]}, config=_thread_config("t-2"))

    assert list(seen_by_thread.keys()) == ["t-1", "t-2"]
    assert seen_by_thread["t-1"][0].previous_results == ()
    assert seen_by_thread["t-2"][0].previous_results == ()


@pytest.mark.asyncio
async def test_multiple_supervisors_share_thread_history_with_independent_countdowns() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="r1"),
            SteerableResponse(text="r2"),
        ]
    )
    seen_a: list[SupervisionContext] = []
    seen_b: list[SupervisionContext] = []

    def sup_a(ctx: SupervisionContext) -> SupervisionResult:
        seen_a.append(ctx)
        return SupervisionResult(record="from-a")

    def sup_b(ctx: SupervisionContext) -> SupervisionResult:
        seen_b.append(ctx)
        return SupervisionResult(record="from-b")

    mw_a = SupervisionMiddleware(
        name="sup_a",
        supervisor=sup_a,
        scheduler=lambda ctx: (
            1 if not any(r.record == "from-a" for r in ctx.previous_results) else None
        ),
    )
    mw_b = SupervisionMiddleware(
        name="sup_b",
        supervisor=sup_b,
        scheduler=lambda ctx: (
            2 if not any(r.record == "from-b" for r in ctx.previous_results) else None
        ),
    )

    cfg = _thread_config("shared-thread")
    agent = create_deep_agent(model=model, middleware=[mw_a, mw_b], checkpointer=MemorySaver())
    await agent.ainvoke({"messages": [HumanMessage(content="turn-1")]}, config=cfg)
    await agent.ainvoke({"messages": [HumanMessage(content="turn-2")]}, config=cfg)

    assert len(seen_a) == 1
    assert seen_a[0].inference_count == 1
    assert seen_a[0].previous_results == ()

    assert len(seen_b) == 1
    assert seen_b[0].inference_count == 2
    # mw_b sees mw_a's result in the shared Thread history!
    assert seen_b[0].previous_results == (SupervisionResult(directive=None, record="from-a"),)
    # Cursors are per-entry, so both supervisors observe the full window since their own
    # previous checkpoint instead of whichever middleware happened to consume it first.
    assert [m.content for m in seen_a[0].messages][0] == "turn-1"
    assert "turn-2" in [m.content for m in seen_b[0].messages]


@pytest.mark.asyncio
async def test_schedule_defer_until_next_user_message_stays_silent_then_rearms() -> None:
    model = _make_steerable_model(
        [
            SteerableResponse(text="turn-1 reply"),
            SteerableResponse(text="turn-2 reply"),
        ]
    )
    supervision_calls: list[SupervisionContext] = []
    scheduler_calls = 0

    def scheduler(_ctx: ScheduleContext) -> int | ScheduleDefer:
        nonlocal scheduler_calls
        scheduler_calls += 1
        return ScheduleDefer.NEXT_USER_MESSAGE

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        supervision_calls.append(ctx)
        return SupervisionResult(record={"at": ctx.inference_count})

    mw = SupervisionMiddleware(name="deferring", supervisor=supervisor, scheduler=scheduler)
    cfg = _thread_config("defer-thread")
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())

    await agent.ainvoke({"messages": [HumanMessage(content="turn-1")]}, config=cfg)
    # No LLM supervision call happened even though the agent inferred.
    assert supervision_calls == []

    await agent.ainvoke({"messages": [HumanMessage(content="turn-2")]}, config=cfg)
    assert len(supervision_calls) == 1
    assert supervision_calls[0].inference_count == 1


def test_schedule_entry_round_trips_awaiting_state_and_cursors() -> None:
    entry = _ScheduleEntry(
        initialized=True,
        countdown=None,
        inference_count=4,
        awaiting_user_message=True,
        last_message_id="msg-1",
        message_cursor=7,
    )
    restored = _ScheduleEntry.from_dict(entry.to_dict())
    assert restored == entry
    assert restored.awaiting_user_message is True
    assert restored.last_message_id == "msg-1"
    assert restored.message_cursor == 7


def test_legacy_schedule_entry_falls_back_to_thread_level_cursor() -> None:
    legacy: dict[str, Any] = {"initialized": True, "countdown": 2, "inference_count": 3}
    restored = _ScheduleEntry.from_dict(
        legacy, legacy_last_message_id="thread-msg", legacy_cursor=9
    )
    assert restored.last_message_id == "thread-msg"
    assert restored.message_cursor == 9
    assert restored.awaiting_user_message is False

    # A brand-new entry never inherits the legacy thread-level cursor.
    fresh = _ScheduleEntry.from_dict(None, legacy_last_message_id="thread-msg", legacy_cursor=9)
    assert fresh.last_message_id is None
    assert fresh.message_cursor == 0


@pytest.mark.asyncio
async def test_persisted_countdown_and_history_survive_restart_with_sql_checkpointer(
    tmp_path: Path,
) -> None:
    """Verify deterministic countdown, inference_count, and opaque records survive restart."""
    db_path = tmp_path / "supervision_test.db"
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{db_path}"))
    await db.init_schema()
    checkpointer = AsyncSqlCheckpointSaver(db=db)
    thread_id = f"restart-thread-{uuid4().hex}"
    cfg = _thread_config(thread_id)

    observed: list[SupervisionContext] = []

    def make_middleware() -> SupervisionMiddleware:
        def record_supervisor(ctx: SupervisionContext) -> SupervisionResult:
            observed.append(ctx)
            return SupervisionResult(
                directive=None,
                record={"at": ctx.inference_count, "nested": [1, {"k": "v"}]},
            )

        # Interval of 3 across turns & restarts.
        return SupervisionMiddleware(
            supervisor=record_supervisor,
            scheduler=lambda _ctx: 3,
        )

    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            # Process 1: 2 inferences (countdown 3 -> 1, no supervision yet).
            model_1 = _make_steerable_model(
                [SteerableResponse(text="t1"), SteerableResponse(text="t2")]
            )
            agent_1 = create_deep_agent(
                model=model_1,
                middleware=[make_middleware()],
                checkpointer=checkpointer,
            )
            await agent_1.ainvoke({"messages": [HumanMessage(content="u1")]}, config=cfg)
            await agent_1.ainvoke({"messages": [HumanMessage(content="u2")]}, config=cfg)
            assert observed == []

            # Simulate full restart: evict SQL checkpointer LRU cache & rebuild graph/middleware.
            checkpointer.evict_thread_from_cache(thread_id)

            model_2 = _make_steerable_model(
                [
                    SteerableResponse(text="t3"),
                    SteerableResponse(text="t4"),
                    SteerableResponse(text="t5"),
                    SteerableResponse(text="t6"),
                ]
            )
            agent_2 = create_deep_agent(
                model=model_2,
                middleware=[make_middleware()],
                checkpointer=checkpointer,
            )
            # 3rd total inference triggers supervision #1!
            await agent_2.ainvoke({"messages": [HumanMessage(content="u3")]}, config=cfg)
            assert len(observed) == 1
            assert observed[0].inference_count == 3
            assert observed[0].previous_results == ()

            # Simulate a second restart after supervision #1 persisted its opaque record.
            checkpointer.evict_thread_from_cache(thread_id)

            model_3 = _make_steerable_model(
                [
                    SteerableResponse(text="t4"),
                    SteerableResponse(text="t5"),
                    SteerableResponse(text="t6"),
                ]
            )
            agent_3 = create_deep_agent(
                model=model_3,
                middleware=[make_middleware()],
                checkpointer=checkpointer,
            )
            await agent_3.ainvoke({"messages": [HumanMessage(content="u4")]}, config=cfg)
            await agent_3.ainvoke({"messages": [HumanMessage(content="u5")]}, config=cfg)
            assert len(observed) == 1
            # 6th total inference triggers supervision #2 with restored previous_results.
            await agent_3.ainvoke({"messages": [HumanMessage(content="u6")]}, config=cfg)
            assert len(observed) == 2
            assert observed[1].inference_count == 6
            assert observed[1].previous_results == (
                SupervisionResult(
                    directive=None,
                    record={"at": 3, "nested": [1, {"k": "v"}]},
                ),
            )

            # Confirm zero JsonPlusSerializer unregistered-type warnings.
            unregistered = [w for w in caught if "unregistered type" in str(w.message).lower()]
            assert unregistered == []
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 8. Callable Objects, Partial Functions, Exception Propagation & Immutability
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_callable_objects_and_functools_partial_satisfy_protocols() -> None:
    import functools

    class _AsyncCallableSupervisor:
        def __init__(self) -> None:
            self.calls: list[int] = []

        async def __call__(self, ctx: SupervisionContext) -> SupervisionResult:
            self.calls.append(ctx.inference_count)
            await asyncio.sleep(0)
            return SupervisionResult(directive=None, record={"obj": True})

    async def _sched_with_step(step: int, ctx: ScheduleContext) -> int | None:
        await asyncio.sleep(0)
        return step if not ctx.previous_results else None

    sup_obj = _AsyncCallableSupervisor()
    sched_partial = functools.partial(_sched_with_step, 1)

    model = _make_steerable_model([SteerableResponse(text="done")])
    mw = SupervisionMiddleware(supervisor=sup_obj, scheduler=sched_partial)
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    await agent.ainvoke({"messages": [HumanMessage(content="hi")]}, config=_thread_config())
    assert sup_obj.calls == [1]


@pytest.mark.asyncio
async def test_sync_exception_in_async_context_propagates_cleanly() -> None:
    model = _make_steerable_model([SteerableResponse(text="done")])

    def failing_supervisor(_ctx: SupervisionContext) -> SupervisionResult:
        raise RuntimeError("boom-from-sync-thread")

    mw = SupervisionMiddleware(
        supervisor=failing_supervisor,
        scheduler=lambda _ctx: 1,
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(RuntimeError, match="boom-from-sync-thread"):
        await agent.ainvoke({"messages": [HumanMessage(content="hi")]}, config=_thread_config())


def test_async_exception_in_sync_context_propagates_cleanly() -> None:
    model = _make_steerable_model([SteerableResponse(text="done")])

    async def failing_scheduler(_ctx: ScheduleContext) -> int | None:
        await asyncio.sleep(0)
        raise RuntimeError("boom-from-async-in-sync")

    mw = SupervisionMiddleware(
        supervisor=lambda _ctx: SupervisionResult(),
        scheduler=failing_scheduler,
    )
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    with pytest.raises(RuntimeError, match="boom-from-async-in-sync"):
        agent.invoke({"messages": [HumanMessage(content="hi")]}, config=_thread_config())


@pytest.mark.asyncio
async def test_contexts_are_frozen_and_metadata_is_read_only() -> None:
    model = _make_steerable_model([SteerableResponse(text="ok")])
    checked = False

    def scheduler(ctx: ScheduleContext) -> int | None:
        with pytest.raises(TypeError):
            ctx.metadata["mutated"] = True  # type: ignore[index]
        return 1 if not ctx.previous_results else None

    def supervisor(ctx: SupervisionContext) -> SupervisionResult:
        nonlocal checked
        with pytest.raises(TypeError):
            ctx.metadata["mutated"] = True  # type: ignore[index]
        checked = True
        return SupervisionResult(directive=None, record=None)

    mw = SupervisionMiddleware(supervisor=supervisor, scheduler=scheduler, metadata={"k": "v"})
    agent = create_deep_agent(model=model, middleware=[mw], checkpointer=MemorySaver())
    await agent.ainvoke({"messages": [HumanMessage(content="hi")]}, config=_thread_config())
    assert checked is True
