"""Read-only catalog and workspace cache for archived agents, sessions, and attempts.

Archived entities never enter :class:`HarnessStore`: they are rebuilt from SQL rows on
demand, are never handed to runners or the steerable registry, and never touched by the
cold-thread LRU. Archived workspace clones live three levels below the workspace root so
``sync_unpushed_local_commits`` (which only walks depth <= 2) can never push them.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from seamus.config.models import AgentConfig
from seamus.domain.entities import (
    Agent,
    Attempt,
    AttemptProvenance,
    AttemptStatus,
    AttemptTrigger,
    EntityMetadata,
    Session,
    SessionBranchProvenance,
    SessionStatus,
    Thread,
    ThreadComment,
    TodoItem,
    deterministic_legacy_attempt_id,
)
from seamus.domain.resolution import EntityNotFoundError, parse_uuid
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.workspace import (
    GitWorkspaceManager,
    get_workspace_manager,
    parse_stored_event,
)

logger = logging.getLogger(__name__)


class AmbiguousArchiveIdentifier(ValueError):
    """Raised when an archived slug matches more than one candidate entity."""


@dataclass(frozen=True)
class ArchiveIndex:
    """Frozen archived entity graph plus the flags needed for display decisions."""

    agents: list[Agent]
    archived_agent_ids: frozenset[UUID]
    archived_session_ids: frozenset[UUID]

    def is_agent_archived(self, agent: Agent) -> bool:
        return agent.id in self.archived_agent_ids

    def find_agent(self, agent_id: UUID) -> Agent | None:
        return next((a for a in self.agents if a.id == agent_id), None)


@dataclass(frozen=True)
class ArchiveDirs:
    """Host directories holding (best-effort) restored archived workspace files."""

    session_dir: Path
    data_dir: Path
    artifacts_dir: Path
    projects_dir: Path
    agent_dir: Path
    available: bool
    reason: str | None = None


_DISABLED_REASON = "Git persistence is disabled; archived workspace files are unavailable."
_CLONE_FAILED_REASON = "Archived workspace files could not be restored from Gitea."


def _agent_from_row(row: dict[str, Any]) -> Agent:
    return Agent(
        id=row["id"],
        custom_name=row["custom_name"],
        generated_name=row["generated_name"],
        config=AgentConfig.model_validate(row["config_json"]),
        created_at=row["created_at"],
        last_touched_at=row["updated_at"],
        metadata=EntityMetadata.model_validate(row.get("metadata_json") or {}),
    )


def _attempt_from_row(row: dict[str, Any], *, session_id: UUID) -> Attempt:
    provenance = (
        AttemptProvenance.model_validate(row["provenance_json"])
        if row.get("provenance_json")
        else None
    )
    return Attempt(
        id=row["id"],
        session_id=session_id,
        index=int(row["index"]),
        parent_attempt_id=row.get("parent_attempt_id"),
        created_at=row["created_at"],
        last_touched_at=row["touched_at"],
        status=AttemptStatus(row["status"]),
        trigger=AttemptTrigger(row["trigger"]),
        trigger_reason=row.get("trigger_reason"),
        failure_reason=row.get("failure_reason"),
        config=AgentConfig.model_validate(row["config_json"]),
        active_plan_id=row.get("active_plan_id"),
        secret_versions=dict(row.get("secret_versions_json") or {}),
        provenance=provenance,
        tip_commit=row.get("tip_commit"),
    )


def _legacy_attempt(session_row: dict[str, Any], *, session_id: UUID) -> Attempt:
    status = SessionStatus(session_row["status"])
    if status == SessionStatus.KILLED:
        legacy_status = AttemptStatus.ABANDONED
    elif status == SessionStatus.FAILED:
        legacy_status = AttemptStatus.FAILED
    else:
        legacy_status = AttemptStatus.ACTIVE
    return Attempt(
        id=deterministic_legacy_attempt_id(session_id),
        session_id=session_id,
        index=1,
        parent_attempt_id=None,
        created_at=session_row["created_at"],
        last_touched_at=session_row["touched_at"],
        status=legacy_status,
        trigger=AttemptTrigger.INITIAL,
        config=AgentConfig.model_validate(session_row["config_json"]),
        active_plan_id=session_row.get("active_plan_id"),
    )


def _thread_from_row(row: dict[str, Any]) -> Thread:
    return Thread(
        id=row["id"],
        custom_name=row["custom_name"],
        daemon_name=row["daemon_name"],
        mode=row["mode"],
        phase=row["phase"],
        status=row["status"],
        is_open=bool(row["is_open"]),
        exchange_count=int(row.get("exchange_count") or 0),
        active_skills=list(row.get("active_skills_json") or []),
        todos=[TodoItem.model_validate(td) for td in (row.get("todos_json") or [])],
        events=[],
        parent_thread_id=row.get("parent_thread_id"),
        parent_event_cutoff=row.get("parent_event_cutoff"),
        base_commit_sha=row.get("base_commit_sha"),
        persisted_event_count=int(row.get("event_count") or 0),
        events_loaded=False,
        comments_loaded=False,
        pending_wait=row.get("pending_wait_json"),
        metadata=EntityMetadata.model_validate(row.get("metadata_json") or {}),
        created_at=row["created_at"],
        last_touched_at=row["touched_at"],
    )


def build_archive_graph(
    agents_rows: list[dict[str, Any]],
    sessions_rows: list[dict[str, Any]],
    threads_rows: list[dict[str, Any]],
    attempts_rows: list[dict[str, Any]],
) -> ArchiveIndex:
    """Rebuild frozen ``Agent`` graphs for archived sessions from SQL rows."""
    threads_by_session: dict[UUID, list[dict[str, Any]]] = {}
    for row in sorted(threads_rows, key=lambda r: r["created_at"]):
        threads_by_session.setdefault(row["session_id"], []).append(row)

    attempts_by_session: dict[UUID, list[dict[str, Any]]] = {}
    for row in sorted(attempts_rows, key=lambda r: (r["index"], r["created_at"])):
        attempts_by_session.setdefault(row["session_id"], []).append(row)

    sessions_by_agent: dict[UUID, list[dict[str, Any]]] = {}
    for row in sessions_rows:
        sessions_by_agent.setdefault(row["agent_id"], []).append(row)

    agents: list[Agent] = []
    for agent_row in agents_rows:
        agent = _agent_from_row(agent_row)
        for session_row in sessions_by_agent.get(agent.id, []):
            session_id: UUID = session_row["id"]
            raw_attempts = attempts_by_session.get(session_id, [])
            attempts: dict[UUID, Attempt] = {}
            if raw_attempts:
                for attempt_row in raw_attempts:
                    attempt = _attempt_from_row(attempt_row, session_id=session_id)
                    attempts[attempt.id] = attempt
            else:
                legacy = _legacy_attempt(session_row, session_id=session_id)
                attempts[legacy.id] = legacy

            head_attempt_id = session_row.get("head_attempt_id")
            if head_attempt_id not in attempts:
                head_attempt_id = max(attempts.values(), key=lambda a: (a.index, a.created_at)).id

            provenance = (
                SessionBranchProvenance.model_validate(session_row["provenance_json"])
                if session_row.get("provenance_json")
                else None
            )
            lineage = [
                SessionBranchProvenance.model_validate(p)
                for p in (session_row.get("lineage_json") or [])
            ]
            session = Session(
                id=session_id,
                agent_id=agent.id,
                custom_name=session_row["custom_name"],
                daemon_name=session_row["daemon_name"],
                status=SessionStatus(session_row["status"]),
                paused=bool(session_row.get("paused", False)),
                pinned=bool(session_row.get("pinned", False)),
                provenance=provenance,
                lineage=lineage,
                past_ids=[UUID(str(pid)) for pid in (session_row.get("past_ids_json") or [])],
                attempts=attempts,
                head_attempt_id=head_attempt_id,
                created_at=session_row["created_at"],
                last_touched_at=session_row["touched_at"],
                metadata=EntityMetadata.model_validate(session_row.get("metadata_json") or {}),
            )
            for thread_row in threads_by_session.get(session_id, []):
                attempt_id = thread_row.get("attempt_id")
                target = attempts.get(attempt_id) if attempt_id is not None else None
                if target is None:
                    target = session.head_attempt
                target.threads[thread_row["id"]] = _thread_from_row(thread_row)
            agent.sessions[session_id] = session
        agents.append(agent)

    return ArchiveIndex(
        agents=agents,
        archived_agent_ids=frozenset(row["id"] for row in agents_rows if row.get("archived")),
        archived_session_ids=frozenset(row["id"] for row in sessions_rows),
    )


async def load_archive_index(repo: SqlPersistenceRepository | None = None) -> ArchiveIndex:
    """Load the archived catalog from SQL and rebuild its frozen entity graph."""
    sql_repo = repo or SqlPersistenceRepository()
    agents_rows, sessions_rows, threads_rows = await sql_repo.load_archived_entities()
    attempts_rows = await sql_repo.load_attempts_for_sessions([row["id"] for row in sessions_rows])
    return build_archive_graph(agents_rows, sessions_rows, threads_rows, attempts_rows)


async def load_session(
    agent_id: UUID,
    session_id: UUID,
    *,
    repo: SqlPersistenceRepository | None = None,
) -> tuple[Agent, Session] | None:
    """Load one archived session and its owning agent, filtered from the SQL catalog."""
    index = await load_archive_index(repo)
    agent = index.find_agent(agent_id)
    session = agent.sessions.get(session_id) if agent is not None else None
    if agent is None or session is None:
        return None
    return agent, session


async def load_archived_session(
    agent_id: UUID,
    session_id: UUID,
    *,
    repo: SqlPersistenceRepository | None = None,
) -> tuple[Agent, Session, bool] | None:
    """Load a single archived session with its owning agent and archived flag."""
    index = await load_archive_index(repo)
    agent = index.find_agent(agent_id)
    session = agent.sessions.get(session_id) if agent is not None else None
    if agent is None or session is None:
        return None
    return agent, session, index.is_agent_archived(agent)


def _resolve_by_slug[NamedT: (Agent, Session, Thread)](
    candidates: list[NamedT],
    identifier: str,
    *,
    label: str,
) -> NamedT:
    matches = [c for c in candidates if c.name == identifier]
    if not matches:
        msg = f"{label} '{identifier}' not found among archived {label.lower()}s."
        raise EntityNotFoundError(msg)
    unique: dict[UUID, NamedT] = {m.id: m for m in matches}
    if len(unique) > 1:
        msg = (
            f"{label} slug '{identifier}' matches {len(unique)} archived {label.lower()}s; "
            "use the UUID instead."
        )
        raise AmbiguousArchiveIdentifier(msg)
    return next(iter(unique.values()))


def resolve_archived_agent(index: ArchiveIndex, identifier: str) -> Agent:
    """Resolve an archived-capable agent by UUID or unique archived slug."""
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None:
        agent = index.find_agent(as_uuid)
        if agent is None:
            msg = f"Agent '{identifier}' not found."
            raise EntityNotFoundError(msg)
        return agent
    return _resolve_by_slug(index.agents, identifier, label="Agent")


def resolve_archived_session(agent: Agent, identifier: str) -> Session:
    """Resolve an archived session within an agent by UUID or unique slug."""
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None and as_uuid in agent.sessions:
        return agent.sessions[as_uuid]
    return _resolve_by_slug(list(agent.sessions.values()), identifier, label="Session")


def resolve_archived_attempt(session: Session, identifier: str) -> Attempt:
    """Resolve an archived attempt by UUID or 1-based ordinal index."""
    as_uuid = parse_uuid(identifier)
    if as_uuid is not None and as_uuid in session.attempts:
        return session.attempts[as_uuid]
    if identifier.isdigit():
        idx = int(identifier)
        for attempt in session.ordered_attempts():
            if attempt.index == idx:
                return attempt
    msg = f"Attempt '{identifier}' not found in session '{session.id}'."
    raise EntityNotFoundError(msg)


def resolve_archived_thread(session: Session, identifier: str) -> Thread:
    """Resolve a thread across every attempt of an archived session."""
    as_uuid = parse_uuid(identifier)
    all_threads = session.all_threads()
    if as_uuid is not None and as_uuid in all_threads:
        return all_threads[as_uuid]
    return _resolve_by_slug(list(all_threads.values()), identifier, label="Thread")


def resolve_display_thread(session: Session, thread_identifier: str | None) -> Thread | None:
    """Return the inspected/displayed thread without ever fabricating one.

    ``Session.get_open_thread()`` creates a thread for ACTIVE sessions that have none, so
    archived sessions resolve explicitly: the head attempt's most recent thread, else the
    session's most recent thread, else ``None``.
    """
    if thread_identifier is not None:
        return resolve_archived_thread(session, thread_identifier)
    head_threads = sorted(session.head_attempt.threads.values(), key=lambda t: t.created_at)
    if head_threads:
        return head_threads[-1]
    all_threads = sorted(session.all_threads().values(), key=lambda t: t.created_at)
    return all_threads[-1] if all_threads else None


async def load_thread_events(
    session: Session,
    thread_id: UUID,
    *,
    repo: SqlPersistenceRepository | None = None,
) -> None:
    """Hydrate a thread and its parent chain from ``thread_events`` without store access."""
    all_threads = session.all_threads()
    sql_repo = repo or SqlPersistenceRepository()
    chain: list[Thread] = []
    visited: set[UUID] = set()
    current: UUID | None = thread_id
    while current is not None and current not in visited:
        visited.add(current)
        thread = all_threads.get(current)
        if thread is None:
            break
        chain.append(thread)
        current = thread.parent_thread_id

    for thread in reversed(chain):
        if not thread.events_loaded:
            rows = await sql_repo.get_thread_events(thread.id)
            thread.events = [parse_stored_event(row["payload_json"]) for row in rows]
            thread.persisted_event_count = max(thread.persisted_event_count, len(thread.events))
            thread.events_loaded = True
        if not thread.comments_loaded:
            comment_rows = await sql_repo.list_thread_comments(thread.id)
            thread.comments = [ThreadComment.model_validate(row) for row in comment_rows]
            thread.comments_loaded = True


async def load_all_session_events(
    session: Session,
    *,
    repo: SqlPersistenceRepository | None = None,
) -> None:
    """Hydrate every thread of an archived session (transcript export path)."""
    for thread in session.all_threads().values():
        await load_thread_events(session, thread.id, repo=repo)


def archive_org_name(agent: Agent, *, archived: bool) -> str:
    """Return the Gitea org owning the agent's repos, archived or live."""
    return f"archived-agent-{agent.id.hex}" if archived else f"agent-{agent.id.hex}"


