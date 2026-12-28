"""Integration tests for session-level and thread-level paginated messages endpoints."""

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    template = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    reset_config_template_store(ConfigTemplateStore(initial_template=template))
    reset_system_settings_store(
        SystemSettingsStore(
            initial_settings=SystemSettings(
                api_batch_size=50, ui_batch_size=200, memory_batch_size=300
            )
        )
    )
    reset_harness_store(HarnessStore())
    reset_runner_registry()


@pytest.fixture
def client() -> TestClient:
    app = create_app()
    return TestClient(app)


def test_session_and_thread_messages_pagination(client: TestClient) -> None:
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

    # Thread 1: 30 messages
    t1 = session.get_open_thread()
    for i in range(30):
        t1.append_event({"type": "USER_MESSAGE", "id": f"t1-msg-{i}", "content": f"T1 Msg {i}"})

    # Thread 2: 40 messages
    t2 = store.create_thread(str(agent.id), str(session.id), name="thread-2")
    for i in range(40):
        t2.append_event({"type": "USER_MESSAGE", "id": f"t2-msg-{i}", "content": f"T2 Msg {i}"})

    # 1. Thread 1 messages (scoped to t1)
    res_t1 = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/messages"
    )
    assert res_t1.status_code == 200
    data_t1 = res_t1.json()
    assert data_t1["total_bubbles"] == 30
    assert len(data_t1["messages"]) == 30
    assert data_t1["oldest_bubble_id"] == "t1-msg-0"
    assert data_t1["newest_bubble_id"] == "t1-msg-29"

    # 2. Thread 2 messages (scoped to t2)
    res_t2 = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t2.id}/messages"
    )
    assert res_t2.status_code == 200
    data_t2 = res_t2.json()
    assert data_t2["total_bubbles"] == 40
    assert len(data_t2["messages"]) == 40
    assert data_t2["oldest_bubble_id"] == "t2-msg-0"
    assert data_t2["newest_bubble_id"] == "t2-msg-39"

    # 3. Session messages: t1 transition + t1 + t2 transition + t2 = 72 bubbles
    res_session = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages")
    assert res_session.status_code == 200
    data_session = res_session.json()
    assert data_session["total_bubbles"] == 72
    # By default limit is 50, so tail 50 bubbles
    assert len(data_session["messages"]) <= 50
    assert data_session["has_more_before"] is True
    assert data_session["has_more_after"] is False
    assert data_session["newest_bubble_id"] == "t2-msg-39"

    focused_thread = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/messages"
        "?focus_only=true&limit=1&tail=true"
    )
    assert focused_thread.status_code == 200
    assert focused_thread.json()["total_bubbles"] == 30
    assert focused_thread.json()["oldest_bubble_id"] == "t1-msg-29"
    focused_session = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages"
        "?focus_only=true&limit=1&tail=true"
    )
    assert focused_session.status_code == 200
    assert focused_session.json()["total_bubbles"] == 72

    # Backward pagination from oldest in current batch
    oldest_in_tail = data_session["oldest_bubble_id"]
    res_older = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages?before_id={oldest_in_tail}&limit=50"
    )
    assert res_older.status_code == 200
    data_older = res_older.json()
    assert data_older["has_more_after"] is True
    assert data_older["oldest_bubble_id"] == f"transition-{t1.id}"


def test_user_image_message_projects_original_attachment_in_history(client: TestClient) -> None:
    store = get_harness_store()
    agent = store.create_agent(
        config=AgentConfig(
            inference=InferenceConfig(provider=InferenceFormat.STEERABLE),
            model_name="steerable",
        ),
        name="image-agent",
    )
    session = store.create_session(str(agent.id), name="image-session")
    thread = session.get_open_thread()
    thread.append_event(
        {
            "type": "USER_MESSAGE",
            "id": "image-user-1",
            "role": "user",
            "content": "",
            "attachments": [
                {"filename": "photo.jpg", "content_type": "image/jpeg", "data": "b3JpZ2luYWw="}
            ],
        }
    )

    response = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{thread.id}/messages"
    )

    assert response.status_code == 200
    message = response.json()["messages"][0]
    assert message["id"] == "image-user-1"
    assert message["text"] == ""
    assert message["attachments"][0] == {
        "filename": "photo.jpg",
        "content_type": "image/jpeg",
        "data": "b3JpZ2luYWw=",
    }


