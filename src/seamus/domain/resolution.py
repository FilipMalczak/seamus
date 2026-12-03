"""Identifier resolution utilities for mapping UUIDs and slugs to entities."""

from uuid import UUID

from seamus.domain.entities import Agent, Attempt, Session, Thread


class EntityNotFoundError(KeyError):
    """Raised when an agent, session, or thread identifier cannot be resolved."""


def parse_uuid(identifier: str) -> UUID | None:
    """Attempt to parse a string as a UUID. Return None if invalid."""
    try:
        return UUID(identifier)
    except (ValueError, TypeError, AttributeError):
        return None


def resolve_session(agent: Agent, identifier: str) -> Session:
    """Resolve a session within an agent by UUID or slug name."""
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None and as_uuid in agent.sessions:
        return agent.sessions[as_uuid]

    for session in agent.sessions.values():
        if session.name == identifier:
            return session

    msg = f"Session '{identifier}' not found in agent '{agent.id}'."
    raise EntityNotFoundError(msg)


def resolve_attempt(session: Session, identifier: str) -> Attempt:
    """Resolve an attempt within a session by UUID or 1-based ordinal index."""
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None and as_uuid in session.attempts:
        return session.attempts[as_uuid]

    if identifier.isdigit():
        idx = int(identifier)
        for attempt in session.attempts.values():
            if attempt.index == idx:
                return attempt

    msg = f"Attempt '{identifier}' not found in session '{session.id}'."
    raise EntityNotFoundError(msg)


def resolve_thread(session: Session, identifier: str) -> Thread:
    """Resolve a thread within a session (across all attempts) by UUID or slug name."""
    all_threads = session.all_threads()
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None and as_uuid in all_threads:
        return all_threads[as_uuid]

    for thread in all_threads.values():
        if thread.name == identifier:
            return thread

    msg = f"Thread '{identifier}' not found in session '{session.id}'."
    raise EntityNotFoundError(msg)
