"""Tests for Chat-mode intent supervision (prompt prep + directive daemons)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from seamus.config.models import AgentConfig, ChatSupervisionConfig, InferenceConfig
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR
from seamus.domain.entities import Thread
from seamus.domain.modes import ModeName, PlanPhase
from seamus.harness.chat_supervision import (
    CHAT_SUPERVISION_DIRECTIVE_HEADER,
    ChatPrepScheduler,
    ChatPromptPrepSupervisor,
    ChatSupervisionScheduler,
    ChatSupervisionSupervisor,
    is_chat_supervision_active,
    parse_chat_prep_verdict,
    parse_chat_supervision_verdict,
)
from seamus.harness.health import ErrorDisposition
from seamus.harness.supervision import (
    ScheduleContext,
    ScheduleDefer,
    SupervisionContext,
    SupervisionResult,
)


def _chat_thread() -> Thread:
    return Thread(mode=ModeName.CHAT.value, phase=None)


def _prep_record(
    *,
    status: str = "ready",
    supervisor_prompt: str | None = "Keep the diff limited to src/seamus.",
    next_check: Any = 5,
    pct: int = 0,
    inference_count: int = 0,
) -> SupervisionResult:
    return SupervisionResult(
        directive=None,
        record={
            "kind": "chat_prep",
            "inference_count": inference_count,
            "status": status,
            "goal_summary": "Implement chat supervision.",
            "supervisor_prompt": supervisor_prompt,
            "change_reason": "",
            "next_check": next_check,
            "supervision_adjustment_pct": pct,
        },
    )


def _supervision_record(
    *, supervisor_prompt: str | None, assessment: str = "on_track"
) -> dict[str, Any]:
    return {
        "kind": "chat_supervisor",
        "inference_count": 3,
        "assessment": assessment,
        "issue_summary": "",
        "directive": None,
        "supervisor_prompt": supervisor_prompt,
        "goal_summary": "Implement chat supervision.",
        "prep_inference_count": 0,
    }


def _schedule_ctx(
    *, results: tuple[SupervisionResult, ...] = (), inference_count: int = 0
) -> ScheduleContext:
    return ScheduleContext(inference_count=inference_count, previous_results=results)


# ---------------------------------------------------------------------------
# 1. Configuration
# ---------------------------------------------------------------------------


def test_chat_supervision_config_defaults_and_validation() -> None:
    cfg = AgentConfig().chat_supervision
    assert cfg.enabled is True
    assert cfg.interval == 10
    assert cfg.prep_interval == 10
    assert cfg.max_adjustment_pct == 10
    assert cfg.model == "openai/gpt-oss-120b"
    assert cfg.provider is None

    with pytest.raises(ValidationError):
        ChatSupervisionConfig(enabled=True, model="")
    with pytest.raises(ValidationError):
        ChatSupervisionConfig(interval=0)
    with pytest.raises(ValidationError):
        ChatSupervisionConfig(prep_interval=0)
    with pytest.raises(ValidationError):
        ChatSupervisionConfig(max_adjustment_pct=51)
    with pytest.raises(ValidationError):
        ChatSupervisionConfig(max_adjustment_pct=-1)
    with pytest.raises(ValidationError):
        ChatSupervisionConfig(model="${secret}")

    disabled = ChatSupervisionConfig(enabled=False, model="")
    assert disabled.enabled is False


def test_chat_supervision_disabled_validation_bypassed_when_disabled() -> None:
    cfg = ChatSupervisionConfig(enabled=False, model=None)
    assert cfg.model is None


def test_chat_supervision_copy_with_overrides_nested_merge() -> None:
    base = AgentConfig(chat_supervision=ChatSupervisionConfig(interval=20, prep_interval=7))
    overrides = AgentConfig(chat_supervision=ChatSupervisionConfig(enabled=False, interval=4))
    merged = base.copy_with_overrides(overrides)

    assert merged.chat_supervision.enabled is False
    assert merged.chat_supervision.interval == 4
    # Untouched nested fields are preserved from the base config.
    assert merged.chat_supervision.prep_interval == 7
    assert merged.chat_supervision.max_adjustment_pct == 10


def test_chat_supervision_copy_with_overrides_provider_merge() -> None:
    base = AgentConfig()
    overrides = AgentConfig(
        chat_supervision=ChatSupervisionConfig(
            provider=InferenceConfig(credential="chat-cred"),
        )
    )
    merged = base.copy_with_overrides(overrides)
    assert merged.chat_supervision.provider is not None
    assert merged.chat_supervision.provider.credential == "chat-cred"


def test_chat_supervision_excluded_from_execution_fingerprint() -> None:
    base = AgentConfig()
    changed = AgentConfig(
        chat_supervision=ChatSupervisionConfig(interval=3, prep_interval=2, enabled=False)
    )
    assert base.execution_fingerprint() == changed.execution_fingerprint()
    assert "chat_supervision" not in base.execution_fingerprint()


# ---------------------------------------------------------------------------
# 2. Verdict parsing
# ---------------------------------------------------------------------------


def test_parse_chat_prep_verdict_accepts_fenced_and_bare_json() -> None:
    bare = (
        '{"status": "ready", "goal_summary": "g", "supervisor_prompt": "Do the thing.", '
        '"change_reason": "first goal", "next_check": 4, "supervision_adjustment_pct": 5}'
    )
    verdict = parse_chat_prep_verdict(bare)
    assert verdict["status"] == "ready"
    assert verdict["supervisor_prompt"] == "Do the thing."
    assert verdict["next_check"] == 4
    assert verdict["supervision_adjustment_pct"] == 5

    fenced = f"```json\n{bare}\n```"
    assert parse_chat_prep_verdict(fenced)["status"] == "ready"

    prose = f"Here is my verdict:\n{bare}\nThanks."
    assert parse_chat_prep_verdict(prose)["next_check"] == 4


def test_parse_chat_prep_verdict_malformed_falls_back_to_needs_more_context() -> None:
    for raw in (None, "", "   ", "not json at all", '{"status": "bogus"}'):
        verdict = parse_chat_prep_verdict(raw)
        assert verdict["status"] == "needs_more_context"
        assert verdict["supervisor_prompt"] is None
        assert verdict["next_check"] is None


def test_parse_chat_prep_verdict_downgrades_ready_without_prompt() -> None:
    verdict = parse_chat_prep_verdict(
        '{"status": "ready", "supervisor_prompt": "   ", "next_check": 3}'
    )
    assert verdict["status"] == "needs_more_context"
    assert verdict["supervisor_prompt"] is None


def test_parse_chat_prep_verdict_next_check_coercion() -> None:
    assert (
        parse_chat_prep_verdict(
            '{"status": "ready", "supervisor_prompt": "p", "next_check": "next_user_message"}'
        )["next_check"]
        == "next_user_message"
    )
    assert (
        parse_chat_prep_verdict('{"status": "ready", "supervisor_prompt": "p", "next_check": "7"}')[
            "next_check"
        ]
        == 7
    )
    assert (
        parse_chat_prep_verdict('{"status": "ready", "supervisor_prompt": "p", "next_check": 0}')[
            "next_check"
        ]
        is None
    )
    assert (
        parse_chat_prep_verdict(
            '{"status": "ready", "supervisor_prompt": "p", "next_check": "soon"}'
        )["next_check"]
        is None
    )


def test_parse_chat_prep_verdict_garbage_pct_becomes_zero() -> None:
    verdict = parse_chat_prep_verdict(
        '{"status": "ready", "supervisor_prompt": "p", "supervision_adjustment_pct": "lots"}'
    )
    assert verdict["supervision_adjustment_pct"] == 0


def test_parse_chat_supervision_verdict_on_track_forces_silence() -> None:
    verdict = parse_chat_supervision_verdict(
        '{"assessment": "on_track", "issue_summary": "fine", "directive": "do more"}'
    )
    assert verdict["assessment"] == "on_track"
    assert verdict["directive"] is None


def test_parse_chat_supervision_verdict_keeps_directive_when_drifting() -> None:
    verdict = parse_chat_supervision_verdict(
        '{"assessment": "drifting", "issue_summary": "off goal", "directive": "Return to X."}'
    )
    assert verdict["assessment"] == "drifting"
    assert verdict["directive"] == "Return to X."


def test_parse_chat_supervision_verdict_malformed_is_silent() -> None:
    for raw in (None, "", "nope", '{"assessment": "unknown"}'):
        verdict = parse_chat_supervision_verdict(raw)
        assert verdict["assessment"] == "on_track"
        assert verdict["directive"] is None


# ---------------------------------------------------------------------------
# 3. Schedulers
# ---------------------------------------------------------------------------


def test_is_chat_supervision_active() -> None:
    cfg = ChatSupervisionConfig()
    assert is_chat_supervision_active(_chat_thread(), cfg) is True
    assert is_chat_supervision_active(None, cfg) is False
    assert is_chat_supervision_active(Thread(mode=ModeName.PLAN.value), cfg) is False
    assert is_chat_supervision_active(_chat_thread(), ChatSupervisionConfig(enabled=False)) is False


def test_chat_prep_scheduler_gates_non_chat_and_disabled() -> None:
    planner = ChatPrepScheduler(
        get_thread=lambda: Thread(mode=ModeName.PLAN.value, phase=PlanPhase.DISCUSS.value),
        get_config=ChatSupervisionConfig,
    )
    assert planner(_schedule_ctx()) is None

    disabled = ChatPrepScheduler(
        get_thread=_chat_thread,
        get_config=lambda: ChatSupervisionConfig(enabled=False),
    )
    assert disabled(_schedule_ctx()) is None

    no_thread = ChatPrepScheduler(get_thread=lambda: None, get_config=ChatSupervisionConfig)
    assert no_thread(_schedule_ctx()) is None


def test_chat_prep_scheduler_supervises_immediately_on_first_poll() -> None:
    scheduler = ChatPrepScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    assert scheduler(_schedule_ctx(inference_count=0)) == 0
    # A later poll without a prep verdict uses the configured prep interval.
    assert scheduler(_schedule_ctx(inference_count=5)) == 10


def test_chat_prep_scheduler_honours_explicit_next_check() -> None:
    scheduler = ChatPrepScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    ctx = _schedule_ctx(results=(_prep_record(next_check=3),))
    assert scheduler(ctx) == 3


def test_chat_prep_scheduler_defers_until_next_user_message() -> None:
    scheduler = ChatPrepScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    ctx = _schedule_ctx(
        results=(_prep_record(status="needs_more_context", next_check="next_user_message"),)
    )
    assert scheduler(ctx) is ScheduleDefer.NEXT_USER_MESSAGE


def test_chat_prep_scheduler_never_returns_zero_twice() -> None:
    scheduler = ChatPrepScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    first = scheduler(_schedule_ctx(inference_count=0))
    assert first == 0
    second = scheduler(_schedule_ctx(results=(_prep_record(next_check=0),), inference_count=1))
    assert second == 10


def test_chat_supervision_scheduler_gates_non_chat_and_disabled() -> None:
    planner = ChatSupervisionScheduler(
        get_thread=lambda: Thread(mode=ModeName.PLAN.value, phase=PlanPhase.EXECUTE.value),
        get_config=ChatSupervisionConfig,
    )
    assert planner(_schedule_ctx()) is None

    disabled = ChatSupervisionScheduler(
        get_thread=_chat_thread,
        get_config=lambda: ChatSupervisionConfig(enabled=False),
    )
    assert disabled(_schedule_ctx()) is None


def test_chat_supervision_scheduler_polls_base_until_prompt_ready() -> None:
    scheduler = ChatSupervisionScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    assert scheduler(_schedule_ctx()) == 10
    needs_context = _schedule_ctx(
        results=(_prep_record(status="needs_more_context", supervisor_prompt=None),)
    )
    assert scheduler(needs_context) == 10


def test_chat_supervision_scheduler_verifies_new_prompt_immediately() -> None:
    scheduler = ChatSupervisionScheduler(get_thread=_chat_thread, get_config=ChatSupervisionConfig)
    never_supervised = _schedule_ctx(results=(_prep_record(),))
    assert scheduler(never_supervised) == 1

    changed_prompt = _schedule_ctx(
        results=(
            _prep_record(supervisor_prompt="Keep going on A."),
            SupervisionResult(
                directive=None,
                record=_supervision_record(supervisor_prompt="Keep going on B."),
            ),
        )
    )
    assert scheduler(changed_prompt) == 1


def test_chat_supervision_scheduler_clamps_adjustment_pct() -> None:
    cfg = ChatSupervisionConfig(interval=10, max_adjustment_pct=10)
    scheduler = ChatSupervisionScheduler(get_thread=_chat_thread, get_config=lambda: cfg)

    def _after_supervision(pct: int) -> ScheduleContext:
        return _schedule_ctx(
            results=(
                _prep_record(pct=pct),
                SupervisionResult(
                    directive=None,
                    record=_supervision_record(
                        supervisor_prompt="Keep the diff limited to src/seamus."
                    ),
                ),
            )
        )

    assert scheduler(_after_supervision(100)) == 11
    assert scheduler(_after_supervision(-100)) == 9
    assert scheduler(_after_supervision(0)) == 10


def test_chat_supervision_scheduler_does_not_compound_adjustments() -> None:
    cfg = ChatSupervisionConfig(interval=10, max_adjustment_pct=10)
    scheduler = ChatSupervisionScheduler(get_thread=_chat_thread, get_config=lambda: cfg)
    drifted = ScheduleContext(
        inference_count=5,
        previous_results=(
            _prep_record(pct=-10),
            SupervisionResult(
                directive=None,
                record=_supervision_record(
                    supervisor_prompt="Keep the diff limited to src/seamus."
                ),
            ),
        ),
    )
    # Each poll recomputes from the configured base, so repeated drift cannot ratchet down.
    assert scheduler(drifted) == 9
    assert scheduler(drifted) == 9


def test_chat_supervision_scheduler_honours_none_interval() -> None:
    cfg = ChatSupervisionConfig(interval=None)
    scheduler = ChatSupervisionScheduler(get_thread=_chat_thread, get_config=lambda: cfg)
    assert scheduler(_schedule_ctx(results=(_prep_record(),))) is None


# ---------------------------------------------------------------------------
# 4. Supervisors
# ---------------------------------------------------------------------------


def _supervision_context(
    *,
    messages: tuple[Any, ...] = (),
    results: tuple[SupervisionResult, ...] = (),
    inference_count: int = 1,
) -> SupervisionContext:
    return SupervisionContext(
        messages=messages,
        previous_results=results,
        inference_count=inference_count,
    )


async def test_chat_prep_supervisor_short_circuits_when_inactive() -> None:
    invoked = False

    async def invoke(_instructions: str, _payload: str) -> str:
        nonlocal invoked
        invoked = True
        return "{}"

    supervisor = ChatPromptPrepSupervisor(
        get_transcript=lambda: "USER: hi",
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: False,
    )
    result = await supervisor(_supervision_context())
    assert result.directive is None
    assert result.record["skipped"] == "inactive"
    assert invoked is False


async def test_chat_prep_supervisor_records_ready_verdict() -> None:
    recorded: list[dict[str, Any]] = []

    async def invoke(_instructions: str, payload: str) -> str:
        assert "Conversation Transcript" in payload
        assert "Max adjustment %" in payload
        return (
            '{"status": "ready", "goal_summary": "Ship chat supervision.", '
            '"supervisor_prompt": "Finish the chat supervision wiring.", '
            '"change_reason": "goal stated", "next_check": 6, '
            '"supervision_adjustment_pct": -5}'
        )

    supervisor = ChatPromptPrepSupervisor(
        get_transcript=lambda: "USER: implement it",
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
        on_record=recorded.append,
    )
    result = await supervisor(_supervision_context())
    assert result.directive is None
    assert result.record["status"] == "ready"
    assert result.record["next_check"] == 6
    assert result.record["supervision_adjustment_pct"] == -5
    assert recorded and recorded[0]["kind"] == "chat_prep"


async def test_chat_prep_supervisor_carries_previous_prompt_on_failure() -> None:
    async def invoke(_instructions: str, _payload: str) -> str:
        raise RuntimeError("daemon down")

    prior = _prep_record(supervisor_prompt="Protect the public API.", next_check=4)
    supervisor = ChatPromptPrepSupervisor(
        get_transcript=lambda: "USER: hi",
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
    )
    result = await supervisor(_supervision_context(results=(prior,)))
    assert result.directive is None
    assert result.record["status"] == "ready"
    assert result.record["supervisor_prompt"] == "Protect the public API."
    assert result.record["next_check"] == 4


async def test_chat_supervision_supervisor_silent_without_ready_prompt() -> None:
    invoked = False

    async def invoke(_instructions: str, _payload: str) -> str:
        nonlocal invoked
        invoked = True
        return "{}"

    supervisor = ChatSupervisionSupervisor(
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
    )
    needs_context = _schedule_ctx(
        results=(_prep_record(status="needs_more_context", supervisor_prompt=None),)
    )
    result = await supervisor(
        _supervision_context(messages=("USER: hi",), results=needs_context.previous_results)
    )
    assert result.directive is None
    assert result.record is None
    assert invoked is False


async def test_chat_supervision_supervisor_emits_header_formatted_directive() -> None:
    emitted: list[str] = []

    async def on_directive(directive: str) -> None:
        emitted.append(directive)

    async def invoke(_instructions: str, payload: str) -> str:
        assert "Supervisor Prompt" in payload
        return (
            '{"assessment": "drifting", "issue_summary": "Agent left the goal.", '
            '"directive": "Return to the chat supervision wiring."}'
        )

    supervisor = ChatSupervisionSupervisor(
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
        on_directive=on_directive,
    )
    result = await supervisor(
        _supervision_context(
            messages=("USER: implement it",),
            results=(_prep_record(),),
        )
    )
    assert result.directive is not None
    assert CHAT_SUPERVISION_DIRECTIVE_HEADER in result.directive
    assert emitted and emitted[0] == result.directive
    assert result.record["assessment"] == "drifting"


async def test_chat_supervision_supervisor_degrades_on_daemon_failure() -> None:
    async def invoke(_instructions: str, _payload: str) -> str:
        raise RuntimeError("daemon down")

    supervisor = ChatSupervisionSupervisor(
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
    )
    result = await supervisor(
        _supervision_context(messages=("USER: implement it",), results=(_prep_record(),))
    )
    assert result.directive is None
    assert result.record is not None
    assert result.record["error"]
    # The prompt anchor survives the failure so the next checkpoint can still supervise.
    assert result.record["supervisor_prompt"] == "Keep the diff limited to src/seamus."


async def test_chat_supervision_supervisor_directive_is_prefixed_with_indicator() -> None:
    async def invoke(_instructions: str, _payload: str) -> str:
        return (
            '{"assessment": "wrap_up", "issue_summary": "done", "directive": "Stop and summarize."}'
        )

    supervisor = ChatSupervisionSupervisor(
        invoke_llm=invoke,
        get_config=ChatSupervisionConfig,
        is_active=lambda: True,
    )
    from seamus.harness.supervision import format_supervisory_directive

    result = await supervisor(
        _supervision_context(messages=("USER: go",), results=(_prep_record(),))
    )
    assert result.directive is not None
    assert result.directive.startswith(SUPERVISORY_MESSAGE_INDICATOR)
    assert result.directive == format_supervisory_directive(result.directive)


def test_chat_thread_fixture_ids_are_unique() -> None:
    assert _chat_thread().id != _chat_thread().id
    assert str(uuid4())


async def test_invoke_daemon_does_not_leak_parent_langgraph_callbacks() -> None:
    """Daemon LLM calls inside LangGraph middleware must not emit into outer callbacks."""
    from langchain_core.callbacks import AsyncCallbackHandler
    from langchain_core.runnables.config import RunnableConfig, var_child_runnable_config

    from seamus.config.models import (
        InferenceProvider,
        SteerableConfig,
        SteerableEmptyQueueStrategy,
    )
    from seamus.harness.daemons.engine import invoke_daemon
    from seamus.harness.steerable import (
        SteerableResponse,
        daemon_instance_id,
        get_steerable_registry,
    )

    leaked_events: list[str] = []

    class _RecordingCallback(AsyncCallbackHandler):
        async def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
            leaked_events.append("on_chat_model_start")

        async def on_llm_new_token(self, *args: Any, **kwargs: Any) -> None:
            leaked_events.append(f"token:{args[0] if args else ''}")

        async def on_llm_end(self, *args: Any, **kwargs: Any) -> None:
            leaked_events.append("on_llm_end")

    inst_id = daemon_instance_id(uuid4(), daemon="chat_prompt_prep")
    cfg = SteerableConfig(
        empty_queue_strategy=SteerableEmptyQueueStrategy.REPEAT,
        default_response="SHOULD_NOT_LEAK",
    )
    inst = get_steerable_registry().get_or_create(inst_id, "daemon", cfg)
    inst.push(SteerableResponse(text='{"status": "needs_more_context"}'))

    provider = InferenceConfig(
        provider=InferenceProvider.STEERABLE,
        base_url="https://openrouter.ai/api/v1",
        steerable=cfg,
    )

    token = var_child_runnable_config.set(
        RunnableConfig(callbacks=[_RecordingCallback()], tags=["outer"], metadata={"outer": True})
    )
    try:
        output = await invoke_daemon(
            provider=provider,
            model="steerable-model",
            instructions="Test instructions",
            input_payload="Test payload",
            steerable_instance_id=inst_id,
            raw=True,
        )
    finally:
        var_child_runnable_config.reset(token)

    assert output == ('{"status": "needs_more_context"}', None)
    assert leaked_events == []


@pytest.mark.asyncio
async def test_emit_daemon_answer_broadcasts_system_role_bubble() -> None:
    from seamus.domain.entities import Session
    from seamus.harness.daemon_messages import daemon_info_from_event
    from seamus.harness.runner import EventBroadcaster, SessionAgentRunner

    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    sess = Session(agent_id=uuid4(), config=cfg)
    thread = sess.create_thread()

    runner = SessionAgentRunner(session=sess)
    broadcaster = EventBroadcaster()
    queue = broadcaster.subscribe()
    runner.broadcaster = broadcaster

    await runner._emit_daemon_answer(
        daemon_kind="chat_supervisor",
        text="stay on target",
        thread=thread,
        model="openai/gpt-oss-120b",
    )

    received = [await queue.get() for _ in range(3)]
    assert [ev["type"] for ev in received] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    assert received[0]["role"] == "system"
    assert received[1]["delta"] == "stay on target"
    info = daemon_info_from_event(received[0])
    assert info is not None
    assert info["kind"] == "chat_supervisor"
    assert info["label"] == "Chat Supervisor"
    assert info["model"] == "openai/gpt-oss-120b"

    # Events persist on the thread in order and carry the metadata.
    assert len(thread.events) == 3
    assert daemon_info_from_event(thread.events[1]) is not None

    broadcaster.unsubscribe(queue)


@pytest.mark.asyncio
async def test_emit_daemon_answer_is_a_noop_for_blank_text() -> None:
    from seamus.domain.entities import Session
    from seamus.harness.runner import SessionAgentRunner

    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    sess = Session(agent_id=uuid4(), config=cfg)
    thread = sess.create_thread()
    runner = SessionAgentRunner(session=sess)

    await runner._emit_daemon_answer(daemon_kind="naming", text="   ", thread=thread)
    assert thread.events == []


@pytest.mark.asyncio
async def test_daemon_answer_never_flips_thread_status() -> None:
    from seamus.domain.entities import AgentStatus, Session
    from seamus.harness.runner import SessionAgentRunner

    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    sess = Session(agent_id=uuid4(), config=cfg)
    thread = sess.create_thread()
    thread.status = AgentStatus.AWAITING_USER
    runner = SessionAgentRunner(session=sess)

    await runner._emit_daemon_answer(daemon_kind="health_judge", text="{}", thread=thread)

    for ev in thread.events:
        runner._update_status_from_event(thread, ev)
    assert thread.status == AgentStatus.AWAITING_USER


@pytest.mark.asyncio
async def test_chat_daemons_emit_answers_and_never_leak_assistant_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every daemon path must surface its raw answer without assistant-role leakage."""
    from seamus.config.models import (
        ChatSupervisionConfig,
        DaemonNamingConfig,
        DaemonsConfig,
        PlanExecuteSupervisionConfig,
        SessionHealthConfig,
    )
    from seamus.domain.entities import Session
    from seamus.harness import health_judge as health_judge_mod
    from seamus.harness import runner as runner_mod
    from seamus.harness.daemon_messages import daemon_info_from_event
    from seamus.harness.daemons import naming as naming_mod

    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        chat_supervision=ChatSupervisionConfig(
            enabled=True, model="openai/gpt-oss-120b", interval=1
        ),
        plan_execute_supervision=PlanExecuteSupervisionConfig(
            enabled=True, model="openai/gpt-oss-120b", interval=1
        ),
        health=SessionHealthConfig(
            judge={"enabled": True, "model": "openai/gpt-oss-120b"}  # type: ignore[arg-type]
        ),
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-oss-120b")),
    )
    sess = Session(agent_id=uuid4(), config=cfg)
    thread = sess.create_thread()
    thread.events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "name and supervise this"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "Working on it."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]

    seen: list[tuple[str, Any]] = []

    async def fake_invoke_daemon(**kwargs: Any) -> tuple[str, None]:
        return (
            '{"action": "retry_clean_point", "reason": "ok", '
            '"guidance_note": null, "delay_seconds": 0, '
            '"status": "ready", "supervisor_prompt": "keep going", '
            '"assessment": "on_track"}',
            None,
        )

    monkeypatch.setattr(health_judge_mod, "invoke_daemon", fake_invoke_daemon)
    monkeypatch.setattr(naming_mod, "invoke_daemon", fake_invoke_daemon)
    # Chat and plan-execute daemons import invoke_daemon lazily from the engine.
    monkeypatch.setattr("seamus.harness.daemons.engine.invoke_daemon", fake_invoke_daemon)

    runner = runner_mod.SessionAgentRunner(session=sess)

    async def fake_broadcast(event: Any) -> None:
        seen.append((str(getattr(event, "type", "")), event))

    runner.broadcaster.broadcast = fake_broadcast  # type: ignore[method-assign]

    await runner._invoke_chat_prep_daemon("prep", "payload")
    await runner._invoke_chat_supervisor_daemon("supervise", "payload")
    await runner._invoke_plan_execute_supervisor("supervise", "payload")
    await health_judge_mod.invoke_health_judge(
        runner=runner,
        thread=thread,
        entry_point="crash",
        exc=RuntimeError("boom"),
        err_event={"message": "boom"},
        disposition=ErrorDisposition.AMBIGUOUS,
    )
    await naming_mod.execute_thread_naming(runner, thread)
    await naming_mod.execute_session_naming(runner)

    daemon_events = [info for _, ev in seen if (info := daemon_info_from_event(ev)) is not None]
    kinds = {info["kind"] for info in daemon_events}
    assert kinds == {
        "chat_prompt_prep",
        "chat_supervisor",
        "plan_execute_supervisor",
        "health_judge",
        "naming",
    }
    scopes = {info["scope"] for info in daemon_events if info["kind"] == "naming"}
    assert scopes == {"thread", "session"}
    for info in daemon_events:
        assert info.get("prompt"), f"Expected prefill prompt on daemon {info}"
        assert "Instructions:" in info["prompt"]
        assert "Input:" in info["prompt"]
        assert "Output:" in info["prompt"]

    # No assistant-role text event may be produced while any daemon runs.
    leaked = [
        ev
        for _, ev in seen
        if getattr(ev, "type", "").endswith("TEXT_MESSAGE_START")
        and str(getattr(ev, "role", "")) == "assistant"
    ]
    assert leaked == []


