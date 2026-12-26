"""End-to-end tests for Session Health monitoring, recovery ladder, and API controls."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from seamus.config.models import (
    HealthJudgeConfig,
    HealthMode,
    InferenceConfig,
    InferenceProvider,
    SessionHealthConfig,
    SteerableConfig,
    SteerableEmptyQueueStrategy,
)
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR
from seamus.domain.entities import AttemptTrigger
from seamus.harness.runner import get_runner_registry
from seamus.harness.steerable import (
    SteerableError,
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    daemon_instance_id,
    get_steerable_registry,
)

SHOWCASE_DIR = Path("examples/steerable/session-health")


async def _drain(runner: Any, *, timeout: float = 30.0) -> None:
    while True:
        task = runner._active_task
        if task is None or task.done():
            await asyncio.sleep(0.01)
            task = runner._active_task
            if task is None or task.done():
                return
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)


def _load_showcase(name: str) -> list[SteerableResponse]:
    data = json.loads((SHOWCASE_DIR / name).read_text(encoding="utf-8"))
    return [SteerableResponse.model_validate(item) for item in data["responses"]]


@pytest.mark.asyncio
async def test_observe_mode_detects_loop_without_injecting_and_supports_live_toggle(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Default observe mode records Trigger->Observed card; PATCH toggles live without fork."""
    ctx = make_session("health-observe-agent", mode="chat")
    session = resolve_session(ctx["session_id"])
    assert session.config.health.mode == HealthMode.OBSERVE

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("01-identical-tool-call-loop.json"):
        inst.push(resp)

    res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Run loop demo."},
    )
    assert res.status_code == 202

    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    # No guidance or supervisory prompt explanation injected in observe mode (chat)
    for inv in inst.invocations:
        sys_text = str(inv[0].content)
        assert "<session_health_guidance>" not in sys_text
        assert SUPERVISORY_MESSAGE_INDICATOR not in sys_text
        assert not any(str(m.content).startswith(SUPERVISORY_MESSAGE_INDICATOR) for m in inv[1:])

    # Messages include a paired Trigger -> Observed healthEvent card
    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    assert msgs_res.status_code == 200
    health_msgs = [m for m in msgs_res.json()["messages"] if m.get("healthEvent")]
    assert len(health_msgs) >= 1
    he = health_msgs[0]["healthEvent"]
    assert he["signalKind"] == "identical_tool_call"
    assert he["interventionStatus"] == "observed_only"

    # include_health=false hides health cards cleanly
    hidden_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
        params={"include_health": "false"},
    )
    assert hidden_res.status_code == 200
    assert all(m.get("healthEvent") is None for m in hidden_res.json()["messages"])

    # Live PATCH /health to active does NOT fork an Attempt
    patch_res = await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"mode": "active"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["mode"] == "active"
    assert len(session.attempts) == 1


@pytest.mark.asyncio
async def test_active_mode_injects_evidence_note_and_clears_on_recovery(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Active mode injects a supervisory directive message (not system prompt) and recovers."""
    ctx = make_session("health-active-guidance-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    patch_res = await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"mode": "active"},
    )
    assert patch_res.status_code == 200

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("01-identical-tool-call-loop.json"):
        inst.push(resp)

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Run active guidance demo."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    # 4th invocation (after 3 identical ls calls) receives a supervisory directive HumanMessage,
    # and the system prompt explains SUPERVISORY_MESSAGE_INDICATOR without <session_health_guidance>
    assert len(inst.invocations) == 5
    for inv in inst.invocations:
        sys_text = str(inv[0].content)
        assert "<session_health_guidance>" not in sys_text
        assert SUPERVISORY_MESSAGE_INDICATOR in sys_text

    inv3_supervisory = [
        m
        for m in inst.invocations[3][1:]
        if str(m.content).startswith(SUPERVISORY_MESSAGE_INDICATOR)
    ]
    assert len(inv3_supervisory) == 1
    assert "ls" in str(inv3_supervisory[0].content)
    assert inv3_supervisory[0].additional_kwargs.get("supervision_directive") is True

    # 5th invocation (after varied glob call) does NOT inject a second supervisory directive
    inv4_supervisory = [
        m
        for m in inst.invocations[4][1:]
        if str(m.content).startswith(SUPERVISORY_MESSAGE_INDICATOR)
    ]
    assert len(inv4_supervisory) == 1

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    health_msgs = [m for m in msgs_res.json()["messages"] if m.get("healthEvent")]
    assert len(health_msgs) == 1
    assert health_msgs[0]["healthEvent"]["responder"] == "evidence_note"
    assert health_msgs[0]["healthEvent"]["interventionStatus"] == "succeeded"


@pytest.mark.asyncio
async def test_active_mode_escalation_to_toolkit_swap_reseed_and_pause(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Persistent loop escalates: EvidenceNote -> ToolkitSwap -> Reseed -> PauseConsult."""
    ctx = make_session("health-escalation-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        identical_call_threshold=3,
        max_interventions_per_attempt=4,
        max_reseed_forks_per_session=1,
        pause_on_exhausted=True,
        judge=HealthJudgeConfig(enabled=False),
    )
    patch_res = await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )
    assert patch_res.status_code == 200

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("03-escalation-ladder-to-reseed-and-pause.json"):
        inst.push(resp)

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Read missing file persistently."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)
    await _drain(runner)

    # Attempt #2 forked with resample_k == 1
    attempts = session.ordered_attempts()
    assert len(attempts) == 2
    assert attempts[1].config.inference.resample_k == 1

    # Session paused by R7 PauseConsult after exhausting reseed budget in Attempt #2
    assert session.paused is True

    # Inspector reports health snapshot accurately
    insp_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/inspect"
    )
    assert insp_res.status_code == 200
    health_report = insp_res.json()["health"]
    assert health_report["mode"] == "active"
    assert health_report["resample_k"] == 1
    assert health_report["reseed_forks_this_session"] == 1
    assert health_report["status"] == "paused"