def test_multipart_image_limits_and_animation_validation(client: TestClient) -> None:
    from io import BytesIO

    from PIL import Image

    store = get_harness_store()
    config = AgentConfig(
        inference=InferenceConfig(provider=InferenceFormat.STEERABLE),
        model_name="steerable",
        max_image_attachments=1,
        max_image_attachment_bytes=1,
    )
    agent = store.create_agent(config=config, name="image-upload-agent")
    session = store.create_session(str(agent.id), name="image-upload-session")

    still = BytesIO()
    Image.new("RGB", (2, 2), "red").save(still, format="PNG")
    animated = BytesIO()
    Image.new("RGB", (2, 2), "red").save(
        animated,
        format="GIF",
        save_all=True,
        append_images=[Image.new("RGB", (2, 2), "blue")],
        duration=100,
        loop=0,
    )
    endpoint = f"/api/v-alpha/agent/{agent.id}/session/{session.id}/input"

    too_many = client.post(
        endpoint,
        files=[
            ("attachments", ("one.png", still.getvalue(), "image/png")),
            ("attachments", ("two.png", still.getvalue(), "image/png")),
        ],
    )
    assert too_many.status_code == 400
    assert "At most 1 images" in too_many.json()["detail"]

    too_large = client.post(
        endpoint,
        files=[("attachments", ("large.png", still.getvalue(), "image/png"))],
    )
    assert too_large.status_code == 400
    assert "total limit" in too_large.json()["detail"]

    rejected_animation = client.post(
        endpoint,
        files=[("attachments", ("animation.gif", animated.getvalue(), "image/gif"))],
    )
    assert rejected_animation.status_code == 400
    assert "Animated image" in rejected_animation.json()["detail"]

    thread = session.get_open_thread()
    assert thread.events == []


def test_session_stream_replay_false(client: TestClient) -> None:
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
    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "content": "Hello past"})

    # With replay=false, no past events are emitted
    res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=false&replay=false",
        headers={"Accept": "text/event-stream"},
    )
    assert res.status_code == 200
    assert res.text.strip() == ""

    # With replay=true (default), past events are emitted
    res_replay = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=false",
        headers={"Accept": "text/event-stream"},
    )
    assert res_replay.status_code == 200
    assert "Hello past" in res_replay.text


