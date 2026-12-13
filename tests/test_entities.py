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


def _resolution_config(model: str = "model-a") -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name=model,
        mode="chat",
    )


def _make_attempt_chain(session: Session, attempts: list[tuple[Attempt, Attempt | None]]) -> None:
    for att, _parent in attempts:
        session.attempts[att.id] = att
    session.head_attempt_id = attempts[-1][0].id


def test_resolve_attempt_threads_multi_phase_and_rewind() -> None:
    cfg = _resolution_config()
    session = Session(agent_id=uuid4(), config=cfg)

    t1 = Thread(name="discuss", mode="chat", phase=None, exchange_count=2)
    t2 = Thread(name="make", mode="plan", phase="make", exchange_count=3)
    t3 = Thread(name="execute", mode="plan", phase="execute", exchange_count=4)
    a1 = Attempt(
        session_id=session.id,
        index=1,
        config=cfg,
        threads={t1.id: t1, t2.id: t2, t3.id: t3},
    )

    # Attempt #2 forks inside the plan/execute thread t3 (cutoff K)
    t4 = Thread(
        name="execute-retry",
        mode="plan",
        phase="execute",
        exchange_count=1,
        parent_thread_id=t3.id,
        parent_event_cutoff=2,
    )
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a1.id,
            parent_thread_id=t3.id,
            parent_target_id="u-1",
            parent_slice_index=2,
            position="after",
        ),
        threads={t4.id: t4},
    )

    # Attempt #3 forks attempt #2's thread at M <= K (depth-1 path compression:
    # t5's parent points at grandparent t3, not t4)
    t5 = Thread(
        name="execute-retry-2",
        mode="plan",
        phase="execute",
        parent_thread_id=t3.id,
        parent_event_cutoff=1,
    )
    a3 = Attempt(
        session_id=session.id,
        index=3,
        parent_attempt_id=a2.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a2.id,
            parent_thread_id=t4.id,
            parent_target_id="u-2",
            parent_slice_index=1,
            position="after",
        ),
        threads={t5.id: t5},
    )

    # Attempt #4 rewinds all the way back into the plan/make thread t2
    t6 = Thread(
        name="make-retry",
        mode="plan",
        phase="make",
        parent_thread_id=t2.id,
        parent_event_cutoff=1,
    )
    a4 = Attempt(
        session_id=session.id,
        index=4,
        parent_attempt_id=a3.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a3.id,
            parent_thread_id=t2.id,
            parent_target_id="u-3",
            parent_slice_index=1,
            position="after",
        ),
        threads={t6.id: t6},
    )

    _make_attempt_chain(session, [(a1, None), (a2, a1), (a3, a2), (a4, a3)])

    assert [t.id for t in session.resolve_attempt_threads(a1)] == [t1.id, t2.id, t3.id]
    assert [t.id for t in session.resolve_attempt_threads(a2)] == [t1.id, t2.id, t4.id]
    assert [t.id for t in session.resolve_attempt_threads(a3)] == [t1.id, t2.id, t5.id]
    assert [t.id for t in session.resolve_attempt_threads(a4)] == [t1.id, t6.id]
    assert [t.id for t in session.resolve_attempt_threads()] == [t1.id, t6.id]

    # Resolved-view timeline sum, no inherited-prefix double counting:
    # view(a4) = [t1(2), t6(0)] -> 2; view(a3) = [t1(2), t2(3), t5(0)] -> 5
    session.head_attempt_id = a4.id
    assert session.total_exchange_count == 2
    session.head_attempt_id = a3.id
    assert session.total_exchange_count == 5
    session.head_attempt_id = a2.id
    assert session.total_exchange_count == 6


def test_resolve_attempt_threads_pre_0088_provenance_fallback() -> None:
    cfg = _resolution_config()
    session = Session(agent_id=uuid4(), config=cfg)

    t1 = Thread(name="first", mode="chat", phase=None, exchange_count=2)
    a1 = Attempt(session_id=session.id, index=1, config=cfg, threads={t1.id: t1})

    # Pre-0088 fork: copied events materialized, no parent_thread_id lineage on the thread
    t2 = Thread(name="retry", mode="chat", phase=None, exchange_count=1)
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a1.id,
            parent_thread_id=t1.id,
            parent_target_id="u-1",
            parent_slice_index=1,
            position="after",
        ),
        threads={t2.id: t2},
    )
    _make_attempt_chain(session, [(a1, None), (a2, a1)])

    view = session.resolve_attempt_threads(a2)
    assert [t.id for t in view] == [t2.id]
    # Provenance-aware root remaps the fork head to its ancestor phase
    assert session.resolve_thread_root_id(t2.id) == t1.id
    assert session.thread_attempt_counts() == {t1.id: 2}
    assert session.total_exchange_count == 1


