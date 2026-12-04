"""End-to-end tests for the session pause toggle over the HTTP API."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from seamus.harness.runner import get_runner_registry
from seamus.harness.steerable import (
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    get_steerable_registry,
)
from tests.e2e.stub_sandbox import StubSandboxBackend


@pytest.mark.asyncio
async def test_e2e_pause_mid_tool_blocks_input_reconfigures_and_resumes(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    stub_sandbox: list[StubSandboxBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pause mid-tool lets running tool finish, blocks input, reconfigures, and resumes."""
    created = make_session(mode="chat", system_prompt="SYSTEM_PROMPT_BEFORE")
    agent_id = created["agent_id"]
    session_id = created["session_id"]

    tool_entered = asyncio.Event()
    allow_tool_exit = asyncio.Event()

    original_awrite = StubSandboxBackend.awrite

    async def gated_awrite(self: StubSandboxBackend, file_path: str, content: str) -> Any:
        tool_entered.set()
        await asyncio.wait_for(allow_tool_exit.wait(), timeout=5.0)
        return await original_awrite(self, file_path, content)

    monkeypatch.setattr(StubSandboxBackend, "awrite", gated_awrite)

    # First LLM turn requests a write_file tool call; second turn shouldn't be popped until unpause
    queue_agent_turn(
        session_id,
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/paused_output.txt", "content": "paused-tool-ok"},
            )
        ],
    )

    resp_in = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "run command"},
    )
    assert resp_in.status_code == 202

    await asyncio.wait_for(tool_entered.wait(), timeout=5.0)

    # Turn Pause ON while tool is executing
    resp_pause = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/pause",
        json={"paused": True},
    )
    assert resp_pause.status_code == 200
    assert resp_pause.json()["paused"] is True

    # Sending user input while paused is rejected with 409
    resp_blocked = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "should be rejected"},
    )
    assert resp_blocked.status_code == 409

    # Allow running tool to finish and wait for the runner task to drain cleanly
    allow_tool_exit.set()
    session = resolve_session(session_id)
    runner = get_runner_registry().get_runner(session)
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=10.0)

    # Verify tool completed and checkpointed, and no second inference was sent yet
    agent_inst = get_steerable_registry().get(agent_instance_id(session_id))
    assert agent_inst is not None
    assert agent_inst.pending_count == 0
    assert session.get_open_thread().status.value == "AWAITING_USER"

    # Reconfigure session system_prompt while paused
    resp_get = await client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}")
    assert resp_get.status_code == 200
    cfg_payload = resp_get.json()["config"]
    cfg_payload["system_prompt"] = "SYSTEM_PROMPT_AFTER_RECONFIG"

    resp_upd = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}",
        json={"name": resp_get.json()["name"], "config": cfg_payload},
    )
    assert resp_upd.status_code == 200
    assert resp_upd.json()["paused"] is True
    assert resp_upd.json()["attempt_count"] == 2

    # Queue the next assistant turn and unpause via POST /pause
    invocations_before_unpause = len(agent_inst.invocations)
    agent_inst.push(SteerableResponse(text="Final answer with updated prompt!"))
    resp_unpause = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/pause",
        json={"paused": False},
    )
    assert resp_unpause.status_code == 200
    assert resp_unpause.json()["paused"] is False

    runner_after = get_runner_registry().get_runner(resolve_session(session_id))
    assert runner_after._active_task is not None
    await asyncio.wait_for(runner_after._active_task, timeout=10.0)

    assert len(agent_inst.invocations) == invocations_before_unpause + 1
    last_msgs = agent_inst.last_invocation or []
    assert any(
        getattr(m, "type", None) == "system" and "SYSTEM_PROMPT_AFTER_RECONFIG" in str(m.content)
        for m in last_msgs
    )
    msgs_resp = await client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/messages")
    assert msgs_resp.status_code == 200
    assistant_texts = [
        m.get("text", "") for m in msgs_resp.json()["messages"] if m.get("role") == "assistant"
    ]
    assert any("Final answer with updated prompt!" in t for t in assistant_texts)