@pytest.mark.asyncio
async def test_active_mode_empty_turn_autocontinue(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Empty terminal turn after tool call triggers synthetic Auto-Continue and finishes cleanly."""
    ctx = make_session("health-autocontinue-empty-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"mode": "active"},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("04-empty-turn-autocontinue.json"):
        inst.push(resp)

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Do setup and explain."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)
    await _drain(runner)

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("responder") == "auto_continue"
        and m.get("healthEvent", {}).get("interventionStatus") == "applied"
        for m in msgs
        if m.get("healthEvent")
    )
    assert any(
        "Finished summarizing the setup step" in (m.get("text") or "")
        for m in msgs
        if m.get("role") == "assistant"
    )


@pytest.mark.asyncio
async def test_active_mode_transient_rate_limit_backoff_forks_recovery_attempt(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Transient 429 triggers R0 BackoffHold retries, forking explicit RECOVERY Attempts."""
    ctx = make_session("health-backoff-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        backoff_base_seconds=0.01,
        max_transient_retries=2,
        judge=HealthJudgeConfig(
            enabled=True,
            model="steerable-judge",
            provider=InferenceConfig(
                provider=InferenceProvider.STEERABLE,
                steerable=SteerableConfig(
                    empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                    wait_timeout=5.0,
                ),
            ),
        ),
    )
    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("05-transient-rate-limit-backoff.json"):
        inst.push(resp)
    inst_judge = get_steerable_registry().get_or_create(
        daemon_instance_id(session.id, daemon="health_judge"), role="daemon"
    )

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Handle transient 429s."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    attempts = session.ordered_attempts()
    assert len(attempts) == 3
    assert attempts[1].trigger == AttemptTrigger.RECOVERY
    assert attempts[2].trigger == AttemptTrigger.RECOVERY
    assert attempts[2].config.inference.resample_k == 0
    assert len(inst_judge.invocations) == 0
    assert session.status.value == "ACTIVE"

    # Attempt #1 & #2 carry the backoff_hold cards before forking RECOVERY Attempts
    att1_msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
        params={"attempt_id": str(attempts[0].id)},
    )
    att1_msgs = att1_msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("responder") == "backoff_hold"
        and m.get("healthEvent", {}).get("interventionStatus") == "applied"
        for m in att1_msgs
        if m.get("healthEvent")
    )

    insp_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/inspect"
    )
    assert insp_res.status_code == 200
    assert insp_res.json()["health"]["transient_retries_this_session"] == 2

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        "Succeeded cleanly after transient 429 backoff retries" in (m.get("text") or "")
        for m in msgs
        if m.get("role") == "assistant"
    )


