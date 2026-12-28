"""Tests for session branching, provenance tracking, and lifecycle states."""

from pathlib import Path
from uuid import uuid4

import pytest
from ag_ui.core.events import (
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import AgentStatus, Session, SessionStatus
from seamus.harness.runner import (
    RunnerRegistry,
    SessionAgentRunner,
    SessionBusyError,
    reset_runner_registry,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.server.app import create_app


def make_complete_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(credential="valid-key"),
        model_name="test-model",
    )


def test_session_lifecycle_entity_transitions() -> None:
    config = make_complete_config()
    session = Session(
        agent_id=uuid4(),
        config=config,
    )
    assert session.status == SessionStatus.ACTIVE
    assert session.is_active is True

    # Initial open thread
    thread = session.create_thread()
    assert thread.is_open is True
    assert thread.status == AgentStatus.AWAITING_USER

    # Fail session
    session.fail()
    assert session.status.value == SessionStatus.FAILED.value
    assert session.is_active is False
    assert thread.is_open is False
    assert thread.status == AgentStatus.ERROR

    # Cannot create new thread in non-active session
    with pytest.raises(ValueError, match="Cannot create thread"):
        session.create_thread()

    # get_open_thread returns latest thread if terminal
    assert session.get_open_thread().id == thread.id

    # Test kill transition
    session2 = Session(agent_id=uuid4(), config=config)
    t2 = session2.create_thread()
    session2.kill()
    assert session2.status == SessionStatus.KILLED
    assert session2.is_active is False
    assert t2.is_open is False


def test_harness_store_kill_session() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="agent-kill-test")
    session = store.create_session(agent_identifier="agent-kill-test", name="session-to-kill")

    assert session.status == SessionStatus.ACTIVE
    killed_session = store.kill_session("agent-kill-test", "session-to-kill")
    assert killed_session.status == SessionStatus.KILLED
    assert killed_session.is_active is False


def test_harness_store_branch_session_and_provenance() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="branch-agent")
    s1 = store.create_session(agent_identifier="branch-agent", name="parent-session")

    # Add 2 turns to open thread:
    # Turn 1: user msg 1 -> assistant msg 1
    # Turn 2: user msg 2 -> assistant msg 2
    t1 = s1.get_open_thread()
    u1_id = "user-msg-1"
    a1_id = "asst-msg-1"
    u2_id = "user-msg-2"
    a2_id = "asst-msg-2"

    t1.append_event(TextMessageStartEvent(message_id=u1_id, role="user"))
    t1.append_event(TextMessageContentEvent(message_id=u1_id, delta="Hello"))
    t1.append_event(TextMessageEndEvent(message_id=u1_id))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(TextMessageStartEvent(message_id=a1_id, role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id=a1_id, delta="Hi there!"))
    t1.append_event(TextMessageEndEvent(message_id=a1_id))
    t1.append_event({"type": "RUN_FINISHED"})

    t1.append_event(TextMessageStartEvent(message_id=u2_id, role="user"))
    t1.append_event(TextMessageContentEvent(message_id=u2_id, delta="How are you?"))
    t1.append_event(TextMessageEndEvent(message_id=u2_id))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(TextMessageStartEvent(message_id=a2_id, role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id=a2_id, delta="Doing great!"))
    t1.append_event(TextMessageEndEvent(message_id=a2_id))
    t1.append_event({"type": "RUN_FINISHED"})

    assert len(t1.events) == 16

    # Branch off turn 1 (asst-msg-1)
    s2 = store.branch_session(
        agent_identifier="branch-agent",
        session_identifier="parent-session",
        message_id=a1_id,
        name="branched-s2",
    )

    assert s2.name == "branched-s2"
    assert s2.status == SessionStatus.ACTIVE
    assert s2.provenance is not None
    assert s2.provenance.parent_session_id == s1.id
    assert s2.provenance.parent_message_id == a1_id
    assert s2.provenance.parent_session_name == "parent-session"

    # S1 remains ACTIVE and unchanged
    assert s1.status == SessionStatus.ACTIVE
    assert len(s1.get_open_thread().events) == 16

    # S2 has only events from Turn 1 (8 events)
    t2 = s2.get_open_thread()
    assert t2.is_open is True
    assert t2.status == AgentStatus.AWAITING_USER
    assert len(t2.events) == 8
    event_message_ids = [
        getattr(ev, "message_id", None) or (ev.get("message_id") if isinstance(ev, dict) else None)
        for ev in t2.events
    ]
    assert u1_id in event_message_ids
    assert a1_id in event_message_ids
    assert u2_id not in event_message_ids
    assert a2_id not in event_message_ids

    # S1 can now be KILLED or FAILED, and we can still branch off it!
    s1.kill()
    assert s1.status.value == SessionStatus.KILLED.value

    s3 = store.branch_session(
        agent_identifier="branch-agent",
        session_identifier="parent-session",
        message_id=a1_id,
        name="branched-from-killed",
    )
    assert s3.status == SessionStatus.ACTIVE
    assert s3.provenance is not None
    assert s3.provenance.parent_session_id == s1.id

    # Reject branching from user message
    with pytest.raises(ValueError, match="Assistant message 'user-msg-1' not found"):
        store.branch_session(
            agent_identifier="branch-agent",
            session_identifier="parent-session",
            message_id=u1_id,
        )

    # Reject branching from non-existent message
    with pytest.raises(ValueError, match="not found"):
        store.branch_session(
            agent_identifier="branch-agent",
            session_identifier="parent-session",
            message_id="non-existent-msg",
        )


@pytest.mark.asyncio
async def test_runner_blocks_input_to_terminal_session() -> None:
    config = make_complete_config()
    session = Session(agent_id=uuid4(), config=config)
    session.kill()

    runner = SessionAgentRunner(session=session)
    assert runner.is_awaiting_user() is False

    with pytest.raises(SessionBusyError, match="not active"):
        await runner.dispatch_user_input("test input")


