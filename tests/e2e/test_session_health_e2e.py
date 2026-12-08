"""End-to-end tests for Session Health monitoring, recovery ladder, and API controls."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from seamus.config.models import HealthMode, SessionHealthConfig
from seamus.harness.runner import get_runner_registry
from seamus.harness.steerable import (
    SteerableResponse,
    agent_instance_id,
    get_steerable_registry,
)

SHOWCASE_DIR = Path("examples/steerable/session-health")


async def _drain(runner: Any, *, timeout: float = 30.0) -> None:
    task = runner._active_task
    if task is not None and not task.done():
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

    # No guidance injected in observe mode
    for inv in inst.invocations:
        sys_text = str(inv[0].content)
        assert "<session_health_guidance>" not in sys_text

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
    """Active mode injects <session_health_guidance> and clears it on varied recovery."""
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

    # 4th invocation (after 3 identical ls calls) receives <session_health_guidance>
    assert len(inst.invocations) == 5
    assert "<session_health_guidance>" in str(inst.invocations[3][0].content)
    assert "ls" in str(inst.invocations[3][0].content)
    # 5th invocation (after varied glob call) has guidance cleared!
    assert "<session_health_guidance>" not in str(inst.invocations[4][0].content)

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
async def test_active_mode_transient_rate_limit_backoff_recovers_in_turn(
    client: httpx.AsyncClient,
    make_session: Any,
    resolve_session: Any,
) -> None:
    """Transient 429 triggers R0 BackoffHold retries and succeeds in-turn without Attempt fork."""
    ctx = make_session("health-backoff-agent", mode="chat")
    session = resolve_session(ctx["session_id"])

    cfg = SessionHealthConfig(
        mode=HealthMode.ACTIVE,
        backoff_base_seconds=0.01,
        max_transient_retries=2,
    )
    await client.patch(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/health",
        json={"health": cfg.model_dump(mode="json")},
    )

    inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for resp in _load_showcase("05-transient-rate-limit-backoff.json"):
        inst.push(resp)

    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Handle transient 429s."},
    )
    runner = get_runner_registry().get_runner(session)
    await _drain(runner)

    assert len(session.attempts) == 1
    assert session.status.value == "ACTIVE"

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
    )
    msgs = msgs_res.json()["messages"]
    assert any(
        m.get("healthEvent", {}).get("responder") == "backoff_hold"
        and m.get("healthEvent", {}).get("interventionStatus") == "succeeded"
        for m in msgs
        if m.get("healthEvent")
    )
    assert any(
        "Succeeded cleanly after transient 429 backoff retries" in (m.get("text") or "")
        for m in msgs
        if m.get("role") == "assistant"
    )
