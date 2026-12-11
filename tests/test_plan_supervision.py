"""Tests for Plan-mode supervision (discuss/make supervisors, config, and transport prefix)."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver
from pydantic import ValidationError

from seamus.config.models import (
    AgentConfig,
    ArtifactsImplementation,
    SteerableConfig,
    SteerableEmptyQueueStrategy,
)
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import Thread
from seamus.domain.modes import ModeName, PlanPhase
from seamus.harness.plan_supervision import (
    PLAN_DISCUSS_DIRECTIVE,
    PLAN_MAKE_DIRECTIVE_ARTIFACTS,
    PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS,
    PlanDiscussSupervisor,
    PlanMakeSupervisor,
    PlanPhaseScheduler,
    format_supervisory_directive,
    is_plan_supervision_active,
)
from seamus.harness.steerable import (
    SteerableChatModel,
    SteerableResponse,
    SteerableToolCall,
    get_steerable_registry,
)
from seamus.harness.supervision import (
    SUPERVISION_DIRECTIVE_KWARG,
    ScheduleContext,
    SupervisionContext,
    SupervisionMiddleware,
)
from seamus.persistence.checkpointer import reconstruct_agui_events_from_messages


def _make_steerable_model(responses: Sequence[SteerableResponse]) -> SteerableChatModel:
    instance_id = f"test-plan-supervision-{uuid4().hex}"
    instance = get_steerable_registry().get_or_create(
        instance_id,
        "agent",
        SteerableConfig(empty_queue_strategy=SteerableEmptyQueueStrategy.ERROR),
    )
    instance.replace(list(responses))
    return SteerableChatModel(instance_id=instance_id, role="agent")


def _make_echo_tool() -> StructuredTool:
    return StructuredTool.from_function(
        name="echo_tool",
        description="Echo back the provided text.",
        func=lambda text: f"echo:{text}",
    )


def _thread_config(thread_id: str | None = None) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id or f"thread-{uuid4().hex}"}}


# ---------------------------------------------------------------------------
# 1. AgentConfig.plan_supervision_interval
# ---------------------------------------------------------------------------


def test_agent_config_plan_supervision_interval_defaults_validation_and_fingerprint() -> None:
    base = AgentConfig()
    assert base.plan_supervision_interval == 10

    disabled = AgentConfig(plan_supervision_interval=None)
    assert disabled.plan_supervision_interval is None

    custom = AgentConfig(plan_supervision_interval=15)
    assert custom.plan_supervision_interval == 15

    # 0 and negative values are rejected.
    with pytest.raises(ValidationError):
        AgentConfig(plan_supervision_interval=0)
    with pytest.raises(ValidationError):
        AgentConfig(plan_supervision_interval=-5)

    # copy_with_overrides preserves base unless explicitly overridden (including to None).
    inherited = base.copy_with_overrides(AgentConfig(model_name="other/model"))
    assert inherited.plan_supervision_interval == 10
    overridden = base.copy_with_overrides(AgentConfig(plan_supervision_interval=12))
    assert overridden.plan_supervision_interval == 12
    cleared = base.copy_with_overrides(AgentConfig(plan_supervision_interval=None))
    assert cleared.plan_supervision_interval is None

    # Excluded from execution_fingerprint so live cadence edits do not fork Attempts.
    assert base.execution_fingerprint() == custom.execution_fingerprint()
    assert base.execution_fingerprint() == disabled.execution_fingerprint()


# ---------------------------------------------------------------------------
# 2. PlanPhaseScheduler & Supervisor Types
# ---------------------------------------------------------------------------


def test_plan_phase_scheduler_gates_by_mode_phase_and_interval() -> None:
    active_thread: Thread | None = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value)
    interval: int | None = 30
    ctx = ScheduleContext(inference_count=0, previous_results=())

    discuss_sched = PlanPhaseScheduler(
        target_phase=PlanPhase.DISCUSS,
        get_thread=lambda: active_thread,
        get_interval=lambda: interval,
    )
    make_sched = PlanPhaseScheduler(
        target_phase=PlanPhase.MAKE,
        get_thread=lambda: active_thread,
        get_interval=lambda: interval,
    )

    assert discuss_sched(ctx) == 30
    assert make_sched(ctx) is None

    active_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.MAKE.value)
    assert discuss_sched(ctx) is None
    assert make_sched(ctx) == 30

    active_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value)
    assert discuss_sched(ctx) is None
    assert make_sched(ctx) is None

    active_thread = Thread(mode=ModeName.CHAT.value, phase=None)
    assert discuss_sched(ctx) is None
    assert make_sched(ctx) is None

    active_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value)
    interval = None
    assert discuss_sched(ctx) is None

    active_thread = None
    interval = 30
    assert discuss_sched(ctx) is None


@pytest.mark.asyncio
async def test_plan_supervisors_directives_and_pending_transition_skip() -> None:
    emitted: list[str] = []

    async def on_directive(d: str) -> None:
        emitted.append(d)

    ctx = SupervisionContext(messages=(), previous_results=(), inference_count=30)

    discuss_sup = PlanDiscussSupervisor(on_directive=on_directive)
    res_discuss = await discuss_sup(ctx)
    assert res_discuss.directive == PLAN_DISCUSS_DIRECTIVE
    assert SYNTHETIC_MESSAGE_INDICATOR not in (res_discuss.directive or "")
    assert res_discuss.record == {"phase": "discuss", "inference_count": 30}
    assert emitted == [PLAN_DISCUSS_DIRECTIVE]

    make_sup_art = PlanMakeSupervisor(
        get_artifacts_implementation=lambda: ArtifactsImplementation.SEAMUS,
        on_directive=on_directive,
    )
    res_make_art = await make_sup_art(ctx)
    assert res_make_art.directive == PLAN_MAKE_DIRECTIVE_ARTIFACTS
    assert SYNTHETIC_MESSAGE_INDICATOR not in (res_make_art.directive or "")

    make_sup_no_art = PlanMakeSupervisor(
        get_artifacts_implementation=lambda: ArtifactsImplementation.NONE,
    )
    res_make_no_art = await make_sup_no_art(ctx)
    assert res_make_no_art.directive == PLAN_MAKE_DIRECTIVE_NO_ARTIFACTS
    assert "/workspace/plan.md" in (res_make_no_art.directive or "")

    # Pending phase transition skips cleanly without injecting a directive.
    emitted.clear()
    discuss_skip = PlanDiscussSupervisor(
        is_transition_pending=lambda: True,
        on_directive=on_directive,
    )
    skipped = await discuss_skip(ctx)
    assert skipped.directive is None
    assert skipped.record["skipped"] == "pending_phase_transition"
    assert emitted == []


# ---------------------------------------------------------------------------
# 3. Transport-Only Synthetic Prefix & Reconstruction Deduplication
# ---------------------------------------------------------------------------


def test_supervisory_prefix_applied_consistently_and_deduplicates_on_reconstruction() -> None:
    prefixed = format_supervisory_directive(PLAN_DISCUSS_DIRECTIVE)
    assert prefixed.startswith(f"{SUPERVISORY_MESSAGE_INDICATOR}\n")
    assert format_supervisory_directive(prefixed) == prefixed
    assert SYNTHETIC_MESSAGE_INDICATOR not in prefixed

    # Legacy unprefixed checkpoint directive is upgraded to SUPERVISORY_MESSAGE_INDICATOR on recon.
    checkpoint_msg = HumanMessage(
        content=PLAN_DISCUSS_DIRECTIVE,
        id="sup-msg-1",
        additional_kwargs={SUPERVISION_DIRECTIVE_KWARG: True},
    )
    events, changed = reconstruct_agui_events_from_messages(
        messages=[checkpoint_msg],
        existing_events=[],
        thread_id="t1",
    )
    assert changed is True
    content_events = [ev for ev in events if getattr(ev, "type", None) == "TEXT_MESSAGE_CONTENT"]
    assert len(content_events) == 1
    assert content_events[0].delta == prefixed

    # If the live transport already emitted the prefixed directive (with a different msg id),
    # reconstruction deduplicates it cleanly.
    live_events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "live-1", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "live-1", "delta": prefixed},
        {"type": "TEXT_MESSAGE_END", "message_id": "live-1"},
    ]
    deduped, changed_again = reconstruct_agui_events_from_messages(
        messages=[checkpoint_msg],
        existing_events=live_events,
        thread_id="t1",
    )
    assert changed_again is False
    assert len(deduped) == 3

    # Verify is_plan_supervision_active helper across modes/phases/intervals
    assert is_plan_supervision_active(
        Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value), 10
    )
    assert is_plan_supervision_active(
        Thread(mode=ModeName.PLAN.value, phase=PlanPhase.MAKE.value), 10
    )
    assert not is_plan_supervision_active(
        Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value), None
    )
    assert not is_plan_supervision_active(
        Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value), 10
    )
    assert not is_plan_supervision_active(Thread(mode=ModeName.CHAT.value, phase=None), 10)
    assert not is_plan_supervision_active(None, 10)


# ---------------------------------------------------------------------------
# 4. End-to-End DeepAgent Integration Across Plan Phases & Chat Mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_discuss_and_make_supervised_while_execute_and_chat_unsupervised() -> None:
    current_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value)
    interval: int | None = 2
    transported: list[str] = []

    async def on_directive(directive: str) -> None:
        transported.append(format_supervisory_directive(directive))

    discuss_mw = SupervisionMiddleware(
        name="PlanDiscussSupervision",
        supervisor=PlanDiscussSupervisor(on_directive=on_directive),
        scheduler=PlanPhaseScheduler(
            target_phase=PlanPhase.DISCUSS,
            get_thread=lambda: current_thread,
            get_interval=lambda: interval,
        ),
        directive_formatter=format_supervisory_directive,
    )
    make_mw = SupervisionMiddleware(
        name="PlanMakeSupervision",
        supervisor=PlanMakeSupervisor(on_directive=on_directive),
        scheduler=PlanPhaseScheduler(
            target_phase=PlanPhase.MAKE,
            get_thread=lambda: current_thread,
            get_interval=lambda: interval,
        ),
        directive_formatter=format_supervisory_directive,
    )

    tool = _make_echo_tool()
    model = _make_steerable_model(
        [
            # Plan/Discuss: 3 inferences (supervision fires at inference 2, NOT 0)
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "1"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "2"})]),
            SteerableResponse(text="discuss complete"),
            # Plan/Make: 3 inferences (supervision fires at inference 2, NOT 0)
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "3"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "4"})]),
            SteerableResponse(text="make complete"),
            # Plan/Execute: 3 inferences (NO supervision)
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "5"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "6"})]),
            SteerableResponse(text="execute complete"),
            # Chat mode: 3 inferences (NO supervision)
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "7"})]),
            SteerableResponse(tool_calls=[SteerableToolCall(name="echo_tool", args={"text": "8"})]),
            SteerableResponse(text="chat complete"),
        ]
    )

    agent = create_deep_agent(
        model=model,
        tools=[tool],
        middleware=[discuss_mw, make_mw],
        checkpointer=MemorySaver(),
    )

    # 1. Plan/Discuss thread
    await agent.ainvoke(
        {"messages": [HumanMessage(content="explore codebase")]},
        config=_thread_config("thread-discuss"),
    )
    # Inference 0 had no directive; inference 2 (the 3rd call, index 2) received Discuss directive.
    expected_discuss = format_supervisory_directive(PLAN_DISCUSS_DIRECTIVE)
    assert expected_discuss not in [str(m.content) for m in model.instance.invocations[0]]
    assert model.instance.invocations[2][-1].content == expected_discuss
    assert str(model.instance.invocations[2][-1].content).startswith(SUPERVISORY_MESSAGE_INDICATOR)

    # 2. Plan/Make thread
    current_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.MAKE.value)
    await agent.ainvoke(
        {"messages": [HumanMessage(content="write plan")]},
        config=_thread_config("thread-make"),
    )
    expected_make = format_supervisory_directive(PLAN_MAKE_DIRECTIVE_ARTIFACTS)
    assert expected_make not in [str(m.content) for m in model.instance.invocations[3]]
    assert model.instance.invocations[5][-1].content == expected_make
    assert str(model.instance.invocations[5][-1].content).startswith(SUPERVISORY_MESSAGE_INDICATOR)

    # 3. Plan/Execute thread (no supervision)
    current_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value)
    await agent.ainvoke(
        {"messages": [HumanMessage(content="execute plan")]},
        config=_thread_config("thread-execute"),
    )

    # 4. Chat mode thread (no supervision)
    current_thread = Thread(mode=ModeName.CHAT.value, phase=None)
    await agent.ainvoke(
        {"messages": [HumanMessage(content="quick chat")]},
        config=_thread_config("thread-chat"),
    )

    # Exactly two directives transported: one in discuss, one in make — both prefixed.
    assert transported == [expected_discuss, expected_make]