def test_api_kill_and_branch_endpoints() -> None:
    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry(RunnerRegistry())

    config = make_complete_config()
    store.create_agent(config=config, name="api-agent")
    session = store.create_session(agent_identifier="api-agent", name="api-session")

    # Add assistant message to open thread
    t = session.get_open_thread()
    asst_id = "api-asst-msg"
    t.append_event(TextMessageStartEvent(message_id=asst_id, role="assistant"))
    t.append_event(TextMessageContentEvent(message_id=asst_id, delta="Answer"))
    t.append_event(TextMessageEndEvent(message_id=asst_id))
    t.append_event({"type": "RUN_FINISHED"})

    app = create_app()
    client = TestClient(app)

    # Branch session via API
    branch_res = client.post(
        "/api/v-alpha/agent/api-agent/session/api-session/branch",
        json={"message_id": asst_id, "name": "api-branched"},
    )
    assert branch_res.status_code == 201
    branch_data = branch_res.json()
    assert branch_data["name"] == "api-branched"
    assert branch_data["status"] == "ACTIVE"
    assert branch_data["provenance"]["parent_message_id"] == asst_id
    assert branch_data["provenance"]["parent_session_name"] == "api-session"

    # Kill session via API
    kill_res = client.post("/api/v-alpha/agent/api-agent/session/api-session/kill")
    assert kill_res.status_code == 200
    kill_data = kill_res.json()
    assert kill_data["status"] == "KILLED"

    # Attempting to post user input to killed session returns 409 Conflict
    input_res = client.post(
        "/api/v-alpha/agent/api-agent/session/api-session/input",
        json={"text": "Hello"},
    )
    assert input_res.status_code == 409
    assert "not active" in input_res.json()["detail"]


def test_branch_image_user_message_remains_one_complete_bubble() -> None:
    from seamus.harness.messages import extract_branchable_bubbles

    attachment_event = {
        "type": "USER_MESSAGE",
        "id": "user-image-1",
        "role": "user",
        "content": "Describe this",
        "attachments": [
            {"filename": "photo.jpg", "content_type": "image/jpeg", "data": "b3JpZ2luYWw="}
        ],
    }
    events = [
        attachment_event,
        {"type": "RUN_STARTED", "run_id": "run-1"},
        {"type": "RUN_FINISHED", "run_id": "run-1"},
    ]

    bubbles = extract_branchable_bubbles(events)

    assert len(bubbles) == 1
    assert bubbles[0].item_type == "user_message"
    assert bubbles[0].user_text == "Describe this"
    assert events[bubbles[0].start_idx] == attachment_event
    assert events[bubbles[0].end_idx] == attachment_event


def test_branch_with_synthetic_and_tool_call_ids() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="robust-branch-agent")
    s = store.create_session(agent_identifier="robust-branch-agent", name="parent-session")
    t = s.get_open_thread()

    # User message
    t.append_event(TextMessageStartEvent(message_id="user-1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="user-1", delta="Please run tool"))
    t.append_event(TextMessageEndEvent(message_id="user-1"))
    t.append_event({"type": "RUN_STARTED", "timestamp": "2026-11-01T20:00:00Z"})
    # Assistant turn with tool call and text response
    t.append_event(
        {
            "type": "TOOL_CALL_START",
            "tool_call_id": "call-abc-123",
            "tool_call_name": "execute",
            "parent_message_id": "parent-turn-msg",
            "timestamp": "2026-11-01T20:00:01Z",
        }
    )
    t.append_event(
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-abc-123",
            "content": "output",
            "timestamp": 1793565450000,
        }
    )
    t.append_event(
        TextMessageStartEvent(
            message_id="asst-text-1",
            role="assistant",
            timestamp=1793565451000,
        )
    )
    t.append_event(TextMessageContentEvent(message_id="asst-text-1", delta="Done!"))
    t.append_event(TextMessageEndEvent(message_id="asst-text-1"))
    t.append_event({"type": "RUN_FINISHED", "timestamp": "2026-11-01T20:00:04Z"})

    # 1. Branch by tool call id
    s_by_tool = store.branch_session(
        agent_identifier="robust-branch-agent",
        session_identifier="parent-session",
        message_id="call-abc-123",
        name="branch-by-tool",
    )
    assert s_by_tool.provenance is not None
    assert s_by_tool.provenance.parent_message_id == "call-abc-123"
    assert len(s_by_tool.get_open_thread().events) == 10

    # 2. Branch by turn index "asst-0"
    s_by_index = store.branch_session(
        agent_identifier="robust-branch-agent",
        session_identifier="parent-session",
        message_id="asst-0",
        name="branch-by-index",
    )
    assert s_by_index.provenance is not None
    assert len(s_by_index.get_open_thread().events) == 10

    # 3. Branch by synthetic client timestamp ID e.g. "asst-1793565453328"
    s_by_synthetic = store.branch_session(
        agent_identifier="robust-branch-agent",
        session_identifier="parent-session",
        message_id="asst-1793565453328",
        name="branch-by-synthetic",
    )
    assert s_by_synthetic.provenance is not None
    assert s_by_synthetic.provenance.parent_message_id in ("call-abc-123", "asst-text-1")
    assert len(s_by_synthetic.get_open_thread().events) == 10


def test_multi_level_branching_lineage_s1_s2_s3() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="chain-agent")

    # 1. S1 with Turn 1
    s1 = store.create_session(agent_identifier="chain-agent", name="session-s1")
    t1 = s1.get_open_thread()
    t1.append_event(TextMessageStartEvent(message_id="user-1", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="user-1", delta="Msg 1"))
    t1.append_event(TextMessageEndEvent(message_id="user-1"))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(TextMessageStartEvent(message_id="asst-1", role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id="asst-1", delta="Reply 1"))
    t1.append_event(TextMessageEndEvent(message_id="asst-1"))
    t1.append_event({"type": "RUN_FINISHED"})

    # 2. S2 branched from S1 at asst-1
    s2 = store.branch_session(
        agent_identifier="chain-agent",
        session_identifier="session-s1",
        message_id="asst-1",
        name="session-s2",
    )
    assert s2.provenance is not None
    assert s2.provenance.parent_session_id == s1.id
    assert s2.provenance.parent_message_id == "asst-1"
    assert len(s2.lineage) == 1
    assert s2.lineage[0].parent_session_id == s1.id
    assert s2.lineage[0].parent_message_id == "asst-1"

    # 3. In S2, user writes a message and assistant responds (Turn 2)
    t2 = s2.get_open_thread()
    t2.append_event(TextMessageStartEvent(message_id="user-2", role="user"))
    t2.append_event(TextMessageContentEvent(message_id="user-2", delta="Msg 2"))
    t2.append_event(TextMessageEndEvent(message_id="user-2"))
    t2.append_event({"type": "RUN_STARTED"})
    t2.append_event(TextMessageStartEvent(message_id="asst-2", role="assistant"))
    t2.append_event(TextMessageContentEvent(message_id="asst-2", delta="Reply 2"))
    t2.append_event(TextMessageEndEvent(message_id="asst-2"))
    t2.append_event({"type": "RUN_FINISHED"})

    # 4. S3 branched from S2 at asst-2
    s3 = store.branch_session(
        agent_identifier="chain-agent",
        session_identifier="session-s2",
        message_id="asst-2",
        name="session-s3",
    )
    assert s3.provenance is not None
    assert s3.provenance.parent_session_id == s2.id
    assert s3.provenance.parent_message_id == "asst-2"

    # Lineage on S3 must contain both S1 (before Turn 2) and S2 (after Turn 2)
    assert len(s3.lineage) == 2
    assert s3.lineage[0].parent_session_id == s1.id
    assert s3.lineage[0].parent_message_id == "asst-1"
    assert s3.lineage[0].parent_session_name == "session-s1"
    assert s3.lineage[1].parent_session_id == s2.id
    assert s3.lineage[1].parent_message_id == "asst-2"
    assert s3.lineage[1].parent_session_name == "session-s2"