def test_messages_endpoints_visibility_filters_and_around_id(client: TestClient) -> None:
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="vis-agent")
    session = store.create_session(str(agent.id), name="vis-session")
    t1 = session.get_open_thread()

    t1.append_event({"type": "USER_MESSAGE", "id": "u-0", "content": "Start"})
    t1.append_event({"type": "REASONING_START", "message_id": "r-1"})
    t1.append_event({"type": "REASONING_MESSAGE_CONTENT", "message_id": "r-1", "delta": "Hmm"})
    t1.append_event({"type": "REASONING_END", "message_id": "r-1"})
    t1.append_event({"type": "TOOL_CALL_START", "tool_call_id": "c-1", "tool_call_name": "cmd"})
    t1.append_event({"type": "TOOL_CALL_END", "tool_call_id": "c-1"})
    t1.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "c-1", "result": "ok"})
    t1.append_event({"type": "TEXT_MESSAGE_START", "message_id": "t-1", "role": "assistant"})
    t1.append_event({"type": "TEXT_MESSAGE_CONTENT", "message_id": "t-1", "delta": "Done"})
    t1.append_event({"type": "TEXT_MESSAGE_END", "message_id": "t-1"})

    # Exclude reasoning & tool calls
    res_filtered = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/messages"
        "?include_reasoning=false&include_tool_calls=false"
    )
    assert res_filtered.status_code == 200
    data_f = res_filtered.json()
    assert data_f["total_bubbles"] == 2
    assert data_f["oldest_bubble_id"] == "u-0"
    assert data_f["newest_bubble_id"] == "t-1"

    # Compact mode: each text bubble anchors a per-gap hidden-content summary.
    assistant_msgs = [m for m in data_f["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    gap = assistant_msgs[0]["hiddenBefore"]["t-1"]
    assert gap["reasoningCount"] == 1
    assert gap["toolCallCount"] == 1
    assert gap["pixelKinds"] == ["reasoning", "tool"]
    assert data_f["trailingHidden"] == {"reasoningCount": 0, "toolCallCount": 0, "pixelKinds": []}
    # The user bubble anchors the (empty) gap from the thread start.
    user_msgs = [m for m in data_f["messages"] if m["role"] == "user"]
    assert user_msgs[0]["hiddenBefore"] == {
        "u-0": {"reasoningCount": 0, "toolCallCount": 0, "pixelKinds": []},
        "t-1": {"reasoningCount": 1, "toolCallCount": 1, "pixelKinds": ["reasoning", "tool"]},
    }

    # Includes on: summaries are null.
    res_included = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/messages"
        "?include_reasoning=true&include_tool_calls=true"
    )
    assert res_included.status_code == 200
    incl_asst = [m for m in res_included.json()["messages"] if m["role"] == "assistant"]
    assert incl_asst[0]["hiddenBefore"] is None
    assert (
        user_msgs
        and client.get(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/messages"
            "?include_reasoning=true&include_tool_calls=true"
        ).json()["trailingHidden"]
        is None
    )

    # Upfetch around t-1 with everything enabled and limit=2
    res_around = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages"
        "?around_id=t-1&limit=2&include_reasoning=true&include_tool_calls=true"
    )
    assert res_around.status_code == 200
    data_a = res_around.json()
    assert data_a["total_bubbles"] == 5
    part_ids = [p["id"] for p in data_a["messages"][0]["parts"]]
    assert part_ids == ["c-1", "t-1"]


def test_thread_status_and_messages_expose_persisted_run_error(client: TestClient) -> None:
    """GET .../status exposes last_error and GET .../messages exposes inline runError."""
    from seamus.domain.entities import AgentStatus

    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="err-api-agent")
    session = store.create_session(str(agent.id), name="err-api-session")
    t1 = session.get_open_thread()
    t1.status = AgentStatus.ERROR
    t1.append_event({"type": "USER_MESSAGE", "id": "u-err", "content": "Run"})
    t1.append_event(
        {
            "type": "RUN_ERROR",
            "message": "Error code: 403 - Key limit exceeded",
            "error_type": "PermissionDeniedError",
            "traceback": "Traceback (most recent call last):\nPermissionDeniedError",
        }
    )

    status_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{t1.id}/status"
    )
    assert status_res.status_code == 200
    s_data = status_res.json()
    assert s_data["status"] == "ERROR"
    assert s_data["last_error"]["errorType"] == "PermissionDeniedError"
    assert "403" in s_data["last_error"]["message"]

    msg_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages"
        "?include_reasoning=false&include_tool_calls=false"
    )
    assert msg_res.status_code == 200
    msgs = msg_res.json()["messages"]
    err_msgs = [m for m in msgs if m.get("runError") is not None]
    assert len(err_msgs) == 1
    assert err_msgs[0]["runError"]["errorType"] == "PermissionDeniedError"
    assert "Traceback" in err_msgs[0]["runError"]["traceback"]


