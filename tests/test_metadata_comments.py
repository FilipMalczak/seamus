"""Tests for user-only entity metadata and inline thread comments."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.domain.entities import EntityMetadata, ThreadComment
from seamus.harness.messages import (
    aggregate_events_to_chat_messages,
    build_thread_chat_messages,
    splice_comments_into_events,
)
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app

BASE = "/api/v-alpha"


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    template = AgentConfig(
        inference=InferenceConfig(
            format=InferenceFormat.OPENAI,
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


@pytest.fixture
def seeded() -> tuple[Any, Any, Any]:
    store = get_harness_store()
    cfg = AgentConfig(
        inference=InferenceConfig(
            format=InferenceFormat.OPENAI,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=cfg, name="meta-agent")
    session = store.create_session(str(agent.id), name="meta-session")
    thread = session.get_open_thread()
    for idx in range(4):
        thread.append_event({"type": "USER_MESSAGE", "id": f"m{idx}", "content": f"msg {idx}"})
    return agent, session, thread


def test_metadata_validation_normalizes_labels_and_properties() -> None:
    metadata = EntityMetadata.model_validate(
        {
            "notes": "  hello  ",
            "labels": ["infra", "infra", " needs-review "],
            "properties": {"flag": True, "count": 3, "ratio": 1.5, "nil": None, "name": "x"},
        }
    )
    assert metadata.notes == "  hello  "
    assert metadata.labels == ["infra", "needs-review"]
    assert metadata.properties == {"flag": True, "count": 3, "ratio": 1.5, "nil": None, "name": "x"}
    assert metadata.is_empty is False


def test_metadata_rejects_invalid_labels_and_collection_properties() -> None:
    with pytest.raises(ValueError):
        EntityMetadata.model_validate({"labels": [{"bad": "type"}]})
    with pytest.raises(ValueError):
        EntityMetadata.model_validate({"properties": {"nested": {"a": 1}}})
    with pytest.raises(ValueError):
        EntityMetadata.model_validate({"properties": {"list": [1, 2]}})


def test_comment_sort_key_ordering() -> None:
    from seamus.domain.entities import comment_sort_key

    first = ThreadComment(thread_id=_thread_id(), text="b", anchor_seq=1, sort_order=1024)
    second = ThreadComment(thread_id=first.thread_id, text="a", anchor_seq=1, sort_order=2048)
    third = ThreadComment(thread_id=first.thread_id, text="c", anchor_seq=0)
    assert sorted([second, first, third], key=comment_sort_key) == [third, first, second]


def _thread_id() -> UUID:
    return uuid4()


def test_splice_comments_inserts_before_events_and_after_last() -> None:
    events = [{"type": "USER_MESSAGE", "id": f"e{i}", "content": f"e{i}"} for i in range(3)]
    thread_id = _thread_id()
    comments = [
        ThreadComment(thread_id=thread_id, text="after", anchor_seq=3),
        ThreadComment(thread_id=thread_id, text="start", anchor_seq=0, sort_order=512),
        ThreadComment(thread_id=thread_id, text="end", anchor_seq=1, sort_order=1024),
        ThreadComment(thread_id=thread_id, text="mid", anchor_seq=1, sort_order=2048),
    ]
    spliced = splice_comments_into_events(events, comments)
    texts = [item.get("comment", {}).get("text") or item.get("content") for item in spliced]
    assert texts == ["start", "e0", "end", "mid", "e1", "e2", "after"]
    # Original events are untouched.
    assert len(events) == 3


def test_splice_clamps_out_of_range_anchor() -> None:
    events = [{"type": "USER_MESSAGE", "id": "e0", "content": "e0"}]
    thread_id = _thread_id()
    spliced = splice_comments_into_events(
        events, [ThreadComment(thread_id=thread_id, text="tail", anchor_seq=99)]
    )
    assert spliced[-1]["comment"]["text"] == "tail"


async def test_comment_aggregation_produces_system_message_and_keeps_events_clean(
    seeded: tuple[Any, Any, Any],
) -> None:
    agent, session, thread = seeded
    store = get_harness_store()
    event_count_before = len(thread.events)

    comment = await store.create_thread_comment(session, thread, text="note", anchor_seq=2)
    assert len(thread.events) == event_count_before, "comments must never enter thread.events"

    messages = build_thread_chat_messages(thread, list(thread.events), comments=[comment])
    comment_messages = [m for m in messages if m.comment]
    assert len(comment_messages) == 1
    assert comment_messages[0].role == "system"
    assert comment_messages[0].id == f"comment-{comment.id}"
    # Anchored after two resolved user events.
    index = next(i for i, m in enumerate(messages) if m.comment)
    assert index == 2


def test_comment_aggregation_ignores_unknown_comment_events() -> None:
    messages = aggregate_events_to_chat_messages(
        [{"type": "COMMENT", "timestamp": None, "comment": "not-a-mapping"}]
    )
    assert messages == []


def test_metadata_patch_agent_session_thread(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded

    res = client.patch(
        f"{BASE}/agent/{agent.id}/metadata",
        json={"notes": "agent note", "labels": ["core"], "properties": {"tier": 1}},
    )
    assert res.status_code == 200, res.text
    assert res.json()["metadata"]["notes"] == "agent note"
    assert res.json()["metadata"]["labels"] == ["core"]
    assert res.json()["metadata"]["properties"] == {"tier": 1}

    res = client.patch(
        f"{BASE}/agent/{agent.id}/session/{session.id}/metadata",
        json={"labels": ["session-label"]},
    )
    assert res.status_code == 200, res.text
    payload = res.json()["metadata"]
    assert payload["labels"] == ["session-label"]
    # Unspecified fields keep their previous value.
    assert payload["notes"] == ""

    res = client.patch(
        f"{BASE}/agent/{agent.id}/session/{session.id}/thread/{thread.id}/metadata",
        json={"properties": {"k": "v"}},
    )
    assert res.status_code == 200, res.text
    assert res.json()["metadata"]["properties"] == {"k": "v"}
    assert res.json()["metadata"]["labels"] == []


def test_metadata_patch_rejects_invalid_labels(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, _, _ = seeded
    res = client.patch(f"{BASE}/agent/{agent.id}/metadata", json={"labels": ["Not A Slug"]})
    assert res.status_code in (400, 422)


def test_metadata_is_exposed_in_tree_and_missing_entity_404(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded
    client.patch(f"{BASE}/agent/{agent.id}/metadata", json={"notes": "tree note"})
    tree = client.get(f"{BASE}/tree")
    assert tree.status_code == 200
    node = next(item for item in tree.json() if item["id"] == str(agent.id))
    assert node["metadata"]["notes"] == "tree note"
    assert node["sessions"][0]["metadata"]["notes"] == ""
    assert node["sessions"][0]["threads"][0]["metadata"]["notes"] == ""

    missing = client.patch(f"{BASE}/agent/does-not-exist/metadata", json={"notes": "x"})
    assert missing.status_code == 404


def test_thread_comment_crud(client: TestClient, seeded: tuple[Any, Any, Any]) -> None:
    agent, session, thread = seeded
    base = f"{BASE}/agent/{agent.id}/session/{session.id}/thread/{thread.id}"

    created = client.post(base + "/comments", json={"text": "first", "anchor_seq": 1})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["text"] == "first"
    assert body["anchor_seq"] == 1
    comment_id = body["id"]

    listed = client.get(base + "/comments")
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()] == [comment_id]

    patched = client.patch(base + f"/comments/{comment_id}", json={"text": "edited"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["text"] == "edited"

    messages = client.get(base + "/messages").json()["messages"]
    comment_messages = [m for m in messages if m.get("comment")]
    assert len(comment_messages) == 1
    assert comment_messages[0]["text"] == "edited"

    deleted = client.delete(base + f"/comments/{comment_id}")
    assert deleted.status_code == 204
    assert client.get(base + "/comments").json() == []


def test_thread_comment_anchor_by_bubble_id(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded
    base = f"{BASE}/agent/{agent.id}/session/{session.id}/thread/{thread.id}"

    created = client.post(base + "/comments", json={"text": "after m1", "after_bubble_id": "m1"})
    assert created.status_code == 201, created.text
    assert created.json()["anchor_seq"] == 2

    invalid = client.post(base + "/comments", json={"text": "x", "after_bubble_id": "missing"})
    assert invalid.status_code == 400

    empty = client.post(base + "/comments", json={"text": "   "})
    assert empty.status_code == 422


def test_thread_comment_missing_thread_404(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, _ = seeded
    res = client.get(f"{BASE}/agent/{agent.id}/session/{session.id}/thread/missing-thread/comments")
    assert res.status_code == 404


def test_session_level_comment_create_and_resolution(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded
    base = f"{BASE}/agent/{agent.id}/session/{session.id}"

    created = client.post(
        base + "/comments",
        json={"text": "merged view", "thread_id": str(thread.id), "anchor_seq": 0},
    )
    assert created.status_code == 201, created.text
    assert created.json()["thread_id"] == str(thread.id)

    listed = client.get(base + "/comments")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    comment_id = created.json()["id"]
    patched = client.patch(base + f"/comments/{comment_id}", json={"text": "updated"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["text"] == "updated"

    deleted = client.delete(base + f"/comments/{comment_id}")
    assert deleted.status_code == 204

    missing = client.patch(base + "/comments/does-not-exist", json={"text": "x"})
    assert missing.status_code in (404, 422)


async def test_comments_are_absent_from_branchable_bubbles(
    seeded: tuple[Any, Any, Any],
) -> None:
    from seamus.harness.messages import extract_branchable_bubbles

    _, session, thread = seeded
    store = get_harness_store()
    await store.create_thread_comment(session, thread, text="branch-safe", anchor_seq=1)
    bubbles = extract_branchable_bubbles(list(thread.events))
    assert all("branch-safe" not in str(bubble) for bubble in bubbles)


def test_transcript_include_comments_toggle(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded
    base = f"{BASE}/agent/{agent.id}/session/{session.id}"
    client.post(
        base + f"/thread/{thread.id}/comments",
        json={"text": "transcript comment", "anchor_seq": 0},
    )

    with_comments = client.get(base + "/transcript?preset=showcase")
    assert with_comments.status_code == 200
    assert "transcript comment" in with_comments.text

    without_comments = client.get(base + "/transcript?include_comments=false")
    assert without_comments.status_code == 200
    assert "transcript comment" not in without_comments.text

    minimal = client.get(base + "/transcript?preset=minimal")
    assert minimal.status_code == 200
    assert "transcript comment" not in minimal.text


def test_comment_relative_to_existing_comment_inherits_anchor(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, thread = seeded
    base = f"{BASE}/agent/{agent.id}/session/{session.id}"

    first = client.post(
        base + f"/thread/{thread.id}/comments",
        json={"text": "first at 2", "anchor_seq": 2},
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]

    # Adding after_comment_id without anchor_seq must inherit anchor_seq=2.
    second = client.post(
        base + f"/thread/{thread.id}/comments",
        json={"text": "second after first", "after_comment_id": first_id},
    )
    assert second.status_code == 201, second.text
    assert second.json()["anchor_seq"] == 2
    assert second.json()["sort_order"] > first.json()["sort_order"]

    # Same via session-merged endpoint without thread_id or anchor_seq.
    third = client.post(
        base + "/comments",
        json={"text": "between via session", "after_comment_id": first_id},
    )
    assert third.status_code == 201, third.text
    assert third.json()["thread_id"] == str(thread.id)
    assert third.json()["anchor_seq"] == 2
    assert first.json()["sort_order"] < third.json()["sort_order"] < second.json()["sort_order"]


def test_session_comment_resolves_earlier_thread_without_thread_id(
    client: TestClient, seeded: tuple[Any, Any, Any]
) -> None:
    agent, session, first_thread = seeded
    store = get_harness_store()
    second_thread = store.create_thread(str(agent.id), str(session.id))
    second_thread.append_event({"type": "USER_MESSAGE", "id": "later-m0", "content": "later"})

    base = f"{BASE}/agent/{agent.id}/session/{session.id}"
    created = client.post(
        base + "/comments",
        json={"text": "on earlier thread", "after_bubble_id": "m1"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["thread_id"] == str(first_thread.id)
    assert created.json()["anchor_seq"] == 2