def test_kill_session_mid_tool_cleans_up_and_errors() -> None:
    config = make_complete_config()
    session = Session(agent_id=uuid4(), config=config)
    thread = session.get_open_thread()
    thread.status = AgentStatus.EXECUTING_TOOL
    thread.append_event({"type": "RUN_STARTED"})
    thread.append_event(
        {
            "type": "TOOL_CALL_START",
            "tool_call_id": "call-mid-tool-1",
            "tool_call_name": "bash",
        }
    )
    thread.append_event(
        {
            "type": "TOOL_CALL_ARGS",
            "tool_call_id": "call-mid-tool-1",
            "args": '{"cmd":"sleep 10"}',
        }
    )
    thread.append_event({"type": "TOOL_CALL_END", "tool_call_id": "call-mid-tool-1"})

    runner = SessionAgentRunner(session=session, agent=object())
    runner.kill()

    assert session.status == SessionStatus.KILLED
    assert session.is_active is False
    assert thread.status == AgentStatus.ERROR

    # Check that tool call result was emitted with is_error=True
    tool_results = [
        ev
        for ev in thread.events
        if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else None))
        == "TOOL_CALL_RESULT"
    ]
    assert len(tool_results) == 1
    assert tool_results[0]["tool_call_id"] == "call-mid-tool-1"
    assert tool_results[0]["is_error"] is True

    # Check that RUN_ERROR was emitted
    run_errors = [
        ev
        for ev in thread.events
        if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else None))
        == "RUN_ERROR"
    ]
    assert len(run_errors) == 1


def test_kill_session_while_thinking_cleans_up_and_errors() -> None:
    config = make_complete_config()
    session = Session(agent_id=uuid4(), config=config)
    thread = session.get_open_thread()
    thread.status = AgentStatus.AWAITING_LLM
    thread.append_event({"type": "RUN_STARTED"})
    thread.append_event({"type": "REASONING_START", "message_id": "r-1"})

    runner = SessionAgentRunner(session=session, agent=object())
    runner.kill()

    assert session.status == SessionStatus.KILLED
    assert session.is_active is False
    assert thread.status == AgentStatus.ERROR

    # Check that RUN_ERROR was emitted
    run_errors = [
        ev
        for ev in thread.events
        if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else None))
        == "RUN_ERROR"
    ]
    assert len(run_errors) == 1


def test_branch_after_tools_slices_at_tool_result() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="tool-branch-agent")
    s1 = store.create_session(agent_identifier="tool-branch-agent", name="parent-session")
    t1 = s1.get_open_thread()

    # User message
    t1.append_event(TextMessageStartEvent(message_id="user-1", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="user-1", delta="Run ls"))
    t1.append_event(TextMessageEndEvent(message_id="user-1"))

    # Assistant turn with tool execution
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event({"type": "TOOL_CALL_START", "tool_call_id": "tc-101", "tool_call_name": "bash"})
    t1.append_event({"type": "TOOL_CALL_ARGS", "tool_call_id": "tc-101", "args": '{"cmd":"ls"}'})
    t1.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc-101"})
    t1.append_event(
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc-101",
            "content": "file1.txt\nfile2.txt",
        }
    )

    # Post-tool assistant text generation (which should be excluded when retrying inference)
    t1.append_event(TextMessageStartEvent(message_id="asst-text-1", role="assistant"))
    t1.append_event(
        TextMessageContentEvent(
            message_id="asst-text-1",
            delta="Here are the files: file1.txt, file2.txt",
        )
    )
    t1.append_event(TextMessageEndEvent(message_id="asst-text-1"))
    t1.append_event({"type": "RUN_FINISHED"})

    # 1. Normal branch off asst-text-1 preserves all 12 events
    s_normal = store.branch_session(
        agent_identifier="tool-branch-agent",
        session_identifier="parent-session",
        message_id="asst-text-1",
        retry_inference=False,
    )
    assert len(s_normal.get_open_thread().events) == 12
    assert s_normal.get_open_thread().status == AgentStatus.AWAITING_USER

    # 2. Branch after tool with retry_inference=True slices right after TOOL_CALL_RESULT (8 events)
    s_retry = store.branch_session(
        agent_identifier="tool-branch-agent",
        session_identifier="parent-session",
        message_id="asst-text-1",
        retry_inference=True,
    )
    retry_events = s_retry.get_open_thread().events
    assert len(retry_events) == 8
    # Last event in sliced history is the TOOL_CALL_RESULT
    last_ev = retry_events[-1]
    assert (getattr(last_ev, "type", None) or last_ev.get("type")) == "TOOL_CALL_RESULT"
    assert s_retry.get_open_thread().status == AgentStatus.AWAITING_LLM


def test_branch_after_tools_raises_when_no_tool_calls() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="no-tool-agent")
    s1 = store.create_session(agent_identifier="no-tool-agent", name="parent-session")
    t1 = s1.get_open_thread()

    t1.append_event(TextMessageStartEvent(message_id="user-1", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="user-1", delta="Hi"))
    t1.append_event(TextMessageEndEvent(message_id="user-1"))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(TextMessageStartEvent(message_id="asst-1", role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id="asst-1", delta="Hello!"))
    t1.append_event(TextMessageEndEvent(message_id="asst-1"))
    t1.append_event({"type": "RUN_FINISHED"})

    with pytest.raises(ValueError, match="does not contain completed tool calls"):
        store.branch_session(
            agent_identifier="no-tool-agent",
            session_identifier="parent-session",
            message_id="asst-1",
            retry_inference=True,
        )


def test_api_branch_with_retry_inference(monkeypatch: pytest.MonkeyPatch) -> None:
    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry()
    config = make_complete_config()
    store.create_agent(config=config, name="api-agent")
    s = store.create_session("api-agent", name="api-parent")
    t = s.get_open_thread()

    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Test"))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event({"type": "TOOL_CALL_START", "tool_call_id": "tc-1", "tool_call_name": "tool"})
    t.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "tc-1", "content": "output"})
    t.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a1", delta="Done"))
    t.append_event(TextMessageEndEvent(message_id="a1"))
    t.append_event({"type": "RUN_FINISHED"})

    app = create_app()
    client = TestClient(app)

    res = client.post(
        f"/api/v-alpha/agent/api-agent/session/{s.id}/branch",
        json={"message_id": "a1", "retry_inference": True},
    )
    assert res.status_code == 201
    data = res.json()
    assert data["provenance"]["parent_message_id"] == "a1"
    from seamus.domain.resolution import resolve_session

    agent = store.resolve_agent("api-agent")
    branch_sess = resolve_session(agent, data["id"])
    # Sliced initial history had 6 events, and runner immediately resumed inference
    # adding retried response events
    events = branch_sess.get_open_thread().events
    assert len(events) >= 6
    assert (getattr(events[5], "type", None) or events[5].get("type")) == "TOOL_CALL_RESULT"


