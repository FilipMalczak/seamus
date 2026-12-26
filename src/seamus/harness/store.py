"""In-memory repository store for agents, sessions, and threads with Gitea Git persistence."""

import asyncio
import json
import logging
import shutil
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import logfire
from ag_ui.core.types import TextInputContent, UserMessage
from langgraph.checkpoint.memory import MemorySaver

from seamus.config.models import AgentConfig
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import (
    Agent,
    AgentStatus,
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
    comment_sort_key,
)
from seamus.domain.modes import ModeName, normalize_mode_and_phase
from seamus.domain.repositories import MountedRepositoryCheckpointRecord
from seamus.domain.resolution import (
    EntityNotFoundError,
    parse_uuid,
    resolve_attempt,
    resolve_session,
    resolve_thread,
)
from seamus.harness.artifacts import ArtifactResolver, PlanBuilder
from seamus.harness.comments import (
    SORT_ORDER_STEP,
    compute_insertion_neighbors,
    midpoint_sort_order,
    needs_renumber,
)
from seamus.persistence import (
    atomic_write_json,
    calculate_mount_paths,
    format_readable_messages,
    get_external_repo_manager,
    get_head_checkpoint_error,
    get_thread_seed_messages,
    get_workspace_manager,
    parse_stored_event,
    reconstruct_agui_events_from_messages,
    resolve_checkpoint_messages,
    strip_seed_prefix,
)

logger = logging.getLogger(__name__)