def test_resolve_attempt_threads_unresolvable_falls_back_to_parent_timeline() -> None:
    cfg = _resolution_config()
    session = Session(agent_id=uuid4(), config=cfg)

    t1 = Thread(name="first", mode="chat", phase=None, exchange_count=2)
    a1 = Attempt(session_id=session.id, index=1, config=cfg, threads={t1.id: t1})

    # Post-0088-style fork without provenance and without a resolvable parent link:
    # the ancestor timeline is kept intact and the fork thread is appended at the end.
    t2 = Thread(name="retry", mode="chat", phase=None)
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        threads={t2.id: t2},
    )
    _make_attempt_chain(session, [(a1, None), (a2, a1)])

    assert [t.id for t in session.resolve_attempt_threads(a2)] == [t1.id, t2.id]
    assert session.total_exchange_count == 2


def test_thread_attempt_counts_multi_phase_and_retries() -> None:
    cfg = _resolution_config()
    session = Session(agent_id=uuid4(), config=cfg)

    t1 = Thread(name="discuss", mode="chat", phase=None)
    t2 = Thread(name="make", mode="plan", phase="make")
    t3 = Thread(name="execute", mode="plan", phase="execute")
    a1 = Attempt(
        session_id=session.id,
        index=1,
        config=cfg,
        threads={t1.id: t1, t2.id: t2, t3.id: t3},
    )

    t4 = Thread(
        name="execute-retry",
        mode="plan",
        phase="execute",
        parent_thread_id=t3.id,
        parent_event_cutoff=2,
    )
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a1.id,
            parent_thread_id=t3.id,
            parent_target_id="u-1",
            parent_slice_index=2,
            position="after",
        ),
        threads={t4.id: t4},
    )

    # Second retry inside plan/execute: another attempt mapping to root t3
    t5 = Thread(
        name="execute-retry-2",
        mode="plan",
        phase="execute",
        parent_thread_id=t3.id,
        parent_event_cutoff=1,
    )
    a3 = Attempt(
        session_id=session.id,
        index=3,
        parent_attempt_id=a2.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a2.id,
            parent_thread_id=t4.id,
            parent_target_id="u-2",
            parent_slice_index=1,
            position="after",
        ),
        threads={t5.id: t5},
    )
    _make_attempt_chain(session, [(a1, None), (a2, a1), (a3, a2)])

    counts = session.thread_attempt_counts()
    assert counts == {t1.id: 1, t2.id: 1, t3.id: 3}

    # Rewinding to plan/make hides plan/execute but keeps its count stable
    t6 = Thread(
        name="make-retry",
        mode="plan",
        phase="make",
        parent_thread_id=t2.id,
        parent_event_cutoff=1,
    )
    a4 = Attempt(
        session_id=session.id,
        index=4,
        parent_attempt_id=a3.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a3.id,
            parent_thread_id=t2.id,
            parent_target_id="u-3",
            parent_slice_index=1,
            position="after",
        ),
        threads={t6.id: t6},
    )
    session.attempts[a4.id] = a4
    session.head_attempt_id = a4.id

    counts = session.thread_attempt_counts()
    assert counts == {t1.id: 1, t2.id: 2, t3.id: 3}


def test_resolve_thread_root_id_plain_and_fallback() -> None:
    cfg = _resolution_config()
    session = Session(agent_id=uuid4(), config=cfg)

    t1 = Thread(name="root", mode="chat", phase=None)
    t2 = Thread(
        name="child", mode="chat", phase=None, parent_thread_id=t1.id, parent_event_cutoff=1
    )
    a1 = Attempt(session_id=session.id, index=1, config=cfg, threads={t1.id: t1, t2.id: t2})

    t3 = Thread(name="retry", mode="chat", phase=None)
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        provenance=AttemptProvenance(
            parent_attempt_id=a1.id,
            parent_thread_id=t2.id,
            parent_target_id="u-1",
            parent_slice_index=1,
            position="after",
        ),
        threads={t3.id: t3},
    )
    _make_attempt_chain(session, [(a1, None), (a2, a1)])

    # Plain walk resolves through parent links
    assert session.resolve_thread_root_id(t2.id) == t1.id
    # Chained remap: pre-0088 fork head t3 remaps via provenance to t2, which walks up to t1
    assert session.resolve_thread_root_id(t3.id) == t1.id
    # Unknown IDs resolve to themselves
    unknown = uuid4()
    assert session.resolve_thread_root_id(unknown) == unknown


def test_session_positions_append_and_order() -> None:
    """New sessions append; ``ordered_sessions`` honors injected positions deterministically."""
    agent = Agent(
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            model_name="test-model",
            mode="plan",
        ),
        name="ordering-agent",
    )
    first = agent.create_session(name="first")
    second = agent.create_session(name="second")
    third = agent.create_session(name="third")

    assert [first.position, second.position, third.position] == [0, 1, 2]
    assert agent.next_session_position() == 3
    assert agent.ordered_sessions() == [first, second, third]

    # Manual reordering is authoritative over creation order.
    third.position = 0
    second.position = 1
    first.position = 2
    assert agent.ordered_sessions() == [third, second, first]
    assert agent.next_session_position() == 3