def test_granular_branch_before_and_after_user_and_system_events() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="user-branch-agent")
    s = store.create_session("user-branch-agent", name="parent")
    t = s.get_open_thread()

    # User message 1
    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="First user message"))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a1", delta="First answer"))
    t.append_event(TextMessageEndEvent(message_id="a1"))
    t.append_event({"type": "RUN_FINISHED"})

    # Synthetic system event
    synthetic_delta = f"{SYNTHETIC_MESSAGE_INDICATOR} User clicked 'approve' on artifact 'plan-1'"
    t.append_event(TextMessageStartEvent(message_id="sys1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="sys1", delta=synthetic_delta))
    t.append_event(TextMessageEndEvent(message_id="sys1"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event(TextMessageStartEvent(message_id="a2", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a2", delta="Second answer"))
    t.append_event(TextMessageEndEvent(message_id="a2"))
    t.append_event({"type": "RUN_FINISHED"})

    # 1. Branch BEFORE user message u1:
    # Gets back to waiting for user message; branch from point where it wasn't sent yet
    s_u1_before = store.branch_session(
        agent_identifier="user-branch-agent",
        session_identifier="parent",
        target_id="u1",
        position="before",
    )
    t_u1_b = s_u1_before.get_open_thread()
    assert t_u1_b.status == AgentStatus.AWAITING_USER
    assert len(t_u1_b.events) == 0

    # 2. Branch AFTER user message u1:
    # Starts from inference on that user message
    s_u1_after = store.branch_session(
        agent_identifier="user-branch-agent",
        session_identifier="parent",
        target_id="u1",
        position="after",
    )
    t_u1_a = s_u1_after.get_open_thread()
    assert t_u1_a.status == AgentStatus.AWAITING_LLM
    assert len(t_u1_a.events) == 3  # Start, content, end for u1

    # 3. Branch BEFORE system event sys1:
    # Gets back to waiting for user message before synthetic event was sent (has u1 + a1)
    s_sys_before = store.branch_session(
        agent_identifier="user-branch-agent",
        session_identifier="parent",
        target_id="sys1",
        position="before",
    )
    t_sys_b = s_sys_before.get_open_thread()
    assert t_sys_b.status == AgentStatus.AWAITING_USER
    assert len(t_sys_b.events) == 8  # 3 user events + 5 assistant events from turn 1

    # 4. Branch AFTER system event sys1:
    # Starts from inference on that synthetic event
    s_sys_after = store.branch_session(
        agent_identifier="user-branch-agent",
        session_identifier="parent",
        target_id="sys1",
        position="after",
    )
    t_sys_a = s_sys_after.get_open_thread()
    assert t_sys_a.status == AgentStatus.AWAITING_LLM
    assert len(t_sys_a.events) == 11  # 8 from turn 1 + 3 events for sys1


def test_granular_branch_before_and_after_tool_calls_and_reasoning() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="tool-reason-agent")
    s = store.create_session("tool-reason-agent", name="parent")
    t = s.get_open_thread()

    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Execute command"))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})

    # Reasoning block
    t.append_event({"type": "REASONING_START", "message_id": "r1"})
    t.append_event(
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "Thinking..."}
    )
    t.append_event({"type": "REASONING_END", "message_id": "r1"})

    # Tool call
    t.append_event({"type": "TOOL_CALL_START", "tool_call_id": "call-1", "tool_call_name": "bash"})
    t.append_event({"type": "TOOL_CALL_ARGS", "tool_call_id": "call-1", "args": '{"command":"ls"}'})
    t.append_event({"type": "TOOL_CALL_END", "tool_call_id": "call-1"})
    t.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "call-1", "content": "file.txt"})

    # Assistant message
    t.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a1", delta="Done listing"))
    t.append_event(TextMessageEndEvent(message_id="a1"))
    t.append_event({"type": "RUN_FINISHED"})

    # 1. Branch BEFORE tool call:
    # Slices before TOOL_CALL_RESULT so tool can re-execute in new session
    s_tc_before = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="call-1",
        position="before",
    )
    t_tc_b = s_tc_before.get_open_thread()
    assert t_tc_b.status == AgentStatus.AWAITING_LLM
    # Sliced events include: u1(3) + RUN_STARTED(1) + reasoning(3) + tool calls(3) = 10 events
    assert len(t_tc_b.events) == 10
    last_ev_b = t_tc_b.events[-1]
    assert (getattr(last_ev_b, "type", None) or last_ev_b.get("type")) == "TOOL_CALL_END"

    # 2. Branch AFTER tool call:
    # Slices after TOOL_CALL_RESULT so result is preserved and inference continues
    s_tc_after = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="call-1",
        position="after",
    )
    t_tc_a = s_tc_after.get_open_thread()
    assert t_tc_a.status == AgentStatus.AWAITING_LLM
    # Sliced events include through TOOL_CALL_RESULT = 11 events
    assert len(t_tc_a.events) == 11
    last_ev_a = t_tc_a.events[-1]
    assert (getattr(last_ev_a, "type", None) or last_ev_a.get("type")) == "TOOL_CALL_RESULT"

    # 3. Branch BEFORE reasoning:
    s_r_before = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="r1",
        position="before",
    )
    t_r_b = s_r_before.get_open_thread()
    assert t_r_b.status == AgentStatus.AWAITING_LLM
    # Slices before REASONING_START: u1(3) + RUN_STARTED(1) = 4 events
    assert len(t_r_b.events) == 4

    # 4. Branch AFTER reasoning:
    s_r_after = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="r1",
        position="after",
    )
    t_r_a = s_r_after.get_open_thread()
    assert t_r_a.status == AgentStatus.AWAITING_LLM
    # Slices after REASONING_END: 4 + 3 = 7 events
    assert len(t_r_a.events) == 7

    # 5. Branch BEFORE bot message a1:
    s_a_before = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="a1",
        position="before",
    )
    t_a_b = s_a_before.get_open_thread()
    assert t_a_b.status == AgentStatus.AWAITING_LLM
    # Slices before TextMessageStartEvent for a1: 11 events
    assert len(t_a_b.events) == 11

    # 6. Branch AFTER bot message a1 (end of turn):
    s_a_after = store.branch_session(
        agent_identifier="tool-reason-agent",
        session_identifier="parent",
        target_id="a1",
        position="after",
    )
    t_a_a = s_a_after.get_open_thread()
    assert t_a_a.status == AgentStatus.AWAITING_USER
    # Full turn: 15 events
    assert len(t_a_a.events) == 15


