"""Unit tests for domain entities, slug validation, and thread invariants."""

from uuid import uuid4

import pytest

from seamus.config.models import AgentConfig, InferenceConfig
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Attempt,
    AttemptProvenance,
    AttemptStatus,
    AttemptTrigger,
    Session,
    SessionStatus,
    Thread,
    deterministic_legacy_attempt_id,
    validate_slug,
)


def test_validate_slug_valid() -> None:
    assert validate_slug(None) is None
    assert validate_slug("foo") == "foo"
    assert validate_slug("foo-bar") == "foo-bar"
    assert validate_slug("agent-1-test") == "agent-1-test"


def test_validate_slug_invalid() -> None:
    for invalid in ["Foo", "foo_bar", "-foo", "foo-", "foo--bar", "foo bar", ""]:
        if invalid == "":
            assert validate_slug(invalid) is None
        else:
            with pytest.raises(ValueError, match="Invalid slug name"):
                validate_slug(invalid)


def test_thread_lifecycle() -> None:
    thread = Thread(name="main-thread")
    assert thread.name == "main-thread"
    assert thread.is_open is True
    assert thread.status == AgentStatus.AWAITING_USER
    assert len(thread.events) == 0

    initial_touched = thread.last_touched_at
    thread.append_event({"type": "test_event"})
    assert len(thread.events) == 1
    assert thread.last_touched_at >= initial_touched


def test_session_single_open_thread_invariant() -> None:
    complete_config = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="test-model",
    )
    agent = Agent(config=complete_config, name="test-agent")
    session = agent.create_session(name="session-1")

    # Session begins with exactly one open thread
    assert len(session.threads) == 1
    t1 = session.get_open_thread()
    assert t1.is_open is True
    assert t1.is_empty is True
    assert session.config.mode == "plan"
    assert t1.mode == "plan"
    assert t1.phase == "discuss"

    # When open thread is empty, creating a thread reuses it
    t_reused = session.create_thread(name="second-thread")
    assert t_reused.id == t1.id
    assert t_reused.name == "second-thread"
    assert len(session.threads) == 1

    # Once the thread is non-empty, creating another thread closes the first (INV-005)
    t_reused.append_event({"type": "MESSAGE", "content": "hi"})
    assert t_reused.is_empty is False
    t2 = session.create_thread(name="third-thread")
    assert len(session.threads) == 2
    assert t1.is_open is False
    assert t2.is_open is True
    assert session.get_open_thread().id == t2.id


def test_agent_session_mode_propagation() -> None:
    # 1. Agent configured with mode='chat' propagates to session and initial thread
    chat_agent = Agent(
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            model_name="test-model",
            mode="chat",
        ),
        name="chat-agent",
    )
    chat_session = chat_agent.create_session(name="chat-session")
    assert chat_session.config.mode == "chat"
    open_thread = chat_session.get_open_thread()
    assert open_thread.mode == "chat"
    assert open_thread.phase is None

    # 2. Session created with explicit mode override in session config
    plan_override_session = chat_agent.create_session(
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            model_name="test-model",
            mode="plan",
        ),
        name="plan-session",
    )
    assert plan_override_session.config.mode == "plan"
    plan_thread = plan_override_session.get_open_thread()
    assert plan_thread.mode == "plan"
    assert plan_thread.phase == "discuss"


def test_attempt_model_compat_seam_and_status_derivation() -> None:
    cfg1 = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="model-a",
        mode="chat",
    )
    cfg2 = cfg1.model_copy(update={"model_name": "model-b"})

    session_id = uuid4()
    legacy_attempt_id = deterministic_legacy_attempt_id(session_id)
    assert legacy_attempt_id != session_id
    assert deterministic_legacy_attempt_id(session_id) == legacy_attempt_id

    # Legacy Session(config=..., threads=...) auto-synthesizes Attempt #1
    legacy_thread = Thread(name="legacy-thread", mode="chat", phase=None)
    session = Session(
        id=session_id,
        agent_id=uuid4(),
        config=cfg1,
        active_plan_id="plan-1",
        secret_versions={"/k": 3},
        threads={legacy_thread.id: legacy_thread},
        use_legacy_attempt_id=True,
    )
    assert session.head_attempt_id == legacy_attempt_id
    assert session.head_attempt.index == 1
    assert session.head_attempt.trigger == AttemptTrigger.INITIAL
    assert session.config.model_name == "model-a"
    assert session.active_plan_id == "plan-1"
    assert session.secret_versions == {"/k": 3}
    assert legacy_thread.id in session.threads

    # mark_retrying keeps derived SessionStatus ACTIVE so UI never flashes FAILED
    session.mark_retrying(reason="TimeoutError")
    assert session.head_attempt.status == AttemptStatus.RETRYING
    assert session.head_attempt.failure_reason == "TimeoutError"
    assert session.status == SessionStatus.ACTIVE
    assert session.sync_status() == SessionStatus.ACTIVE

    # Attaching a second attempt as a parent-linked DAG node isolates head threads
    a1 = session.head_attempt
    a1.status = AttemptStatus.FAILED
    legacy_thread.is_open = False
    legacy_thread.exchange_count = 4

    t2 = Thread(name="retry-thread", mode="chat", phase=None, exchange_count=1)
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        status=AttemptStatus.ACTIVE,
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Autocontinue retry",
        config=cfg2,
        provenance=AttemptProvenance(
            parent_attempt_id=a1.id,
            parent_thread_id=legacy_thread.id,
            parent_target_id="msg-1",
            parent_slice_index=3,
            position="after",
            item_type="user_message",
            commit_sha="deadbeef",
        ),
        threads={t2.id: t2},
    )
    session.attempts[a2.id] = a2
    session.head_attempt_id = a2.id
    assert session.sync_status() == SessionStatus.ACTIVE
    assert session.config.model_name == "model-b"
    assert list(session.threads.keys()) == [t2.id]
    assert set(session.all_threads().keys()) == {legacy_thread.id, t2.id}
    # total_exchange_count does not double-count prior attempt slices
    assert session.total_exchange_count == 1

    # Failing head attempt makes SessionStatus FAILED
    session.fail(reason="Quota exceeded")
    assert session.sync_status() == SessionStatus.FAILED
    assert session.status.value == "FAILED"
    assert session.head_attempt.status.value == "FAILED"
    assert session.head_attempt.failure_reason == "Quota exceeded"
    assert t2.is_open is False

    # Killing marks session KILLED and closes all attempts
    session2 = Session(agent_id=uuid4(), config=cfg1)
    session2.create_thread(mode="chat")
    session2.kill()
    assert session2.status == SessionStatus.KILLED
    assert session2.head_attempt.status == AttemptStatus.ABANDONED
    assert all(not t.is_open for t in session2.all_threads().values())