def test_resolved_attempt_view_exposes_ancestor_phase_threads(client: TestClient) -> None:
    """Retrying inside a later thread keeps earlier phase threads visible in tree/feed/replay."""
    import json as _json

    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="resolved-view-agent")
    session = store.create_session(str(agent.id), name="resolved-view-session")

    # Phase thread 1 (plan/discuss): two user bubbles
    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "id": "d-u1", "content": "Discuss phase content"})
    t1.append_event({"type": "USER_MESSAGE", "id": "d-u2", "content": "Discuss phase more"})

    # Phase thread 2 (plan/make): superseded by the retry below
    t2 = store.create_thread(str(agent.id), str(session.id), name="make-thread")
    t2.append_event({"type": "USER_MESSAGE", "id": "m-u1", "content": "Make phase content"})
    t2.append_event({"type": "USER_MESSAGE", "id": "m-u2", "content": "Make phase tail"})

    # Fork a retry after the first make-thread bubble, keeping the new attempt idle
    attempt = store.fork_attempt(
        str(agent.id),
        str(session.id),
        trigger="retry",
        trigger_reason="Retry from make phase",
        target_id="m-u1",
        position="after",
        auto_resume=False,
    )
    t3 = attempt.get_open_thread(allow_create=False)
    assert t3 is not None
    t3.append_event({"type": "USER_MESSAGE", "id": "r-u1", "content": "Retry phase content"})

    # 1. Tree exposes ancestor thread + forked thread with per-thread attempt counts
    tree_res = client.get("/api/v-alpha/tree")
    assert tree_res.status_code == 200
    tree_session = next(
        ts for a in tree_res.json() for ts in a["sessions"] if ts["id"] == str(session.id)
    )
    tree_threads = tree_session["threads"]
    assert [t["id"] for t in tree_threads] == [str(t1.id), str(t3.id)]
    counts = {t["id"]: t["attempt_count"] for t in tree_threads}
    assert counts[str(t1.id)] == 1
    assert counts[str(t3.id)] == 2

    # 2. Session detail matches the tree view
    detail_res = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}")
    assert detail_res.status_code == 200
    detail_threads = detail_res.json()["threads"]
    assert [t["id"] for t in detail_threads] == [str(t1.id), str(t3.id)]

    # 3. Messages feed contains discuss + make head + retry content, not the superseded tail
    msgs_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages"
        "?include_reasoning=false&include_tool_calls=false"
    )
    assert msgs_res.status_code == 200
    msgs = msgs_res.json()["messages"]
    msg_text = _json.dumps(msgs)
    assert "Discuss phase content" in msg_text
    assert "Make phase content" in msg_text
    assert "Retry phase content" in msg_text
    assert "Make phase tail" not in msg_text

    # 4. SSE replay emits transitions for t1 then t3 with no duplicated events
    stream_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/stream?follow=false",
        headers={"Accept": "text/event-stream"},
    )
    assert stream_res.status_code == 200
    events = [
        _json.loads(line[6:])
        for line in stream_res.text.split("\n")
        if line.strip().startswith("data: ")
    ]
    transitions = [e for e in events if e.get("type") == "THREAD_TRANSITION"]
    assert [tr["thread_id"] for tr in transitions] == [str(t1.id), str(t3.id)]
    stream_text = _json.dumps(events)
    assert "Make phase tail" not in stream_text