@pytest.mark.asyncio
async def test_active_mode_permanent_error_fails_fast_without_judge(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Permanent provider errors fail fast at $0 without invoking the Tier-N LLM judge."""
    ctx = make_session("health-permanent-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        judge=HealthJudgeConfig(
            enabled=True,
            model="steerable-judge",
            provider=InferenceConfig(
                provider=InferenceProvider.STEERABLE,
                steerable=SteerableConfig(
                    empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                    wait_timeout=5.0,
                ),
            ),
        ),
    )
    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    inst.push(SteerableResponse.for_error("out_of_cash"))
    inst_judge = get_steerable_registry().get_or_create(
        daemon_instance_id(session.id, daemon="health_judge"), role="daemon"
    )

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Trigger permanent quota error."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    assert len(session.attempts) == 1
    assert len(inst_judge.invocations) == 0

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("signalKind") == "permanent_provider_error"
        for m in msgs
        if m.get("healthEvent")
    )


@pytest.mark.asyncio
async def test_active_mode_ambiguous_crash_invokes_llm_judge_reseed_and_pause(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Unclassified crash escalates to Tier-N Judge (retry_with_reseed, then pause_consult)."""
    ctx = make_session("health-judge-crash-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        judge=HealthJudgeConfig(
            enabled=True,
            model="steerable-judge",
            max_judge_interventions_per_session=2,
            provider=InferenceConfig(
                provider=InferenceProvider.STEERABLE,
                steerable=SteerableConfig(
                    empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                    wait_timeout=5.0,
                ),
            ),
        ),
    )
    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    inst.push(
        SteerableResponse(
            error=SteerableError(
                error_type="CustomProviderError",
                message="Opaque upstream state glitch",
            )
        )
    )
    inst.push(
        SteerableResponse(
            error=SteerableError(
                error_type="CustomProviderError",
                message="Second opaque upstream state glitch",
            )
        )
    )

    inst_judge = get_steerable_registry().get_or_create(
        daemon_instance_id(session.id, daemon="health_judge"), role="daemon"
    )
    inst_judge.push(
        SteerableResponse(
            text=(
                '{"action": "retry_with_reseed", "reason": "Try fresh seed branch", '
                '"delay_seconds": 0}'
            )
        )
    )
    inst_judge.push(
        SteerableResponse(
            text='{"action": "pause_consult", "reason": "Repeated upstream glitch needs operator"}'
        )
    )

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Run task with ambiguous provider crashes."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    attempts = session.ordered_attempts()
    assert len(attempts) == 2
    assert attempts[1].trigger == AttemptTrigger.RECOVERY
    assert attempts[1].config.inference.resample_k == 1
    assert len(inst_judge.invocations) == 2
    assert session.paused is True

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("responder") == "llm_judge"
        and m.get("healthEvent", {}).get("interventionStatus") == "applied"
        for m in msgs
        if m.get("healthEvent")
    )


@pytest.mark.asyncio
async def test_active_mode_pre_pause_stall_invokes_llm_judge_inject_guidance(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Stall at Stage 3 consults Tier-N Judge which can inject guidance in-attempt."""
    ctx = make_session("health-judge-stall-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        identical_call_threshold=2,
        max_interventions_per_attempt=2,
        max_reseed_forks_per_session=0,
        judge=HealthJudgeConfig(
            enabled=True,
            model="steerable-judge",
            invoke_before_pause=True,
            max_judge_interventions_per_session=2,
            provider=InferenceConfig(
                provider=InferenceProvider.STEERABLE,
                steerable=SteerableConfig(
                    empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                    wait_timeout=5.0,
                ),
            ),
        ),
    )
    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    # 2 repeated errors -> R2; 3 (cooldown), 4 -> R6; 5 (cooldown), 6 -> Judge drain
    for _ in range(6):
        inst.push(
            SteerableResponse(
                tool_calls=[
                    SteerableToolCall(
                        name="read_file",
                        args={"file_path": "/workspace/missing.txt"},
                    )
                ]
            )
        )
    # Judge runs before next turn and injects guidance; agent continues and answers cleanly
    inst.push(SteerableResponse(text="Recovered after LLM Judge injected guidance."))

    inst_judge = get_steerable_registry().get_or_create(
        daemon_instance_id(session.id, daemon="health_judge"), role="daemon"
    )
    judge_payload = (
        '{"action": "inject_guidance", "reason": "Stop reading missing file", '
        '"guidance_note": "FACTS: file is absent. CONSTRAINT: summarize directly."}'
    )
    inst_judge.push(SteerableResponse(text=judge_payload))

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Try reading missing file."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    assert len(session.attempts) == 1
    assert session.paused is False
    assert len(inst_judge.invocations) == 1

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("responder") == "llm_judge"
        and m.get("healthEvent", {}).get("interventionStatus") == "applied"
        for m in msgs
        if m.get("healthEvent")
    )
    assert any(
        "Recovered after LLM Judge injected guidance." in (m.get("text") or "")
        for m in msgs
        if m.get("role") == "assistant"
    )