@pytest.mark.asyncio
async def test_daemon_answer_persists_across_lazy_thread_hydration_and_reload() -> None:
    """Daemon answers emitted onto a lazily hydrated thread must persist to SQL for reload."""
    from unittest.mock import MagicMock, patch

    from seamus.harness import runner as runner_mod
    from seamus.harness.messages import aggregate_events_to_chat_messages
    from seamus.harness.store import get_harness_store
    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.events import serialize_event_for_storage
    from seamus.persistence.workspace import parse_stored_event

    store = get_harness_store()
    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    mock_ws = MagicMock()
    with patch("seamus.harness.store.get_workspace_manager", return_value=mock_ws):
        agent = store.create_agent(config=cfg, name="daemon-persist-agent")
        session = store.create_session(str(agent.id), config=cfg, name="daemon-persist-session")
    thread = session.get_open_thread()

    repo = SqlPersistenceRepository()
    seed_events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "hello"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "hi there"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]
    rows = [
        (seq, *serialize_event_for_storage(ev), None, None) for seq, ev in enumerate(seed_events)
    ]
    async with repo.db.transaction() as conn:
        await repo.append_thread_events_batch(
            conn,
            thread_id=thread.id,
            rows=rows,
            total_event_count=len(seed_events),
        )

    # Simulate a hydrated thread whose events have not been lazy-loaded into memory yet.
    thread.events = []
    thread.events_loaded = False
    thread.persisted_event_count = len(seed_events)

    with patch("seamus.harness.runner.get_workspace_manager", return_value=mock_ws):
        runner = runner_mod.SessionAgentRunner(session=session)
    await runner._emit_daemon_answer(
        daemon_kind="naming",
        text="cool-session-slug",
        thread=thread,
        scope="session",
        name="cool-session-slug",
        model="openai/gpt-oss-20b",
        prompt="Instructions:\nName it.\n\nInput:\nhello\n\nOutput:\n",
    )

    stored_rows = await repo.get_thread_events(thread.id)
    parsed_events = [parse_stored_event(r["payload_json"]) for r in stored_rows]
    chat_msgs = aggregate_events_to_chat_messages(parsed_events)

    daemon_msgs = [m for m in chat_msgs if m.daemon is not None]
    assert len(daemon_msgs) == 1
    assert daemon_msgs[0].role == "system"
    assert daemon_msgs[0].text == "cool-session-slug"
    assert daemon_msgs[0].daemon is not None
    assert daemon_msgs[0].daemon.label == "Session Naming"
    assert daemon_msgs[0].daemon.prompt == ("Instructions:\nName it.\n\nInput:\nhello\n\nOutput:\n")
    assert any(m.role == "user" and m.text == "hello" for m in chat_msgs)
    assert any(m.role == "assistant" for m in chat_msgs)
