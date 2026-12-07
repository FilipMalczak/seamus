"""End-to-end tests for usage tracking isolation and non-persisted live USAGE_UPDATED events."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from seamus.domain.entities import Session
from seamus.harness.runner import get_runner_registry
from seamus.persistence.events import NON_PERSISTED_EVENT_TYPES


@pytest.mark.e2e
async def test_steerable_run_emits_no_persisted_usage_events_and_inspector_handles_empty_usage(
    client: httpx.AsyncClient,
    make_session: Callable[..., dict[str, Any]],
    queue_agent_turn: Callable[..., None],
    resolve_session: Callable[[str], Session],
) -> None:
    """Verify steerable runs emit zero usage and USAGE_UPDATED is never persisted."""
    assert "USAGE_UPDATED" in NON_PERSISTED_EVENT_TYPES

    ids = make_session(name="usage-e2e-agent")
    queue_agent_turn(ids["session_id"], text="All done without billing.")

    post_res = await client.post(
        f"/api/v-alpha/agent/{ids['agent_id']}/session/{ids['session_id']}/input",
        json={"text": "Say hello"},
    )
    assert post_res.status_code == 202

    session_obj = resolve_session(ids["session_id"])
    runner = get_runner_registry().get_runner(session_obj)
    if runner._active_task is not None:
        await runner._active_task

    # Broadcast a synthetic USAGE_UPDATED delta and confirm replay/persisted events drop it.
    await runner.broadcaster.broadcast(
        {
            "type": "USAGE_UPDATED",
            "agent_id": ids["agent_id"],
            "session_id": ids["session_id"],
            "thread_id": ids["thread_id"],
            "role": "agent",
            "model": "steerable",
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "reasoning_tokens": 0,
            "delta_cost_usd": None,
            "cost_source": "unavailable",
        }
    )

    stream_res = await client.get(
        f"/api/v-alpha/agent/{ids['agent_id']}/session/{ids['session_id']}/stream",
        params={"follow": "false"},
    )
    assert stream_res.status_code == 200
    assert "USAGE_UPDATED" not in stream_res.text

    inspect_res = await client.get(
        f"/api/v-alpha/agent/{ids['agent_id']}/session/{ids['session_id']}/inspect"
    )
    assert inspect_res.status_code == 200
    inspect_body = inspect_res.json()
    if inspect_body.get("usage") is not None:
        assert inspect_body["usage"]["session"]["call_count"] == 0
        assert inspect_body["usage"]["session"]["cost_usd"] is None

    tree_res = await client.get("/api/v-alpha/tree")
    assert tree_res.status_code == 200
    agent_node = next(a for a in tree_res.json() if a["id"] == ids["agent_id"])
    assert agent_node["cost_usd"] is None
    assert agent_node["total_cost_usd"] is None