def test_api_granular_branching() -> None:
    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry()
    config = make_complete_config()
    store.create_agent(config=config, name="api-granular-agent")
    s = store.create_session("api-granular-agent", name="api-parent")
    t = s.get_open_thread()

    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Prompt 1"))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a1", delta="Response 1"))
    t.append_event(TextMessageEndEvent(message_id="a1"))
    t.append_event({"type": "RUN_FINISHED"})

    app = create_app()
    client = TestClient(app)

    # Branch before user message via API
    res_b = client.post(
        f"/api/v-alpha/agent/api-granular-agent/session/{s.id}/branch",
        json={"target_id": "u1", "position": "before", "item_type": "user_message"},
    )
    assert res_b.status_code == 201
    data_b = res_b.json()
    assert data_b["provenance"]["parent_message_id"] == "u1"

    # Branch after assistant message via API
    res_a = client.post(
        f"/api/v-alpha/agent/api-granular-agent/session/{s.id}/branch",
        json={"target_id": "a1", "position": "after", "item_type": "bot_message"},
    )
    assert res_a.status_code == 201
    data_a = res_a.json()
    assert data_a["provenance"]["parent_message_id"] == "a1"
    assert data_a["provenance"]["branch_position"] == "after"


def test_tool_grouping_branching() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="tool-group-agent")
    s = store.create_session("tool-group-agent", name="parent")
    t = s.get_open_thread()

    # User message
    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Run tools"))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})

    # Tool group: two tool calls in single inference
    # 1. tc1 call
    t.append_event({"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "tool_a"})
    t.append_event({"type": "TOOL_CALL_ARGS", "tool_call_id": "tc1", "args": "{}"})
    t.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc1"})
    # 2. tc2 call
    t.append_event({"type": "TOOL_CALL_START", "tool_call_id": "tc2", "tool_call_name": "tool_b"})
    t.append_event({"type": "TOOL_CALL_ARGS", "tool_call_id": "tc2", "args": "{}"})
    t.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc2"})
    # Results
    t.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "tc1", "content": "res1"})
    t.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "tc2", "content": "res2"})
    t.append_event({"type": "RUN_FINISHED"})

    # Branch BEFORE tc2 in group: restarts ALL tools in the group
    s_b = store.branch_session(
        agent_identifier="tool-group-agent",
        session_identifier="parent",
        target_id="tc2",
        position="before",
    )
    t_b = s_b.get_open_thread()
    assert t_b.status == AgentStatus.AWAITING_LLM
    # Events should include u1 (3) + RUN_STARTED (1)
    # + tc1 start/args/end (3) + tc2 start/args/end (3) = 10 events
    assert len(t_b.events) == 10
    ev_types = [getattr(e, "type", None) or e.get("type") for e in t_b.events]
    assert "TOOL_CALL_RESULT" not in ev_types
    assert s_b.provenance is not None
    assert s_b.provenance.branch_position == "before"

    # Branch AFTER tc1 in group: includes ALL tool results in the group
    s_a = store.branch_session(
        agent_identifier="tool-group-agent",
        session_identifier="parent",
        target_id="tc1",
        position="after",
    )
    t_a = s_a.get_open_thread()
    assert t_a.status == AgentStatus.AWAITING_LLM
    # Slices after tc2 result: 10 + 2 results = 12 events
    assert len(t_a.events) == 12
    a_types = [getattr(e, "type", None) or e.get("type") for e in t_a.events]
    assert a_types.count("TOOL_CALL_RESULT") == 2
    assert s_a.provenance is not None
    assert s_a.provenance.branch_position == "after"


def test_branching_preserves_mode_and_phase() -> None:
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="mode-agent")
    s = store.create_session("mode-agent", name="parent")
    t = s.get_open_thread()
    t.mode = "plan"
    t.phase = "make"

    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Hello"))
    t.append_event(TextMessageEndEvent(message_id="u1"))

    child = store.branch_session(
        agent_identifier="mode-agent",
        session_identifier="parent",
        target_id="u1",
        position="after",
    )
    assert child.config.mode == "plan"
    child_thread = child.get_open_thread()
    assert child_thread.mode == "plan"
    assert child_thread.phase == "make"


