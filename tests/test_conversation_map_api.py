"""Tests for the session-wide conversation map projection and endpoints."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.harness.messages import build_conversation_map
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app
from seamus.server.schemas import (
    ChatMessageResponse,
    CommentInfoSchema,
    DaemonMessageInfoSchema,
    HealthEventInfoSchema,
    MessagePartSchema,
    ThreadTransitionInfoSchema,
)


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
    return TestClient(create_app())


def test_build_conversation_map_filters_noise_and_resolves_targets() -> None:
    dt = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    ts = dt.isoformat()
    messages = [
        ChatMessageResponse(id="u1", role="user", text="First user prompt", timestamp=ts),
        ChatMessageResponse(
            id="sup1",
            role="user",
            text=f"{SUPERVISORY_MESSAGE_INDICATOR} check budget",
            timestamp=ts,
        ),
        ChatMessageResponse(
            id="syn1",
            role="user",
            text=f"{SYNTHETIC_MESSAGE_INDICATOR} continue",
            timestamp=ts,
        ),
        ChatMessageResponse(
            id="h1",
            role="system",
            text="budget warning",
            timestamp=ts,
            healthEvent=HealthEventInfoSchema(
                eventId="ev-1",
                signalId="sig-1",
                family="budget",
                signalKind="budget_warning",
                signalSummary="80% spent",
            ),
        ),
        ChatMessageResponse(
            id="d1",
            role="assistant",
            text="daemon summary",
            timestamp=ts,
            daemon=DaemonMessageInfoSchema(kind="naming", label="Naming"),
        ),
        ChatMessageResponse(
            id="a1",
            role="assistant",
            text="",
            timestamp=ts,
            parts=[
                MessagePartSchema(type="reasoning", id="r1", content="Thinking..."),
                MessagePartSchema(type="tool_call", id="tc1"),
                MessagePartSchema(type="text", id="a1-text", content="Assistant answer one."),
            ],
        ),
        ChatMessageResponse(
            id="comment-c1",
            role="system",
            text="Review this answer",
            timestamp=ts,
            comment=CommentInfoSchema(
                id=UUID("11111111-1111-4111-8111-111111111111"),
                thread_id=UUID("22222222-2222-4222-8222-222222222222"),
                anchor_seq=2,
                sort_order=100,
                text="Review this answer",
                created_at=dt,
                updated_at=dt,
            ),
        ),
        ChatMessageResponse(
            id="transition-t2",
            role="system",
            text="",
            timestamp=ts,
            threadTransition=ThreadTransitionInfoSchema(
                threadId="t2",
                threadName="Implement map",
                mode="act",
                modeLabel="act",
            ),
        ),
        ChatMessageResponse(id="u2", role="user", text="Second thread prompt", timestamp=ts),
    ]

    items = build_conversation_map(messages)
    assert [(item.kind, item.id, item.role) for item in items] == [
        ("message", "u1", "user"),
        ("message", "a1-text", "assistant"),
        ("comment", "comment-c1", None),
        ("thread_transition", "transition-t2", None),
        ("message", "u2", "user"),
    ]
    assert items[0].target_bubble_id == "u1"
    assert items[1].target_bubble_id == "a1-text"
    assert items[2].target_bubble_id == "a1-text"
    assert items[2].label == "Review this answer"
    assert items[3].target_bubble_id == "transition-t2"
    assert items[3].label == "act"
    assert items[4].target_bubble_id == "u2"


def test_session_conversation_map_endpoint_spans_threads_and_comments(
    client: TestClient,
) -> None:
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="map-agent")
    session = store.create_session(str(agent.id), name="map-session")

    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "id": "u-1", "content": "Hello in thread 1"})
    t1.append_event({"type": "THINKING_START", "id": "r-1"})
    t1.append_event({"type": "THINKING_CONTENT", "id": "r-1", "delta": "Hidden thinking"})
    t1.append_event({"type": "THINKING_END", "id": "r-1"})
    t1.append_event(
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "a-1",
            "role": "assistant",
        }
    )
    t1.append_event(
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "a-1",
            "delta": "Visible assistant response",
        }
    )
    t1.append_event({"type": "TEXT_MESSAGE_END", "message_id": "a-1"})

    t2 = store.create_thread(str(agent.id), str(session.id), name="follow-up-thread")
    t2.append_event({"type": "USER_MESSAGE", "id": "u-2", "content": "Hello in thread 2"})

    comment_res = client.post(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/comments",
        json={"text": "Important note", "after_bubble_id": "u-1"},
    )
    assert comment_res.status_code == 201

    res = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/conversation-map")
    assert res.status_code == 200
    data = res.json()
    items = data["items"]
    assert [item["kind"] for item in items] == [
        "thread_transition",
        "message",
        "comment",
        "message",
        "thread_transition",
        "message",
    ]
    assert items[0]["thread_id"] == str(t1.id)
    assert items[0]["label"] == "plan/discuss"
    assert items[0]["target_bubble_id"] == f"transition-{t1.id}"
    assert items[1]["id"] == "u-1"
    assert items[2]["label"] == "Important note"
    assert items[2]["target_bubble_id"] == "u-1"
    assert items[3]["role"] == "assistant"
    assert items[3]["label"] == "Visible assistant response"
    assert items[4]["thread_id"] == str(t2.id)
    assert items[4]["label"] == "plan/discuss"
    assert items[4]["target_bubble_id"] == f"transition-{t2.id}"
    assert items[5]["id"] == "u-2"

    focus_res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/messages?focus_only=true"
    )
    assert focus_res.status_code == 200
    focus_ids = [m["id"] for m in focus_res.json()["messages"]]
    assert f"transition-{t1.id}" in focus_ids
    assert f"transition-{t2.id}" in focus_ids
