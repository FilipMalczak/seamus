"""Integration tests for session-level SSE stream endpoint."""

import json

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.domain.entities import SessionStatus
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    """Ensure clean isolation between tests."""
    template = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    reset_config_template_store(ConfigTemplateStore(initial_template=template))
    reset_system_settings_store(SystemSettingsStore(initial_settings=SystemSettings()))
    reset_harness_store(HarnessStore())
    reset_runner_registry()


@pytest.fixture
def client() -> TestClient:
    app = create_app()
    return TestClient(app)


def test_session_stream_replays_multi_thread_events_with_delimiters(client: TestClient) -> None:
    """Test that stream_session concatenates events across threads with transition delimiters."""
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="test-agent")
    session = store.create_session(str(agent.id), name="test-session")

    # Thread 1: initial open thread
    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "content": "Hello in thread 1"})
    t1.append_event({"type": "TEXT_CHUNK", "delta": "Reply in thread 1"})

    # Thread 2: create new thread (closing thread 1)
    t2 = store.create_thread(str(agent.id), str(session.id), name="second-thread")
    t2.append_event({"type": "USER_MESSAGE", "content": "Hello in thread 2"})
    t2.append_event({"type": "TEXT_CHUNK", "delta": "Reply in thread 2"})

    response = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=false",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200

    # Parse SSE data lines
    events = []
    for line in response.text.split("\n"):
        line = line.strip()
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))

    assert len(events) == 6
    # 1. Delimiter for Thread 1
    assert events[0]["type"] == "THREAD_TRANSITION"
    assert events[0]["thread_id"] == str(t1.id)
    assert events[0]["is_first"] is True
    # 2. Thread 1 events
    assert events[1]["content"] == "Hello in thread 1"
    assert events[2]["delta"] == "Reply in thread 1"
    # 3. Delimiter for Thread 2
    assert events[3]["type"] == "THREAD_TRANSITION"
    assert events[3]["thread_id"] == str(t2.id)
    assert events[3]["is_first"] is False
    # 4. Thread 2 events
    assert events[4]["content"] == "Hello in thread 2"
    assert events[5]["delta"] == "Reply in thread 2"


def test_session_stream_terminal_session_closes_immediately(client: TestClient) -> None:
    """Test that stream_session closes immediately if session is not active."""
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="test-agent")
    session = store.create_session(str(agent.id), name="test-session")
    session.status = SessionStatus.KILLED

    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "content": "Prior message"})

    response = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=true",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200

    events = [
        json.loads(line[6:])
        for line in response.text.split("\n")
        if line.strip().startswith("data: ")
    ]
    assert len(events) == 2
    assert events[0]["type"] == "THREAD_TRANSITION"
    assert events[1]["content"] == "Prior message"


@pytest.mark.asyncio
async def test_session_stream_f3_replays_only_head_attempt_and_supports_attempt_id() -> None:
    """Default F3 stream replays only head_attempt; explicit attempt_id replays historical one."""
    from seamus.domain.entities import (
        Attempt,
        AttemptProvenance,
        AttemptStatus,
        AttemptTrigger,
        Thread,
    )

    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="f3-stream-agent")
    session = store.create_session(str(agent.id), name="f3-stream-session")
    att1 = session.head_attempt
    t1 = att1.get_open_thread()
    assert t1 is not None
    t1.events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "Hello"},
        {"type": "RUN_ERROR", "message": "TimeoutError"},
    ]
    att1.status = AttemptStatus.FAILED
    att1.failure_reason = "TimeoutError"
    t1.is_open = False

    t2 = Thread(
        is_open=True,
        events=[
            {"type": "USER_MESSAGE", "id": "u1", "content": "Hello"},
            {
                "type": "ATTEMPT_TRANSITION",
                "from_attempt_id": str(att1.id),
                "from_attempt_index": 1,
                "to_attempt_index": 2,
                "trigger": "retry",
            },
            {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a2", "delta": "Succeeded"},
        ],
    )
    att2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=att1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg.model_copy(deep=True),
        provenance=AttemptProvenance(
            parent_attempt_id=att1.id,
            parent_thread_id=t1.id,
            parent_target_id="u1",
            parent_slice_index=1,
            position="after",
            item_type="user_message",
        ),
        threads={t2.id: t2},
    )
    t2.events[1]["to_attempt_id"] = str(att2.id)
    session.attempts[att2.id] = att2
    session.head_attempt_id = att2.id

    from seamus.harness.runner import get_runner_registry

    runner = get_runner_registry().get_runner(session, agent=agent)

    # Default stream: replays head_attempt (att2) only -> zero duplicated "Hello" user bubbles
    chunks_head = [
        chunk async for chunk in runner.stream_session_events(session, follow=False, replay=True)
    ]
    head_events = [
        json.loads(line[6:])
        for chunk in chunks_head
        for line in chunk.split("\n")
        if line.strip().startswith("data: ")
    ]
    user_msgs = [e for e in head_events if e.get("type") == "USER_MESSAGE"]
    assert len(user_msgs) == 1
    assert not any(e.get("type") == "RUN_ERROR" for e in head_events)
    assert any(e.get("type") == "ATTEMPT_TRANSITION" for e in head_events)

    # Explicit attempt_id=att1: replays historical Attempt #1 including RUN_ERROR
    chunks_hist = [
        chunk
        async for chunk in runner.stream_session_events(
            session, follow=False, replay=True, attempt_id=str(att1.id)
        )
    ]
    hist_events = [
        json.loads(line[6:])
        for chunk in chunks_hist
        for line in chunk.split("\n")
        if line.strip().startswith("data: ")
    ]
    assert any(e.get("type") == "RUN_ERROR" for e in hist_events)
    assert any(e.get("type") == "USER_MESSAGE" for e in hist_events)


def test_session_stream_replays_subagent_lane_events(client: TestClient) -> None:
    """Persisted ``SUBAGENT_*`` and lane events are replayed verbatim to the UI."""
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="subagent-stream-agent")
    session = store.create_session(str(agent.id), name="subagent-stream-session")
    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "content": "Scan the repo"})
    t1.append_event({"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"})
    t1.append_event(
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "parent_tool_call_id": "task-1",
            "name": "general-purpose",
        }
    )
    t1.append_event(
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "lane-t",
            "delta": "Looking",
            "subagent_run_id": "sub-1",
        }
    )
    t1.append_event(
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-1", "result": "found a.py"}
    )

    response = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=false",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200
    events = [
        json.loads(line[6:])
        for line in response.text.split("\n")
        if line.strip().startswith("data: ")
    ]
    types = [e.get("type") for e in events]
    assert "USER_MESSAGE" in types
    assert types.count("SUBAGENT_STARTED") == 1
    assert types.count("SUBAGENT_FINISHED") == 1
    started = next(e for e in events if e.get("type") == "SUBAGENT_STARTED")
    assert started["subagent_run_id"] == "sub-1"
    assert started["parent_tool_call_id"] == "task-1"