@pytest.mark.asyncio
async def test_kill_session_while_awaiting_click_cancels_pending_future(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-009: Killing a session with an active wait_for_click task cancels it and cleans up."""
    import asyncio
    import contextlib

    import httpx

    from seamus.harness.artifacts import ArtifactBuilder
    from seamus.persistence import GitWorkspaceManager, reset_workspace_manager
    from seamus.persistence.config import get_persistence_settings

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    get_persistence_settings.cache_clear()
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path
    reset_workspace_manager(ws_mgr)

    store = HarnessStore()
    reset_harness_store(store)
    registry = RunnerRegistry()
    reset_runner_registry(registry)

    config = make_complete_config()
    agent = store.create_agent(config=config, name="kill-click-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="kill-click-session")
    runner = registry.get_runner(session, agent=agent)

    artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)
    art_uuid = ArtifactBuilder.create_artifact(
        artifacts_dir=artifacts_dir,
        family="custom",
        manifest={"name": "Kill Wait", "buttons": [{"id": "btn", "clicks": "*"}]},
        components=[
            {"id": "root", "component": "Column", "children": ["btn"]},
            {"id": "btn", "component": "Button", "child": "lbl"},
            {"id": "lbl", "component": "Text", "text": "Go"},
        ],
    )

    async def _run_wait() -> None:
        await runner.handle_wait_for_click(art_uuid, fresh=True)

    wait_task: asyncio.Task[None] = asyncio.create_task(_run_wait())
    runner._active_task = wait_task
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while (art_uuid, None) not in runner._pending_clicks:
            assert not wait_task.done(), "wait_task finished before registering pending click"
            assert loop.time() < deadline, "Timed out waiting for pending click registration"
            await asyncio.sleep(0.01)

        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            res = await client.post(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/kill")
        assert res.status_code == 200
        assert res.json()["status"] == SessionStatus.KILLED.value

        done, _ = await asyncio.wait({wait_task}, timeout=5.0)
        assert wait_task in done, f"wait_task did not finish after kill: {wait_task!r}"
        assert wait_task.cancelled()
        assert runner._pending_clicks == {}
    finally:
        if not wait_task.done():
            wait_task.cancel()
            with contextlib.suppress(BaseException):
                await wait_task


def test_branch_from_unknown_target_and_isolated_runtime_state() -> None:
    """I-005, I-008, I-009: Unknown target error; child clears active_plan_id & pending clicks."""
    store = HarnessStore()
    reset_harness_store(store)
    registry = RunnerRegistry()
    reset_runner_registry(registry)

    config = make_complete_config()
    agent = store.create_agent(config=config, name="iso-branch-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="iso-branch-parent")
    session.active_plan_id = "plan-123"
    thread = session.get_open_thread()
    thread.status = AgentStatus.AWAITING_USER
    thread.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    thread.append_event(TextMessageContentEvent(message_id="u1", delta="Go"))
    thread.append_event(TextMessageEndEvent(message_id="u1"))

    child = store.branch_session(
        agent_identifier=str(agent.id),
        session_identifier=str(session.id),
        target_id="u1",
        position="after",
    )
    assert child.active_plan_id is None
    child_runner = registry.get_runner(child, agent=agent)
    assert child_runner._pending_clicks == {}

    app = create_app()
    client = TestClient(app)
    bad_res = client.post(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/branch",
        json={"target_id": "nonexistent-msg-id", "position": "after"},
    )
    assert bad_res.status_code in (400, 404)


def test_branch_after_multi_chunk_reasoning_and_text_slices_full_bubble() -> None:
    """Branching after a multi-chunk bubble must include all chunks, not just the first."""
    store = HarnessStore()
    config = make_complete_config()
    agent = store.create_agent(config=config, name="chunk-branch-agent")
    session = store.create_session(str(agent.id), name="chunk-parent")
    thread = session.get_open_thread()

    thread.append_event({"type": "USER_MESSAGE", "id": "u-raw-1", "content": "Explain"})
    thread.append_event({"type": "RUN_STARTED"})
    thread.append_event({"type": "REASONING_START", "message_id": "r-1"})
    thread.append_event(
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r-1", "delta": "Chunk 1 "}
    )
    thread.append_event({"type": "STEP_FINISHED", "step_name": "think-1"})
    thread.append_event({"type": "STEP_STARTED", "step_name": "think-2"})
    thread.append_event(
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r-2", "delta": "Chunk 2"}
    )
    thread.append_event({"type": "REASONING_END", "message_id": "r-2"})
    thread.append_event(TextMessageStartEvent(message_id="t-1", role="assistant"))
    thread.append_event(TextMessageContentEvent(message_id="t-1", delta="Part A "))
    thread.append_event({"type": "STEP_FINISHED", "step_name": "say-1"})
    thread.append_event(TextMessageContentEvent(message_id="t-2", delta="Part B"))
    thread.append_event(TextMessageEndEvent(message_id="t-2"))
    thread.append_event({"type": "RUN_FINISHED"})

    # Branch after the reasoning bubble using the first chunk's ID (what the UI passes)
    child_r = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="r-1",
        position="after",
        item_type="bot_thinking",
    )
    r_events = child_r.get_open_thread().events
    # User message + both reasoning chunks + REASONING_END must be present
    assert any(
        (getattr(e, "id", None) or (e.get("id") if isinstance(e, dict) else None)) == "u-raw-1"
        for e in r_events
    )
    reasoning_deltas = [
        e.get("delta")
        for e in r_events
        if isinstance(e, dict) and e.get("type") == "REASONING_MESSAGE_CONTENT"
    ]
    assert reasoning_deltas == ["Chunk 1 ", "Chunk 2"]

    # Branch after the text bubble using the first chunk's ID
    child_t = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="t-1",
        position="after",
        item_type="bot_message",
    )
    t_events = child_t.get_open_thread().events
    text_deltas = [
        getattr(e, "delta", None) or (e.get("delta") if isinstance(e, dict) else None)
        for e in t_events
        if (getattr(e, "type", None) or (e.get("type") if isinstance(e, dict) else None))
        == "TEXT_MESSAGE_CONTENT"
    ]
    assert text_deltas == ["Part A ", "Part B"]

    # Branch after USER_MESSAGE preserves user message in new session
    child_u = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="u-raw-1",
        position="after",
        item_type="user_message",
    )
    u_events = child_u.get_open_thread().events
    assert any(
        isinstance(e, dict) and e.get("type") == "USER_MESSAGE" and e.get("id") == "u-raw-1"
        for e in u_events
    )


def test_branch_session_api_flushes_outbox_before_branching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /branch must flush the parent session's git_outbox before branching."""
    from typing import Any
    from unittest.mock import AsyncMock, MagicMock

    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry()
    config = make_complete_config()
    agent = store.create_agent(config=config, name="flush-agent")
    parent = store.create_session(str(agent.id), name="flush-parent")
    t = parent.get_open_thread()
    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Hi"))
    t.append_event(TextMessageEndEvent(message_id="u1"))

    call_order: list[str] = []
    mock_worker = MagicMock()

    async def _fake_flush(sid: Any, *, timeout_s: float = 30.0) -> None:
        assert sid == parent.id
        call_order.append("flush")

    mock_worker.flush_session = AsyncMock(side_effect=_fake_flush)
    orig_branch = store.branch_session

    def _wrapped_branch(*args: Any, **kwargs: Any) -> Any:
        call_order.append("branch")
        return orig_branch(*args, **kwargs)

    monkeypatch.setattr("seamus.persistence.outbox.get_outbox_worker", lambda: mock_worker)
    monkeypatch.setattr(store, "branch_session", _wrapped_branch)

    app = create_app()
    client = TestClient(app)
    res = client.post(
        f"/api/v-alpha/agent/{agent.id}/session/{parent.id}/branch",
        json={"target_id": "u1", "position": "before"},
    )
    assert res.status_code == 201
    assert call_order == ["flush", "branch"]


@pytest.mark.asyncio
async def test_fork_attempt_d3_reconfigure_revival_and_session_branching() -> None:
    """Test fork_attempt (retry, busy guard), D3-A reconfigure/revival, and attempt_id branch."""
    import asyncio

    from seamus.domain.entities import AttemptStatus, AttemptTrigger
    from seamus.harness.runner import SessionBusyError

    store = HarnessStore()
    reset_harness_store(store)
    registry = RunnerRegistry()
    reset_runner_registry(registry)

    config = make_complete_config()
    agent = store.create_agent(config=config, name="attempt-lifecycle-agent")
    session = store.create_session(str(agent.id), name="attempt-parent")

    # 1. Empty head attempt: execution-relevant edit mutates in place (INV-034)
    edited_empty_cfg = config.model_copy(deep=True)
    edited_empty_cfg.system_prompt = "Updated empty prompt"
    store.update_session(str(agent.id), str(session.id), edited_empty_cfg, "attempt-parent")
    assert len(session.attempts) == 1
    assert session.config.system_prompt == "Updated empty prompt"

    # Populate Attempt #1 with events
    t1 = session.get_open_thread()
    assert t1 is not None
    t1.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="u1", delta="Step 1"))
    t1.append_event(TextMessageEndEvent(message_id="u1"))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id="a1", delta="Answer 1"))
    t1.append_event(TextMessageEndEvent(message_id="a1"))
    t1.append_event({"type": "RUN_FINISHED"})

    # 2. Cosmetic / mode change on non-empty active attempt mutates in place (no fork)
    cosmetic_cfg = edited_empty_cfg.model_copy(deep=True)
    cosmetic_cfg.mode = "chat"
    cosmetic_cfg.health.judge.enabled = True
    store.update_session(str(agent.id), str(session.id), cosmetic_cfg, "attempt-parent")
    assert len(session.attempts) == 1

    # 3. Execution-relevant change on non-empty active attempt forks RECONFIGURE Attempt #2
    reconf_cfg = cosmetic_cfg.model_copy(deep=True)
    reconf_cfg.model_name = "anthropic/claude-sonnet-4"
    store.update_session(str(agent.id), str(session.id), reconf_cfg, "attempt-parent")
    assert len(session.attempts) == 2
    atts = session.ordered_attempts()
    assert atts[0].status == AttemptStatus.SUPERSEDED
    assert atts[1].status == AttemptStatus.ACTIVE
    assert atts[1].trigger == AttemptTrigger.RECONFIGURE
    assert atts[1].parent_attempt_id == atts[0].id
    assert session.config.model_name == "anthropic/claude-sonnet-4"

    # 4. SessionBusyError guard when active runner task is running
    runner = registry.get_runner(session, agent=agent)
    dummy_wait = asyncio.create_task(asyncio.sleep(10))
    runner._active_task = dummy_wait
    with pytest.raises(SessionBusyError):
        store.fork_attempt(
            str(agent.id),
            str(session.id),
            trigger=AttemptTrigger.RETRY,
            target_id="u1",
            position="before",
            auto_resume=False,
        )
    dummy_wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dummy_wait

    # 5. Manual RETRY fork from explicit target in Attempt #2
    att3 = store.fork_attempt(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Manual retry from u1",
        target_id="u1",
        position="after",
        auto_resume=False,
    )
    assert len(session.attempts) == 3
    assert att3.index == 3
    assert att3.trigger == AttemptTrigger.RETRY
    assert att3.parent_attempt_id == atts[1].id
    att3_thread = att3.get_open_thread(allow_create=False)
    assert att3_thread is not None
    assert any(
        isinstance(e, dict) and e.get("type") == "ATTEMPT_TRANSITION" for e in att3_thread.events
    )

    # 6. Branching from explicit Attempt #1 preserves parent_attempt_id & strips ATTEMPT_TRANSITION
    branched = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="a1",
        position="after",
        attempt_id=str(atts[0].id),
        name="from-att1",
    )
    assert branched.provenance is not None
    assert branched.provenance.parent_attempt_id == atts[0].id
    assert len(branched.attempts) == 1
    assert not any(
        isinstance(e, dict) and e.get("type") == "ATTEMPT_TRANSITION"
        for e in branched.get_open_thread().events
    )

    # 7. Editing execution config on FAILED session revives it to ACTIVE + forks RECONFIGURE Attempt
    session.fail(reason="Rate limit exceeded")
    assert session.status == SessionStatus.FAILED
    revive_cfg = session.config.model_copy(deep=True)
    revive_cfg.system_prompt = "Revived prompt"
    await store.update_session_async(str(agent.id), str(session.id), revive_cfg, "attempt-parent")
    assert session.status.value == "ACTIVE"
    assert len(session.attempts) == 4
    head = session.head_attempt
    assert head.trigger == AttemptTrigger.RECONFIGURE
    assert session.config.system_prompt == "Revived prompt"