def _build_credentials_snapshot_dict(config: AgentConfig) -> dict[str, Any]:
    """Serialize resolved non-secret credential metadata snapshot for SQL storage."""
    from seamus.credentials.resolver import build_credential_snapshot

    return build_credential_snapshot(config).model_dump(mode="json", by_alias=True)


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
        self._cold_loaded_threads: OrderedDict[UUID, tuple[UUID, UUID]] = OrderedDict()
        self._cold_thread_limit: int = 64

    def ensure_hydrated(self) -> bool:
        """Hydrate store from SQL if seeded, otherwise fall back to legacy Gitea hydration."""
        if self._hydrated:
            return True
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            sql_repo = SqlPersistenceRepository()
            if _run_coro_sync(sql_repo.count_agents()) > 0:
                if _run_coro_sync(self.hydrate_from_sql()):
                    return True
        except Exception:
            logger.debug(
                "SQL check in ensure_hydrated failed; falling back to Gitea", exc_info=True
            )
        with self._hydration_lock:
            if self._hydrated:
                return True
            self.hydrate_from_gitea()
            return self._hydrated

    def _evict_session_cold_threads(self, session: Session) -> None:
        for th in session.all_threads().values():
            self._cold_loaded_threads.pop(th.id, None)

    def _touch_cold_thread(self, agent_id: UUID, session_id: UUID, thread_id: UUID) -> None:
        self._cold_loaded_threads[thread_id] = (agent_id, session_id)
        self._cold_loaded_threads.move_to_end(thread_id)
        while len(self._cold_loaded_threads) > self._cold_thread_limit:
            oldest_tid, (old_aid, old_sid) = self._cold_loaded_threads.popitem(last=False)
            if oldest_tid == thread_id:
                continue
            old_agent = self._agents.get(old_aid)
            old_sess = old_agent.sessions.get(old_sid) if old_agent is not None else None
            if old_sess is None:
                continue
            referenced = {
                t.parent_thread_id
                for t in old_sess.head_attempt.threads.values()
                if t.is_open and t.parent_thread_id is not None
            }
            if oldest_tid in referenced:
                continue
            old_th = old_sess.all_threads().get(oldest_tid)
            if old_th is not None and not old_th.is_open:
                old_th.events.clear()
                old_th.events_loaded = False

    async def _reconcile_thread_events_from_sql_checkpoints(
        self,
        sql_repo: Any,
        thread: Thread,
        *,
        existing_rows: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        """Heal truncated SQL ``thread_events`` from authoritative SQL checkpoints."""
        if not thread.is_open or thread.parent_thread_id is not None:
            return
        from seamus.persistence.events import serialize_event_for_storage
        from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver

        sql_saver = AsyncSqlCheckpointSaver()
        loaded_sql = await sql_saver.load_thread_from_sql(thread.id)
        if loaded_sql <= 0:
            return
        cp_msgs = resolve_checkpoint_messages(sql_saver._cache, str(thread.id))
        _, seed_msgs = get_thread_seed_messages(sql_saver._cache, str(thread.id))
        own_cp_msgs = strip_seed_prefix(cp_msgs, seed_msgs) if seed_msgs else cp_msgs
        cp_err = get_head_checkpoint_error(sql_saver._cache, str(thread.id))
        if not (own_cp_msgs or cp_err):
            return
        reconciled, ev_changed = reconstruct_agui_events_from_messages(
            own_cp_msgs,
            thread.events,
            thread_id=thread.id.hex,
            error_message=cp_err,
        )
        if not ev_changed:
            return

        anchor_by_idx: dict[int, tuple[str | None, str | None]] = {}
        if existing_rows:
            for idx, er in enumerate(existing_rows):
                anchor_by_idx[idx] = (er.get("git_commit_sha"), er.get("checkpoint_id"))

        from sqlalchemy import select

        from seamus.persistence.db.tables import lg_checkpoints_table
        from seamus.persistence.sql_checkpointer import _thread_id_variants

        t_keys = _thread_id_variants(thread.id)
        async with sql_repo.db.connection() as conn:
            cp_meta_rows = (
                await conn.execute(
                    select(
                        lg_checkpoints_table.c.checkpoint_id,
                        lg_checkpoints_table.c.git_commit_sha,
                    )
                    .where(lg_checkpoints_table.c.thread_id.in_(t_keys))
                    .order_by(lg_checkpoints_table.c.created_at.asc())
                )
            ).all()

        id_to_anchor: dict[str, tuple[str | None, str | None]] = {}
        running_sha: str | None = None
        for r in cp_meta_rows:
            cp_id = str(r._mapping["checkpoint_id"])
            cp_sha = str(r._mapping["git_commit_sha"]) if r._mapping["git_commit_sha"] else None
            if cp_sha:
                running_sha = cp_sha
            msgs = resolve_checkpoint_messages(sql_saver._cache, str(thread.id), cp_id)
            for m_idx, msg in enumerate(msgs):
                m_keys: list[str] = []
                m_id = msg.get("id") if isinstance(msg, dict) else getattr(msg, "id", None)
                if m_id:
                    m_keys.append(str(m_id))
                tc_id = (
                    msg.get("tool_call_id")
                    if isinstance(msg, dict)
                    else getattr(msg, "tool_call_id", None)
                )
                if tc_id:
                    m_keys.append(str(tc_id))
                tcs = (
                    msg.get("tool_calls")
                    if isinstance(msg, dict)
                    else getattr(msg, "tool_calls", None)
                ) or []
                for tc in tcs:
                    if isinstance(tc, dict) and tc.get("id"):
                        m_keys.append(str(tc["id"]))
                for k in m_keys:
                    if k not in id_to_anchor:
                        id_to_anchor[k] = (running_sha, cp_id)
                    elif cp_sha is not None and m_idx == len(msgs) - 1:
                        id_to_anchor[k] = (cp_sha, cp_id)

        thread.events = [parse_stored_event(ev) for ev in reconciled]
        thread.persisted_event_count = len(thread.events)
        curr_sha: str | None = None
        curr_cp: str | None = None
        rows = []
        for idx, ev in enumerate(thread.events):
            ev_type, payload = serialize_event_for_storage(ev)
            existing_sha, existing_cp = anchor_by_idx.get(idx, (None, None))
            mapped_sha: str | None = None
            mapped_cp: str | None = None
            for attr in ("message_id", "messageId", "tool_call_id", "toolCallId", "id"):
                val = getattr(ev, attr, None)
                if val is None and isinstance(ev, dict):
                    val = ev.get(attr)
                if val and str(val) in id_to_anchor:
                    m_sha, m_cp = id_to_anchor[str(val)]
                    mapped_sha = m_sha or mapped_sha
                    mapped_cp = m_cp or mapped_cp
            curr_sha = existing_sha or mapped_sha or curr_sha
            curr_cp = existing_cp or mapped_cp or curr_cp
            rows.append((idx, ev_type, payload, curr_sha, curr_cp))
        async with sql_repo.db.transaction() as conn:
            await sql_repo.replace_thread_events(conn, thread_id=thread.id, events=rows)

    async def ensure_thread_events_loaded(self, session: Session, thread_id: UUID) -> None:
        """Lazily hydrate ``thread_id`` (and any ``parent_thread_id`` ancestors) from SQL."""
        all_threads = session.all_threads()
        visited: set[UUID] = set()
        chain: list[Thread] = []
        curr_id: UUID | None = thread_id
        while curr_id is not None and curr_id not in visited:
            visited.add(curr_id)
            th = all_threads.get(curr_id)
            if th is None:
                break
            chain.append(th)
            curr_id = th.parent_thread_id

        if not chain:
            return

        need_load = [th for th in reversed(chain) if not th.events_loaded]
        need_comments = [th for th in reversed(chain) if not th.comments_loaded]
        if need_load or need_comments:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            sql_repo = SqlPersistenceRepository()
            for th in need_load:
                ev_rows = await sql_repo.get_thread_events(th.id)
                th.events = [parse_stored_event(er["payload_json"]) for er in ev_rows]
                th.persisted_event_count = max(th.persisted_event_count, len(th.events))
                th.events_loaded = True
                if th.is_open and th.parent_thread_id is None:
                    await self._reconcile_thread_events_from_sql_checkpoints(
                        sql_repo, th, existing_rows=ev_rows
                    )
            for th in need_comments:
                comment_rows = await sql_repo.list_thread_comments(th.id)
                th.comments = [ThreadComment.model_validate(row) for row in comment_rows]
                th.comments_loaded = True

        for th in chain:
            if not th.is_open:
                self._touch_cold_thread(session.agent_id, session.id, th.id)

    def ensure_thread_events_loaded_sync(self, session: Session, thread_id: UUID) -> None:
        """Synchronously hydrate ``thread_id`` and its parent slice ancestors from SQL."""
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        try:
            _run_coro_sync(self.ensure_thread_events_loaded(session, thread_id))
        except Exception:
            logger.debug("Sync lazy load failed for thread %s", thread_id, exc_info=True)

    async def hydrate_from_sql(self) -> bool:
        """Hydrate store directly from PostgreSQL/SQLite without crawling Gitea."""
        from seamus.domain.entities import (
            Agent,
            AgentStatus,
            Attempt,
            AttemptProvenance,
            AttemptStatus,
            AttemptTrigger,
            Session,
            SessionBranchProvenance,
            SessionStatus,
            Thread,
            TodoItem,
            deterministic_legacy_attempt_id,
        )
        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        agents_rows, sessions_rows, threads_rows = await sql_repo.load_all_active_entities()
        attempts_rows = await sql_repo.load_all_active_attempts()

        threads_by_session: dict[UUID, list[dict[str, Any]]] = {}
        for tr in threads_rows:
            threads_by_session.setdefault(tr["session_id"], []).append(tr)

        attempts_by_session: dict[UUID, list[dict[str, Any]]] = {}
        for atr in attempts_rows:
            attempts_by_session.setdefault(atr["session_id"], []).append(atr)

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
                position=int(ar["position"]),
                config=AgentConfig.model_validate(ar["config_json"]),
                created_at=ar["created_at"],
                last_touched_at=ar["updated_at"],
                metadata=EntityMetadata.model_validate(ar.get("metadata_json") or {}),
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
                session_status = SessionStatus(sr["status"])
                raw_attempts = attempts_by_session.get(s_id, [])
                hydrated_attempts: dict[UUID, Attempt] = {}
                if raw_attempts:
                    for atr in raw_attempts:
                        att_id: UUID = atr["id"]
                        att_prov = (
                            AttemptProvenance.model_validate(atr["provenance_json"])
                            if atr.get("provenance_json")
                            else None
                        )
                        att = Attempt(
                            id=att_id,
                            session_id=s_id,
                            index=int(atr["index"]),
                            parent_attempt_id=atr.get("parent_attempt_id"),
                            created_at=atr["created_at"],
                            last_touched_at=atr["touched_at"],
                            status=AttemptStatus(atr["status"]),
                            trigger=AttemptTrigger(atr["trigger"]),
                            trigger_reason=atr.get("trigger_reason"),
                            failure_reason=atr.get("failure_reason"),
                            config=AgentConfig.model_validate(atr["config_json"]),
                            active_plan_id=atr.get("active_plan_id"),
                            secret_versions=dict(atr.get("secret_versions_json") or {}),
                            provenance=att_prov,
                            tip_commit=atr.get("tip_commit"),
                        )
                        hydrated_attempts[att_id] = att
                else:
                    legacy_att_id = deterministic_legacy_attempt_id(s_id)
                    if session_status == SessionStatus.KILLED:
                        legacy_status = AttemptStatus.ABANDONED
                    elif session_status == SessionStatus.FAILED:
                        legacy_status = AttemptStatus.FAILED
                    else:
                        legacy_status = AttemptStatus.ACTIVE
                    hydrated_attempts[legacy_att_id] = Attempt(
                        id=legacy_att_id,
                        session_id=s_id,
                        index=1,
                        parent_attempt_id=None,
                        created_at=sr["created_at"],
                        last_touched_at=sr["touched_at"],
                        status=legacy_status,
                        trigger=AttemptTrigger.INITIAL,
                        config=AgentConfig.model_validate(sr["config_json"]),
                        active_plan_id=sr["active_plan_id"],
                    )

                head_attempt_id = sr.get("head_attempt_id")
                if head_attempt_id not in hydrated_attempts:
                    head_attempt_id = max(
                        hydrated_attempts.values(), key=lambda a: (a.index, a.created_at)
                    ).id

                session = Session(
                    id=s_id,
                    agent_id=a_id,
                    custom_name=sr["custom_name"],
                    daemon_name=sr["daemon_name"],
                    status=session_status,
                    paused=bool(sr.get("paused", False)),
                    pinned=bool(sr.get("pinned", False)),
                    position=int(sr.get("position") or 0),
                    provenance=prov,
                    lineage=lineage,
                    past_ids=[UUID(str(pid)) for pid in (sr.get("past_ids_json") or [])],
                    attempts=hydrated_attempts,
                    head_attempt_id=head_attempt_id,
                    created_at=sr["created_at"],
                    last_touched_at=sr["touched_at"],
                    metadata=EntityMetadata.model_validate(sr.get("metadata_json") or {}),
                )
                hot_parent_ids: list[UUID] = []
                for tr in threads_by_session.get(s_id, []):
                    t_id: UUID = tr["id"]
                    target_att_id = tr.get("attempt_id")
                    target_att = (
                        session.attempts.get(target_att_id) if target_att_id is not None else None
                    ) or session.head_attempt
                    is_hot = (
                        session_status == SessionStatus.ACTIVE
                        and target_att.id == session.head_attempt_id
                        and bool(tr["is_open"])
                    )
                    ev_count = int(tr.get("event_count") or 0)
                    hydrated_events: list[Any] = []
                    events_loaded = False
                    loaded_ev_rows: list[dict[str, Any]] | None = None
                    if is_hot:
                        loaded_ev_rows = await sql_repo.get_thread_events(t_id)
                        hydrated_events = [
                            parse_stored_event(er["payload_json"]) for er in loaded_ev_rows
                        ]
                        ev_count = max(ev_count, len(hydrated_events))
                        events_loaded = True
                        if tr.get("parent_thread_id") is not None:
                            hot_parent_ids.append(tr["parent_thread_id"])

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
                        events=hydrated_events,
                        parent_thread_id=tr.get("parent_thread_id"),
                        parent_event_cutoff=tr.get("parent_event_cutoff"),
                        base_commit_sha=tr.get("base_commit_sha"),
                        persisted_event_count=ev_count,
                        events_loaded=events_loaded,
                        comments=[],
                        comments_loaded=False,
                        pending_wait=tr.get("pending_wait_json"),
                        metadata=EntityMetadata.model_validate(tr.get("metadata_json") or {}),
                        created_at=tr["created_at"],
                        last_touched_at=tr["touched_at"],
                    )
                    if is_hot and thread.parent_thread_id is None:
                        await self._reconcile_thread_events_from_sql_checkpoints(
                            sql_repo, thread, existing_rows=loaded_ev_rows
                        )
                    target_att.threads[t_id] = thread
                    if is_hot and thread.status in (
                        AgentStatus.AWAITING_LLM,
                        AgentStatus.EXECUTING_TOOL,
                    ):
                        self._interrupted_resumptions.append((a_id, s_id, t_id))

                # Preload ancestor slices for active open forked threads
                for parent_tid in hot_parent_ids:
                    await self.ensure_thread_events_loaded(session, parent_tid)

                agent.sessions[s_id] = session
            reconstructed[a_id] = agent

        with self._hydration_lock:
            self._agents = reconstructed
            self._hydrated = True
        logger.info("Hydrated %d agents directly from SQL", len(reconstructed))
        return True

    def list_agents(self) -> list[Agent]:
        """Return registered agents in persisted display order."""
        return sorted(self._agents.values(), key=lambda a: (a.position, a.created_at, str(a.id)))

    async def reorder_agents_async(self, ordered_agent_ids: Sequence[UUID]) -> list[Agent]:
        """Persist a complete manual ordering for the active agents."""
        from seamus.persistence.db.repository import SqlPersistenceRepository

        current_agents = self.list_agents()
        current_ids = [agent.id for agent in current_agents]
        if len(ordered_agent_ids) != len(set(ordered_agent_ids)):
            msg = "Agent order contains duplicate ids."
            raise ValueError(msg)
        if set(ordered_agent_ids) != set(current_ids):
            msg = "Agent order does not match the active agents; refresh and retry."
            raise ValueError(msg)

        by_id = {agent.id: agent for agent in current_agents}
        assignments = [(agent_id, position) for position, agent_id in enumerate(ordered_agent_ids)]
        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.update_agent_positions(conn, assignments)
        for agent_id, position in assignments:
            by_id[agent_id].position = position
        return self.list_agents()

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

    @staticmethod
    def _uniquify_session_name(agent: Agent, desired: str) -> str:
        """Return ``desired`` or the first free ``desired<n>`` suffix in ``agent``."""
        taken = {s.name for s in agent.sessions.values() if s.name}
        if desired not in taken:
            return desired
        n = 1
        while f"{desired}{n}" in taken:
            n += 1
        return f"{desired}{n}"

    def _ensure_thread_slug_unique(
        self, session: Session, name: str | None, current_thread_id: UUID | None
    ) -> None:
        if name is None:
            return
        for thread in session.resolve_attempt_threads():
            if thread.id != current_thread_id and thread.name == name:
                msg = f"Thread slug '{name}' is already in use in session '{session.id}'."
                raise SlugConflictError(msg)

    def create_agent(self, config: AgentConfig, name: str | None = None) -> Agent:
        """Create a new agent after validating complete configuration and slug uniqueness."""
        import coolname

        config.validate_complete()
        self._ensure_agent_slug_unique(name, current_agent_id=None)

        agent = Agent(
            name=name,
            config=config,
            position=max((a.position for a in self._agents.values()), default=-1) + 1,
        )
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
                session_dir = ws_mgr.create_session_workspace(initial_session, agent)
                ws_mgr.ensure_sync_pr_branch_commit(agent.id, initial_session.id)
                ws_mgr.open_sync_pr(initial_session, agent)
                from seamus.persistence.outbox import get_local_head_sha

                base_sha = get_local_head_sha(session_dir)
                if base_sha:
                    for th in initial_session.threads.values():
                        th.base_commit_sha = base_sha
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
                from seamus.persistence.db.repository import SqlPersistenceRepository
                from seamus.persistence.sql_checkpointer import _run_coro_sync

                async def _persist() -> None:
                    repo = SqlPersistenceRepository()
                    async with repo.db.transaction() as conn:
                        await repo.upsert_agent(
                            conn,
                            agent_id=agent.id,
                            custom_name=agent.custom_name,
                            generated_name=agent.generated_name or "",
                            config_json=agent.config.model_dump(mode="json"),
                            credentials_snapshot_json=_build_credentials_snapshot_dict(
                                agent.config
                            ),
                            metadata_json=agent.metadata.model_dump(mode="json"),
                            archived=getattr(agent, "archived", False),
                            created_at=agent.created_at,
                            updated_at=agent.last_touched_at,
                            position=agent.position,
                        )

                _run_coro_sync(_persist())
            except Exception:
                logger.debug("Sync SQL update_agent failed for %s", agent.id, exc_info=True)

            return agent

    async def update_agent_async(
        self,
        identifier: str,
        config: AgentConfig,
        name: str | None = None,
    ) -> Agent:
        """Update agent in memory and SQL (configurations live exclusively in SQL)."""
        agent = self.resolve_agent(identifier)
        config.validate_complete()
        self._ensure_agent_slug_unique(name, current_agent_id=agent.id)
        agent.name = name
        agent.config = config.model_copy(deep=True)
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=agent.id,
                custom_name=agent.custom_name,
                generated_name=agent.generated_name or "",
                config_json=agent.config.model_dump(mode="json"),
                credentials_snapshot_json=_build_credentials_snapshot_dict(agent.config),
                metadata_json=agent.metadata.model_dump(mode="json"),
                archived=getattr(agent, "archived", False),
                created_at=agent.created_at,
                updated_at=agent.last_touched_at,
                position=agent.position,
            )
        return agent

    def _apply_metadata_patch(
        self,
        metadata: EntityMetadata,
        *,
        notes: str | None,
        labels: list[str] | None,
        properties: dict[str, Any] | None,
        fields_set: set[str],
    ) -> EntityMetadata:
        updates: dict[str, Any] = {}
        if "notes" in fields_set:
            updates["notes"] = notes or ""
        if "labels" in fields_set:
            updates["labels"] = labels or []
        if "properties" in fields_set:
            updates["properties"] = properties or {}
        if not updates:
            return metadata
        candidate = EntityMetadata.model_validate({**metadata.model_dump(), **updates})
        candidate.created_at = metadata.created_at
        candidate.updated_at = datetime.now(UTC)
        return candidate

    def update_agent_metadata(
        self,
        agent_identifier: str,
        *,
        notes: str | None = None,
        labels: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        fields_set: set[str] | None = None,
    ) -> Agent:
        """Apply a partial user-metadata patch to an agent and persist it to SQL."""
        agent = self.resolve_agent(agent_identifier)
        applied = fields_set if fields_set is not None else {"notes", "labels", "properties"}
        agent.metadata = self._apply_metadata_patch(
            agent.metadata,
            notes=notes,
            labels=labels,
            properties=properties,
            fields_set=applied,
        )
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        async def _persist() -> None:
            repo = SqlPersistenceRepository()
            async with repo.db.transaction() as conn:
                await repo.update_agent_metadata(
                    conn,
                    agent_id=agent.id,
                    metadata_json=agent.metadata.model_dump(mode="json"),
                    updated_at=agent.last_touched_at,
                )

        _run_coro_sync(_persist())
        return agent

    async def update_agent_metadata_async(
        self,
        agent_identifier: str,
        *,
        notes: str | None = None,
        labels: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        fields_set: set[str] | None = None,
    ) -> Agent:
        agent = self.resolve_agent(agent_identifier)
        applied = fields_set if fields_set is not None else {"notes", "labels", "properties"}
        agent.metadata = self._apply_metadata_patch(
            agent.metadata,
            notes=notes,
            labels=labels,
            properties=properties,
            fields_set=applied,
        )
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            await repo.update_agent_metadata(
                conn,
                agent_id=agent.id,
                metadata_json=agent.metadata.model_dump(mode="json"),
                updated_at=agent.last_touched_at,
            )
        return agent

    async def update_session_metadata_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        *,
        notes: str | None = None,
        labels: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        fields_set: set[str] | None = None,
    ) -> Session:
        """Apply a partial user-metadata patch to a session and persist it to SQL."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        applied = fields_set if fields_set is not None else {"notes", "labels", "properties"}
        session.metadata = self._apply_metadata_patch(
            session.metadata,
            notes=notes,
            labels=labels,
            properties=properties,
            fields_set=applied,
        )
        session.touch()
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            await repo.update_session_metadata(
                conn,
                session_id=session.id,
                metadata_json=session.metadata.model_dump(mode="json"),
                touched_at=session.last_touched_at,
            )
        return session

    async def update_thread_metadata_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        thread_identifier: str,
        *,
        notes: str | None = None,
        labels: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        fields_set: set[str] | None = None,
    ) -> Thread:
        """Apply a partial user-metadata patch to a thread and persist it to SQL."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
        applied = fields_set if fields_set is not None else {"notes", "labels", "properties"}
        thread.metadata = self._apply_metadata_patch(
            thread.metadata,
            notes=notes,
            labels=labels,
            properties=properties,
            fields_set=applied,
        )
        thread.touch()
        session.touch()
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            await repo.update_thread_metadata(
                conn,
                thread_id=thread.id,
                metadata_json=thread.metadata.model_dump(mode="json"),
                touched_at=thread.last_touched_at,
            )
        return thread

    async def list_thread_comments(
        self,
        session: Session,
        thread: Thread,
        *,
        resolved: bool = False,
    ) -> list[ThreadComment]:
        """List comments for ``thread`` (own only, or resolved across its parent chain)."""
        await self.ensure_thread_events_loaded(session, thread.id)
        if resolved:
            return session.resolve_thread_comments(thread.id)
        return sorted(thread.comments, key=comment_sort_key)

    def _choose_sort_order(
        self,
        siblings: Sequence[ThreadComment],
        *,
        after_comment_id: UUID | None,
        before_comment_id: UUID | None,
    ) -> tuple[int, list[ThreadComment]]:
        previous, nxt = compute_insertion_neighbors(
            siblings, after_comment_id=after_comment_id, before_comment_id=before_comment_id
        )
        if previous is None and nxt is None:
            if siblings:
                return max(c.sort_order for c in siblings) + SORT_ORDER_STEP, []
            return SORT_ORDER_STEP, []
        renumbered: list[ThreadComment] = []
        if needs_renumber(previous, nxt):
            ordered = sorted(siblings, key=comment_sort_key)
            for idx, sibling in enumerate(ordered):
                sibling.sort_order = (idx + 1) * SORT_ORDER_STEP
                renumbered.append(sibling)
            # Recompute bounds after renumbering.
            previous, nxt = compute_insertion_neighbors(
                ordered, after_comment_id=after_comment_id, before_comment_id=before_comment_id
            )
        return midpoint_sort_order(previous, nxt), renumbered

    async def create_thread_comment(
        self,
        session: Session,
        thread: Thread,
        *,
        text: str,
        anchor_seq: int,
        after_comment_id: UUID | None = None,
        before_comment_id: UUID | None = None,
    ) -> ThreadComment:
        """Create an anchored comment on ``thread`` and persist it to SQL."""
        await self.ensure_thread_events_loaded(session, thread.id)
        resolved_events = session.resolve_thread_events(thread.id)
        if anchor_seq < 0 or anchor_seq > len(resolved_events):
            msg = (
                f"anchor_seq {anchor_seq} is out of range for thread with "
                f"{len(resolved_events)} events."
            )
            raise ValueError(msg)
        siblings = [c for c in thread.comments if c.anchor_seq == anchor_seq]
        sort_order, renumbered = self._choose_sort_order(
            siblings,
            after_comment_id=after_comment_id,
            before_comment_id=before_comment_id,
        )
        now = datetime.now(UTC)
        comment = ThreadComment(
            thread_id=thread.id,
            text=text,
            anchor_seq=anchor_seq,
            sort_order=sort_order,
            created_at=now,
            updated_at=now,
        )
        thread.comments.append(comment)
        thread.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            for sibling in renumbered:
                await repo.update_thread_comment(
                    conn,
                    comment_id=sibling.id,
                    thread_id=sibling.thread_id,
                    sort_order=sibling.sort_order,
                    updated_at=now,
                )
            await repo.create_thread_comment(
                conn,
                comment_id=comment.id,
                thread_id=comment.thread_id,
                text=comment.text,
                anchor_seq=comment.anchor_seq,
                sort_order=comment.sort_order,
                created_at=comment.created_at,
                updated_at=comment.updated_at,
            )
        return comment

    async def update_thread_comment(
        self,
        session: Session,
        thread: Thread,
        comment_id: UUID,
        *,
        text: str | None = None,
        anchor_seq: int | None = None,
    ) -> ThreadComment:
        """Update a comment's text and/or anchor, persisting the change to SQL."""
        await self.ensure_thread_events_loaded(session, thread.id)
        target = next((c for c in thread.comments if c.id == comment_id), None)
        if target is None:
            msg = f"Comment '{comment_id}' not found on thread '{thread.id}'."
            raise EntityNotFoundError(msg)
        resolved_events = session.resolve_thread_events(thread.id)
        new_anchor = target.anchor_seq
        if anchor_seq is not None:
            if anchor_seq < 0 or anchor_seq > len(resolved_events):
                msg = (
                    f"anchor_seq {anchor_seq} is out of range for thread with "
                    f"{len(resolved_events)} events."
                )
                raise ValueError(msg)
            new_anchor = anchor_seq
        new_text = target.text if text is None else text
        now = datetime.now(UTC)
        renumbered: list[ThreadComment] = []
        if new_anchor != target.anchor_seq:
            target.sort_order, renumbered = self._choose_sort_order(
                [c for c in thread.comments if c.id != target.id and c.anchor_seq == new_anchor],
                after_comment_id=None,
                before_comment_id=None,
            )
        target.text = new_text
        target.anchor_seq = new_anchor
        target.updated_at = now
        thread.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            for sibling in renumbered:
                await repo.update_thread_comment(
                    conn,
                    comment_id=sibling.id,
                    thread_id=sibling.thread_id,
                    sort_order=sibling.sort_order,
                    updated_at=now,
                )
            await repo.update_thread_comment(
                conn,
                comment_id=target.id,
                thread_id=target.thread_id,
                text=target.text,
                anchor_seq=target.anchor_seq,
                sort_order=target.sort_order,
                updated_at=target.updated_at,
            )
        return target

    async def delete_thread_comment(
        self,
        session: Session,
        thread: Thread,
        comment_id: UUID,
    ) -> None:
        """Delete a comment from ``thread`` and SQL."""
        await self.ensure_thread_events_loaded(session, thread.id)
        target = next((c for c in thread.comments if c.id == comment_id), None)
        if target is None:
            msg = f"Comment '{comment_id}' not found on thread '{thread.id}'."
            raise EntityNotFoundError(msg)
        thread.comments = [c for c in thread.comments if c.id != comment_id]
        thread.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            await repo.delete_thread_comment(conn, comment_id=comment_id, thread_id=thread.id)

    def archive_agent(self, agent_identifier: str) -> None:
        """Archive agent: archive all sessions, mark archived in SQL, rename Gitea org."""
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

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            async def _archive_sql() -> None:
                repo = SqlPersistenceRepository()
                async with repo.db.transaction() as conn:
                    await repo.archive_agent_sql(conn, agent.id)

            _run_coro_sync(_archive_sql())
        except Exception:
            logger.debug("Sync SQL archive_agent_sql failed for %s", agent.id, exc_info=True)

    async def archive_agent_async(self, agent_identifier: str) -> None:
        """Archive agent in SQL & memory immediately, enqueueing Gitea/disk archive in outbox."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            self._evict_session_cold_threads(session)
            runner = registry._runners.pop(str(session.id), None)
            if runner is not None:
                await asyncio.to_thread(runner.kill)

        self._agents.pop(agent.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.archive_agent_sql(conn, agent.id)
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
        """Hard-delete agent: remove org repos/Gitea org, purge local files & SQL state."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            self._evict_session_cold_threads(session)
            runner = registry._runners.pop(str(session.id), None)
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

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            async def _purge_sql() -> None:
                repo = SqlPersistenceRepository()
                async with repo.db.transaction() as conn:
                    await repo.purge_agent_sql(conn, agent.id)
                await repo.purge_outbox_for_repo(f"agent:{agent.id}")
                for s in agent.sessions.values():
                    await repo.purge_outbox_for_repo(f"session:{s.id}")

            _run_coro_sync(_purge_sql())
        except Exception:
            logger.debug("Sync SQL purge_agent_sql failed for %s", agent.id, exc_info=True)

    async def delete_agent_async(self, agent_identifier: str) -> None:
        """Kill active runners, purge agent from SQL & memory, and enqueue Gitea/disk cleanup."""
        agent = self.resolve_agent(agent_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        for session in list(agent.sessions.values()):
            self._evict_session_cold_threads(session)
            runner = registry._runners.pop(str(session.id), None)
            if runner is not None:
                await asyncio.to_thread(runner.kill)

        self._agents.pop(agent.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.purge_agent_sql(conn, agent.id)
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
                    session_dir = ws_mgr.create_session_workspace(session, agent)
                    ws_mgr.ensure_sync_pr_branch_commit(agent.id, session.id)
                    ws_mgr.open_sync_pr(session, agent)
                    from seamus.persistence.outbox import get_local_head_sha

                    base_sha = get_local_head_sha(session_dir)
                    if base_sha:
                        for th in session.threads.values():
                            th.base_commit_sha = base_sha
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
        """Update session config and optional name, forking a reconfigure Attempt per D3-A."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        config.validate_complete()
        self._ensure_session_slug_unique(agent, name, current_session_id=session.id)

        old_fp = session.config.execution_fingerprint()
        new_fp = config.execution_fingerprint()
        should_fork = old_fp != new_fp and (
            session.status == SessionStatus.FAILED
            or (session.status == SessionStatus.ACTIVE and not session.head_attempt.is_empty)
        )

        if should_fork:
            session.name = name
            self.fork_attempt(
                str(agent.id),
                str(session.id),
                trigger=AttemptTrigger.RECONFIGURE,
                trigger_reason="Execution configuration updated",
                new_config=config,
                auto_resume=False,
            )
            return session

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
            session.head_attempt.touch()
            session.touch()
            agent.touch()

            try:
                from seamus.persistence.backfill import persist_entities_to_sql_sync

                persist_entities_to_sql_sync(agent, session, list(session.all_threads().values()))
            except Exception:
                logger.debug("Sync SQL update_session failed for %s", session.id, exc_info=True)

            return session

    async def update_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        config: AgentConfig,
        name: str | None = None,
    ) -> Session:
        """Update session in memory and SQL (forking reconfigure Attempt per D3-A when needed)."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        config.validate_complete()
        self._ensure_session_slug_unique(agent, name, current_session_id=session.id)

        old_fp = session.config.execution_fingerprint()
        new_fp = config.execution_fingerprint()
        should_fork = old_fp != new_fp and (
            session.status == SessionStatus.FAILED
            or (session.status == SessionStatus.ACTIVE and not session.head_attempt.is_empty)
        )

        if should_fork:
            session.name = name
            await self.fork_attempt_async(
                str(agent.id),
                str(session.id),
                trigger=AttemptTrigger.RECONFIGURE,
                trigger_reason="Execution configuration updated",
                new_config=config,
                auto_resume=False,
            )
            return session

        session.name = name
        session.config = config.model_copy(deep=True)
        session.head_attempt.touch()
        session.touch()
        agent.touch()

        from seamus.persistence.db.repository import SqlPersistenceRepository

        head_att = session.head_attempt
        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                head_attempt_id=session.head_attempt_id,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                paused=session.paused,
                pinned=session.pinned,
                position=session.position,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                metadata_json=session.metadata.model_dump(mode="json"),
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await self._upsert_attempt_row(conn, sql_repo, session.id, head_att)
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
            ws_mgr.close_sync_pr(session, agent)
        except Exception:
            logger.exception("Failed to close Sync PR on killing session %s", session.id)

        try:
            from seamus.persistence.backfill import persist_entities_to_sql_sync

            persist_entities_to_sql_sync(agent, session, list(session.all_threads().values()))
        except Exception:
            logger.debug("Sync SQL kill_session persist failed for %s", session.id, exc_info=True)

        return session

    async def kill_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> Session:
        """Kill session, update SQL, and enqueue Sync PR close in git_outbox."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is not None:
            await asyncio.to_thread(runner.kill)
        else:
            session.kill()

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            if runner is not None:
                try:
                    open_thread = session.get_open_thread()
                    await runner._flush_unpersisted_events_to_sql(open_thread, conn=conn)
                except Exception:
                    pass
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                head_attempt_id=session.head_attempt_id,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                paused=session.paused,
                pinned=session.pinned,
                position=session.position,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                metadata_json=session.metadata.model_dump(mode="json"),
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await self._upsert_attempt_row(conn, sql_repo, session.id, session.head_attempt)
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

    async def set_session_paused_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        paused: bool | None = None,
    ) -> Session:
        """Toggle or set session pause state, persist to SQL, and pause/resume the runner."""
        from seamus.harness.runner import SessionBusyError, get_runner_registry
        from seamus.persistence.db.repository import SqlPersistenceRepository

        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        if not session.is_active:
            msg = f"Cannot pause or resume {session.status.value} session '{session.id}'."
            raise SessionBusyError(msg)

        target_paused = (not session.paused) if paused is None else paused
        session.paused = target_paused
        session.touch()

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.update_session_paused(
                conn,
                session_id=session.id,
                paused=target_paused,
                touched_at=session.last_touched_at,
            )

        registry = get_runner_registry()
        if target_paused:
            runner = registry.peek_runner(str(session.id))
            if runner is not None:
                await runner.pause()
        else:
            runner = registry.peek_runner(str(session.id))
            if runner is None and session.config.is_complete():
                try:
                    runner = registry.get_runner(session, agent=agent)
                except Exception:
                    logger.debug(
                        "Runner initialization skipped on unpause for %s",
                        session.id,
                        exc_info=True,
                    )
            if runner is not None:
                await runner.unpause()

        return session

    async def set_session_pinned_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        pinned: bool,
    ) -> Session:
        """Set the session's pinned flag and persist it to SQL.

        Archived sessions are not held by the store, so resolving an archived session
        raises ``EntityNotFoundError`` (surfaced as 404 by the route).
        """
        from seamus.persistence.db.repository import SqlPersistenceRepository

        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)

        session.pinned = pinned
        session.touch()

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.update_session_pinned(
                conn,
                session_id=session.id,
                pinned=pinned,
                touched_at=session.last_touched_at,
            )

        return session

    def _busy_reason(self, session: Session) -> str | None:
        """Return why a session cannot be relocated, or ``None`` when it is movable."""
        from seamus.harness.runner import get_runner_registry

        runner = get_runner_registry().peek_runner(str(session.id))
        if runner is not None and runner._active_task is not None:
            if not runner._active_task.done():
                return "Session is busy — pause or kill it first."
        if not session.paused and any(
            t.is_open and t.status in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL)
            for t in session.resolve_attempt_threads()
        ):
            return "Session is busy — pause or kill it first."
        return None

    async def move_session_async(
        self,
        source_agent_identifier: str,
        session_identifier: str,
        target_agent_id: UUID,
    ) -> Session:
        """Move a session to another agent, relocating its workspace, repos and ledger entries."""
        from seamus.harness.runner import SessionBusyError, get_runner_registry
        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        source = self.resolve_agent(source_agent_identifier)
        target = self.resolve_agent(str(target_agent_id))
        session = resolve_session(source, session_identifier)

        if source.id == target.id:
            msg = "Session already belongs to the requested agent."
            raise ValueError(msg)

        busy_reason = self._busy_reason(session)
        if busy_reason is not None:
            raise SessionBusyError(busy_reason)

        try:
            await get_outbox_worker().flush_session(session.id, timeout_s=30.0)
        except Exception:
            logger.warning(
                "Proceeding with session move %s after outbox flush did not complete",
                session.id,
                exc_info=True,
            )

        # A cached runner binds the old agent id into its checkpointer and sandbox subPaths.
        registry = get_runner_registry()
        runner = registry._runners.pop(str(session.id), None)
        if runner is not None:
            await runner.release_for_relocation()
        self._evict_session_cold_threads(session)

        desired_name = session.name or f"session-{session.id.hex[:8]}"
        new_name = self._uniquify_session_name(target, desired_name)
        renamed = new_name != desired_name
        if renamed:
            session.name = new_name
        custom_name = new_name if renamed else session.custom_name

        position = target.next_session_position()
        session.touch()

        ws_mgr = get_workspace_manager()
        try:
            new_dir = ws_mgr.move_session_between_agents(
                session, source_agent=source, target_agent=target
            )
        except Exception:
            source_dir = ws_mgr.get_session_workspace_path(source.id, session.id)
            sql_repo = SqlPersistenceRepository()
            async with sql_repo.db.transaction() as conn:
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{session.id}",
                    session_id=session.id,
                    op_type=OutboxOpType.OPEN_SYNC_PR,
                    idempotency_key=f"move-restore-pr:{session.id}:{uuid4().hex}",
                    payload_json={
                        "agent_id": str(source.id),
                        "session_id": str(session.id),
                        "repo_path": str(source_dir),
                    },
                )
            get_outbox_worker().notify()
            raise

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.reassign_session_agent_sql(
                conn,
                session_id=session.id,
                target_agent_id=target.id,
                custom_name=custom_name,
                position=position,
                repo_path=str(new_dir),
                touched_at=session.last_touched_at,
            )
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{session.id}",
                session_id=session.id,
                op_type=OutboxOpType.OPEN_SYNC_PR,
                idempotency_key=f"move-open-pr:{session.id}:{uuid4().hex}",
                payload_json={
                    "agent_id": str(target.id),
                    "session_id": str(session.id),
                    "repo_path": str(new_dir),
                },
            )

        session.agent_id = target.id
        session.position = position
        source.sessions.pop(session.id, None)
        target.sessions[session.id] = session
        source.touch()
        target.touch()
        self._interrupted_resumptions = [
            (target.id if sid == session.id else aid, sid, tid)
            for aid, sid, tid in self._interrupted_resumptions
        ]

        get_outbox_worker().notify()
        return session

    async def reorder_sessions_async(
        self,
        agent_identifier: str,
        ordered_session_ids: Sequence[UUID],
    ) -> Agent:
        """Persist a complete manual ordering for one agent's non-archived sessions."""
        from seamus.persistence.db.repository import SqlPersistenceRepository

        agent = self.resolve_agent(agent_identifier)
        current = [s.id for s in agent.ordered_sessions() if not getattr(s, "archived", False)]

        if len(ordered_session_ids) != len(set(ordered_session_ids)):
            msg = "Session order contains duplicate ids."
            raise ValueError(msg)
        if set(ordered_session_ids) != set(current):
            msg = "Session order does not match the agent's sessions; refresh and retry."
            raise ValueError(msg)

        assignments: list[tuple[UUID, int]] = []
        for position, session_id in enumerate(ordered_session_ids):
            session = agent.sessions.get(session_id)
            if session is None:
                continue
            session.position = position
            assignments.append((session_id, position))

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.update_session_positions(conn, assignments)
        agent.touch()
        return agent

    def archive_session(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Archive session: archive SQL state, repo & forks in Gitea, clean local clone."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        self._evict_session_cold_threads(session)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.pop(str(session.id), None)
        if runner is not None:
            runner.kill()

        ws_mgr = get_workspace_manager()
        try:
            ws_mgr.close_sync_pr(session, agent)
        except Exception:
            logger.exception("Failed to close Sync PR before archiving session %s", session.id)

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

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            async def _archive_sql() -> None:
                repo = SqlPersistenceRepository()
                async with repo.db.transaction() as conn:
                    await repo.archive_session_sql(conn, session.id)

            _run_coro_sync(_archive_sql())
        except Exception:
            logger.debug("Sync SQL archive_session_sql failed for %s", session.id, exc_info=True)

    async def archive_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Archive session in SQL & memory immediately, enqueueing Gitea/disk archive."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        self._evict_session_cold_threads(session)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.pop(str(session.id), None)
        if runner is not None:
            await asyncio.to_thread(runner.kill)

        agent.sessions.pop(session.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        if session.config.close_prs_on_archive and session.config.repositories:
            try:
                tracked_prs = await sql_repo.list_session_mounted_repo_prs(session.id)
                open_prs = {
                    rid: rec for rid, rec in tracked_prs.items() if rec.get("state") == "open"
                }
                if open_prs:
                    from seamus.persistence.external_repo import get_external_repo_manager

                    ext_mgr = get_external_repo_manager()
                    for rid, rec in open_prs.items():
                        repo_cfg = next(
                            (r for r in session.config.repositories if r.id == rid), None
                        )
                        if repo_cfg is None:
                            continue
                        try:
                            new_state = await asyncio.to_thread(
                                ext_mgr.close_forge_pull_request,
                                agent.id,
                                session.id,
                                repo_cfg,
                                rec,
                            )
                            if new_state:
                                await sql_repo.update_mounted_repo_pr_state(
                                    session.id, rid, new_state
                                )
                        except Exception as exc:
                            logger.warning(
                                "Best-effort close of forge PR #%s on archive of %s failed: %s",
                                rec.get("number"),
                                session.id,
                                exc,
                            )
            except Exception as exc:
                logger.warning(
                    "Failed to list/close open PRs while archiving session %s: %s",
                    session.id,
                    exc,
                )

        async with sql_repo.db.transaction() as conn:
            await sql_repo.archive_session_sql(conn, session.id)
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
        """Hard delete session: remove repo/forks from Gitea, purge local files & SQL."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        self._evict_session_cold_threads(session)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.pop(str(session.id), None)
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

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            async def _purge_sql() -> None:
                repo = SqlPersistenceRepository()
                async with repo.db.transaction() as conn:
                    await repo.purge_session_sql(conn, session.id)
                await repo.purge_outbox_for_repo(f"session:{session.id}")

            _run_coro_sync(_purge_sql())
        except Exception:
            logger.debug("Sync SQL purge_session_sql failed for %s", session.id, exc_info=True)

    async def delete_session_async(
        self,
        agent_identifier: str,
        session_identifier: str,
    ) -> None:
        """Kill active runner, purge session from SQL & memory, enqueue Gitea/disk cleanup."""
        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        self._evict_session_cold_threads(session)

        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        runner = registry._runners.pop(str(session.id), None)
        if runner is not None:
            await asyncio.to_thread(runner.kill)

        agent.sessions.pop(session.id, None)

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.purge_session_sql(conn, session.id)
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
        events_override: Sequence[Any] | None = None,
    ) -> _BranchSliceResult | None:
        """Locate exact slice point and resumption parameters for any conversation element.

        Supports user messages, synthetic system events, tool calls, reasoning blocks,
        and assistant text messages. Falls back to legacy assistant turn matching.
        """

        def ev_attr(ev: Any, attr: str) -> Any:
            return getattr(ev, attr, None) or (ev.get(attr) if isinstance(ev, dict) else None)

        events = list(events_override) if events_override is not None else thread.events
        if not events:
            return None

        # Resolve synthetic ChatMessageResponse wrapper IDs (e.g. "asst-3" or "asst-3-reasoning")
        # to the concrete part ID of that assistant message before matching.
        if target_id.startswith("asst-") and not is_legacy_call and not retry_inference:
            from seamus.harness.messages import aggregate_events_to_chat_messages

            chat_msgs = aggregate_events_to_chat_messages(events)
            is_reasoning_alias = target_id.endswith("-reasoning")
            base_msg_id = target_id[: -len("-reasoning")] if is_reasoning_alias else target_id
            matched_msg = next(
                (m for m in chat_msgs if m.id == base_msg_id and m.role == "assistant"),
                None,
            )
            if matched_msg is not None and matched_msg.parts:
                if is_reasoning_alias:
                    chosen_part = next(
                        (p for p in matched_msg.parts if p.type == "reasoning"),
                        matched_msg.parts[0],
                    )
                else:
                    chosen_part = (
                        matched_msg.parts[0] if position == "before" else matched_msg.parts[-1]
                    )
                if chosen_part.id:
                    target_id = chosen_part.id

        # 0. Legacy Retry Inference or Legacy Message-ID Call
        if retry_inference or is_legacy_call:
            legacy_res = HarnessStore._find_assistant_turn(
                thread,
                target_id,
                retry_inference=retry_inference,
                events_override=events,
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
                    turns = HarnessStore._collect_assistant_turns(thread, events_override=events)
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

        # 1. Unified full-bubble matching aligned with UI aggregation
        from seamus.harness.messages import extract_branchable_bubbles

        bubbles = extract_branchable_bubbles(
            events, synthetic_indicator=SYNTHETIC_MESSAGE_INDICATOR
        )
        matched_bubble = next(
            (
                b
                for b in bubbles
                if (not item_type or b.item_type == item_type)
                and (target_id in b.associated_ids or target_id == b.rep_id)
            ),
            None,
        )
        if matched_bubble is None:
            matched_bubble = next(
                (b for b in bubbles if target_id in b.associated_ids or target_id == b.rep_id),
                None,
            )

        if matched_bubble is not None:
            b = matched_bubble
            if b.item_type == "tool_call":
                if position == "before":
                    first_res = (
                        min(b.tool_result_indices) if b.tool_result_indices else (b.end_idx + 1)
                    )
                    return _BranchSliceResult(
                        slice_index=first_res,
                        rep_id=b.rep_id,
                        item_type="tool_call",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )
                last_res = max(b.tool_result_indices) if b.tool_result_indices else b.end_idx
                return _BranchSliceResult(
                    slice_index=last_res + 1,
                    rep_id=b.rep_id,
                    item_type="tool_call",
                    should_resume=True,
                    status=AgentStatus.AWAITING_LLM,
                )

            if b.item_type in ("user_message", "system_event"):
                if position == "before":
                    return _BranchSliceResult(
                        slice_index=b.start_idx,
                        rep_id=b.rep_id,
                        item_type=b.item_type,
                        should_resume=False,
                        status=AgentStatus.AWAITING_USER,
                    )
                user_msg = UserMessage(
                    id=b.rep_id,
                    role="user",
                    content=[TextInputContent(text=b.user_text)],
                )
                return _BranchSliceResult(
                    slice_index=b.end_idx + 1,
                    rep_id=b.rep_id,
                    item_type=b.item_type,
                    should_resume=True,
                    status=AgentStatus.AWAITING_LLM,
                    user_message_to_dispatch=user_msg,
                )

            if b.item_type == "bot_thinking":
                slice_idx = b.start_idx if position == "before" else b.end_idx + 1
                return _BranchSliceResult(
                    slice_index=slice_idx,
                    rep_id=b.rep_id,
                    item_type="bot_thinking",
                    should_resume=True,
                    status=AgentStatus.AWAITING_LLM,
                )

            if b.item_type == "bot_message":
                if position == "before":
                    return _BranchSliceResult(
                        slice_index=b.start_idx,
                        rep_id=b.rep_id,
                        item_type="bot_message",
                        should_resume=True,
                        status=AgentStatus.AWAITING_LLM,
                    )

                def _norm_ev_type(ev_obj: Any) -> str:
                    raw_t = ev_attr(ev_obj, "type") or ev_attr(ev_obj, "event")
                    if hasattr(raw_t, "value"):
                        raw_t = raw_t.value
                    name = str(raw_t or "").upper()
                    if name.startswith("EVENTTYPE."):
                        name = name[len("EVENTTYPE.") :]
                    return name

                slice_idx = b.end_idx + 1
                has_tools_following = False
                for sev in events[slice_idx:]:
                    sev_type = _norm_ev_type(sev)
                    if not sev_type:
                        continue
                    if ev_attr(sev, "subagent_run_id") or ev_attr(sev, "subagentRunId"):
                        continue
                    if sev_type.startswith("TOOL_CALL"):
                        has_tools_following = True
                        break
                    if sev_type in (
                        "RUN_FINISHED",
                        "RUN_STARTED",
                        "RUN_ERROR",
                        "THREAD_TRANSITION",
                        "ATTEMPT_TRANSITION",
                        "USER_MESSAGE",
                        "USER_INPUT",
                        "TEXT_MESSAGE_START",
                        "TEXT_MESSAGE_CHUNK",
                        "REASONING_START",
                        "REASONING_MESSAGE_START",
                    ):
                        break
                    if sev_type == "STEP_FINISHED":
                        step_name = str(
                            ev_attr(sev, "step_name") or ev_attr(sev, "stepName") or ""
                        ).lower()
                        if step_name == "model":
                            break

                if not has_tools_following:
                    scan = slice_idx
                    while scan < len(events):
                        t_name = _norm_ev_type(events[scan])
                        if t_name == "STEP_FINISHED":
                            scan += 1
                            continue
                        if t_name == "RUN_FINISHED":
                            slice_idx = scan + 1
                        break
                    return _BranchSliceResult(
                        slice_index=slice_idx,
                        rep_id=b.rep_id,
                        item_type="bot_message",
                        should_resume=False,
                        status=AgentStatus.AWAITING_USER,
                    )
                return _BranchSliceResult(
                    slice_index=slice_idx,
                    rep_id=b.rep_id,
                    item_type="bot_message",
                    should_resume=True,
                    status=AgentStatus.AWAITING_LLM,
                )

        # 5. Final Legacy Assistant Turn Fallback
        legacy_res = HarnessStore._find_assistant_turn(
            thread, target_id, retry_inference=retry_inference, events_override=events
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
                turns = HarnessStore._collect_assistant_turns(thread, events_override=events)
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
    def _collect_assistant_turns(
        thread: Thread,
        *,
        events_override: Sequence[Any] | None = None,
    ) -> list[_AssistantTurn]:
        """Collect all assistant turns with their event indices and tool results."""
        events = list(events_override) if events_override is not None else thread.events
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
        for idx, ev in enumerate(events):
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
        thread: Thread,
        message_id: str,
        retry_inference: bool = False,
        *,
        events_override: Sequence[Any] | None = None,
    ) -> tuple[int, str] | None:
        """Locate the target assistant turn and its slice index in a thread's events.

        Matches by exact event/tool/message ID, turn index (e.g. 'asst-0'), or client-generated
        timestamp identifier (e.g. 'asst-1793565453328').
        Returns (slice_index, representative_id) or None if not found.
        """
        events = list(events_override) if events_override is not None else thread.events
        turns = HarnessStore._collect_assistant_turns(thread, events_override=events)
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
                ev = events[idx]
                if message_id in str(ev):
                    return get_turn_result(turn)

        return None

    @staticmethod
    def _is_attempt_transition_event(ev: Any) -> bool:
        raw_t = getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else "")
        ev_type = str(raw_t).upper()
        if ev_type.startswith("EVENTTYPE."):
            ev_type = ev_type[len("EVENTTYPE.") :]
        return ev_type == "ATTEMPT_TRANSITION"

    @staticmethod
    async def _upsert_attempt_row(
        conn: Any,
        sql_repo: Any,
        session_id: UUID,
        attempt: Attempt,
    ) -> None:
        await sql_repo.upsert_attempt(
            conn,
            attempt_id=attempt.id,
            session_id=session_id,
            index=attempt.index,
            parent_attempt_id=attempt.parent_attempt_id,
            status=attempt.status.value,
            trigger=(
                attempt.trigger.value if hasattr(attempt.trigger, "value") else str(attempt.trigger)
            ),
            trigger_reason=attempt.trigger_reason,
            failure_reason=attempt.failure_reason,
            config_json=attempt.config.model_dump(mode="json"),
            active_plan_id=attempt.active_plan_id,
            secret_versions_json=dict(attempt.secret_versions),
            credentials_snapshot_json=_build_credentials_snapshot_dict(attempt.config),
            provenance_json=(
                attempt.provenance.model_dump(mode="json") if attempt.provenance else None
            ),
            tip_commit=attempt.tip_commit,
            created_at=attempt.created_at,
            touched_at=attempt.last_touched_at,
        )

    def _locate_branch_target(
        self,
        session: Session,
        *,
        resolved_id: str,
        position: Literal["before", "after"],
        item_type: str | None,
        retry_inference: bool = False,
        is_legacy: bool = False,
        attempt: Attempt | None = None,
    ) -> tuple[Attempt, Thread, _BranchSliceResult, str, str]:
        """Locate the Attempt, Thread, and slice boundary for a target item ID."""
        search_threads = (
            list(session.resolve_attempt_threads(attempt))
            if attempt is not None
            else list(session.all_threads().values())
        )
        for thread in search_threads:
            if not thread.events_loaded:
                self.ensure_thread_events_loaded_sync(session, thread.id)

        # Resolve synthetic ChatMessageResponse wrapper IDs (e.g. "asst-3" or "asst-3-reasoning")
        # against the attempt's assembled message list first so attempt-level markers such as
        # initial THREAD_TRANSITION (and prior threads) match GET .../messages indices, while
        # still falling back to per-thread aggregation for single-thread callers.
        lookup_id = resolved_id
        if resolved_id.startswith("asst-") and not is_legacy and not retry_inference:
            from seamus.harness.messages import build_attempt_chat_messages

            candidate_attempts = (
                [attempt] if attempt is not None else list(reversed(session.ordered_attempts()))
            )
            attempts_by_id = {str(a.id): a for a in session.attempts.values()}
            is_reasoning_alias = resolved_id.endswith("-reasoning")
            base_msg_id = resolved_id[: -len("-reasoning")] if is_reasoning_alias else resolved_id
            for cand_attempt in candidate_attempts:
                for t in session.resolve_attempt_threads(cand_attempt):
                    if not t.events_loaded:
                        self.ensure_thread_events_loaded_sync(session, t.id)
                chat_msgs = build_attempt_chat_messages(
                    cand_attempt, attempts_by_id=attempts_by_id, session=session
                )
                matched_msg = next(
                    (m for m in chat_msgs if m.id == base_msg_id and m.role == "assistant"),
                    None,
                )
                if matched_msg is not None and matched_msg.parts:
                    if is_reasoning_alias:
                        chosen_part = next(
                            (p for p in matched_msg.parts if p.type == "reasoning"),
                            matched_msg.parts[0],
                        )
                    else:
                        chosen_part = (
                            matched_msg.parts[0] if position == "before" else matched_msg.parts[-1]
                        )
                    if chosen_part.id:
                        lookup_id = chosen_part.id
                        break

        target_thread: Thread | None = None
        branch_res: _BranchSliceResult | None = None

        for thread in search_threads:
            resolved_events = session.resolve_thread_events(thread.id)
            branch_res = self._find_branch_slice_point(
                thread,
                lookup_id,
                position=position,
                item_type=item_type,
                retry_inference=retry_inference,
                is_legacy_call=is_legacy,
                events_override=resolved_events,
            )
            if branch_res is not None:
                target_thread = thread
                break

        if target_thread is None or branch_res is None:
            if is_legacy:
                msg = f"Assistant message '{resolved_id}' not found in session '{session.id}'."
            else:
                msg = f"Target item '{resolved_id}' not found in session '{session.id}'."
            raise ValueError(msg)

        owning_attempt = attempt or next(
            (a for a in session.attempts.values() if target_thread.id in a.threads),
            session.head_attempt,
        )
        target_rep_id = branch_res.rep_id
        provenance_id = (
            target_rep_id
            if (resolved_id.startswith("asst-") and resolved_id not in target_rep_id)
            else resolved_id
        )
        return owning_attempt, target_thread, branch_res, target_rep_id, provenance_id

    @staticmethod
    def _seed_source_thread_in_memory_checkpointer(
        source_runner: Any,
        dest_runner: Any,
        source_thread_id: UUID,
    ) -> None:
        """Copy source_thread checkpoint entries into dest_runner under the canonical hex key."""
        if (
            source_runner is None
            or source_runner is dest_runner
            or source_runner.checkpointer is None
            or dest_runner.checkpointer is None
        ):
            return
        from seamus.persistence.checkpointer import _resolve_thread_storage_key

        canon_src = source_thread_id.hex
        src_variants = {str(source_thread_id), canon_src}
        found_src = _resolve_thread_storage_key(source_runner.checkpointer, canon_src)
        if found_src not in source_runner.checkpointer.storage:
            return

        for k in src_variants:
            if k != canon_src:
                dest_runner.checkpointer.storage.pop(k, None)
        for k_w in [
            k for k in dest_runner.checkpointer.writes if k[0] in src_variants and k[0] != canon_src
        ]:
            del dest_runner.checkpointer.writes[k_w]
        for k_b in [
            k for k in dest_runner.checkpointer.blobs if k[0] in src_variants and k[0] != canon_src
        ]:
            del dest_runner.checkpointer.blobs[k_b]

        if canon_src not in dest_runner.checkpointer.storage:
            dest_runner.checkpointer.storage[canon_src] = {
                ns: dict(cps) for ns, cps in source_runner.checkpointer.storage[found_src].items()
            }
        for k_w, v_w in list(source_runner.checkpointer.writes.items()):
            if k_w[0] == found_src:
                dest_key_w = (canon_src, k_w[1], k_w[2])
                if dest_key_w not in dest_runner.checkpointer.writes:
                    dest_runner.checkpointer.writes[dest_key_w] = dict(v_w)
        for k_b, v_b in list(source_runner.checkpointer.blobs.items()):
            if k_b[0] == found_src:
                dest_key_b = (canon_src, k_b[1], k_b[2], k_b[3])
                if dest_key_b not in dest_runner.checkpointer.blobs:
                    dest_runner.checkpointer.blobs[dest_key_b] = v_b
        if hasattr(dest_runner.checkpointer, "_sql_saver"):
            dest_runner.checkpointer._sql_saver._touch_cached_thread(canon_src)

    @staticmethod
    def _copy_and_rewind_checkpoints(
        ws_mgr: Any,
        *,
        agent: Agent,
        source_session_id: UUID,
        dest_session: Session,
        source_thread: Thread,
        dest_thread: Thread,
        sliced_events: list[Any],
        exclude_uid: str | None,
        target_checkpoint_id: str | None = None,
    ) -> Any:
        """Copy LangGraph checkpoints from source_thread to dest_thread via SQL and rewind."""
        _ = ws_mgr
        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        source_runner = registry._runners.get(str(source_session_id))
        dest_runner = registry.get_runner(dest_session, agent=agent)

        if dest_runner.checkpointer is not None:
            HarnessStore._seed_source_thread_in_memory_checkpointer(
                source_runner, dest_runner, source_thread.id
            )
            dest_runner.checkpointer.copy_and_rewind_thread(
                str(source_thread.id),
                str(dest_thread.id),
                sliced_events,
                exclude_user_message_id=exclude_uid,
                target_checkpoint_id=target_checkpoint_id,
            )
            if source_session_id == dest_session.id and source_thread.id != dest_thread.id:
                dest_runner.checkpointer.evict_thread(source_thread.id)
        return dest_runner

    @staticmethod
    async def _copy_and_rewind_checkpoints_async(
        *,
        agent: Agent,
        source_session_id: UUID,
        dest_session: Session,
        source_thread: Thread,
        dest_thread: Thread,
        sliced_events: list[Any],
        exclude_uid: str | None,
        target_checkpoint_id: str | None = None,
    ) -> Any:
        """Async SQL-first checkpoint copy and rewind from source_thread to dest_thread."""
        from seamus.harness.runner import get_runner_registry

        registry = get_runner_registry()
        source_runner = registry._runners.get(str(source_session_id))
        dest_runner = registry.get_runner(dest_session, agent=agent)

        if dest_runner.checkpointer is not None:
            HarnessStore._seed_source_thread_in_memory_checkpointer(
                source_runner, dest_runner, source_thread.id
            )
            await dest_runner.checkpointer.acopy_and_rewind_thread(
                str(source_thread.id),
                str(dest_thread.id),
                sliced_events,
                exclude_user_message_id=exclude_uid,
                target_checkpoint_id=target_checkpoint_id,
            )
            if source_session_id == dest_session.id and source_thread.id != dest_thread.id:
                dest_runner.checkpointer.evict_thread(source_thread.id)
        return dest_runner

    @staticmethod
    def _restore_external_repos_from_checkpoint(
        ws_mgr: Any,
        *,
        agent: Agent,
        session: Session,
        parent_session_id: UUID,
        source_thread_id: UUID,
        provision_missing: bool,
        checkpoint_id: str | None = None,
        ext_cp_override: dict[str, Any] | None = None,
    ) -> None:
        """Restore mounted external repository working copies from SQL or legacy checkpoints."""
        if not session.config.repositories:
            return
        ext_mgr = get_external_repo_manager()
        ext_cp = ext_cp_override
        if ext_cp is None:
            try:
                from seamus.persistence.db.repository import SqlPersistenceRepository
                from seamus.persistence.sql_checkpointer import _run_coro_sync

                ext_cp = _run_coro_sync(
                    SqlPersistenceRepository().get_external_checkpoint(
                        source_thread_id, checkpoint_id
                    )
                )
            except Exception:
                ext_cp = None
        if ext_cp is None:
            ext_cp = ws_mgr.load_thread_external_checkpoints(
                agent.id, session.id, source_thread_id
            ) or ws_mgr.load_thread_external_checkpoints(
                agent.id, parent_session_id, source_thread_id
            )
        mount_paths = calculate_mount_paths(session.config.repositories)
        for repo_cfg in session.config.repositories:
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
                    session.id,
                    record,
                    parent_session_id=parent_session_id,
                )
            elif provision_missing:
                ext_mgr.provision_session_working_copy(
                    agent.id,
                    session.id,
                    repo_cfg,
                    mount_name,
                    parent_session_id=parent_session_id,
                )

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
        attempt_id: str | None = None,
    ) -> Session:
        """Branch off any item in a session (or specific Attempt) to create a new session."""
        agent = self.resolve_agent(agent_identifier)
        parent_session = resolve_session(agent, session_identifier)
        self._ensure_session_slug_unique(agent, name, current_session_id=None)

        resolved_id = target_id or message_id
        if not resolved_id:
            msg = "target_id or message_id must be provided to branch a session."
            raise ValueError(msg)

        explicit_attempt = (
            resolve_attempt(parent_session, attempt_id) if attempt_id is not None else None
        )
        is_legacy = target_id is None and message_id is not None and not retry_inference
        owning_attempt, target_thread, branch_res, target_rep_id, provenance_id = (
            self._locate_branch_target(
                parent_session,
                resolved_id=resolved_id,
                position=position,
                item_type=item_type,
                retry_inference=retry_inference,
                is_legacy=is_legacy,
                attempt=explicit_attempt,
            )
        )

        search_ref = (
            "HEAD"
            if owning_attempt.id == parent_session.head_attempt_id
            else (owning_attempt.tip_commit or f"refs/seamus/attempts/{owning_attempt.id}/tip")
        )
        ws_mgr = get_workspace_manager()
        branch_commit: str | None = None
        selected_cp_id: str | None = None
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            sql_repo = SqlPersistenceRepository()
            branch_commit = _run_coro_sync(
                sql_repo.resolve_git_commit_sha_at_slice(target_thread.id, branch_res.slice_index)
            )
            selected_cp_id = _run_coro_sync(
                sql_repo.resolve_checkpoint_id_at_slice(target_thread.id, branch_res.slice_index)
            )
        except Exception:
            logger.debug("SQL branch anchor resolution skipped", exc_info=True)

        if branch_commit is None:
            try:
                branch_commit = ws_mgr.find_commit_for_event(
                    agent.id,
                    parent_session.id,
                    provenance_id,
                    before=(position == "before"),
                    ref=search_ref,
                )
                if not branch_commit and target_rep_id != provenance_id:
                    branch_commit = ws_mgr.find_commit_for_event(
                        agent.id,
                        parent_session.id,
                        target_rep_id,
                        before=(position == "before"),
                        ref=search_ref,
                    )
            except Exception:
                branch_commit = None

        provenance = SessionBranchProvenance(
            parent_session_id=parent_session.id,
            parent_attempt_id=owning_attempt.id,
            parent_message_id=provenance_id,
            parent_session_name=parent_session.name,
            parent_agent_id=agent.id,
            branch_position=position,
            item_type=branch_res.item_type,
            commit_sha=branch_commit[:8] if branch_commit else None,
        )

        # Materialize compacted resolved events for independent new session lifecycle
        resolved_source = parent_session.resolve_thread_events(target_thread.id)
        raw_sliced = list(resolved_source[: branch_res.slice_index])
        sliced_events = [e for e in raw_sliced if not self._is_attempt_transition_event(e)]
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
            new_session_config = owning_attempt.config.model_copy(deep=True)
            new_session_config.mode = target_thread.mode
            new_session = Session(
                agent_id=agent.id,
                custom_name=name,
                config=new_session_config,
                status=SessionStatus.ACTIVE,
                provenance=provenance,
                lineage=inherited_lineage,
                position=agent.next_session_position(),
                metadata=parent_session.metadata.model_copy(deep=True),
            )
            from seamus.harness.todos import reconstruct_todos_at_slice

            inherited_todos = reconstruct_todos_at_slice(
                target_thread, resolved_source, branch_res.slice_index
            )
            new_thread = Thread(
                custom_name=None,
                is_open=True,
                status=branch_res.status,
                events=sliced_events,
                todos=inherited_todos,
                base_commit_sha=branch_commit,
                persisted_event_count=len(sliced_events),
                events_loaded=True,
                mode=target_thread.mode,
                phase=target_thread.phase,
                metadata=target_thread.metadata.model_copy(deep=True),
            )
            new_session.head_attempt.threads = {new_thread.id: new_thread}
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
                    session_dir = ws_mgr.create_session_workspace(
                        new_session, agent, branch_from=branch_from
                    )
                    if not new_thread.base_commit_sha:
                        from seamus.persistence.outbox import get_local_head_sha

                        new_thread.base_commit_sha = get_local_head_sha(session_dir)
                    ws_mgr.ensure_sync_pr_branch_commit(agent.id, new_session.id)
                    pr = ws_mgr.open_sync_pr(new_session, agent)
                    if pr is None and ws_mgr.settings.enabled:
                        if (session_dir / ".git").exists():
                            ws_mgr._push_branch_best_effort(session_dir, "main", set_upstream=True)
                        pr = ws_mgr.open_sync_pr(new_session, agent)
                    if pr is None and ws_mgr.settings.enabled:
                        from seamus.persistence.outbox import OutboxOpType

                        new_session._needs_sync_pr_outbox = True  # type: ignore[attr-defined]
                        _ = OutboxOpType.OPEN_SYNC_PR

                    self._restore_external_repos_from_checkpoint(
                        ws_mgr,
                        agent=agent,
                        session=new_session,
                        parent_session_id=parent_session.id,
                        source_thread_id=target_thread.id,
                        provision_missing=True,
                        checkpoint_id=selected_cp_id,
                    )
                    try:
                        from seamus.harness.dind import clone_session_docker_data

                        clone_session_docker_data(
                            ws_mgr.workspace_root,
                            agent.id,
                            parent_session.id,
                            new_session.id,
                        )
                    except Exception:
                        logger.debug(
                            "Skipped docker_data clone for branched session %s",
                            new_session.id,
                            exc_info=True,
                        )
                except Exception:
                    logger.exception(
                        "Failed to initialize git workspace for branched session %s",
                        new_session.id,
                    )

                exclude_uid = (
                    branch_res.user_message_to_dispatch.id
                    if branch_res.user_message_to_dispatch is not None
                    else None
                )
                runner = self._copy_and_rewind_checkpoints(
                    ws_mgr,
                    agent=agent,
                    source_session_id=parent_session.id,
                    dest_session=new_session,
                    source_thread=target_thread,
                    dest_thread=new_thread,
                    sliced_events=sliced_events,
                    exclude_uid=exclude_uid,
                    target_checkpoint_id=selected_cp_id,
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

                persist_entities_to_sql_sync(
                    agent, new_session, list(new_session.all_threads().values())
                )
                try:
                    from seamus.persistence.db.repository import SqlPersistenceRepository
                    from seamus.persistence.sql_checkpointer import _run_coro_sync

                    async def _copy_sql_anchors() -> None:
                        sql_repo = SqlPersistenceRepository()
                        async with sql_repo.db.transaction() as conn:
                            await sql_repo.copy_resolved_events_to_thread(
                                conn,
                                source_thread_id=target_thread.id,
                                slice_index=branch_res.slice_index,
                                target_thread_id=new_thread.id,
                                strip_attempt_transitions=True,
                            )

                    _run_coro_sync(_copy_sql_anchors())
                except Exception:
                    logger.debug(
                        "Failed copying historical SQL anchors for branched thread %s",
                        new_thread.id,
                        exc_info=True,
                    )
                return new_session

    def _prepare_attempt_fork(
        self,
        agent_identifier: str,
        session_identifier: str,
        *,
        trigger: AttemptTrigger | str,
        trigger_reason: str | None = None,
        target_id: str | None = None,
        position: Literal["before", "after"] = "after",
        item_type: str | None = None,
        parent_attempt_id: str | None = None,
        new_config: AgentConfig | None = None,
        allow_active_runner: bool = False,
        auto_resume: bool | None = None,
        defer_resume: bool = False,
    ) -> dict[str, Any]:
        """Validate and resolve inputs for forking an Attempt inside an existing Session."""
        from seamus.harness.runner import SessionBusyError, get_runner_registry

        agent = self.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        trigger_enum = AttemptTrigger(trigger) if isinstance(trigger, str) else trigger

        if session.status == SessionStatus.KILLED or getattr(session, "archived", False):
            msg = f"Cannot fork attempt on {session.status.value} session '{session.id}'."
            raise ValueError(msg)

        if trigger_enum == AttemptTrigger.RETRY and session.paused:
            msg = f"Session '{session.id}' is paused. Turn off pause before retrying."
            raise SessionBusyError(msg)

        registry = get_runner_registry()
        runner = registry.peek_runner(str(session.id))
        if not allow_active_runner and runner is not None:
            if runner._active_task is not None and not runner._active_task.done():
                msg = f"Session '{session.id}' is currently executing a turn."
                raise SessionBusyError(msg)

        old_head = session.head_attempt
        source_attempt = (
            resolve_attempt(session, parent_attempt_id) if parent_attempt_id else old_head
        )

        resolved_target_id = target_id
        resolved_item_type = item_type
        if resolved_target_id is None and trigger_enum in (
            AttemptTrigger.RETRY,
            AttemptTrigger.RECOVERY,
        ):
            from seamus.harness.health_judge import (
                find_last_successful_bubble,
                find_last_successful_bubble_across_attempts,
            )

            open_th = source_attempt.get_open_thread(allow_create=False)
            bubble = (
                find_last_successful_bubble(open_th, session=session)
                if open_th is not None
                else None
            )
            if bubble is not None:
                resolved_target_id, resolved_item_type = bubble
            else:
                cross = find_last_successful_bubble_across_attempts(
                    session, start_attempt=source_attempt
                )
                if cross is not None:
                    source_attempt = resolve_attempt(session, cross[0])
                    resolved_target_id, resolved_item_type = cross[1], cross[2]

        branch_res: _BranchSliceResult | None = None
        target_rep_id: str | None = None
        provenance_id: str | None = None
        user_msg_to_dispatch: UserMessage | None = None

        if resolved_target_id is not None:
            source_attempt, target_thread, branch_res, target_rep_id, provenance_id = (
                self._locate_branch_target(
                    session,
                    resolved_id=resolved_target_id,
                    position=position,
                    item_type=resolved_item_type,
                    attempt=source_attempt,
                )
            )
            resolved_target_events = session.resolve_thread_events(target_thread.id)
            sliced_events = list(resolved_target_events[: branch_res.slice_index])
            should_resume = branch_res.should_resume if auto_resume is None else auto_resume
            next_thread_status = branch_res.status if should_resume else AgentStatus.AWAITING_USER
            user_msg_to_dispatch = branch_res.user_message_to_dispatch if should_resume else None
            slice_index = branch_res.slice_index
        else:
            open_th = source_attempt.get_open_thread(allow_create=True)
            assert open_th is not None
            target_thread = open_th
            if not target_thread.events_loaded:
                self.ensure_thread_events_loaded_sync(session, target_thread.id)
            resolved_target_events = session.resolve_thread_events(target_thread.id)
            sliced_events = list(resolved_target_events)
            should_resume = False if auto_resume is None else auto_resume
            next_thread_status = (
                AgentStatus.AWAITING_LLM if should_resume else AgentStatus.AWAITING_USER
            )
            slice_index = len(resolved_target_events)

        source_ref = (
            "HEAD"
            if source_attempt.id == old_head.id
            else (source_attempt.tip_commit or f"refs/seamus/attempts/{source_attempt.id}/tip")
        )
        return {
            "agent": agent,
            "session": session,
            "trigger_enum": trigger_enum,
            "trigger_reason": trigger_reason,
            "old_head": old_head,
            "source_attempt": source_attempt,
            "source_ref": source_ref,
            "target_thread": target_thread,
            "resolved_target_events": resolved_target_events,
            "branch_res": branch_res,
            "target_rep_id": target_rep_id,
            "provenance_id": provenance_id,
            "position": position,
            "sliced_events": sliced_events,
            "slice_index": slice_index,
            "should_resume": should_resume,
            "next_thread_status": next_thread_status,
            "user_msg_to_dispatch": user_msg_to_dispatch,
            "new_config": new_config,
            "allow_active_runner": allow_active_runner,
            "auto_resume": auto_resume,
            "defer_resume": defer_resume,
        }

    def _apply_attempt_fork(
        self,
        ctx: dict[str, Any],
        target_commit: str | None,
        *,
        selected_cp_id: str | None = None,
        ext_cp_override: dict[str, Any] | None = None,
        is_async: bool = False,
    ) -> dict[str, Any]:
        """Mutate domain entities, Git workspace (G1), and checkpoints for an Attempt fork."""
        from seamus.harness.runner import get_runner_registry

        agent: Agent = ctx["agent"]
        session: Session = ctx["session"]
        trigger_enum: AttemptTrigger = ctx["trigger_enum"]
        trigger_reason: str | None = ctx["trigger_reason"]
        old_head: Attempt = ctx["old_head"]
        source_attempt: Attempt = ctx["source_attempt"]
        target_thread: Thread = ctx["target_thread"]
        resolved_target_events: list[Any] = ctx["resolved_target_events"]
        branch_res: _BranchSliceResult | None = ctx["branch_res"]
        provenance_id: str | None = ctx["provenance_id"]
        position: Literal["before", "after"] = ctx["position"]
        sliced_events: list[Any] = ctx["sliced_events"]
        slice_index: int = ctx["slice_index"]
        next_thread_status: AgentStatus = ctx["next_thread_status"]
        new_config: AgentConfig | None = ctx["new_config"]

        ws_mgr = get_workspace_manager()
        old_repos = {r.id: r for r in session.config.repositories}
        was_failed = session.status == SessionStatus.FAILED

        # 1. Pin outgoing head Attempt tip ref before advancing main
        try:
            pinned_sha = ws_mgr.pin_attempt_tip_ref(agent.id, session.id, old_head.id)
            if pinned_sha:
                old_head.tip_commit = pinned_sha
        except Exception:
            logger.debug("Failed to pin tip ref for attempt %s", old_head.id, exc_info=True)

        # 2. Load external repo checkpoints (prefer SQL snapshot, legacy fallback)
        ext_cp = ext_cp_override
        if (
            ext_cp is None
            and not is_async
            and provenance_id is not None
            and session.config.repositories
        ):
            try:
                from seamus.persistence.db.repository import SqlPersistenceRepository
                from seamus.persistence.sql_checkpointer import _run_coro_sync

                ext_cp = _run_coro_sync(
                    SqlPersistenceRepository().get_external_checkpoint(
                        target_thread.id, selected_cp_id
                    )
                )
            except Exception:
                ext_cp = None
        if ext_cp is None and provenance_id is not None and session.config.repositories:
            try:
                ext_cp = ws_mgr.load_thread_external_checkpoints(
                    agent.id, session.id, target_thread.id
                )
            except Exception:
                ext_cp = None

        # 3. Transition outgoing head & close its threads
        old_status_before = old_head.status.value
        if trigger_enum == AttemptTrigger.RECOVERY:
            old_head.status = AttemptStatus.FAILED
            if trigger_reason and not old_head.failure_reason:
                old_head.failure_reason = trigger_reason
        elif old_head.status in (AttemptStatus.ACTIVE, AttemptStatus.RETRYING):
            old_head.status = AttemptStatus.SUPERSEDED
        for att in session.attempts.values():
            for th in att.threads.values():
                if th.is_open:
                    th.is_open = False
                    th.touch()
        old_head.touch()

        # 4. Build new Attempt + zero-copy sliced Thread (with depth-1 path compression)
        next_index = max((a.index for a in session.attempts.values()), default=0) + 1
        effective_config = (
            new_config.model_copy(deep=True)
            if new_config is not None
            else source_attempt.config.model_copy(deep=True)
        )
        if new_config is not None:
            if effective_config.mode == target_thread.mode:
                effective_mode, effective_phase = normalize_mode_and_phase(
                    effective_config.mode, target_thread.phase
                )
            else:
                effective_mode, effective_phase = normalize_mode_and_phase(
                    effective_config.mode, None
                )
        else:
            effective_mode, effective_phase = target_thread.mode, target_thread.phase

        base_cutoff = target_thread.parent_event_cutoff or 0
        if target_thread.parent_thread_id is not None and slice_index <= base_cutoff:
            zero_copy_parent_id = target_thread.parent_thread_id
            zero_copy_cutoff = slice_index
        else:
            zero_copy_parent_id = target_thread.id
            zero_copy_cutoff = slice_index

        session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
        from seamus.persistence.outbox import get_local_head_sha

        current_head_sha = get_local_head_sha(session_dir)

        from seamus.harness.todos import reconstruct_todos_at_slice

        inherited_todos = reconstruct_todos_at_slice(
            target_thread, resolved_target_events, slice_index
        )
        new_thread = Thread(
            custom_name=None,
            is_open=True,
            status=next_thread_status,
            events=[],
            parent_thread_id=zero_copy_parent_id,
            parent_event_cutoff=zero_copy_cutoff,
            base_commit_sha=target_commit or current_head_sha,
            persisted_event_count=0,
            events_loaded=True,
            mode=effective_mode,
            phase=effective_phase,
            active_skills=list(target_thread.active_skills),
            todos=inherited_todos,
            metadata=target_thread.metadata.model_copy(deep=True),
        )
        new_attempt = Attempt(
            session_id=session.id,
            index=next_index,
            parent_attempt_id=source_attempt.id,
            status=AttemptStatus.ACTIVE,
            trigger=trigger_enum,
            trigger_reason=trigger_reason,
            config=effective_config,
            active_plan_id=source_attempt.active_plan_id,
            secret_versions=dict(source_attempt.secret_versions),
            provenance=AttemptProvenance(
                parent_attempt_id=source_attempt.id,
                parent_thread_id=target_thread.id,
                parent_target_id=provenance_id or "",
                parent_slice_index=slice_index,
                position=position,
                item_type=branch_res.item_type if branch_res else None,
                commit_sha=target_commit[:8] if target_commit else None,
            ),
            threads={new_thread.id: new_thread},
        )
        session.attempts[new_attempt.id] = new_attempt
        session.head_attempt_id = new_attempt.id
        session.status = SessionStatus.ACTIVE
        session.touch()
        agent.touch()

        # 5. Copy & rewind LangGraph checkpoints (sync; async runs in fork_attempt_async)
        exclude_uid = (
            ctx["user_msg_to_dispatch"].id if ctx["user_msg_to_dispatch"] is not None else None
        )
        registry = get_runner_registry()
        runner = registry.peek_runner(str(session.id))
        if not is_async:
            runner = self._copy_and_rewind_checkpoints(
                ws_mgr,
                agent=agent,
                source_session_id=session.id,
                dest_session=session,
                source_thread=target_thread,
                dest_thread=new_thread,
                sliced_events=sliced_events,
                exclude_uid=exclude_uid,
                target_checkpoint_id=selected_cp_id,
            )

        # 6. Insert ONLY inline ATTEMPT_TRANSITION event into zero-copy new_thread
        from seamus.harness.messages import extract_last_run_error

        failure_reason = old_head.failure_reason or source_attempt.failure_reason
        failure_error_type: str | None = None
        last_err_info = extract_last_run_error(resolved_target_events)
        if last_err_info is None:
            for th in sorted(old_head.threads.values(), key=lambda t: t.created_at, reverse=True):
                last_err_info = extract_last_run_error(session.resolve_thread_events(th.id))
                if last_err_info is not None:
                    break
        if last_err_info is not None:
            if not failure_reason:
                failure_reason = last_err_info.message
            failure_error_type = last_err_info.errorType

        transition_ev: dict[str, Any] = {
            "type": "ATTEMPT_TRANSITION",
            "session_id": str(session.id),
            "from_attempt_id": str(source_attempt.id),
            "from_attempt_index": source_attempt.index,
            "from_attempt_status": (
                source_attempt.status.value
                if source_attempt.id != old_head.id
                else old_head.status.value
            ),
            "to_attempt_id": str(new_attempt.id),
            "to_attempt_index": new_attempt.index,
            "trigger": trigger_enum.value,
            "trigger_reason": trigger_reason,
            "failure_reason": failure_reason,
            "failure_error_type": failure_error_type,
            "fork_message_id": provenance_id,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        new_thread.events.append(transition_ev)
        new_thread.persisted_event_count = len(new_thread.events)

        # 7. Sync external repos on config change or historical rewind
        if new_config is not None:
            new_repos = {r.id: r for r in new_config.repositories}
            ext_mgr = get_external_repo_manager()
            removed_ids = set(old_repos.keys()) - set(new_repos.keys())
            if removed_ids:
                old_mounts = calculate_mount_paths(list(old_repos.values()))
                for rem_id in removed_ids:
                    ext_mgr.unmount_working_copy(
                        agent.id, session.id, old_mounts.get(rem_id, "repo")
                    )
            added_ids = set(new_repos.keys()) - set(old_repos.keys())
            if added_ids:
                new_mounts = calculate_mount_paths(new_config.repositories)
                for add_id in added_ids:
                    ext_mgr.provision_session_working_copy(
                        agent.id,
                        session.id,
                        new_repos[add_id],
                        new_mounts.get(add_id, "repo"),
                    )
        if ext_cp is not None and session.config.repositories:
            ext_mgr = get_external_repo_manager()
            for repo_cfg in session.config.repositories:
                rec_data = (
                    ext_cp.get("repositories", {}).get(repo_cfg.id)
                    if isinstance(ext_cp, dict)
                    else None
                )
                if rec_data:
                    record = MountedRepositoryCheckpointRecord.model_validate(rec_data)
                    ext_mgr.restore_working_copy_checkpoint(
                        agent.id,
                        session.id,
                        record,
                        parent_session_id=session.id,
                    )

        # 8. G1 monotonic workspace rewind ONLY when target_commit differs from current HEAD
        if target_commit and target_commit != current_head_sha:
            try:
                secret_versions = runner._loaded_secret_versions if runner is not None else None
                ws_mgr.rewind_workspace_to_commit(
                    agent.id,
                    session.id,
                    target_commit,
                    new_attempt.id,
                    new_attempt.index,
                    session,
                    secret_versions=secret_versions,
                )
            except Exception:
                logger.exception("Failed workspace rewind during attempt fork for %s", session.id)

        reopen_sync_pr = False
        if was_failed:
            try:
                ws_mgr.ensure_sync_pr_branch_commit(agent.id, session.id)
                pr = ws_mgr.open_sync_pr(session, agent)
                if pr is None and ws_mgr.settings.enabled:
                    reopen_sync_pr = True
            except Exception:
                logger.debug("Deferred Sync PR reopen on attempt revival for %s", session.id)
                reopen_sync_pr = ws_mgr.settings.enabled

        fp_changed = (
            runner is None
            or old_head.config.execution_fingerprint() != effective_config.execution_fingerprint()
        )
        reloaded_runner = runner
        if fp_changed:
            registry.reload_session_runner(session)
            reloaded_runner = registry.peek_runner(str(session.id))
        if reloaded_runner is not None:
            reloaded_runner._sql_flushed_seq[new_thread.id] = 0

        return {
            "new_attempt": new_attempt,
            "new_thread": new_thread,
            "runner": reloaded_runner,
            "transition_ev": transition_ev,
            "reopen_sync_pr": reopen_sync_pr,
            "old_status_before": old_status_before,
        }

    def fork_attempt(
        self,
        agent_identifier: str,
        session_identifier: str,
        *,
        trigger: AttemptTrigger | str,
        trigger_reason: str | None = None,
        target_id: str | None = None,
        position: Literal["before", "after"] = "after",
        item_type: str | None = None,
        parent_attempt_id: str | None = None,
        new_config: AgentConfig | None = None,
        allow_active_runner: bool = False,
        auto_resume: bool | None = None,
        defer_resume: bool = False,
    ) -> Attempt:
        """Fork a new Attempt inside an existing Session (sync entrypoint)."""
        ctx = self._prepare_attempt_fork(
            agent_identifier,
            session_identifier,
            trigger=trigger,
            trigger_reason=trigger_reason,
            target_id=target_id,
            position=position,
            item_type=item_type,
            parent_attempt_id=parent_attempt_id,
            new_config=new_config,
            allow_active_runner=allow_active_runner,
            auto_resume=auto_resume,
            defer_resume=defer_resume,
        )
        ws_mgr = get_workspace_manager()
        target_commit: str | None = None
        selected_cp_id: str | None = None
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            sql_repo = SqlPersistenceRepository()
            target_commit = _run_coro_sync(
                sql_repo.resolve_git_commit_sha_at_slice(
                    ctx["target_thread"].id, ctx["slice_index"]
                )
            )
            selected_cp_id = _run_coro_sync(
                sql_repo.resolve_checkpoint_id_at_slice(ctx["target_thread"].id, ctx["slice_index"])
            )
        except Exception:
            logger.debug("Sync SQL fork anchor lookup skipped", exc_info=True)

        if target_commit is None and ctx["provenance_id"]:
            try:
                target_commit = ws_mgr.find_commit_for_event(
                    ctx["agent"].id,
                    ctx["session"].id,
                    ctx["provenance_id"],
                    before=(position == "before"),
                    ref=ctx["source_ref"],
                )
                if not target_commit and ctx["target_rep_id"] != ctx["provenance_id"]:
                    target_commit = ws_mgr.find_commit_for_event(
                        ctx["agent"].id,
                        ctx["session"].id,
                        ctx["target_rep_id"],
                        before=(position == "before"),
                        ref=ctx["source_ref"],
                    )
            except Exception:
                target_commit = None

        res = self._apply_attempt_fork(
            ctx,
            target_commit,
            selected_cp_id=selected_cp_id,
            is_async=False,
        )
        session: Session = ctx["session"]
        agent: Agent = ctx["agent"]
        new_attempt: Attempt = res["new_attempt"]
        new_thread: Thread = res["new_thread"]
        runner = res["runner"]

        if runner is not None:
            runner.broadcaster.broadcast_sync(res["transition_ev"])

        from seamus.persistence.backfill import persist_entities_to_sql_sync

        persist_entities_to_sql_sync(agent, session, list(session.all_threads().values()))
        if runner is not None:
            runner._sql_flushed_seq[new_thread.id] = len(new_thread.events)

        if ctx["should_resume"] and runner is not None:
            if ctx["defer_resume"]:
                runner._pending_attempt_resume = (new_thread, ctx["user_msg_to_dispatch"])
            else:
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(
                        runner.resume_turn(new_thread, user_message=ctx["user_msg_to_dispatch"])
                    )
                except RuntimeError:
                    pass

        return new_attempt

    async def fork_attempt_async(
        self,
        agent_identifier: str,
        session_identifier: str,
        *,
        trigger: AttemptTrigger | str,
        trigger_reason: str | None = None,
        target_id: str | None = None,
        position: Literal["before", "after"] = "after",
        item_type: str | None = None,
        parent_attempt_id: str | None = None,
        new_config: AgentConfig | None = None,
        allow_active_runner: bool = False,
        auto_resume: bool | None = None,
        defer_resume: bool = False,
    ) -> Attempt:
        """Fork a new Attempt inside an existing Session (async SQL-first + outbox entrypoint)."""
        pre_agent = self.resolve_agent(agent_identifier)
        pre_session = resolve_session(pre_agent, session_identifier)
        for th in list(pre_session.all_threads().values()):
            if not th.events_loaded:
                await self.ensure_thread_events_loaded(pre_session, th.id)

        ctx = self._prepare_attempt_fork(
            agent_identifier,
            session_identifier,
            trigger=trigger,
            trigger_reason=trigger_reason,
            target_id=target_id,
            position=position,
            item_type=item_type,
            parent_attempt_id=parent_attempt_id,
            new_config=new_config,
            allow_active_runner=allow_active_runner,
            auto_resume=auto_resume,
            defer_resume=defer_resume,
        )
        agent: Agent = ctx["agent"]
        session: Session = ctx["session"]
        ws_mgr = get_workspace_manager()
        target_commit: str | None = None
        selected_cp_id: str | None = None
        ext_cp_override: dict[str, Any] | None = None

        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import OutboxOpType, get_local_head_sha, get_outbox_worker

        sql_repo = SqlPersistenceRepository()
        try:
            target_commit = await sql_repo.resolve_git_commit_sha_at_slice(
                ctx["target_thread"].id, ctx["slice_index"]
            )
            selected_cp_id = await sql_repo.resolve_checkpoint_id_at_slice(
                ctx["target_thread"].id, ctx["slice_index"]
            )
            if session.config.repositories and ctx["provenance_id"] is not None:
                ext_cp_override = await sql_repo.get_external_checkpoint(
                    ctx["target_thread"].id, selected_cp_id
                )
        except Exception:
            logger.debug("Async SQL fork anchor lookup skipped", exc_info=True)

        if target_commit is None and ctx["provenance_id"]:
            try:
                target_commit = await asyncio.to_thread(
                    ws_mgr.find_commit_for_event,
                    agent.id,
                    session.id,
                    ctx["provenance_id"],
                    before=(position == "before"),
                    ref=ctx["source_ref"],
                )
                if not target_commit and ctx["target_rep_id"] != ctx["provenance_id"]:
                    target_commit = await asyncio.to_thread(
                        ws_mgr.find_commit_for_event,
                        agent.id,
                        session.id,
                        ctx["target_rep_id"],
                        before=(position == "before"),
                        ref=ctx["source_ref"],
                    )
            except Exception:
                target_commit = None

        session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
        head_before = get_local_head_sha(session_dir)

        res = self._apply_attempt_fork(
            ctx,
            target_commit,
            selected_cp_id=selected_cp_id,
            ext_cp_override=ext_cp_override,
            is_async=True,
        )
        new_attempt: Attempt = res["new_attempt"]
        new_thread: Thread = res["new_thread"]
        old_head: Attempt = ctx["old_head"]

        exclude_uid = (
            ctx["user_msg_to_dispatch"].id if ctx["user_msg_to_dispatch"] is not None else None
        )
        runner = await self._copy_and_rewind_checkpoints_async(
            agent=agent,
            source_session_id=session.id,
            dest_session=session,
            source_thread=ctx["target_thread"],
            dest_thread=new_thread,
            sliced_events=ctx["sliced_events"],
            exclude_uid=exclude_uid,
            target_checkpoint_id=selected_cp_id,
        )
        if res["runner"] is not None:
            runner = res["runner"]

        head_after = get_local_head_sha(session_dir)
        workspace_changed = bool(head_after and head_after != head_before)

        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
                head_attempt_id=session.head_attempt_id,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                paused=session.paused,
                pinned=session.pinned,
                position=session.position,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                metadata_json=session.metadata.model_dump(mode="json"),
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await self._upsert_attempt_row(conn, sql_repo, session.id, old_head)
            await self._upsert_attempt_row(conn, sql_repo, session.id, new_attempt)
            for th in (*old_head.threads.values(), *new_attempt.threads.values()):
                owner_att_id = old_head.id if th.id in old_head.threads else new_attempt.id
                await sql_repo.upsert_thread(
                    conn,
                    thread_id=th.id,
                    session_id=session.id,
                    attempt_id=owner_att_id,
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
                    parent_thread_id=th.parent_thread_id,
                    parent_event_cutoff=th.parent_event_cutoff,
                    base_commit_sha=th.base_commit_sha,
                    event_count=len(th.events) if th.events_loaded else th.persisted_event_count,
                    pending_wait_json=th.pending_wait,
                    metadata_json=th.metadata.model_dump(mode="json"),
                    created_at=th.created_at,
                    touched_at=th.last_touched_at,
                )
            await sql_repo.append_thread_events_batch(
                conn,
                thread_id=new_thread.id,
                rows=[
                    (
                        0,
                        "ATTEMPT_TRANSITION",
                        dict(res["transition_ev"]),
                        new_thread.base_commit_sha,
                        selected_cp_id,
                    )
                ],
                total_event_count=len(new_thread.events),
            )
            if old_head.tip_commit:
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{session.id}",
                    session_id=session.id,
                    op_type=OutboxOpType.PUSH_REF,
                    idempotency_key=f"pin-att:{old_head.id}:{uuid4().hex}",
                    payload_json={
                        "agent_id": str(agent.id),
                        "session_id": str(session.id),
                        "ref_name": f"refs/seamus/attempts/{old_head.id}/tip",
                    },
                )
            if workspace_changed:
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{session.id}",
                    session_id=session.id,
                    op_type=OutboxOpType.PUSH_BRANCH,
                    idempotency_key=f"fork-att:{new_attempt.id}:{uuid4().hex}",
                    payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
                )
            if res["reopen_sync_pr"]:
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{session.id}",
                    session_id=session.id,
                    op_type=OutboxOpType.OPEN_SYNC_PR,
                    idempotency_key=f"reopen-pr:{session.id}:{uuid4().hex}",
                    payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
                )
        if old_head.tip_commit or workspace_changed or res["reopen_sync_pr"]:
            get_outbox_worker().notify()

        if runner is not None:
            runner._sql_flushed_seq[new_thread.id] = len(new_thread.events)
            await runner.broadcaster.broadcast(res["transition_ev"])

        if ctx["should_resume"] and runner is not None:
            if ctx["defer_resume"]:
                runner._pending_attempt_resume = (new_thread, ctx["user_msg_to_dispatch"])
            else:
                await runner.resume_turn(new_thread, user_message=ctx["user_msg_to_dispatch"])

        return new_attempt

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
                        ws_mgr = get_workspace_manager()
                        from seamus.persistence.outbox import get_local_head_sha

                        session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
                        base_sha = get_local_head_sha(session_dir)
                        if base_sha:
                            thread.base_commit_sha = base_sha
                    except Exception:
                        pass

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

            # 1. Archive workspace plan files and close active plan if present
            if thread.mode == ModeName.PLAN.value:
                try:
                    ws_mgr.archive_session_plan_files(agent.id, session.id)
                    ws_mgr.commit_local_data_changes(agent.id, session.id, thread.id)
                except Exception:
                    logger.exception(
                        "Failed to archive plan files upon Sync PR accept for session %s",
                        session.id,
                    )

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
                    ws_mgr.commit_local_data_changes(agent.id, session.id, thread.id)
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

            # 3. Approve and merge active Sync PR into main
            try:
                ws_mgr.merge_sync_pr(session, agent)
            except Exception:
                logger.exception("Failed to merge Sync PR for session %s", session.id)

            # 4. Open a new thread on the same session branch (Plan mode resets to Discuss)
            new_thread = session.create_thread(mode=thread.mode, phase=None)
            try:
                from seamus.persistence.outbox import get_local_head_sha

                session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
                base_sha = get_local_head_sha(session_dir)
                if base_sha:
                    new_thread.base_commit_sha = base_sha
            except Exception:
                pass
            session.touch()
            agent.touch()

            try:
                from seamus.harness.runner import get_runner_registry

                runner = get_runner_registry()._runners.get(str(session.id))
                if runner is not None:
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

            # 5. Open a renewed Sync PR (adding empty marker commit if session HEAD == agent HEAD)
            try:
                ws_mgr.ensure_sync_pr_branch_commit(agent.id, session.id)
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
        # Capture before create_thread(): reuse-empty mutates the reused thread's mode in place.
        archiving_plan_files = (
            old_thread.mode == ModeName.PLAN.value and target_mode != ModeName.PLAN.value
        )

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
        try:
            from seamus.persistence.outbox import get_local_head_sha

            session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
            base_sha = get_local_head_sha(session_dir)
            if base_sha:
                new_thread.base_commit_sha = base_sha
        except Exception:
            pass
        session.touch()
        agent.touch()

        if runner is not None:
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
            if archiving_plan_files:
                ws_mgr.archive_session_plan_files(agent.id, session.id)
            ws_mgr.commit_local_data_changes(agent.id, session.id, old_thread.id)
        except Exception:
            logger.exception("Failed to commit deliverables during mode switch for %s", session.id)

        try:
            from seamus.persistence.backfill import persist_entities_to_sql_sync

            persist_entities_to_sql_sync(agent, session, list(session.all_threads().values()))
        except Exception:
            logger.debug("Sync SQL persist_entities failed on switch_session_mode", exc_info=True)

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
        # Capture before create_thread(): reuse-empty mutates the reused thread's mode in place.
        archiving_plan_files = (
            old_thread.mode == ModeName.PLAN.value and target_mode != ModeName.PLAN.value
        )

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
        try:
            from seamus.persistence.outbox import get_local_head_sha

            session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
            base_sha = await asyncio.to_thread(get_local_head_sha, session_dir)
            if base_sha:
                new_thread.base_commit_sha = base_sha
        except Exception:
            pass
        session.touch()
        agent.touch()

        if runner is not None:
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

        if archiving_plan_files:
            await asyncio.to_thread(ws_mgr.archive_session_plan_files, agent.id, session.id)
        local_sha = await asyncio.to_thread(
            ws_mgr.commit_local_data_changes, agent.id, session.id, old_thread.id
        )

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
                head_attempt_id=session.head_attempt_id,
                config_json=session.config.model_dump(mode="json"),
                status=session.status.value,
                paused=session.paused,
                pinned=session.pinned,
                position=session.position,
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                total_exchange_count=session.total_exchange_count,
                metadata_json=session.metadata.model_dump(mode="json"),
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await self._upsert_attempt_row(conn, sql_repo, session.id, session.head_attempt)
            for th in (old_thread, new_thread):
                await sql_repo.upsert_thread(
                    conn,
                    thread_id=th.id,
                    session_id=session.id,
                    attempt_id=session.head_attempt_id,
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
                    parent_thread_id=th.parent_thread_id,
                    parent_event_cutoff=th.parent_event_cutoff,
                    base_commit_sha=th.base_commit_sha,
                    event_count=len(th.events) if th.events_loaded else th.persisted_event_count,
                    pending_wait_json=th.pending_wait,
                    metadata_json=th.metadata.model_dump(mode="json"),
                    created_at=th.created_at,
                    touched_at=th.last_touched_at,
                )
            if local_sha is not None:
                await sql_repo.enqueue_outbox_job(
                    conn,
                    repo_key=f"session:{session.id}",
                    session_id=session.id,
                    op_type=OutboxOpType.PUSH_BRANCH,
                    idempotency_key=f"mode-push:{session.id}:{uuid4().hex}",
                    payload_json={"agent_id": str(agent.id), "session_id": str(session.id)},
                )
        if local_sha is not None:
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
                            from seamus.domain.entities import (
                                Attempt,
                                AttemptProvenance,
                                AttemptStatus,
                                AttemptTrigger,
                                deterministic_legacy_attempt_id,
                            )

                            raw_attempts = session_payload.get("attempts")
                            hydrated_attempts: dict[UUID, Attempt] = {}
                            attempt_thread_specs: list[tuple[Attempt, list[dict[str, Any]]]] = []

                            if isinstance(raw_attempts, list) and raw_attempts:
                                for idx, att_data in enumerate(raw_attempts, start=1):
                                    if not isinstance(att_data, dict):
                                        continue
                                    att_id = parse_uuid(str(att_data.get("id") or "")) or uuid4()
                                    att_raw_cfg = att_data.get("config") or persisted_config
                                    att_secret_versions: dict[str, int] = dict(
                                        att_data.get("secret_versions") or {}
                                    )
                                    for _, ref in find_secret_references(
                                        json.dumps(att_raw_cfg), allow_version=True
                                    ):
                                        if ref.version is not None:
                                            att_secret_versions.setdefault(
                                                f"{ref.normalized_path}:{ref.field}", ref.version
                                            )
                                    att_cfg = AgentConfig.model_validate(
                                        strip_secret_versions(att_raw_cfg)
                                    )
                                    att_created_str = att_data.get("created_at")
                                    att_created = (
                                        datetime.fromisoformat(att_created_str)
                                        if att_created_str
                                        else session_created_at
                                    )
                                    att_touched_str = att_data.get("last_touched_at")
                                    att_touched = (
                                        datetime.fromisoformat(att_touched_str)
                                        if att_touched_str
                                        else att_created
                                    )
                                    att_status_val = att_data.get("status", "ACTIVE")
                                    att_status = (
                                        AttemptStatus(att_status_val)
                                        if att_status_val in AttemptStatus.__members__
                                        else AttemptStatus.ACTIVE
                                    )
                                    att_trigger_val = att_data.get("trigger", "initial")
                                    try:
                                        att_trigger = AttemptTrigger(att_trigger_val)
                                    except ValueError:
                                        att_trigger = AttemptTrigger.INITIAL
                                    att_prov_data = att_data.get("provenance")
                                    att_prov = (
                                        AttemptProvenance.model_validate(att_prov_data)
                                        if att_prov_data
                                        else None
                                    )
                                    att = Attempt(
                                        id=att_id,
                                        session_id=session_id,
                                        index=int(att_data.get("index") or idx),
                                        parent_attempt_id=parse_uuid(
                                            str(att_data.get("parent_attempt_id") or "")
                                        ),
                                        created_at=att_created,
                                        last_touched_at=att_touched,
                                        status=att_status,
                                        trigger=att_trigger,
                                        trigger_reason=att_data.get("trigger_reason"),
                                        failure_reason=att_data.get("failure_reason"),
                                        config=att_cfg,
                                        active_plan_id=att_data.get("active_plan_id"),
                                        secret_versions=att_secret_versions,
                                        provenance=att_prov,
                                        tip_commit=att_data.get("tip_commit"),
                                    )
                                    hydrated_attempts[att_id] = att
                                    attempt_thread_specs.append(
                                        (att, list(att_data.get("threads") or []))
                                    )

                            if not hydrated_attempts:
                                legacy_att_id = deterministic_legacy_attempt_id(session_id)
                                if session_status == SessionStatus.KILLED:
                                    legacy_att_status = AttemptStatus.ABANDONED
                                elif session_status == SessionStatus.FAILED:
                                    legacy_att_status = AttemptStatus.FAILED
                                else:
                                    legacy_att_status = AttemptStatus.ACTIVE
                                legacy_att = Attempt(
                                    id=legacy_att_id,
                                    session_id=session_id,
                                    index=1,
                                    parent_attempt_id=None,
                                    created_at=session_created_at,
                                    last_touched_at=session_created_at,
                                    status=legacy_att_status,
                                    trigger=AttemptTrigger.INITIAL,
                                    config=session_config,
                                    active_plan_id=session_payload.get("active_plan_id"),
                                    secret_versions=loaded_secret_versions,
                                )
                                hydrated_attempts[legacy_att_id] = legacy_att
                                attempt_thread_specs.append(
                                    (legacy_att, list(session_payload.get("threads", [])))
                                )

                            head_att_id = parse_uuid(
                                str(session_payload.get("head_attempt_id") or "")
                            )
                            if head_att_id not in hydrated_attempts:
                                head_att_id = max(
                                    hydrated_attempts.values(),
                                    key=lambda a: (a.index, a.created_at),
                                ).id

                            session = Session(
                                id=session_id,
                                agent_id=agent.id,
                                custom_name=(
                                    session_payload.get("custom_name")
                                    or session_payload.get("name")
                                ),
                                daemon_name=session_payload.get("daemon_name"),
                                status=session_status,
                                provenance=provenance,
                                lineage=lineage,
                                attempts=hydrated_attempts,
                                head_attempt_id=head_att_id,
                                created_at=session_created_at,
                            )

                            session_repaired = False
                            for att, threads_data in attempt_thread_specs:
                                for t_data in threads_data:
                                    t_id = parse_uuid(str(t_data.get("id") or ""))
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

                                    # Hydrate thread events from Gitea & local workspace,
                                    # picking whichever has more turn progress.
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
                                            loaded_sql = sql_temp.load_thread_from_sql_sync(
                                                thread.id
                                            )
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
                                    if att.id == session.head_attempt_id and thread.is_open:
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

                                        if (
                                            has_terminal_err
                                            or session.status == SessionStatus.FAILED
                                        ):
                                            if thread.status != AgentStatus.ERROR:
                                                thread.status = AgentStatus.ERROR
                                                session_repaired = True
                                            if session.status == SessionStatus.ACTIVE:
                                                session.fail()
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

                                    att.threads[thread.id] = thread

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
        registry = get_runner_registry()

        for agent_id, session_id, thread_id in pending:
            agent = self._agents.get(agent_id)
            if agent is None:
                continue
            session = agent.sessions.get(session_id)
            if session is None or not session.is_active or session.paused:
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

                await self.ensure_thread_events_loaded(session, thread.id)
                resolved_events = session.resolve_thread_events(thread.id)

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

                chat_msgs = aggregate_events_to_chat_messages(resolved_events)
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
                        mid = (
                            getattr(ev, "message_id", None)
                            or getattr(ev, "messageId", None)
                            or (
                                ev.get("message_id") or ev.get("messageId")
                                if isinstance(ev, dict)
                                else None
                            )
                        )
                        eid = getattr(ev, "id", None) or (
                            ev.get("id") if isinstance(ev, dict) else None
                        )
                        if str(mid or "") == last_u.id or str(eid or "") == last_u.id:
                            last_u_end_idx = ev_i
                    orig_local_len = len(thread.events)
                    trimmed_events = False
                    if last_u_end_idx is not None and last_u_end_idx + 1 < len(thread.events):
                        thread.events = list(thread.events[: last_u_end_idx + 1])
                        trimmed_events = True
                    elif (
                        last_u_end_idx is None
                        and thread.parent_thread_id is not None
                        and len(thread.events) > 0
                    ):
                        thread.events = []
                        trimmed_events = True

                    if trimmed_events:
                        from seamus.harness.todos import reconstruct_todos_at_slice

                        trimmed_count = orig_local_len - len(thread.events)
                        new_slice_idx = max(0, len(resolved_events) - trimmed_count)
                        thread.todos = reconstruct_todos_at_slice(
                            thread, resolved_events, new_slice_idx
                        )
                        thread.persisted_event_count = len(thread.events)
                        runner._sql_flushed_seq[thread.id] = len(thread.events)
                        try:
                            from seamus.persistence.db.repository import SqlPersistenceRepository
                            from seamus.persistence.events import serialize_event_for_storage

                            sql_repo = SqlPersistenceRepository()
                            rows: list[tuple[int, str, dict[str, Any], str | None, str | None]] = [
                                (
                                    i,
                                    *serialize_event_for_storage(ev),
                                    None,
                                    None,
                                )
                                for i, ev in enumerate(thread.events)
                            ]
                            async with sql_repo.db.transaction() as conn:
                                await sql_repo.replace_thread_events(
                                    conn, thread_id=thread.id, events=rows
                                )
                                await sql_repo.update_thread_todos(
                                    conn,
                                    thread_id=thread.id,
                                    todos_json=[t.model_dump(mode="json") for t in thread.todos],
                                )
                        except Exception:
                            logger.debug("SQL trim replace failed on resume", exc_info=True)

                    if runner.checkpointer is not None:
                        await runner.checkpointer.arewind_thread_to_events(
                            thread.id.hex,
                            session.resolve_thread_events(thread.id),
                            exclude_user_message_id=last_u.id,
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
                    try:
                        from seamus.persistence.db.repository import SqlPersistenceRepository

                        sql_repo = SqlPersistenceRepository()
                        async with sql_repo.db.transaction() as conn:
                            await sql_repo.update_thread_status(
                                conn, thread_id=thread.id, status=thread.status.value
                            )
                    except Exception:
                        logger.debug("SQL thread status update failed on resume", exc_info=True)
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
