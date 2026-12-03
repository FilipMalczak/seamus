"""Unit tests for identifier resolution (UUID and slug)."""

from uuid import uuid4

import pytest

from seamus.config.models import AgentConfig, InferenceConfig
from seamus.domain.entities import Agent, Attempt, AttemptTrigger, Thread
from seamus.domain.resolution import (
    EntityNotFoundError,
    parse_uuid,
    resolve_attempt,
    resolve_session,
    resolve_thread,
)


def test_parse_uuid() -> None:
    valid = uuid4()
    assert parse_uuid(str(valid)) == valid
    assert parse_uuid("not-a-uuid") is None
    assert parse_uuid("") is None


def test_resolve_session_and_thread() -> None:
    config = AgentConfig(
        inference=InferenceConfig(credential="key"),
        model_name="model",
    )
    agent = Agent(config=config, name="agent-one")
    session = agent.create_session(name="session-slug")
    thread = session.create_thread(name="thread-slug")

    # Resolve session by UUID
    assert resolve_session(agent, str(session.id)).id == session.id
    # Resolve session by slug
    assert resolve_session(agent, "session-slug").id == session.id

    # Resolve thread by UUID
    assert resolve_thread(session, str(thread.id)).id == thread.id
    # Resolve thread by slug
    assert resolve_thread(session, "thread-slug").id == thread.id

    # Unknown resolution raises EntityNotFoundError
    with pytest.raises(EntityNotFoundError):
        resolve_session(agent, "unknown-session")

    with pytest.raises(EntityNotFoundError):
        resolve_thread(session, "unknown-thread")


def test_resolve_attempt_and_historical_thread() -> None:
    config = AgentConfig(
        inference=InferenceConfig(credential="key"),
        model_name="model",
    )
    agent = Agent(config=config, name="agent-two")
    session = agent.create_session(name="multi-attempt")
    hist_thread = session.get_open_thread()
    hist_thread.name = "hist-thread"
    hist_thread.is_open = False
    a1 = session.head_attempt

    t2 = Thread(name="head-thread", mode="plan", phase="discuss")
    a2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=a1.id,
        trigger=AttemptTrigger.RETRY,
        config=config,
        threads={t2.id: t2},
    )
    session.attempts[a2.id] = a2
    session.head_attempt_id = a2.id

    assert resolve_attempt(session, str(a1.id)).id == a1.id
    assert resolve_attempt(session, "1").id == a1.id
    assert resolve_attempt(session, "2").id == a2.id
    with pytest.raises(EntityNotFoundError):
        resolve_attempt(session, "99")

    # Historical thread from attempt 1 remains resolvable via session.all_threads()
    assert resolve_thread(session, str(hist_thread.id)).id == hist_thread.id
    assert resolve_thread(session, "hist-thread").id == hist_thread.id
    assert resolve_thread(session, "head-thread").id == t2.id