@dataclass
class ArchiveWorkspaceCache:
    """Lazily materialize read-only clones of archived repositories."""

    _manager: Any | None = None
    _locks: dict[Path, asyncio.Lock] = field(default_factory=dict)
    _locks_guard: threading.Lock = field(default_factory=threading.Lock)

    @property
    def manager(self) -> GitWorkspaceManager:
        return self._manager or get_workspace_manager()

    def _root(self) -> Path:
        root: Path = self.manager.workspace_root / "_archive"
        return root

    def session_dir(self, agent: Agent, session: Session) -> Path:
        return self._root() / agent.id.hex / str(session.id)

    def agent_dir(self, agent: Agent) -> Path:
        return self._root() / agent.id.hex / "_agent"

    def _lock_for(self, path: Path) -> asyncio.Lock:
        with self._locks_guard:
            lock = self._locks.get(path)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[path] = lock
            return lock

    def _dirs(
        self, agent: Agent, session: Session, *, available: bool, reason: str | None
    ) -> ArchiveDirs:
        session_dir = self.session_dir(agent, session)
        return ArchiveDirs(
            session_dir=session_dir,
            data_dir=session_dir / "data",
            artifacts_dir=session_dir / "artifacts",
            projects_dir=session_dir / "projects",
            agent_dir=self.agent_dir(agent),
            available=available,
            reason=reason,
        )

    async def ensure(
        self,
        agent: Agent,
        session: Session,
        *,
        agent_archived: bool,
    ) -> ArchiveDirs:
        """Clone (or refresh) the archived session and agent repos, read-only."""
        mgr = self.manager
        if not mgr.settings.enabled:
            return self._dirs(agent, session, available=False, reason=_DISABLED_REASON)

        owner = archive_org_name(agent, archived=agent_archived)
        session_dir = self.session_dir(agent, session)
        agent_dir = self.agent_dir(agent)
        lock = self._lock_for(session_dir)
        async with lock:
            try:
                session_path = await asyncio.to_thread(
                    mgr.ensure_local_repo_clone,
                    owner,
                    mgr.get_session_repo_name(session.id),
                    session_dir,
                )
            except Exception:
                logger.debug(
                    "Failed to restore archived session clone %s", session_dir, exc_info=True
                )
                session_path = None
            try:
                await asyncio.to_thread(
                    mgr.ensure_local_repo_clone,
                    owner,
                    mgr.get_agent_repo_name(),
                    agent_dir,
                )
            except Exception:
                logger.debug("Failed to restore archived agent clone %s", agent_dir, exc_info=True)

        available = session_path is not None and (session_dir / ".git").exists()
        return self._dirs(
            agent,
            session,
            available=available,
            reason=None if available else _CLONE_FAILED_REASON,
        )

    async def refresh(
        self,
        agent: Agent,
        session: Session,
        *,
        agent_archived: bool,
    ) -> ArchiveDirs:
        """Re-run ``ensure`` for existing clones; prunes nothing (see backlog)."""
        return await self.ensure(agent, session, agent_archived=agent_archived)


_GLOBAL_ARCHIVE_CACHE: ArchiveWorkspaceCache | None = None
_GLOBAL_ARCHIVE_CACHE_GUARD = threading.Lock()


def get_archive_workspace_cache() -> ArchiveWorkspaceCache:
    """Return the process-wide archive workspace cache singleton."""
    global _GLOBAL_ARCHIVE_CACHE
    with _GLOBAL_ARCHIVE_CACHE_GUARD:
        if _GLOBAL_ARCHIVE_CACHE is None:
            _GLOBAL_ARCHIVE_CACHE = ArchiveWorkspaceCache()
        return _GLOBAL_ARCHIVE_CACHE


def reset_archive_workspace_cache(cache: ArchiveWorkspaceCache | None = None) -> None:
    """Replace the process-wide archive workspace cache (test seam)."""
    global _GLOBAL_ARCHIVE_CACHE
    with _GLOBAL_ARCHIVE_CACHE_GUARD:
        _GLOBAL_ARCHIVE_CACHE = cache