def test_branch_after_plain_text_bot_message_does_not_leak_later_turn_tools() -> None:
    """Branching after an earlier plain-text bot_message stays AWAITING_USER despite later tools."""
    store = HarnessStore()
    config = make_complete_config()
    store.create_agent(config=config, name="turn-boundary-agent")
    s = store.create_session("turn-boundary-agent", name="multi-turn")
    t = s.get_open_thread()

    # Turn 1: plain-text response with no tool calls
    t.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u1", delta="Explain alpha."))
    t.append_event(TextMessageEndEvent(message_id="u1"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a1", delta="Alpha explanation."))
    t.append_event(TextMessageEndEvent(message_id="a1"))
    t.append_event({"type": "STEP_FINISHED", "step_name": "model"})
    t.append_event({"type": "RUN_FINISHED"})

    # Turn 2: response with tool call
    t.append_event(TextMessageStartEvent(message_id="u2", role="user"))
    t.append_event(TextMessageContentEvent(message_id="u2", delta="Run a tool."))
    t.append_event(TextMessageEndEvent(message_id="u2"))
    t.append_event({"type": "RUN_STARTED"})
    t.append_event(TextMessageStartEvent(message_id="a2", role="assistant"))
    t.append_event(TextMessageContentEvent(message_id="a2", delta="Running tool."))
    t.append_event(TextMessageEndEvent(message_id="a2"))
    t.append_event(
        {
            "type": "TOOL_CALL_START",
            "tool_call_id": "tc2",
            "tool_call_name": "read_file",
        }
    )
    t.append_event({"type": "TOOL_CALL_ARGS", "tool_call_id": "tc2", "args": "{}"})
    t.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc2"})
    t.append_event({"type": "STEP_FINISHED", "step_name": "model"})
    t.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "tc2", "content": "ok"})
    t.append_event({"type": "RUN_FINISHED"})

    res_a1 = HarnessStore._find_branch_slice_point(
        t, "a1", position="after", item_type="bot_message"
    )
    assert res_a1 is not None
    assert res_a1.should_resume is False
    assert res_a1.status == AgentStatus.AWAITING_USER
    assert res_a1.slice_index == 9
    assert [
        e.get("type") if isinstance(e, dict) else getattr(e, "type", None)
        for e in t.events[: res_a1.slice_index]
    ][-2:] == ["STEP_FINISHED", "RUN_FINISHED"]

    res_a2 = HarnessStore._find_branch_slice_point(
        t, "a2", position="after", item_type="bot_message"
    )
    assert res_a2 is not None
    assert res_a2.should_resume is True
    assert res_a2.status == AgentStatus.AWAITING_LLM