def test_messages_expose_nested_subagent_block_without_extra_bubbles(client: TestClient) -> None:
    """A ``task`` call keeps one bubble while its subagent run rides inside the tool record."""
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="subagent-api-agent")
    session = store.create_session(str(agent.id), name="subagent-api-session")
    t1 = session.get_open_thread()

    t1.append_event({"type": "USER_MESSAGE", "id": "u-0", "content": "Scan the repo"})
    t1.append_event({"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"})
    t1.append_event({"type": "TOOL_CALL_END", "tool_call_id": "task-1"})
    t1.append_event(
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "parent_tool_call_id": "task-1",
            "name": "general-purpose",
            "description": "scan",
        }
    )
    t1.append_event(
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "lane-t",
            "subagent_run_id": "sub-1",
        }
    )
    t1.append_event(
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "lane-t",
            "delta": "Looking around",
            "subagent_run_id": "sub-1",
        }
    )
    t1.append_event(
        {"type": "TEXT_MESSAGE_END", "message_id": "lane-t", "subagent_run_id": "sub-1"}
    )
    t1.append_event(
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-1", "result": "found a.py"}
    )
    t1.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "task-1", "result": "ok"})
    t1.append_event({"type": "TEXT_MESSAGE_START", "message_id": "t-1", "role": "assistant"})
    t1.append_event({"type": "TEXT_MESSAGE_CONTENT", "message_id": "t-1", "delta": "Done"})
    t1.append_event({"type": "TEXT_MESSAGE_END", "message_id": "t-1"})

    res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages"
        "?include_reasoning=false&include_tool_calls=true"
    )
    assert res.status_code == 200
    data = res.json()

    # A control thread without the subagent lane reserves the same bubble slots
    # (user, ``task`` tool call, final text): lane events add none of their own.
    control_session = store.create_session(str(agent.id), name="subagent-api-control")
    c1 = control_session.get_open_thread()
    for event in (
        {"type": "USER_MESSAGE", "id": "u-0", "content": "Scan the repo"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"},
        {"type": "TOOL_CALL_END", "tool_call_id": "task-1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "task-1", "result": "ok"},
        {"type": "TEXT_MESSAGE_START", "message_id": "t-1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "t-1", "delta": "Done"},
        {"type": "TEXT_MESSAGE_END", "message_id": "t-1"},
    ):
        c1.append_event(event)
    control_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{control_session.id}/messages"
        "?include_reasoning=false&include_tool_calls=true"
    )
    assert control_res.status_code == 200
    assert data["total_bubbles"] == control_res.json()["total_bubbles"] == 4

    tool_parts = [
        part
        for msg in data["messages"]
        for part in (msg["parts"] or [])
        if part["type"] == "tool_call"
    ]
    assert len(tool_parts) == 1
    subagent = tool_parts[0]["toolCall"]["subagent"]
    assert subagent["subagentRunId"] == "sub-1"
    assert subagent["parentToolCallId"] == "task-1"
    assert subagent["status"] == "done"
    assert subagent["result"] == "found a.py"
    assert [p["content"] for p in subagent["parts"] if p["type"] == "text"] == ["Looking around"]

    # Lane text never leaks into a top-level message.
    assert all("Looking around" not in (msg["text"] or "") for msg in data["messages"])


def test_daemon_bubbles_are_returned_and_counted(client: TestClient) -> None:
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
    thread = session.get_open_thread()

    thread.append_event({"type": "USER_MESSAGE", "id": "u1", "content": "Name this"})
    metadata = {"daemon": {"kind": "naming", "label": "Thread Naming", "scope": "thread"}}
    thread.append_event(
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "d1",
            "role": "system",
            "metadata": metadata,
        }
    )
    thread.append_event(
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "d1",
            "delta": "daemon-answer",
            "metadata": metadata,
        }
    )
    thread.append_event({"type": "TEXT_MESSAGE_END", "message_id": "d1", "metadata": metadata})

    thread_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/thread/{thread.id}/messages"
    )
    assert thread_res.status_code == 200
    thread_data = thread_res.json()
    assert thread_data["total_bubbles"] == 2
    daemon_msgs = [m for m in thread_data["messages"] if m.get("daemon")]
    assert len(daemon_msgs) == 1
    assert daemon_msgs[0]["role"] == "system"
    assert daemon_msgs[0]["text"] == "daemon-answer"
    assert daemon_msgs[0]["daemon"]["kind"] == "naming"
    assert daemon_msgs[0]["daemon"]["label"] == "Thread Naming"

    session_res = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages")
    assert session_res.status_code == 200
    session_data = session_res.json()
    assert session_data["total_bubbles"] == 3
    assert any(m.get("daemon") for m in session_data["messages"])
