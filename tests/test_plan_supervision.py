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


# ---------------------------------------------------------------------------
# 0105: Dynamic Plan/Execute Supervision Tests
# ---------------------------------------------------------------------------


def test_plan_execute_supervision_config_validation_and_fingerprint() -> None:
    """PlanExecuteSupervisionConfig validates model/secrets, overrides, and fingerprint."""
    from seamus.config.models import PlanExecuteSupervisionConfig

    default_cfg = AgentConfig()
    assert default_cfg.plan_execute_supervision.enabled is True
    assert default_cfg.plan_execute_supervision.model == "openai/gpt-oss-120b"
    assert default_cfg.plan_execute_supervision.interval is None

    with pytest.raises(ValidationError):
        PlanExecuteSupervisionConfig(enabled=True, model="")

    with pytest.raises(ValidationError):
        PlanExecuteSupervisionConfig(enabled=True, model="${secret('/api/key')}")

    with pytest.raises(ValidationError):
        PlanExecuteSupervisionConfig(interval=0)

    # Disabled config allows empty/None model.
    disabled = PlanExecuteSupervisionConfig(enabled=False, model=None)
    assert disabled.enabled is False

    # Excluded from execution_fingerprint so tuning supervision does not fork an Attempt.
    alt_cfg = AgentConfig(
        plan_execute_supervision=PlanExecuteSupervisionConfig(
            enabled=False, model=None, interval=20
        )
    )
    assert default_cfg.execution_fingerprint() == alt_cfg.execution_fingerprint()

    # copy_with_overrides merges nested fields cleanly.
    merged = default_cfg.copy_with_overrides(
        AgentConfig(
            plan_execute_supervision=PlanExecuteSupervisionConfig(interval=6),
        )
    )
    assert merged.plan_execute_supervision.interval == 6
    assert merged.plan_execute_supervision.enabled is True


def test_plan_execute_scheduler_gating_and_adaptive_cadence() -> None:
    """PlanExecuteScheduler gates strictly to plan/execute and adapts cadence by assessment."""
    from seamus.config.models import PlanExecuteSupervisionConfig
    from seamus.harness.plan_supervision import PlanExecuteScheduler
    from seamus.harness.supervision import SupervisionResult

    thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value)
    base_interval: int | None = 10
    exec_cfg = PlanExecuteSupervisionConfig(enabled=True, model="openai/gpt-oss-120b")

    scheduler = PlanExecuteScheduler(
        get_thread=lambda: thread,
        get_base_interval=lambda: base_interval,
        get_execute_config=lambda: exec_cfg,
    )

    # Initial schedule uses base interval.
    assert scheduler(ScheduleContext(inference_count=0, previous_results=())) == 10

    # on_track backs off up to 15.
    on_track_res = SupervisionResult(
        directive=None, record={"phase": "execute", "assessment": "on_track"}
    )
    assert scheduler(ScheduleContext(inference_count=10, previous_results=(on_track_res,))) == 15

    # thrashing / drifting / scope_creep tighten cadence to base // 2 (min 4).
    for bad in ("thrashing", "drifting", "scope_creep"):
        bad_res = SupervisionResult(
            directive="fix it", record={"phase": "execute", "assessment": bad}
        )
        assert scheduler(ScheduleContext(inference_count=10, previous_results=(bad_res,))) == 5

    # ready_to_finish checks again quickly (4).
    ready_res = SupervisionResult(
        directive="wrap up", record={"phase": "execute", "assessment": "ready_to_finish"}
    )
    assert scheduler(ScheduleContext(inference_count=10, previous_results=(ready_res,))) == 4

    # Disabled config or other phases return None.
    exec_cfg = PlanExecuteSupervisionConfig(enabled=False, model=None)
    assert scheduler(ScheduleContext(inference_count=0, previous_results=())) is None

    exec_cfg = PlanExecuteSupervisionConfig(enabled=True, model="openai/gpt-oss-120b", interval=6)
    assert scheduler(ScheduleContext(inference_count=0, previous_results=())) == 6

    thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value)
    assert scheduler(ScheduleContext(inference_count=0, previous_results=())) is None


def test_is_plan_supervision_active_execute_phase() -> None:
    """is_plan_supervision_active enables supervisory prompt in plan/execute when configured."""
    from seamus.config.models import PlanExecuteSupervisionConfig

    exec_thread = Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value)
    enabled_cfg = PlanExecuteSupervisionConfig(enabled=True, model="openai/gpt-oss-120b")
    disabled_cfg = PlanExecuteSupervisionConfig(enabled=False, model=None)

    assert is_plan_supervision_active(exec_thread, 10) is False
    assert is_plan_supervision_active(exec_thread, 10, enabled_cfg) is True
    assert is_plan_supervision_active(exec_thread, None, enabled_cfg) is False
    assert (
        is_plan_supervision_active(
            exec_thread,
            None,
            PlanExecuteSupervisionConfig(enabled=True, model="openai/gpt-oss-120b", interval=8),
        )
        is True
    )
    assert is_plan_supervision_active(exec_thread, 10, disabled_cfg) is False