@pytest.mark.asyncio
async def test_todos_preserved_across_branch_retry_reconfigure_and_recovery() -> None:
    """TODOs survive session branching and attempt forks (RETRY, MANUAL, RECONFIGURE, RECOVERY)."""
    from sqlalchemy import select

    from seamus.domain.entities import AttemptTrigger, TodoItem
    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.db.tables import threads_table

    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry(RunnerRegistry())

    config = make_complete_config()
    agent = store.create_agent(config=config, name="todo-preserve-agent")
    session = store.create_session(str(agent.id), name="todo-preserve-session")
    t1 = session.get_open_thread()
    assert t1 is not None

    # Turn 1 creates todo Alpha (id aa11)
    t1.append_event(TextMessageStartEvent(message_id="u1", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="u1", delta="Start"))
    t1.append_event(TextMessageEndEvent(message_id="u1"))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(
        {"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "create_todo_item"}
    )
    t1.append_event(
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc1", "delta": '{"content": "Alpha"}'}
    )
    t1.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc1"})
    t1.append_event(
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc1",
            "content": "Created todo item (aa11) [TODO]: Alpha",
        }
    )
    t1.append_event(TextMessageStartEvent(message_id="a1", role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id="a1", delta="Created Alpha."))
    t1.append_event(TextMessageEndEvent(message_id="a1"))
    t1.append_event({"type": "STEP_FINISHED", "step_name": "model"})
    t1.append_event({"type": "RUN_FINISHED"})

    # Turn 2 edits Alpha -> done and creates Beta (id bb22)
    t1.append_event(TextMessageStartEvent(message_id="u2", role="user"))
    t1.append_event(TextMessageContentEvent(message_id="u2", delta="Next"))
    t1.append_event(TextMessageEndEvent(message_id="u2"))
    t1.append_event({"type": "RUN_STARTED"})
    t1.append_event(
        {"type": "TOOL_CALL_START", "tool_call_id": "tc2", "tool_call_name": "edit_todo_item"}
    )
    t1.append_event(
        {
            "type": "TOOL_CALL_ARGS",
            "tool_call_id": "tc2",
            "delta": '{"id": "aa11", "new_status": "done"}',
        }
    )
    t1.append_event(
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "tc2", "content": "Updated todo item (aa11)."}
    )
    t1.append_event(
        {"type": "TOOL_CALL_START", "tool_call_id": "tc3", "tool_call_name": "create_todo_item"}
    )
    t1.append_event(
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc3", "delta": '{"content": "Beta"}'}
    )
    t1.append_event(
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc3",
            "content": "Created todo item (bb22) [TODO]: Beta",
        }
    )
    t1.append_event(TextMessageStartEvent(message_id="a2", role="assistant"))
    t1.append_event(TextMessageContentEvent(message_id="a2", delta="Updated Alpha, added Beta."))
    t1.append_event(TextMessageEndEvent(message_id="a2"))
    t1.append_event({"type": "STEP_FINISHED", "step_name": "model"})
    t1.append_event({"type": "RUN_FINISHED"})

    t1.todos = [
        TodoItem(id="aa11", content="Alpha", status="done", position=1),
        TodoItem(id="bb22", content="Beta", status="pending", position=2),
    ]

    # 1. Branch at tip (after a2) -> preserves both todos with deep copy isolation
    branched_tip = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="a2",
        position="after",
        name="branch-tip",
    )
    bt_thread = branched_tip.get_open_thread()
    assert [(t.id, t.content, t.status) for t in bt_thread.todos] == [
        ("aa11", "Alpha", "done"),
        ("bb22", "Beta", "pending"),
    ]
    bt_thread.todos[0].content = "Mutated in branch"
    assert t1.todos[0].content == "Alpha"

    # 2. Historical branch after a1 -> rewinds Turn 2 mutations (only Alpha as pending)
    branched_hist = store.branch_session(
        str(agent.id),
        str(session.id),
        target_id="a1",
        position="after",
        name="branch-hist",
    )
    bh_thread = branched_hist.get_open_thread()
    assert [(t.id, t.content, t.status) for t in bh_thread.todos] == [
        ("aa11", "Alpha", "pending"),
    ]

    # 3. RECONFIGURE via update_session_async -> preserves tip todos and persists to SQL
    reconf_cfg = config.model_copy(deep=True)
    reconf_cfg.model_name = "anthropic/claude-sonnet-4"
    await store.update_session_async(str(agent.id), str(session.id), reconf_cfg, session.name)
    reconf_thread = session.get_open_thread()
    assert [(t.id, t.content, t.status) for t in reconf_thread.todos] == [
        ("aa11", "Alpha", "done"),
        ("bb22", "Beta", "pending"),
    ]

    # 4. Sync tip RETRY attempt fork (without target_id) -> preserves todos
    att_tip_retry = store.fork_attempt(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Tip retry fork",
        auto_resume=False,
    )
    tip_retry_thread = att_tip_retry.get_open_thread(allow_create=False)
    assert tip_retry_thread is not None
    assert [(t.id, t.content, t.status) for t in tip_retry_thread.todos] == [
        ("aa11", "Alpha", "done"),
        ("bb22", "Beta", "pending"),
    ]

    # 5. RETRY attempt fork (async) -> preserves todos & persists to SQL threads_table.todos_json
    att_retry = await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Retry after failure",
        target_id="a2",
        position="after",
        auto_resume=False,
    )
    retry_thread = att_retry.get_open_thread(allow_create=False)
    assert retry_thread is not None
    assert [(t.id, t.content, t.status) for t in retry_thread.todos] == [
        ("aa11", "Alpha", "done"),
        ("bb22", "Beta", "pending"),
    ]

    repo = SqlPersistenceRepository()
    async with repo.db.connection() as conn:
        row = (
            await conn.execute(
                select(threads_table.c.todos_json).where(threads_table.c.id == retry_thread.id)
            )
        ).first()
    assert row is not None
    assert [(td["id"], td["content"], td["status"]) for td in row._mapping["todos_json"]] == [
        ("aa11", "Alpha", "done"),
        ("bb22", "Beta", "pending"),
    ]

    # 6. Historical RETRY attempt fork before Turn 2 (after a1) -> rewinds to Alpha pending
    att_hist_retry = await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Retry from Turn 1",
        target_id="a1",
        position="after",
        auto_resume=False,
    )
    hist_retry_thread = att_hist_retry.get_open_thread(allow_create=False)
    assert hist_retry_thread is not None
    assert [(t.id, t.content, t.status) for t in hist_retry_thread.todos] == [
        ("aa11", "Alpha", "pending"),
    ]

    # 7. RECOVERY attempt fork -> preserves todos from source attempt
    att_recovery = await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RECOVERY,
        trigger_reason="Health recovery",
        target_id="a1",
        position="after",
        auto_resume=False,
    )
    rec_thread = att_recovery.get_open_thread(allow_create=False)
    assert rec_thread is not None
    assert [(t.id, t.content, t.status) for t in rec_thread.todos] == [
        ("aa11", "Alpha", "pending"),
    ]
