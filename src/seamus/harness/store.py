"""In-memory repository store for agents, sessions, and threads with Gitea Git persistence."""

import asyncio
import json
import logging
import shutil
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import logfire
from ag_ui.core.types import TextInputContent, UserMessage
from langgraph.checkpoint.memory import MemorySaver

from seamus.config.models import AgentConfig
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Session,
    SessionBranchProvenance,
    SessionStatus,
    Thread,
)
from seamus.domain.modes import normalize_mode_and_phase
from seamus.domain.repositories import MountedRepositoryCheckpointRecord
from seamus.domain.resolution import (
    EntityNotFoundError,
    parse_uuid,
    resolve_session,
    resolve_thread,
)
from seamus.harness.artifacts import ArtifactResolver, PlanBuilder
from seamus.persistence import (
    atomic_write_json,
    calculate_mount_paths,
    format_readable_messages,
    get_external_repo_manager,
    get_head_checkpoint_error,
    get_workspace_manager,
    parse_stored_event,
    reconstruct_agui_events_from_messages,
    resolve_checkpoint_messages,
)

logger = logging.getLogger(__name__)


@dataclass
class _AssistantTurn:
    turn_index: int
    slice_index: int
    associated_ids: set[str]
    rep_id: str
    event_indices: list[int]
    timestamp_ms: float | None = None
    tool_result_slice_index: int | None = None
    tool_ids: set[str] = field(default_factory=set)


@dataclass
class _BranchSliceResult:
    slice_index: int
    rep_id: str
    item_type: str
    should_resume: bool
    status: AgentStatus
    user_message_to_dispatch: UserMessage | None = None


class SlugConflictError(ValueError):
    """Raised when an entity slug conflicts with an existing entity in the same scope."""