@pytest.mark.asyncio
async def test_plan_execute_supervisor_silent_on_track_and_intervenes_on_thrashing() -> None:
    """PlanExecuteSupervisor stays silent on_track, intervenes on thrashing, degrades safely."""
    import json
    from typing import Any

    from seamus.harness.plan_supervision import PlanExecuteSupervisor

    emitted: list[str] = []
    recorded: list[dict[str, Any]] = []
    seen_payloads: list[str] = []
    seen_instructions: list[str] = []
    responses: list[str | Exception] = [
        json.dumps(
            {
                "assessment": "on_track",
                "plan_progress": {
                    "completed": ["Backend route"],
                    "in_progress": ["UI component"],
                    "remaining": ["Tests"],
                },
                "issue_summary": "",
                "directive": "This should be suppressed because assessment is on_track.",
            }
        ),
        json.dumps(
            {
                "assessment": "thrashing",
                "plan_progress": {
                    "completed": ["Backend route"],
                    "in_progress": ["UI tests"],
                    "remaining": ["Docs"],
                },
                "issue_summary": "Repeated inline python scripts on failing test.",
                "directive": (
                    "Stop writing temp debug files; use edit_file and verify the plan assertion."
                ),
            }
        ),
        RuntimeError("transient daemon failure"),
    ]

    async def fake_invoke(instructions: str, payload: str) -> str:
        seen_instructions.append(instructions)
        seen_payloads.append(payload)
        nxt = responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def on_directive(text: str) -> None:
        emitted.append(text)

    supervisor = PlanExecuteSupervisor(
        get_plan_text=lambda: (
            "/workspace/plan.md",
            "## Proposed Changes\n- Update GitDetailsView",
        ),
        get_repo_snapshot=lambda: (
            "Repo `/projects/seamus` (branch: `0105-test`):\n  M ui/src/GitDetailsView.tsx"
        ),
        get_todos_snapshot=lambda: "- [DONE] (a1b2) Backend\n- [WIP] (c3d4) UI tests",
        invoke_llm=fake_invoke,
        on_directive=on_directive,
        on_record=lambda rec: recorded.append(rec),
    )

    # 1. on_track -> silent (directive=None), plan_progress persisted in record.
    ctx1 = SupervisionContext(
        messages=(
            HumanMessage(content="Proceed"),
            HumanMessage(content="After the planned tests, also document the new option."),
        ),
        previous_results=(),
        inference_count=10,
    )
    res1 = await supervisor(ctx1)
    assert res1.directive is None
    assert res1.record["assessment"] == "on_track"
    assert res1.record["plan_progress"]["completed"] == ["Backend route"]
    assert emitted == []
    assert "Update GitDetailsView" in seen_payloads[0]
    assert "0105-test" in seen_payloads[0]
    assert "After the planned tests, also document the new option." in seen_payloads[0]
    assert "user-authored messages" in seen_instructions[0]
    assert (
        "not scope creep merely because it was absent from the approved plan"
        in seen_instructions[0]
    )
    assert "not explicitly requested by the user" in seen_instructions[0]
    assert "no clear user-authored follow-up" in seen_instructions[0]

    # 2. thrashing -> emits formatted directive and passes prior checkpoint in payload.
    ctx2 = SupervisionContext(
        messages=(HumanMessage(content="still debugging"),),
        previous_results=(res1,),
        inference_count=20,
    )
    res2 = await supervisor(ctx2)
    assert res2.directive is not None
    assert res2.directive.startswith("**Supervision checkpoint (Plan / Execute):**\n")
    assert "temp debug files" in res2.directive
    assert len(emitted) == 1
    assert '"completed": ["Backend route"]' in seen_payloads[1]

    # 3. Daemon exception -> gracefully degrades to directive=None without raising.
    ctx3 = SupervisionContext(
        messages=(),
        previous_results=(res1, res2),
        inference_count=25,
    )
    res3 = await supervisor(ctx3)
    assert res3.directive is None
    assert res3.record["assessment"] == "on_track"
    assert "transient daemon failure" in res3.record["error"]
    assert len(recorded) == 3


@pytest.mark.asyncio
async def test_plan_execute_supervisor_skips_when_transition_pending() -> None:
    """PlanExecuteSupervisor skips without invoking LLM when a phase transition is pending."""
    from seamus.harness.plan_supervision import PlanExecuteSupervisor

    called = False

    async def fake_invoke(_instructions: str, _payload: str) -> str:
        nonlocal called
        called = True
        return "{}"

    supervisor = PlanExecuteSupervisor(
        get_plan_text=lambda: (None, None),
        get_repo_snapshot=lambda: "",
        get_todos_snapshot=lambda: "",
        invoke_llm=fake_invoke,
        is_transition_pending=lambda: True,
    )
    res = await supervisor(SupervisionContext(messages=(), previous_results=(), inference_count=5))
    assert res.directive is None
    assert res.record["skipped"] == "pending_phase_transition"
    assert called is False


@pytest.mark.asyncio
async def test_plan_execute_supervisor_emits_daemon_bubble(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from seamus.domain.entities import Session
    from seamus.harness.daemon_messages import daemon_info_from_event
    from seamus.harness.runner import SessionAgentRunner

    cfg = AgentConfig(
        inference={"credential": "test-key"},  # type: ignore[arg-type]
        plan_execute_supervision={"enabled": True, "model": "openai/gpt-oss-120b"},  # type: ignore[arg-type]
    )
    session = Session(agent_id=uuid4(), config=cfg)
    thread = session.create_thread()
    runner = SessionAgentRunner(session=session)

    seen: list[object] = []

    async def fake_broadcast(event: object) -> None:
        seen.append(event)

    async def fake_invoke_daemon(**kwargs: object) -> tuple[str, None]:
        return "PLAN ANSWER", None

    runner.broadcaster.broadcast = fake_broadcast  # type: ignore[method-assign]
    monkeypatch.setattr("seamus.harness.daemons.engine.invoke_daemon", fake_invoke_daemon)

    result = await runner._invoke_plan_execute_supervisor("instructions", "payload")
    assert result == "PLAN ANSWER"

    infos = [daemon_info_from_event(ev) for ev in seen]
    assert any(info and info["kind"] == "plan_execute_supervisor" for info in infos)
    assert any(daemon_info_from_event(ev) is not None for ev in thread.events)