class HarnessStore:
    """In-memory storage manager for agents, sessions, and threads."""

    def __init__(self) -> None:
        self._agents: dict[UUID, Agent] = {}
        self._hydrated: bool = False
        self._hydration_lock = threading.RLock()
        self._interrupted_resumptions: list[tuple[UUID, UUID, UUID]] = []

    def ensure_hydrated(self) -> bool:
        """Hydrate store from Gitea if not yet hydrated, retrying once Gitea becomes reachable."""
        if self._hydrated:
            return True
        with self._hydration_lock:
            if self._hydrated:
                return True
            self.hydrate_from_gitea()
            return self._hydrated

    async def hydrate_from_sql(self) -> bool:
        """Hydrate store directly from PostgreSQL/SQLite without crawling Gitea."""
        from seamus.domain.entities import (
            Agent,
            AgentStatus,
            Session,
            SessionBranchProvenance,
            SessionStatus,
            Thread,
            TodoItem,
        )
        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        agents_rows, sessions_rows, threads_rows = await sql_repo.load_all_active_entities()
        threads_by_session: dict[UUID, list[dict[str, Any]]] = {}
        for tr in threads_rows:
            threads_by_session.setdefault(tr["session_id"], []).append(tr)

        sessions_by_agent: dict[UUID, list[dict[str, Any]]] = {}
        for sr in sessions_rows:
            sessions_by_agent.setdefault(sr["agent_id"], []).append(sr)

        reconstructed: dict[UUID, Agent] = {}
        for ar in agents_rows:
            a_id: UUID = ar["id"]
            agent = Agent(
                id=a_id,
                custom_name=ar["custom_name"],
                generated_name=ar["generated_name"],
                config=AgentConfig.model_validate(ar["config_json"]),
                created_at=ar["created_at"],
                last_touched_at=ar["updated_at"],
            )
            for sr in sessions_by_agent.get(a_id, []):
                s_id: UUID = sr["id"]
                prov = (
                    SessionBranchProvenance.model_validate(sr["provenance_json"])
                    if sr["provenance_json"]
                    else None
                )
                lineage = [
                    SessionBranchProvenance.model_validate(p) for p in (sr["lineage_json"] or [])
                ]
                session = Session(
                    id=s_id,
                    agent_id=a_id,
                    custom_name=sr["custom_name"],
                    daemon_name=sr["daemon_name"],
                    config=AgentConfig.model_validate(sr["config_json"]),
                    status=SessionStatus(sr["status"]),
                    active_plan_id=sr["active_plan_id"],
                    provenance=prov,
                    lineage=lineage,
                    total_exchange_count=int(sr["total_exchange_count"] or 0),
                    created_at=sr["created_at"],
                    last_touched_at=sr["touched_at"],
                )
                for tr in threads_by_session.get(s_id, []):
                    t_id: UUID = tr["id"]
                    ev_rows = await sql_repo.get_thread_events(t_id)
                    todos = [TodoItem.model_validate(td) for td in (tr["todos_json"] or [])]
                    thread = Thread(
                        id=t_id,
                        custom_name=tr["custom_name"],
                        daemon_name=tr["daemon_name"],
                        mode=tr["mode"],
                        phase=tr["phase"],
                        status=AgentStatus(tr["status"]),
                        is_open=bool(tr["is_open"]),
                        exchange_count=int(tr["exchange_count"] or 0),
                        active_skills=list(tr["active_skills_json"] or []),
                        todos=todos,
                        events=[er["payload_json"] for er in ev_rows],
                        created_at=tr["created_at"],
                        last_touched_at=tr["touched_at"],
                    )
                    session.threads[t_id] = thread
                    if (
                        thread.is_open
                        and session.status == SessionStatus.ACTIVE
                        and thread.status in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL)
                    ):
                        self._interrupted_resumptions.append((a_id, s_id, t_id))
                agent.sessions[s_id] = session
            reconstructed[a_id] = agent

        with self._hydration_lock:
            self._agents = reconstructed
            self._hydrated = True
        logger.info("Hydrated %d agents directly from SQL", len(reconstructed))
        return True

    def list_agents(self) -> list[Agent]:
        """Return a list of all registered agents sorted by creation time."""
        return sorted(self._agents.values(), key=lambda a: a.created_at)

    def resolve_agent(self, identifier: str) -> Agent:
        """Resolve an agent by UUID or slug name."""
        as_uuid = parse_uuid(identifier)
        if as_uuid is not None and as_uuid in self._agents:
            return self._agents[as_uuid]

        for agent in self._agents.values():
            if agent.name == identifier:
                return agent

        msg = f"Agent '{identifier}' not found."
        raise EntityNotFoundError(msg)

    def _ensure_agent_slug_unique(self, name: str | None, current_agent_id: UUID | None) -> None:
        if name is None:
            return
        for agent in self._agents.values():
            if agent.id != current_agent_id and agent.name == name:
                msg = f"Agent slug '{name}' is already in use by agent '{agent.id}'."
                raise SlugConflictError(msg)

    def _ensure_session_slug_unique(
        self, agent: Agent, name: str | None, current_session_id: UUID | None
    ) -> None:
        if name is None:
            return
        for session in agent.sessions.values():
            if session.id != current_session_id and session.name == name:
                msg = f"Session slug '{name}' is already in use in agent '{agent.id}'."
                raise SlugConflictError(msg)

    def _ensure_thread_slug_unique(
        self, session: Session, name: str | None, current_thread_id: UUID | None
    ) -> None:
        if name is None:
            return
        for thread in session.threads.values():
            if thread.id != current_thread_id and thread.name == name:
                msg = f"Thread slug '{name}' is already in use in session '{session.id}'."
                raise SlugConflictError(msg)

    def create_agent(self, config: AgentConfig, name: str | None = None) -> Agent:
        """Create a new agent after validating complete configuration and slug uniqueness."""
        import coolname

        config.validate_complete()
        self._ensure_agent_slug_unique(name, current_agent_id=None)

        agent = Agent(name=name, config=config)
        occupied = {a.name for a in self._agents.values() if a.name}
        while agent.generated_name in occupied:
            agent.generated_name = coolname.generate_slug()

        agent_ident = agent.name or str(agent.id)
        with logfire.span(
            f"agent {agent_ident}",
            agent_id=str(agent.id),
            agent_name=agent.name,
            agent_identifier=agent_ident,
            operation="create",
        ):
            # Automatically create initial no-name session (which creates an open thread)
            initial_session = agent.create_session(name=None)
            self._agents[agent.id] = agent

            # Synchronize with Gitea Git repository
            try:
                ws_mgr = get_workspace_manager()
                ws_mgr.initialize_agent_repo(agent)
                ws_mgr.create_session_workspace(initial_session, agent)
                ws_mgr.open_sync_pr(initial_session, agent)
            except Exception:
                logger.exception("Failed to initialize git repository for agent %s", agent.id)

            from seamus.persistence.backfill import persist_entities_to_sql_sync

            persist_entities_to_sql_sync(
                agent, initial_session, list(initial_session.threads.values())
            )
            return agent

    def update_agent(
        self,
        identifier: str,
        config: AgentConfig,
        name: str | None,
    ) -> Agent:
        """Update an agent's configuration and optional name with the full updated object."""
        agent = self.resolve_agent(identifier)
        config.validate_complete()
        if name is not None:
            self._ensure_agent_slug_unique(name, current_agent_id=agent.id)
        else:
            import coolname

            occupied = {a.name for a in self._agents.values() if a.id != agent.id and a.name}
            while agent.generated_name in occupied:
                agent.generated_name = coolname.generate_slug()

        agent_ident = name or agent.generated_name or str(agent.id)
        with logfire.span(
            f"agent {agent_ident}",
            agent_id=str(agent.id),
            agent_name=name or agent.generated_name,
            agent_identifier=agent_ident,
            operation="update",
        ):
            agent.name = name
            agent.config = config.model_copy(deep=True)
            agent.touch()

            try:
                get_workspace_manager().commit_agent_config(agent)
            except Exception:
                logger.exception("Failed to commit updated agent config for %s", agent.id)

            return agent

    async def update_agent_async(
        self,
        identifier: str,
        config: AgentConfig,
        name: str | None = None,
    ) -> Agent:
        """Update agent in memory and SQL, enqueueing Gitea config commit in git_outbox."""
        agent = self.resolve_agent(identifier)
        config.validate_complete()
        self._ensure_agent_slug_unique(name, current_agent_id=agent.id)
        agent.name = name
        agent.config = config.model_copy(deep=True)
        agent.touch()

        from uuid import uuid4

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=agent.id,
                custom_name=agent.custom_name,
                generated_name=agent.generated_name or "",
                config_json=agent.config.model_dump(mode="json"),
                archived=getattr(agent, "archived", False),
                created_at=agent.created_at,
                updated_at=agent.last_touched_at,
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"agent:{agent.id}",
                op_type=OutboxOpType.COMMIT_AGENT_CONFIG,
                idempotency_key=f"update-agent:{agent.id}:{uuid4().hex}",
                payload_json={"agent_id": str(agent.id)},
            )
        get_outbox_worker().notify()
        return agent

    def archive_agent(self, agent_identifier: str) -> None:
        """Archive agent: archive all sessions, rename Gitea org, and purge local files."""
        agent = self.resolve_agent(agent_identifier)

        for session in list(agent.sessions.values()):
            if not getattr(session, "archived", False):
                self.archive_session(str(agent.id), str(session.id))

        ws_mgr = get_workspace_manager()
        org_name = ws_mgr.get_agent_org_name(agent.id)
        archived_org_name = f"archived-{org_name}"
        client = ws_mgr.client
        if ws_mgr.settings.enabled and client.is_healthy():
            try:
                client.rename_org(org_name, archived_org_name)
            except Exception:
                logger.exception("Failed to rename Gitea org %s to %s", org_name, archived_org_name)

        agent_dir = ws_mgr.workspace_root / str(agent.id)
        if agent_dir.exists():
            shutil.rmtree(agent_dir, ignore_errors=True)

        self._agents.pop(agent.id, None)

    async def archive_agent_async(self, agent_identifier: str) -> None:
        """Archive agent in SQL & memory immediately, enqueueing Gitea/disk archive in outbox."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            runner = registry._runners.get(str(session.id))
            if runner is not None:
                await asyncio.to_thread(runner.kill)

        self._agents.pop(agent.id, None)

        from datetime import UTC, datetime

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=agent.id,
                custom_name=agent.custom_name,
                generated_name=agent.generated_name or "",
                config_json=agent.config.model_dump(mode="json"),
                archived=True,
                created_at=agent.created_at,
                updated_at=datetime.now(UTC),
            )
            for s in list(agent.sessions.values()):
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{s.id}",
                    session_id=s.id,
                    op_type=OutboxOpType.ARCHIVE_SESSION_GITEA,
                    idempotency_key=f"archive-session:{s.id}",
                    payload_json={"agent_id": str(agent.id), "session_id": str(s.id)},
                )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"agent:{agent.id}",
                op_type=OutboxOpType.ARCHIVE_AGENT_GITEA,
                idempotency_key=f"archive-agent:{agent.id}",
                payload_json={"agent_id": str(agent.id)},
            )
        get_outbox_worker().notify()

    def delete_agent(self, agent_identifier: str) -> None:
        """Hard-delete agent: remove all org repos, delete Gitea org, and purge local files."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            runner = registry._runners.get(str(session.id))
            if runner is not None:
                runner.kill()

        ws_mgr = get_workspace_manager()
        org_name = ws_mgr.get_agent_org_name(agent.id)
        client = ws_mgr.client
        if ws_mgr.settings.enabled and client.is_healthy():
            try:
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name:
                        client.delete_repo(r_name, owner=org_name)
            except Exception:
                logger.exception("Failed to delete repositories for org %s", org_name)

            try:
                client.delete_org(org_name)
            except Exception:
                logger.exception("Failed to delete Gitea org %s", org_name)

        agent_dir = ws_mgr.workspace_root / str(agent.id)
        if agent_dir.exists():
            shutil.rmtree(agent_dir, ignore_errors=True)

        self._agents.pop(agent.id, None)

    async def delete_agent_async(self, agent_identifier: str) -> None:
        """Kill active runners, delete agent from SQL & memory, and enqueue Gitea/disk cleanup."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            runner = registry._runners.get(str(session.id))
            if runner is not None:
                await asyncio.to_thread(runner.kill)

        self._agents.pop(agent.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.delete_agent(conn, agent.id)
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"agent:{agent.id}",
                op_type=OutboxOpType.DELETE_AGENT_GITEA,
                idempotency_key=f"delete-agent:{agent.id}",
                payload_json={"agent_id": str(agent.id)},
            )
        get_outbox_worker().notify()

    def create_session(
        self,
        agent_identifier: str,
        config: AgentConfig | None = None,
        name: str | None = None,
    ) -> Session:
        """Create a new session within the resolved agent."""
        agent = self.resolve_agent(agent_identifier)
        self._ensure_session_slug_unique(agent, name, current_session_id=None)

        agent_ident = agent.name or str(agent.id)
        with logfire.span(
            f"agent {agent_ident}",
            agent_id=str(agent.id),
            agent_name=agent.name,
            agent_identifier=agent_ident,
        ):
            session = agent.create_session(config=config, name=name)
            session_ident = session.name or str(session.id)
            with logfire.span(
                f"session {session_ident}",
                session_id=str(session.id),
                session_name=session.name,
                session_identifier=session_ident,
                agent_id=str(agent.id),
                operation="create",
            ):
                session.config.validate_complete()

                try:
                    ws_mgr = get_workspace_manager()
                    ws_mgr.create_session_workspace(session, agent)
                    ws_mgr.open_sync_pr(session, agent)
                except Exception:
                    logger.exception("Failed to initialize session workspace for %s", session.id)

                from seamus.persistence.backfill import persist_entities_to_sql_sync

                persist_entities_to_sql_sync(agent, session, list(session.threads.values()))
                return session

    def update_session(
        self,
        agent_identifier: str,
        session_identifier: str,
        config: AgentConfig,
        name: str | None,
    ) -> Session:
        """Update a session's configuration and optional name with the full updated object."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        config.validate_complete()
        self._ensure_session_slug_unique(agent, name, current_session_id=session.id)

        session_ident = name or str(session.id)
        with logfire.span(
            f"session {session_ident}",
            session_id=str(session.id),
            session_name=name,
            session_identifier=session_ident,
            agent_id=str(agent.id),
            operation="update",
        ):
            session.name = name
            session.config = config.model_copy(deep=True)
            session.touch()
            agent.touch()

            try:
                get_workspace_manager().commit_session_config(session)
            except Exception:
                logger.exception("Failed to commit updated session config for %s", session.id)

            return session

    async def update_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        config: AgentConfig,
        name: str | None = None,
    ) -> Session:
        """Update session in memory and SQL, enqueueing Gitea config commit in git_outbox."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        config.validate_complete()
        self._ensure_session_slug_unique(agent, name, current_session_id=session.id)
        session.name = name
        session.config = config.model_copy(deep=True)
        session.touch()
        agent.touch()

        from uuid import uuid4

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.COMMIT_SESSION_CONFIG,
                idempotency_key=f"update-session:{session.id}:{uuid4().hex}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
        get_outbox_worker().notify()
        return session

    def kill_session(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> Session:
        """Manually terminate a session, preventing future turns and closing Sync PR."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            runner.kill()
        else:
            session.kill()

        try:
            ws_mgr = get_workspace_manager()
            ws_mgr.commit_session_config(session)
            ws_mgr.close_sync_pr(session, agent)
        except Exception:
            logger.exception("Failed to update workspace on killing session %s", session.id)

        return session

    async def kill_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> Session:
        """Kill session, update SQL, and enqueue config + Sync PR close in git_outbox."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            await asyncio.to_thread(runner.kill)
        else:
            session.kill()

        from uuid import uuid4

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.COMMIT_SESSION_CONFIG,
                idempotency_key=f"kill-cfg:{session.id}:{uuid4().hex}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.CLOSE_SYNC_PR,
                idempotency_key=f"kill-pr:{session.id}:{uuid4().hex}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
        get_outbox_worker().notify()
        return session

    def archive_session(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Archive session: checkpoint state, archive repo & forks in Gitea, clean local clone."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            runner.kill()

        ws_mgr = get_workspace_manager()
        open_thread = next(
            (t for t in session.threads.values() if t.is_open),
            next(iter(session.threads.values()), None),
        )
        thread_id = open_thread.id if open_thread else None

        # Guarantee full checkpoint before archiving
        if thread_id is not None:
            try:
                ws_mgr.commit_checkpoint_changes(agent.id, session.id, thread_id)
            except Exception:
                logger.exception("Failed to commit checkpoint changes for session %s", session.id)

        try:
            ws_mgr.commit_session_config(session)
            ws_mgr.close_sync_pr(session, agent)
        except Exception:
            logger.exception("Failed to checkpoint session %s before archiving", session.id)

        try:
            ext_mgr = get_external_repo_manager()
            mount_paths = calculate_mount_paths(session.config.repositories)
            for repo_cfg in session.config.repositories:
                mount_name = mount_paths.get(repo_cfg.id, "repo")
                ext_mgr.checkpoint_working_copy(
                    agent_id=agent.id,
                    session_id=session.id,
                    repo_config=repo_cfg,
                    mount_name=mount_name,
                    checkpoint_id="archive",
                )
        except Exception:
            logger.exception(
                "Failed to snapshot external repositories before archiving session %s", session.id
            )

        # Gitea repository archiving
        org_name = ws_mgr.get_agent_org_name(agent.id)
        session_repo = ws_mgr.get_session_repo_name(session.id)
        session_hash = session.id.hex[:8]
        client = ws_mgr.client
        if ws_mgr.settings.enabled and client.is_healthy():
            try:
                client.archive_repo(session_repo, owner=org_name)
            except Exception:
                logger.exception("Failed to archive Gitea repo %s/%s", org_name, session_repo)

            try:
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name.startswith("project-") and r_name.endswith(f"-{session_hash}"):
                        client.archive_repo(r_name, owner=org_name)
            except Exception:
                logger.exception(
                    "Failed to archive external mount forks for session %s", session.id
                )

        # Clean local workspace clone
        ws_path = ws_mgr.get_session_workspace_path(agent.id, session.id)
        if ws_path.exists():
            shutil.rmtree(ws_path, ignore_errors=True)

        agent.sessions.pop(session.id, None)

    async def archive_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Archive session in SQL & memory immediately, enqueueing Gitea/disk archive."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            await asyncio.to_thread(runner.kill)

        agent.sessions.pop(session.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                archived=True,
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.CLOSE_SYNC_PR,
                idempotency_key=f"archive-close-pr:{session.id}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.ARCHIVE_SESSION_GITEA,
                idempotency_key=f"archive-session:{session.id}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
        get_outbox_worker().notify()

    def delete_session(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Hard delete session: remove repo and mount forks from Gitea and purge local clone."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            runner.kill()

        ws_mgr = get_workspace_manager()
        try:
            ws_mgr.close_sync_pr(session, agent)
        except Exception:
            pass

        org_name = ws_mgr.get_agent_org_name(agent.id)
        session_repo = ws_mgr.get_session_repo_name(session.id)
        session_hash = session.id.hex[:8]
        client = ws_mgr.client
        if ws_mgr.settings.enabled and client.is_healthy():
            # Delete external mount forks first
            try:
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name.startswith("project-") and r_name.endswith(f"-{session_hash}"):
                        client.delete_repo(r_name, owner=org_name)
            except Exception:
                logger.exception("Failed to delete mount forks for session %s", session.id)

            try:
                client.delete_repo(session_repo, owner=org_name)
            except Exception:
                logger.exception("Failed to delete Gitea repo %s/%s", org_name, session_repo)

        # Clean local workspace clone
        ws_path = ws_mgr.get_session_workspace_path(agent.id, session.id)
        if ws_path.exists():
            shutil.rmtree(ws_path, ignore_errors=True)

        agent.sessions.pop(session.id, None)

    async def delete_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Kill active runner, delete session from SQL & memory, and enqueue Gitea/disk cleanup."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            await asyncio.to_thread(runner.kill)

        agent.sessions.pop(session.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.delete_session(conn, session.id)
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.DELETE_SESSION_GITEA,
                idempotency_key=f"delete-session:{session.id}",
                payload_json={
                    "agent_id": str(agent.id),
                    "session_id": str(session.id),
                },
            )
        get_outbox_worker().notify()

    @staticmethod
    def _find_branch_slice_point(
        thread: Thread,
        target_id: str,
        position: Literal["before", "after"] = "after",
        item_type: str | None = None,
        retry_inference: bool = False,
        is_legacy_call: bool = False,
    ) -> _BranchSliceResult | None:
        """Locate exact slice point and resumption parameters for any conversation element.

        Supports user messages, synthetic system events, tool calls, reasoning blocks,
        and assistant text messages. Falls back to legacy assistant turn matching.
        """

        def ev_attr(ev: Any, attr: str) -> Any:
            return getattr(ev, attr, None) or (ev.get(attr) if isinstance(ev, dict) else None)

        events = thread.events
        if not events:
            return None

        # Resolve synthetic ChatMessageResponse wrapper IDs (e.g. "asst-3" from messages.py)
        # to the concrete first/last part ID of that assistant message before matching.
        if target_id.startswith("asst-") and not is_legacy_call and not retry_inference:
            from seamus.harness.messages import aggregate_events_to_chat_messages

            chat_msgs = aggregate_events_to_chat_messages(events)
            matched_msg = next(
                (m for m in chat_msgs if m.id == target_id and m.role == "assistant"),
                None,
            )
            if matched_msg is not None and matched_msg.parts:
                chosen_part = (
                    matched_msg.parts[0] if position == "before" else matched_msg.parts[-1]
                )
                if chosen_part.id:
                    target_id = chosen_part.id

        # 0. Legacy Retry Inference or Legacy Message-ID Call
        if retry_inference or is_legacy_call:
            legacy_res = HarnessStore._find_assistant_turn(
                thread, target_id, retry_inference=retry_inference
            )
            if legacy_res is not None:
                slice_idx, rep_id = legacy_res
                if retry_inference:
                    return _BranchSliceResult(
                        slice_index=slice_idx,
                        rep_id=rep_id,
                        item_type="tool_call",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )
                if position == "before":
                    turns = HarnessStore._collect_assistant_turns(thread)
                    for turn in turns:
                        if rep_id == turn.rep_id or target_id in turn.associated_ids:
                            return _BranchSliceResult(
                                slice_index=turn.event_indices[0],
                                rep_id=turn.rep_id,
                                item_type="bot_message",
                                should_resume=True,
                                status=AgentStatus.AWAITING_LLM,
                            )
                return _BranchSliceResult(
                    slice_index=slice_idx,
                    rep_id=rep_id,
                    item_type="bot_message",
                    should_resume=False,
                    status=AgentStatus.AWAITING_USER,
                )
            if is_legacy_call:
                return None

        # 1. Parse Tool Calls
        tool_records: list[dict[str, Any]] = []
        tool_by_id: dict[str, dict[str, Any]] = {}
        for idx, ev in enumerate(events):
            t_type = str(ev_attr(ev, "type") or "").upper()
            tcid = ev_attr(ev, "tool_call_id") or (
                ev_attr(ev, "id") if t_type.startswith("TOOL_CALL") else None
            )
            if tcid:
                tcid_str = str(tcid)
                if tcid_str not in tool_by_id:
                    rec = {
                        "tool_call_id": tcid_str,
                        "start_idx": idx,
                        "end_idx": idx,
                        "result_idx": None,
                        "associated_ids": {tcid_str, f"call-{tcid_str}"},
                    }
                    tool_by_id[tcid_str] = rec
                    tool_records.append(rec)
                else:
                    rec = tool_by_id[tcid_str]

                if t_type == "TOOL_CALL_RESULT":
                    rec["result_idx"] = idx
                else:
                    rec["end_idx"] = idx

        # Cluster tool records into inference groups
        tool_groups: list[list[dict[str, Any]]] = []
        for trec in tool_records:
            if not tool_groups:
                tool_groups.append([trec])
            else:
                last_group = tool_groups[-1]
                prev_res = last_group[-1].get("result_idx")
                if prev_res is None or trec["start_idx"] <= prev_res:
                    last_group.append(trec)
                else:
                    prev_end = max(
                        t["result_idx"] if t["result_idx"] is not None else t["end_idx"]
                        for t in last_group
                    )
                    has_intervening = any(
                        str(ev_attr(events[k], "type") or "").upper()
                        in ("RUN_FINISHED", "USER_MESSAGE")
                        or str(ev_attr(events[k], "role") or "").lower() == "user"
                        for k in range(prev_end + 1, trec["start_idx"])
                    )
                    if not has_intervening:
                        last_group.append(trec)
                    else:
                        tool_groups.append([trec])

        # Check Tool Call / Group match
        for group in tool_groups:
            group_all_ids: set[str] = set()
            for t in group:
                group_all_ids.update(t["associated_ids"])
                group_all_ids.add(t["tool_call_id"])
                group_all_ids.add(f"group-{t['tool_call_id']}")

            if target_id in group_all_ids or any(target_id == t["tool_call_id"] for t in group):
                rep_tcid = group[0]["tool_call_id"]
                results = [t["result_idx"] for t in group if t["result_idx"] is not None]
                group_end = max(t["end_idx"] for t in group)

                if position == "before":
                    # Branch before tools were executed: restart all tools in the group
                    first_res = min(results) if results else (group_end + 1)
                    return _BranchSliceResult(
                        slice_index=first_res,
                        rep_id=rep_tcid,
                        item_type="tool_call",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )
                else:
                    # Branch after tools were executed: include all results in the group
                    last_res = max(results) if results else group_end
                    return _BranchSliceResult(
                        slice_index=last_res + 1,
                        rep_id=rep_tcid,
                        item_type="tool_call",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )

        # 2. Parse User Messages and System Events
        user_records: list[dict[str, Any]] = []
        curr_user: dict[str, Any] | None = None

        for idx, ev in enumerate(events):
            e_type = str(ev_attr(ev, "type") or "").upper()
            role = str(ev_attr(ev, "role") or "").lower()

            is_user_start = (
                e_type in ("USER_INPUT",)
                or (role == "user" and e_type in ("TEXT_MESSAGE_START",))
                or (
                    role == "user"
                    and not curr_user
                    and e_type not in ("RUN_STARTED", "RUN_FINISHED")
                )
            )

            if is_user_start:
                if curr_user is not None:
                    user_records.append(curr_user)
                mid = ev_attr(ev, "message_id") or ev_attr(ev, "id") or f"user-{len(user_records)}"
                mid_str = str(mid)
                delta = str(
                    ev_attr(ev, "delta") or ev_attr(ev, "text") or ev_attr(ev, "content") or ""
                )
                curr_user = {
                    "message_id": mid_str,
                    "start_idx": idx,
                    "end_idx": idx,
                    "text": delta,
                    "is_synthetic": SYNTHETIC_MESSAGE_INDICATOR in delta,
                    "associated_ids": {
                        mid_str,
                        f"user-{len(user_records)}",
                        f"user-msg-{len(user_records)}",
                    },
                }
                eid = ev_attr(ev, "id")
                if eid:
                    curr_user["associated_ids"].add(str(eid))
                continue

            if curr_user is not None:
                curr_mid = str(ev_attr(ev, "message_id") or "")
                if curr_mid == curr_user["message_id"] or role == "user":
                    curr_user["end_idx"] = idx
                    delta = str(
                        ev_attr(ev, "delta") or ev_attr(ev, "text") or ev_attr(ev, "content") or ""
                    )
                    if delta:
                        curr_user["text"] += delta
                        if SYNTHETIC_MESSAGE_INDICATOR in delta:
                            curr_user["is_synthetic"] = True
                elif e_type in ("RUN_STARTED", "TEXT_MESSAGE_START") or role in (
                    "assistant",
                    "system",
                ):
                    user_records.append(curr_user)
                    curr_user = None

        if curr_user is not None:
            user_records.append(curr_user)

        # Check User Message / System Event match
        for urec in user_records:
            if target_id in urec["associated_ids"] or target_id == urec["message_id"]:
                mid = urec["message_id"]
                itype = "system_event" if urec["is_synthetic"] else "user_message"
                if position == "before":
                    # Branch before user message: wait for user, message not sent yet
                    return _BranchSliceResult(
                        slice_index=urec["start_idx"],
                        rep_id=mid,
                        item_type=itype,
                        should_resume=False,
                        status=AgentStatus.AWAITING_USER,
                    )
                else:
                    # Branch after user message: start from inference
                    user_msg = UserMessage(
                        id=mid,
                        role="user",
                        content=[TextInputContent(text=urec["text"])],
                    )
                    return _BranchSliceResult(
                        slice_index=urec["end_idx"] + 1,
                        rep_id=mid,
                        item_type=itype,
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                        user_message_to_dispatch=user_msg,
                    )

        # 3. Parse Reasoning / Bot Thinking Blocks
        reasoning_records: list[dict[str, Any]] = []
        curr_reasoning: dict[str, Any] | None = None
        for idx, ev in enumerate(events):
            e_type = str(ev_attr(ev, "type") or "").upper()
            if "REASONING" in e_type:
                rid = (
                    ev_attr(ev, "message_id")
                    or ev_attr(ev, "id")
                    or f"reasoning-{len(reasoning_records)}"
                )
                rid_str = str(rid)
                if curr_reasoning is None:
                    curr_reasoning = {
                        "id": rid_str,
                        "start_idx": idx,
                        "end_idx": idx,
                        "associated_ids": {
                            rid_str,
                            f"reasoning-{len(reasoning_records)}",
                            f"{rid_str}-reasoning",
                        },
                    }
                else:
                    curr_reasoning["end_idx"] = idx
                    curr_reasoning["associated_ids"].add(rid_str)
                    curr_reasoning["associated_ids"].add(f"{rid_str}-reasoning")
            else:
                if curr_reasoning is not None:
                    reasoning_records.append(curr_reasoning)
                    curr_reasoning = None
        if curr_reasoning is not None:
            reasoning_records.append(curr_reasoning)

        # Check Reasoning match
        for rrec in reasoning_records:
            if (
                target_id in rrec["associated_ids"]
                or target_id == rrec["id"]
                or target_id.endswith("-reasoning")
            ):
                rid = rrec["id"]
                if position == "before":
                    return _BranchSliceResult(
                        slice_index=rrec["start_idx"],
                        rep_id=rid,
                        item_type="bot_thinking",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )
                else:
                    return _BranchSliceResult(
                        slice_index=rrec["end_idx"] + 1,
                        rep_id=rid,
                        item_type="bot_thinking",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )

        # 4. Parse Bot Text Messages
        bot_text_records: list[dict[str, Any]] = []
        curr_bot: dict[str, Any] | None = None
        for idx, ev in enumerate(events):
            e_type = str(ev_attr(ev, "type") or "").upper()
            role = str(ev_attr(ev, "role") or "").lower()
            mid = str(ev_attr(ev, "message_id") or ev_attr(ev, "id") or "")

            if role == "assistant" and "TEXT_MESSAGE" in e_type:
                mid_str = mid or f"asst-text-{len(bot_text_records)}"
                if curr_bot is not None and curr_bot["message_id"] != mid_str:
                    bot_text_records.append(curr_bot)
                    curr_bot = None
                if curr_bot is None:
                    curr_bot = {
                        "message_id": mid_str,
                        "start_idx": idx,
                        "end_idx": idx,
                        "associated_ids": {
                            mid_str,
                            f"asst-text-{len(bot_text_records)}",
                            f"text-{mid_str}",
                        },
                    }
                else:
                    curr_bot["end_idx"] = idx
            elif curr_bot is not None:
                if mid == curr_bot["message_id"] or "TEXT_MESSAGE" in e_type:
                    curr_bot["end_idx"] = idx
                elif e_type == "RUN_FINISHED":
                    curr_bot["end_idx"] = idx
                    bot_text_records.append(curr_bot)
                    curr_bot = None
                else:
                    bot_text_records.append(curr_bot)
                    curr_bot = None
        if curr_bot is not None:
            bot_text_records.append(curr_bot)

        # Check Bot Text Message match
        for brec in bot_text_records:
            if target_id in brec["associated_ids"] or target_id == brec["message_id"]:
                mid = brec["message_id"]
                if position == "before":
                    return _BranchSliceResult(
                        slice_index=brec["start_idx"],
                        rep_id=mid,
                        item_type="bot_message",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )
                else:
                    slice_idx = brec["end_idx"] + 1
                    # Check if subsequent events in turn contain tool calls
                    subsequent_events = events[slice_idx:]
                    has_tools_following = any(
                        "TOOL_CALL" in str(ev_attr(sev, "type") or "").upper()
                        for sev in subsequent_events
                    )
                    if not has_tools_following:
                        # Message was already sent and turn finished
                        if (
                            slice_idx < len(events)
                            and str(ev_attr(events[slice_idx], "type") or "").upper()
                            == "RUN_FINISHED"
                        ):
                            slice_idx += 1
                        return _BranchSliceResult(
                            slice_index=slice_idx,
                            rep_id=mid,
                            item_type="bot_message",
                            should_resume=False,
                            status=AgentStatus.AWAITING_USER,
                        )
                    else:
                        return _BranchSliceResult(
                            slice_index=slice_idx,
                            rep_id=mid,
                            item_type="bot_message",
                            should_resume=True,
                            status=AgentStatus.AWAITING_LLM,
                        )

        # 5. Final Legacy Assistant Turn Fallback
        legacy_res = HarnessStore._find_assistant_turn(
            thread, target_id, retry_inference=retry_inference
        )
        if legacy_res is not None:
            slice_idx, rep_id = legacy_res
            if retry_inference:
                return _BranchSliceResult(
                    slice_index=slice_idx,
                    rep_id=rep_id,
                    item_type="tool_call",
                    should_resume=True,
                    status=AgentStatus.AWAITING_LLM,
                )
            if position == "before":
                turns = HarnessStore._collect_assistant_turns(thread)
                for turn in turns:
                    if rep_id == turn.rep_id or target_id in turn.associated_ids:
                        return _BranchSliceResult(
                            slice_index=turn.event_indices[0],
                            rep_id=turn.rep_id,
                            item_type="bot_message",
                            should_resume=True,
                            status=AgentStatus.AWAITING_LLM,
                        )
            return _BranchSliceResult(
                slice_index=slice_idx,
                rep_id=rep_id,
                item_type="bot_message",
                should_resume=False,
                status=AgentStatus.AWAITING_USER,
            )

        return None

    @staticmethod
    def _collect_assistant_turns(thread: Thread) -> list[_AssistantTurn]:
        """Collect all assistant turns with their event indices and tool results."""
        turns: list[_AssistantTurn] = []
        current_turn_events: list[tuple[int, Any]] = []
        in_assistant_turn = False

        def finish_current_turn() -> None:
            nonlocal in_assistant_turn, current_turn_events
            if not current_turn_events:
                in_assistant_turn = False
                return

            last_idx = current_turn_events[-1][0]
            slice_idx = last_idx + 1

            turn_ids: set[str] = set()
            turn_tool_ids: set[str] = set()
            turn_indices: list[int] = []
            rep_id: str | None = None
            turn_ts: float | None = None
            last_tool_res_idx: int | None = None

            for ev_idx, ev in current_turn_events:
                turn_indices.append(ev_idx)
                ev_type = getattr(ev, "type", None) or (
                    ev.get("type") if isinstance(ev, dict) else None
                )
                if ev_type in ("TOOL_CALL_RESULT", "tool_call_result"):
                    last_tool_res_idx = ev_idx

                mid = getattr(ev, "message_id", None) or (
                    ev.get("message_id") if isinstance(ev, dict) else None
                )
                if mid:
                    turn_ids.add(str(mid))
                    if rep_id is None:
                        rep_id = str(mid)

                tcid = getattr(ev, "tool_call_id", None) or (
                    ev.get("tool_call_id") if isinstance(ev, dict) else None
                )
                if tcid:
                    turn_ids.add(str(tcid))
                    turn_tool_ids.add(str(tcid))
                    if rep_id is None:
                        rep_id = str(tcid)

                pmid = getattr(ev, "parent_message_id", None) or (
                    ev.get("parent_message_id") if isinstance(ev, dict) else None
                )
                if pmid:
                    turn_ids.add(str(pmid))

                eid = getattr(ev, "id", None) or (ev.get("id") if isinstance(ev, dict) else None)
                if eid:
                    turn_ids.add(str(eid))

                ts = getattr(ev, "timestamp", None) or (
                    ev.get("timestamp") if isinstance(ev, dict) else None
                )
                if ts and turn_ts is None:
                    try:
                        if isinstance(ts, (int, float)):
                            turn_ts = float(ts) * (1000 if ts < 1e11 else 1)
                        elif isinstance(ts, str):
                            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                            turn_ts = dt.timestamp() * 1000
                    except Exception:
                        pass

            if rep_id is None:
                rep_id = f"asst-turn-{len(turns)}"

            tool_slice = (last_tool_res_idx + 1) if last_tool_res_idx is not None else None

            turns.append(
                _AssistantTurn(
                    turn_index=len(turns),
                    slice_index=slice_idx,
                    associated_ids=turn_ids,
                    rep_id=rep_id,
                    event_indices=turn_indices,
                    timestamp_ms=turn_ts,
                    tool_result_slice_index=tool_slice,
                    tool_ids=turn_tool_ids,
                )
            )
            current_turn_events = []
            in_assistant_turn = False

        current_role: str | None = None
        for idx, ev in enumerate(thread.events):
            role = getattr(ev, "role", None) or (ev.get("role") if isinstance(ev, dict) else None)
            ev_type = getattr(ev, "type", None) or (
                ev.get("type") if isinstance(ev, dict) else None
            )

            if ev_type in ("RUN_STARTED", "run_started"):
                if in_assistant_turn:
                    finish_current_turn()
                current_role = "assistant"
                in_assistant_turn = True
                current_turn_events.append((idx, ev))
                continue

            if ev_type in ("RUN_FINISHED", "run_finished"):
                if in_assistant_turn:
                    current_turn_events.append((idx, ev))
                    finish_current_turn()
                current_role = None
                continue

            if role:
                current_role = role

            if ev_type in ("USER_INPUT", "user_input"):
                current_role = "user"

            if current_role == "user":
                if in_assistant_turn:
                    finish_current_turn()
                continue

            in_assistant_turn = True
            current_turn_events.append((idx, ev))

        if in_assistant_turn:
            finish_current_turn()

        return turns

    @staticmethod
    def _find_assistant_turn(
        thread: Thread, message_id: str, retry_inference: bool = False
    ) -> tuple[int, str] | None:
        """Locate the target assistant turn and its slice index in a thread's events.

        Matches by exact event/tool/message ID, turn index (e.g. 'asst-0'), or client-generated
        timestamp identifier (e.g. 'asst-1793565453328').
        Returns (slice_index, representative_id) or None if not found.
        """
        turns = HarnessStore._collect_assistant_turns(thread)
        if not turns:
            return None

        def get_turn_result(turn: _AssistantTurn) -> tuple[int, str]:
            if retry_inference:
                if turn.tool_result_slice_index is not None:
                    return turn.tool_result_slice_index, turn.rep_id
                msg = (
                    f"Assistant turn '{message_id}' does not contain completed "
                    "tool calls to branch after."
                )
                raise ValueError(msg)
            return turn.slice_index, turn.rep_id

        # 1. Exact match in associated_ids
        for turn in turns:
            if message_id in turn.associated_ids:
                return get_turn_result(turn)

        # 2. Check asst-<turn_index> e.g. "asst-0", "asst-1"
        if message_id.startswith("asst-"):
            suffix = message_id[5:]
            if suffix.isdigit():
                idx = int(suffix)
                if 0 <= idx < len(turns):
                    return get_turn_result(turns[idx])

        # 3. Handle asst-<timestamp_ms> (e.g. from frontend Date.now(), >= 10 digits)
        if message_id.startswith("asst-") and len(message_id[5:]) >= 10:
            suffix = message_id[5:]
            try:
                ts_val = float(suffix)
                if len(turns) == 1:
                    return get_turn_result(turns[0])

                closest_turn = None
                min_diff = float("inf")
                for turn in turns:
                    if turn.timestamp_ms is not None:
                        diff = abs(turn.timestamp_ms - ts_val)
                        if diff < min_diff:
                            min_diff = diff
                            closest_turn = turn
                if closest_turn is not None:
                    return get_turn_result(closest_turn)

                return get_turn_result(turns[-1])
            except ValueError:
                pass

        # 4. Fallback: check if message_id is a substring in events of that assistant turn
        for turn in turns:
            for idx in turn.event_indices:
                ev = thread.events[idx]
                if message_id in str(ev):
                    return get_turn_result(turn)

        return None

    def branch_session(
        self,
        agent_identifier: str,
        session_identifier: str,
        target_id: str | None = None,
        position: Literal["before", "after"] = "after",
        item_type: str | None = None,
        name: str | None = None,
        retry_inference: bool = False,
        message_id: str | None = None,
    ) -> Session:
        """Branch off any item in a session to create a new session.

        Supports branching before or after user messages, system events, bot text
        messages, reasoning blocks, and tool calls.
        """
        agent = self.resolve_agent(agent_identifier)
        parent_session = resolve_session(agent, session_identifier)
        self._ensure_session_slug_unique(agent, name, current_session_id=None)

        resolved_id = target_id or message_id
        if not resolved_id:
            msg = "target_id or message_id must be provided to branch a session."
            raise ValueError(msg)

        # Locate target message and thread
        target_thread: Thread | None = None
        branch_res: _BranchSliceResult | None = None

        is_legacy = target_id is None and message_id is not None and not retry_inference

        for thread in parent_session.threads.values():
            branch_res = self._find_branch_slice_point(
                thread,
                resolved_id,
                position=position,
                item_type=item_type,
                retry_inference=retry_inference,
                is_legacy_call=is_legacy,
            )
            if branch_res is not None:
                target_thread = thread
                break

        if target_thread is None or branch_res is None:
            if is_legacy:
                msg = (
                    f"Assistant message '{resolved_id}' not found in session '{parent_session.id}'."
                )
            else:
                msg = f"Target item '{resolved_id}' not found in session '{parent_session.id}'."
            raise ValueError(msg)

        target_rep_id = branch_res.rep_id
        provenance_id = (
            target_rep_id
            if (resolved_id.startswith("asst-") and resolved_id not in target_rep_id)
            else resolved_id
        )

        ws_mgr = get_workspace_manager()
        branch_commit: str | None = None
        try:
            branch_commit = ws_mgr.find_commit_for_event(
                agent.id, parent_session.id, provenance_id, before=(position == "before")
            )
            if not branch_commit and target_rep_id != provenance_id:
                branch_commit = ws_mgr.find_commit_for_event(
                    agent.id,
                    parent_session.id,
                    target_rep_id,
                    before=(position == "before"),
                )
        except Exception:
            branch_commit = None

        provenance = SessionBranchProvenance(
            parent_session_id=parent_session.id,
            parent_message_id=provenance_id,
            parent_session_name=parent_session.name,
            branch_position=position,
            item_type=branch_res.item_type,
            commit_sha=branch_commit[:8] if branch_commit else None,
        )

        # Sliced events for new session
        sliced_events = list(target_thread.events[: branch_res.slice_index])
        sliced_event_ids: set[str] = set()
        for ev in sliced_events:
            for attr in ("message_id", "tool_call_id", "parent_message_id", "id"):
                val = getattr(ev, attr, None) or (ev.get(attr) if isinstance(ev, dict) else None)
                if val:
                    sliced_event_ids.add(str(val))

        inherited_lineage: list[SessionBranchProvenance] = []
        candidates = (
            parent_session.lineage
            if parent_session.lineage
            else ([parent_session.provenance] if parent_session.provenance else [])
        )
        for entry in candidates:
            if entry.parent_message_id in sliced_event_ids:
                inherited_lineage.append(entry)

        inherited_lineage.append(provenance)

        agent_ident = agent.name or str(agent.id)
        with logfire.span(
            f"agent {agent_ident}",
            agent_id=str(agent.id),
            agent_name=agent.name,
            agent_identifier=agent_ident,
        ):
            new_session_config = parent_session.config.model_copy(deep=True)
            new_session_config.mode = target_thread.mode
            new_session = Session(
                agent_id=agent.id,
                custom_name=name,
                config=new_session_config,
                status=SessionStatus.ACTIVE,
                provenance=provenance,
                lineage=inherited_lineage,
            )
            new_thread = Thread(
                custom_name=None,
                is_open=True,
                status=branch_res.status,
                events=sliced_events,
                mode=target_thread.mode,
                phase=target_thread.phase,
            )
            new_session.threads[new_thread.id] = new_thread
            agent.sessions[new_session.id] = new_session
            agent.touch()

            session_ident = new_session.name or str(new_session.id)
            with logfire.span(
                f"session {session_ident}",
                session_id=str(new_session.id),
                session_name=new_session.name,
                session_identifier=session_ident,
                parent_session_id=str(parent_session.id),
                operation="branch",
            ):
                try:
                    branch_from = branch_commit or "origin/main"
                    ws_mgr.create_session_workspace(new_session, agent, branch_from=branch_from)
                    ws_mgr.save_thread_events(
                        agent.id, new_session.id, new_thread.id, new_thread.events
                    )
                    ws_mgr.open_sync_pr(new_session, agent)

                    # Restore or provision mounted external repositories for the branched session
                    if new_session.config.repositories:
                        ext_mgr = get_external_repo_manager()
                        ext_cp = ws_mgr.load_thread_external_checkpoints(
                            agent.id, new_session.id, target_thread.id
                        ) or ws_mgr.load_thread_external_checkpoints(
                            agent.id, parent_session.id, target_thread.id
                        )
                        mount_paths = calculate_mount_paths(new_session.config.repositories)
                        for repo_cfg in new_session.config.repositories:
                            mount_name = mount_paths.get(repo_cfg.id, "repo")
                            rec_data = (
                                ext_cp.get("repositories", {}).get(repo_cfg.id)
                                if isinstance(ext_cp, dict)
                                else None
                            )
                            if rec_data:
                                record = MountedRepositoryCheckpointRecord.model_validate(rec_data)
                                ext_mgr.restore_working_copy_checkpoint(
                                    agent.id,
                                    new_session.id,
                                    record,
                                    parent_session_id=parent_session.id,
                                )
                            else:
                                ext_mgr.provision_session_working_copy(
                                    agent.id,
                                    new_session.id,
                                    repo_cfg,
                                    mount_name,
                                    parent_session_id=parent_session.id,
                                )
                except Exception:
                    logger.exception(
                        "Failed to initialize git workspace for branched session %s",
                        new_session.id,
                    )

                import asyncio

                from seamus.harness.runner import get_runner_registry

                registry = get_runner_registry()
                parent_runner = registry._runners.get(str(parent_session.id))
                runner = registry.get_runner(new_session, agent=agent)

                if runner.checkpointer is not None:
                    if parent_runner and parent_runner.checkpointer is not None:
                        for k_s, v_s in parent_runner.checkpointer.storage.items():
                            if k_s not in runner.checkpointer.storage:
                                runner.checkpointer.storage[k_s] = v_s
                        for k_w, v_w in parent_runner.checkpointer.writes.items():
                            if k_w not in runner.checkpointer.writes:
                                runner.checkpointer.writes[k_w] = v_w
                        for k_b, v_b in parent_runner.checkpointer.blobs.items():
                            if k_b not in runner.checkpointer.blobs:
                                runner.checkpointer.blobs[k_b] = v_b

                    # Ensure parent thread checkpoints are loaded from disk even after a restart
                    parent_keys = {str(target_thread.id), target_thread.id.hex}
                    if not (parent_keys & set(runner.checkpointer.storage.keys())):
                        try:
                            parent_dumps = ws_mgr.load_all_thread_checkpoints(
                                agent.id, parent_session.id
                            )
                            if isinstance(parent_dumps, list):
                                for dump in parent_dumps:
                                    if isinstance(dump, dict):
                                        runner.checkpointer.load_state(dump)
                        except Exception:
                            logger.debug(
                                "Unable to load parent checkpoints from disk for %s",
                                parent_session.id,
                                exc_info=True,
                            )
                        sql_saver = getattr(runner.checkpointer, "_sql_saver", None)
                        if sql_saver is not None:
                            sql_saver.load_thread_from_sql_sync(target_thread.id)

                    runner.checkpointer.copy_thread(str(target_thread.id), str(new_thread.id))
                    exclude_uid = (
                        branch_res.user_message_to_dispatch.id
                        if branch_res.user_message_to_dispatch is not None
                        else None
                    )
                    runner.checkpointer.rewind_thread_to_events(
                        str(new_thread.id),
                        sliced_events,
                        exclude_user_message_id=exclude_uid,
                    )
                    try:
                        ws_mgr.commit_checkpoint_changes(agent.id, new_session.id, new_thread.id)
                    except Exception:
                        logger.debug(
                            "Deferred git commit of branched checkpoints for %s",
                            new_session.id,
                            exc_info=True,
                        )

                if branch_res.should_resume:
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(
                            runner.resume_turn(
                                new_thread,
                                user_message=branch_res.user_message_to_dispatch,
                            )
                        )
                    except RuntimeError:
                        pass

                from seamus.persistence.backfill import persist_entities_to_sql_sync

                persist_entities_to_sql_sync(agent, new_session, list(new_session.threads.values()))
                return new_session

    def create_thread(
        self,
        agent_identifier: str,
        session_identifier: str,
        name: str | None = None,
        retained_skills: list[str] | None = None,
    ) -> Thread:
        """Create a new thread within the resolved session."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        self._ensure_thread_slug_unique(session, name, current_thread_id=None)

        agent_ident = agent.name or str(agent.id)
        session_ident = session.name or str(session.id)
        with logfire.span(
            f"agent {agent_ident}",
            agent_id=str(agent.id),
            agent_name=agent.name,
            agent_identifier=agent_ident,
        ):
            with logfire.span(
                f"session {session_ident}",
                session_id=str(session.id),
                session_name=session.name,
                session_identifier=session_ident,
                agent_id=str(agent.id),
            ):
                thread = session.create_thread(name=name, retained_skills=retained_skills)
                thread_ident = thread.name or str(thread.id)
                with logfire.span(
                    f"thread {thread_ident}",
                    thread_id=str(thread.id),
                    thread_name=thread.name,
                    thread_identifier=thread_ident,
                    session_id=str(session.id),
                    agent_id=str(agent.id),
                    operation="create",
                ):
                    agent.touch()
                    try:
                        get_workspace_manager().commit_session_config(session)
                    except Exception:
                        logger.exception(
                            "Failed to commit session thread creation for %s", session.id
                        )

                    from seamus.persistence.backfill import persist_entities_to_sql_sync

                    persist_entities_to_sql_sync(agent, session, list(session.threads.values()))
                    return thread

    def update_thread(
        self,
        agent_identifier: str,
        session_identifier: str,
        thread_identifier: str,
        name: str | None,
    ) -> Thread:
        """Update a thread's name with the full updated object."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
        self._ensure_thread_slug_unique(session, name, current_thread_id=thread.id)

        thread_ident = name or str(thread.id)
        with logfire.span(
            f"thread {thread_ident}",
            thread_id=str(thread.id),
            thread_name=name,
            thread_identifier=thread_ident,
            session_id=str(session.id),
            agent_id=str(agent.id),
            operation="update",
        ):
            thread.name = name
            thread.touch()
            session.touch()
            agent.touch()

            try:
                get_workspace_manager().commit_session_config(session)
            except Exception:
                logger.exception("Failed to commit session thread update for %s", session.id)

            from seamus.persistence.backfill import persist_entities_to_sql_sync

            persist_entities_to_sql_sync(agent, session, [thread])
            return thread

    def accept_thread(
        self,
        agent_identifier: str,
        session_identifier: str,
        thread_identifier: str,
    ) -> Thread:
        """Accept the active thread, merge its Sync PR, and spawn a new thread with a new PR."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)

        if not thread.is_open:
            raise ValueError(f"Thread '{thread_identifier}' is already closed.")

        agent_ident = agent.name or str(agent.id)
        session_ident = session.name or str(session.id)
        thread_ident = thread.name or str(thread.id)

        with logfire.span(
            f"thread {thread_ident}",
            thread_id=str(thread.id),
            thread_name=thread.name,
            thread_identifier=thread_ident,
            session_id=str(session.id),
            session_identifier=session_ident,
            agent_id=str(agent.id),
            agent_identifier=agent_ident,
            operation="accept",
        ):
            ws_mgr = get_workspace_manager()

            # 1. Close active plan if present (e.g. when accepting Sync PR in Plan/Execute)
            if session.active_plan_id:
                try:
                    artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)
                    PlanBuilder.close_plan(artifacts_dir, session.active_plan_id)
                    closed_plan_id = session.active_plan_id
                    session.active_plan_id = None
                    from seamus.harness.runner import get_runner_registry

                    runner = get_runner_registry()._runners.get(str(session.id))
                    if runner is not None:
                        runner.broadcaster.broadcast_sync(
                            {
                                "type": "ARTIFACT_CLOSED",
                                "artifact_id": closed_plan_id,
                                "kind": "plans",
                            }
                        )
                    ws_mgr.commit_checkpoint_changes(agent.id, session.id, thread.id)
                except Exception:
                    logger.exception(
                        "Failed to close active plan upon Sync PR accept for session %s",
                        session.id,
                    )

            # 2. Close current thread
            thread.is_open = False
            thread.touch()
            session.touch()
            agent.touch()

            # 3. Commit closed thread state to session branch
            try:
                ws_mgr.commit_session_config(session)
            except Exception:
                logger.exception(
                    "Failed to commit session config upon thread close for %s", session.id
                )

            # 4. Approve and merge active Sync PR into main
            try:
                ws_mgr.merge_sync_pr(session, agent)
            except Exception:
                logger.exception("Failed to merge Sync PR for session %s", session.id)

            # 5. Open a new thread on the same session branch (Plan mode resets to Discuss)
            new_thread = session.create_thread(mode=thread.mode, phase=None)
            session.touch()
            agent.touch()

            try:
                from seamus.harness.runner import get_runner_registry

                runner = get_runner_registry()._runners.get(str(session.id))
                if runner is not None:
                    runner.sync_sandbox_mounts(new_thread)
                    runner.broadcaster.broadcast_sync(
                        {
                            "type": "THREAD_TRANSITION",
                            "thread_id": str(new_thread.id),
                            "mode": new_thread.mode,
                            "phase": new_thread.phase,
                            "mode_label": new_thread.mode_label,
                            "active_plan_id": session.active_plan_id,
                            "auto_wake": False,
                        }
                    )
            except Exception:
                logger.exception("Failed to sync runner mounts after accept_thread")

            # 6. Commit session config with the new thread and open a renewed Sync PR
            try:
                ws_mgr.commit_session_config(session)
            except Exception:
                logger.exception("Failed to commit session config for new thread in %s", session.id)

            try:
                ws_mgr.open_sync_pr(session, agent)
            except Exception:
                logger.exception("Failed to open renewed Sync PR for session %s", session.id)

            from seamus.persistence.backfill import persist_entities_to_sql_sync

            persist_entities_to_sql_sync(agent, session, list(session.threads.values()))
            return new_thread

    def switch_session_mode(
        self,
        agent_identifier: str,
        session_identifier: str,
        mode: str,
    ) -> Session:
        """Switch the operational mode of a session by spawning a new thread in the target mode."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        if not session.is_active:
            raise ValueError(
                f"Cannot switch mode on inactive session '{session.id}' "
                f"(status: {session.status.value})."
            )

        target_mode, target_phase = normalize_mode_and_phase(mode, None)
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)

        from seamus.harness.runner import get_runner_registry

        runner = get_runner_registry()._runners.get(str(session.id))
        old_thread = session.get_open_thread()

        # Close active plan if one is open when switching modes
        if session.active_plan_id:
            closed_plan_id = session.active_plan_id
            PlanBuilder.close_plan(artifacts_dir, closed_plan_id)
            session.active_plan_id = None
            if runner is not None:
                runner.broadcaster.broadcast_sync(
                    {
                        "type": "ARTIFACT_CLOSED",
                        "artifact_id": closed_plan_id,
                        "kind": "plans",
                    }
                )

        # Close any open questionnaires or forms so the new mode thread starts unblocked
        if artifacts_dir.is_dir():
            resolver = ArtifactResolver(artifacts_dir)
            for art in resolver.list_artifacts():
                if not art.is_closed:
                    del_file = artifacts_dir / art.kind / art.name / "closed.json"
                    atomic_write_json(del_file, {"closed": True})
                    if runner is not None:
                        runner.broadcaster.broadcast_sync(
                            {
                                "type": "ARTIFACT_CLOSED",
                                "artifact_id": art.name,
                                "kind": art.kind,
                            }
                        )

        session.config.mode = target_mode
        new_thread = session.create_thread(mode=target_mode, phase=target_phase)
        session.touch()
        agent.touch()

        if runner is not None:
            runner.sync_sandbox_mounts(new_thread)
            runner.broadcaster.broadcast_sync(
                {
                    "type": "THREAD_TRANSITION",
                    "from_thread_id": str(old_thread.id),
                    "to_thread_id": str(new_thread.id),
                    "thread_id": str(new_thread.id),
                    "mode": new_thread.mode,
                    "phase": new_thread.phase,
                    "mode_label": new_thread.mode_label,
                    "active_plan_id": session.active_plan_id,
                    "auto_wake": False,
                }
            )

        try:
            ws_mgr.commit_checkpoint_changes(agent.id, session.id, old_thread.id)
            ws_mgr.commit_session_config(session)
        except Exception:
            logger.exception("Failed to commit session mode switch for %s", session.id)

        return session

    async def switch_session_mode_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        mode: str,
    ) -> Session:
        """Switch session mode, update SQL immediately, and enqueue Git/Gitea commits."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        if not session.is_active:
            raise ValueError(
                f"Cannot switch mode on inactive session '{session.id}' "
                f"(status: {session.status.value})."
            )

        target_mode, target_phase = normalize_mode_and_phase(mode, None)
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)

        from seamus.harness.runner import get_runner_registry

        runner = get_runner_registry()._runners.get(str(session.id))
        old_thread = session.get_open_thread()

        if session.active_plan_id:
            closed_plan_id = session.active_plan_id
            await asyncio.to_thread(PlanBuilder.close_plan, artifacts_dir, closed_plan_id)
            session.active_plan_id = None
            if runner is not None:
                await runner.broadcaster.broadcast(
                    {
                        "type": "ARTIFACT_CLOSED",
                        "artifact_id": closed_plan_id,
                        "kind": "plans",
                    }
                )

        if artifacts_dir.is_dir():
            resolver = ArtifactResolver(artifacts_dir)
            for art in await asyncio.to_thread(resolver.list_artifacts):
                if not art.is_closed:
                    del_file = artifacts_dir / art.kind / art.name / "closed.json"
                    await asyncio.to_thread(atomic_write_json, del_file, {"closed": True})
                    if runner is not None:
                        await runner.broadcaster.broadcast(
                            {
                                "type": "ARTIFACT_CLOSED",
                                "artifact_id": art.name,
                                "kind": art.kind,
                            }
                        )

        session.config.mode = target_mode
        new_thread = session.create_thread(mode=target_mode, phase=target_phase)
        session.touch()
        agent.touch()

        if runner is not None:
            runner.sync_sandbox_mounts(new_thread)
            await runner.broadcaster.broadcast(
                {
                    "type": "THREAD_TRANSITION",
                    "from_thread_id": str(old_thread.id),
                    "to_thread_id": str(new_thread.id),
                    "thread_id": str(new_thread.id),
                    "mode": new_thread.mode,
                    "phase": new_thread.phase,
                    "mode_label": new_thread.mode_label,
                    "active_plan_id": session.active_plan_id,
                    "auto_wake": False,
                }
            )

        from uuid import uuid4

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            for th in (old_thread, new_thread):
                await sql_repo.upsert_thread(
                    conn,
                    thread_id=th.id,
                    session_id=session.id,
                    custom_name=th.custom_name,
                    daemon_name=th.daemon_name,
                    mode=th.mode.value if hasattr(th.mode, "value") else str(th.mode),
                    phase=(
                        th.phase.value
                        if th.phase is not None and hasattr(th.phase, "value")
                        else (str(th.phase) if th.phase is not None else None)
                    ),
                    status=th.status.value,
                    is_open=th.is_open,
                    exchange_count=th.exchange_count,
                    active_skills_json=list(th.active_skills),
                    todos_json=[t.model_dump(mode="json") for t in th.todos],
                    created_at=th.created_at,
                    touched_at=th.last_touched_at,
                )
            op_uid = uuid4().hex
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.COMMIT_STATE_SNAPSHOT,
                idempotency_key=f"mode-snap:{session.id}:{op_uid}",
                payload_json={
                    "agent_id": str(agent.id),
                    "session_id": str(session.id),
                    "thread_id": str(old_thread.id),
                },
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.COMMIT_SESSION_CONFIG,
                idempotency_key=f"mode-cfg:{session.id}:{op_uid}",
                payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
            )
        get_outbox_worker().notify()
        return session

    @staticmethod
    def _read_local_json_text(repo_dir: Any, *rel_paths: str) -> str | None:
        """Read the first existing valid JSON file from a local workspace Path."""
        if not isinstance(repo_dir, Path) or not repo_dir.is_dir():
            return None
        for rel in rel_paths:
            candidate = repo_dir / rel
            if candidate.is_file():
                try:
                    raw = candidate.read_text(encoding="utf-8")
                    json.loads(raw)
                    return raw
                except Exception:
                    continue
        return None

    def hydrate_from_gitea(self) -> None:
        """Discover existing agent organizations from Gitea and reconstruct domain entities."""
        ws_mgr = get_workspace_manager()
        client = ws_mgr.client
        if not ws_mgr.settings.enabled:
            self._hydrated = True
            return
        if not client.is_healthy():
            return

        with self._hydration_lock:
            try:
                sync_fn = getattr(ws_mgr, "sync_unpushed_local_commits", None)
                if callable(sync_fn):
                    with logfire.span("sync unpushed local workspace commits"):
                        sync_fn()
            except Exception:
                logger.debug("Best-effort sync of unpushed commits skipped", exc_info=True)

            try:
                orgs = client.list_orgs()
                for org in orgs:
                    org_name = org.get("name") or org.get("username") or ""
                    # Filter for agent-<uuid> and strictly exclude prefixed orgs
                    # (e.g. archived-agent-...)
                    if not org_name.startswith("agent-"):
                        continue
                    agent_id_str = org_name[len("agent-") :]
                    agent_id = parse_uuid(agent_id_str)
                    if agent_id is None or agent_id in self._agents:
                        continue

                    agent_dir = ws_mgr.get_agent_workspace_path(agent_id)
                    main_raw = (
                        self._read_local_json_text(
                            agent_dir, "agent/config/config.json", "config/config.json"
                        )
                        or client.get_file_content(
                            "agent", "main", "agent/config/config.json", owner=org_name
                        )
                        or client.get_file_content(
                            "agent", "main", "config/config.json", owner=org_name
                        )
                    )
                    if not main_raw and isinstance(agent_dir, Path):
                        cloned_agent_dir = ws_mgr.ensure_local_repo_clone(
                            org_name, "agent", agent_dir
                        )
                        main_raw = self._read_local_json_text(
                            cloned_agent_dir, "agent/config/config.json", "config/config.json"
                        )
                    if not main_raw:
                        continue
                    try:
                        from seamus.vault.interpolator import strip_secret_versions

                        agent_payload = json.loads(main_raw)
                        agent_config = AgentConfig.model_validate(
                            strip_secret_versions(agent_payload.get("config", {}))
                        )
                        created_at_str = agent_payload.get("created_at")
                        agent_created_at = (
                            datetime.fromisoformat(created_at_str)
                            if created_at_str
                            else datetime.now(UTC)
                        )
                        agent = Agent(
                            id=agent_id,
                            custom_name=(
                                agent_payload.get("custom_name") or agent_payload.get("name")
                            ),
                            generated_name=agent_payload.get("generated_name"),
                            config=agent_config,
                            created_at=agent_created_at,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to reconstruct agent from org %s agent repo", org_name
                        )
                        continue

                    org_repos = client.list_org_repos(org_name)
                    has_unarchived_session_repos = False
                    for repo in org_repos:
                        if repo.get("archived") is True:
                            continue
                        repo_name = repo.get("name", "")
                        if not repo_name.startswith("session-"):
                            continue
                        session_id_str = repo_name[len("session-") :]
                        session_id = parse_uuid(session_id_str)
                        if session_id is None:
                            continue
                        has_unarchived_session_repos = True

                        session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
                        local_session_raw = self._read_local_json_text(
                            session_dir, "agent/config/config.json", "config/config.json"
                        )
                        gitea_session_raw = client.get_file_content(
                            repo_name, "main", "agent/config/config.json", owner=org_name
                        ) or client.get_file_content(
                            repo_name, "main", "config/config.json", owner=org_name
                        )
                        session_raw = local_session_raw or gitea_session_raw
                        if not session_raw and isinstance(session_dir, Path):
                            cloned_dir = ws_mgr.ensure_local_repo_clone(
                                org_name, repo_name, session_dir
                            )
                            session_raw = self._read_local_json_text(
                                cloned_dir, "agent/config/config.json", "config/config.json"
                            )
                        if not session_raw:
                            logger.warning(
                                "Skipping unhydratable session repository %s/%s "
                                "without fabricating replacement",
                                org_name,
                                repo_name,
                            )
                            continue
                        try:
                            session_payload = json.loads(session_raw)
                            persisted_config = session_payload.get("config", {})
                            from seamus.vault.parser import find_secret_references

                            loaded_secret_versions: dict[str, int] = {}
                            for _, ref in find_secret_references(
                                json.dumps(persisted_config), allow_version=True
                            ):
                                if ref.version is not None:
                                    loaded_secret_versions[f"{ref.normalized_path}:{ref.field}"] = (
                                        ref.version
                                    )
                            session_config = AgentConfig.model_validate(
                                strip_secret_versions(persisted_config)
                            )
                            session_created_at_str = session_payload.get("created_at")
                            session_created_at = (
                                datetime.fromisoformat(session_created_at_str)
                                if session_created_at_str
                                else datetime.now(UTC)
                            )
                            status_val = session_payload.get("status", "ACTIVE")
                            session_status = (
                                SessionStatus(status_val)
                                if status_val in SessionStatus.__members__
                                else SessionStatus.ACTIVE
                            )
                            provenance_data = session_payload.get("provenance")
                            provenance = (
                                SessionBranchProvenance.model_validate(provenance_data)
                                if provenance_data
                                else None
                            )
                            lineage_data = session_payload.get("lineage")
                            lineage = (
                                [
                                    SessionBranchProvenance.model_validate(entry)
                                    for entry in lineage_data
                                ]
                                if isinstance(lineage_data, list)
                                else ([provenance] if provenance else [])
                            )
                            session = Session(
                                id=session_id,
                                agent_id=agent.id,
                                custom_name=(
                                    session_payload.get("custom_name")
                                    or session_payload.get("name")
                                ),
                                daemon_name=session_payload.get("daemon_name"),
                                config=session_config,
                                status=session_status,
                                active_plan_id=session_payload.get("active_plan_id"),
                                secret_versions=loaded_secret_versions,
                                provenance=provenance,
                                lineage=lineage,
                                created_at=session_created_at,
                            )

                            session_repaired = False
                            threads_data = session_payload.get("threads", [])
                            for t_data in threads_data:
                                t_id = parse_uuid(t_data.get("id"))
                                if t_id is None:
                                    continue
                                t_created_at_str = t_data.get("created_at")
                                t_created_at = (
                                    datetime.fromisoformat(t_created_at_str)
                                    if t_created_at_str
                                    else datetime.now(UTC)
                                )
                                status_str = t_data.get("status", "AWAITING_USER")
                                status_enum = (
                                    AgentStatus(status_str)
                                    if status_str in AgentStatus.__members__
                                    else AgentStatus.AWAITING_USER
                                )
                                t_mode, t_phase = normalize_mode_and_phase(
                                    t_data.get("mode"),
                                    t_data.get("phase"),
                                )
                                thread = Thread(
                                    id=t_id,
                                    custom_name=t_data.get("custom_name") or t_data.get("name"),
                                    daemon_name=t_data.get("daemon_name"),
                                    exchange_count=int(t_data.get("exchange_count", 0)),
                                    is_open=bool(t_data.get("is_open", False)),
                                    status=status_enum,
                                    mode=t_mode,
                                    phase=t_phase,
                                    created_at=t_created_at,
                                )

                                # Hydrate thread events from both Gitea and local workspace,
                                # preferring whichever captured more turn progress before restart.
                                gitea_events: list[Any] = []
                                events_raw = client.get_file_content(
                                    repo_name,
                                    "main",
                                    f"agent/state/threads/{thread.id}/events.json",
                                    owner=org_name,
                                )
                                if events_raw:
                                    try:
                                        events_data = json.loads(events_raw)
                                        if isinstance(events_data, list):
                                            gitea_events = [
                                                parse_stored_event(ev) for ev in events_data
                                            ]
                                    except Exception:
                                        logger.exception(
                                            "Failed to parse events for thread %s in repo %s",
                                            thread.id,
                                            repo_name,
                                        )

                                local_events: list[Any] = []
                                try:
                                    loaded_local = ws_mgr.load_thread_events(
                                        agent.id, session.id, thread.id
                                    )
                                    if isinstance(loaded_local, list):
                                        local_events = loaded_local
                                except Exception:
                                    pass

                                thread.events = (
                                    local_events
                                    if len(local_events) >= len(gitea_events) and local_events
                                    else gitea_events
                                )

                                # Self-heal missing AG-UI events from LangGraph checkpoints.json
                                cp_err: str | None = None
                                try:
                                    if (
                                        isinstance(session_dir, Path)
                                        and not (session_dir / ".git").exists()
                                    ):
                                        ws_mgr.ensure_local_repo_clone(
                                            org_name, repo_name, session_dir
                                        )
                                    cp_dump = ws_mgr.load_thread_checkpoints(
                                        agent.id, session.id, thread.id
                                    )
                                    if not isinstance(cp_dump, dict):
                                        cp_raw = client.get_file_content(
                                            repo_name,
                                            "main",
                                            f"agent/state/threads/{thread.id}/checkpoints.json",
                                            owner=org_name,
                                        )
                                        if cp_raw:
                                            parsed_cp = json.loads(cp_raw)
                                            if isinstance(parsed_cp, dict):
                                                cp_dump = parsed_cp
                                    if isinstance(cp_dump, dict) and cp_dump.get("storage"):
                                        temp_saver = MemorySaver()
                                        from seamus.persistence.checkpointer import (
                                            GitCheckpointSaver,
                                        )

                                        GitCheckpointSaver.load_state(
                                            temp_saver,  # type: ignore[arg-type]
                                            cp_dump,
                                        )
                                        cp_msgs = resolve_checkpoint_messages(
                                            temp_saver, str(thread.id)
                                        )
                                        cp_err = get_head_checkpoint_error(
                                            temp_saver, str(thread.id)
                                        )
                                    else:
                                        from seamus.persistence.sql_checkpointer import (
                                            AsyncSqlCheckpointSaver,
                                        )

                                        sql_temp = AsyncSqlCheckpointSaver()
                                        loaded_sql = sql_temp.load_thread_from_sql_sync(thread.id)
                                        if loaded_sql > 0:
                                            cp_msgs = resolve_checkpoint_messages(
                                                sql_temp._cache, str(thread.id)
                                            )
                                            cp_err = get_head_checkpoint_error(
                                                sql_temp._cache, str(thread.id)
                                            )
                                        else:
                                            cp_msgs = []
                                    if cp_msgs or cp_err:
                                        reconciled, ev_changed = (
                                            reconstruct_agui_events_from_messages(
                                                cp_msgs,
                                                thread.events,
                                                thread_id=thread.id.hex,
                                                error_message=cp_err,
                                            )
                                        )
                                        if ev_changed:
                                            thread.events = [
                                                parse_stored_event(ev) for ev in reconciled
                                            ]
                                            session_repaired = True
                                            if (
                                                isinstance(session_dir, Path)
                                                and (session_dir / ".git").exists()
                                            ):
                                                ws_mgr.save_thread_events(
                                                    agent.id,
                                                    session.id,
                                                    thread.id,
                                                    thread.events,
                                                )
                                                ws_mgr.save_thread_messages(
                                                    agent.id,
                                                    session.id,
                                                    thread.id,
                                                    format_readable_messages(cp_msgs),
                                                )
                                except Exception:
                                    logger.debug(
                                        "Checkpoint-to-events reconciliation skipped for %s",
                                        thread.id,
                                        exc_info=True,
                                    )

                                # Reconcile thread & session status across abrupt restarts
                                if thread.is_open:
                                    has_terminal_err = bool(cp_err) or any(
                                        str(
                                            getattr(ev, "type", None)
                                            or (ev.get("type") if isinstance(ev, dict) else "")
                                        ).upper()
                                        in ("RUN_ERROR", "EVENTTYPE.RUN_ERROR")
                                        for ev in thread.events[-2:]
                                    )
                                    thread_state_dir = ws_mgr.get_thread_state_dir(
                                        agent.id, session.id, thread.id
                                    )
                                    has_pending_wait = (
                                        isinstance(thread_state_dir, Path)
                                        and (thread_state_dir / "pending_wait.json").is_file()
                                    )

                                    if has_terminal_err or session.status == SessionStatus.FAILED:
                                        if thread.status != AgentStatus.ERROR:
                                            thread.status = AgentStatus.ERROR
                                            session_repaired = True
                                        if session.status == SessionStatus.ACTIVE:
                                            session.status = SessionStatus.FAILED
                                            session_repaired = True
                                    elif has_pending_wait:
                                        if thread.status != AgentStatus.AWAITING_USER:
                                            thread.status = AgentStatus.AWAITING_USER
                                            session_repaired = True
                                    elif thread.status in (
                                        AgentStatus.AWAITING_LLM,
                                        AgentStatus.EXECUTING_TOOL,
                                    ):
                                        if session.status == SessionStatus.ACTIVE:
                                            item = (agent.id, session.id, thread.id)
                                            if item not in self._interrupted_resumptions:
                                                self._interrupted_resumptions.append(item)
                                        else:
                                            thread.status = AgentStatus.AWAITING_USER
                                            session_repaired = True

                                session.threads[thread.id] = thread

                            open_thread = session.get_open_thread()
                            if (
                                session_repaired
                                and isinstance(session_dir, Path)
                                and (session_dir / ".git").exists()
                            ):
                                try:
                                    ws_mgr.write_session_config_file(session)
                                    ws_mgr.commit_checkpoint_changes(
                                        agent.id, session.id, open_thread.id
                                    )
                                except Exception:
                                    logger.debug(
                                        "Deferred git commit of repaired state for %s",
                                        session.id,
                                        exc_info=True,
                                    )
                            agent.sessions[session.id] = session
                        except Exception:
                            logger.exception(
                                "Failed to reconstruct session from repo %s", repo_name
                            )
                            continue

                    if not agent.sessions and not has_unarchived_session_repos:
                        agent.create_session(name=None)

                    self._agents[agent.id] = agent
                    logger.info(
                        "Hydrated agent %s with %d sessions from Gitea org %s",
                        agent.id,
                        len(agent.sessions),
                        org_name,
                    )
                self._hydrated = True
            except Exception:
                logger.exception("Failed during Gitea store hydration")

    async def resume_interrupted_sessions(self) -> int:
        """Resume any ACTIVE sessions hydrated mid-turn after an abrupt container restart."""
        if not self._interrupted_resumptions:
            return 0

        from seamus.harness.messages import aggregate_events_to_chat_messages
        from seamus.harness.runner import get_runner_registry

        pending = list(self._interrupted_resumptions)
        self._interrupted_resumptions.clear()
        resumed = 0
        ws_mgr = get_workspace_manager()
        registry = get_runner_registry()

        for agent_id, session_id, thread_id in pending:
            agent = self._agents.get(agent_id)
            if agent is None:
                continue
            session = agent.sessions.get(session_id)
            if session is None or not session.is_active:
                continue
            thread = session.threads.get(thread_id)
            if (
                thread is None
                or not thread.is_open
                or thread.status not in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL)
            ):
                continue

            try:
                runner = registry.get_runner(session, agent=agent)
                if runner._active_task is not None and not runner._active_task.done():
                    continue

                state = runner._agent.graph.get_state(
                    {"configurable": {"thread_id": thread.id.hex}}
                )
                has_next = bool(state and getattr(state, "next", None))
                if has_next:
                    logger.info(
                        "Resuming interrupted session %s thread %s at pending nodes %s",
                        session.id,
                        thread.id,
                        state.next,
                    )
                    await runner.resume_turn(thread, user_message=None)
                    resumed += 1
                    continue

                chat_msgs = aggregate_events_to_chat_messages(thread.events)
                cp_msgs = state.values.get("messages", []) if state and state.values else []
                cp_ids = {
                    str(getattr(m, "id", "")) for m in cp_msgs if getattr(m, "id", None) is not None
                }
                last_u = next((m for m in reversed(chat_msgs) if m.role == "user"), None)
                tail_msg = chat_msgs[-1] if chat_msgs else None
                tail_incomplete_asst = bool(
                    tail_msg is not None
                    and tail_msg.role == "assistant"
                    and (
                        any(tc.status != "done" for tc in (tail_msg.toolCalls or []))
                        or not (tail_msg.text or "").strip()
                    )
                )
                needs_user_replay = last_u is not None and (
                    (tail_msg is not None and tail_msg.role == "user")
                    or last_u.id not in cp_ids
                    or tail_incomplete_asst
                )
                if needs_user_replay and last_u is not None:
                    # Trim any uncheckpointed partial assistant events emitted after last_u
                    last_u_end_idx: int | None = None
                    for ev_i, ev in enumerate(thread.events):
                        mid = getattr(ev, "message_id", None) or (
                            ev.get("message_id") if isinstance(ev, dict) else None
                        )
                        eid = getattr(ev, "id", None) or (
                            ev.get("id") if isinstance(ev, dict) else None
                        )
                        if str(mid or "") == last_u.id or str(eid or "") == last_u.id:
                            last_u_end_idx = ev_i
                    if last_u_end_idx is not None and last_u_end_idx + 1 < len(thread.events):
                        thread.events = list(thread.events[: last_u_end_idx + 1])
                        ws_mgr.save_thread_events(agent.id, session.id, thread.id, thread.events)
                        if runner.checkpointer is not None:
                            runner.checkpointer.rewind_thread_to_events(
                                thread.id.hex, thread.events
                            )

                    user_msg = UserMessage(
                        id=last_u.id,
                        role="user",
                        content=[TextInputContent(text=last_u.text or "")],
                    )
                    logger.info(
                        "Resuming interrupted session %s thread %s from user message %s",
                        session.id,
                        thread.id,
                        last_u.id,
                    )
                    await runner.resume_turn(thread, user_message=user_msg)
                    resumed += 1
                else:
                    # Checkpoint already completed the final assistant message prior to crash
                    thread.status = AgentStatus.AWAITING_USER
                    thread.touch()
                    session.touch()
                    ws_mgr.commit_session_config(session)
            except Exception:
                logger.exception(
                    "Failed to resume interrupted session %s thread %s",
                    session_id,
                    thread_id,
                )
        return resumed


_GLOBAL_STORE: HarnessStore | None = None


def get_harness_store() -> HarnessStore:
    """Return the singleton instance of HarnessStore, hydrating when Gitea is ready."""
    global _GLOBAL_STORE
    if _GLOBAL_STORE is None:
        _GLOBAL_STORE = HarnessStore()
    if not _GLOBAL_STORE._hydrated:
        _GLOBAL_STORE.ensure_hydrated()
    return _GLOBAL_STORE


def reset_harness_store(store: HarnessStore | None = None) -> HarnessStore:
    """Reset the global singleton store (useful in tests)."""
    global _GLOBAL_STORE
    if store is not None:
        store._hydrated = True
    _GLOBAL_STORE = store
    return get_harness_store()
