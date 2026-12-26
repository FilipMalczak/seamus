"""Async SQL repository operations for Seamus domain, events, outbox, and sync state."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from seamus.harness.usage import QUANT_8DP, UsageRecord
from seamus.persistence.db.engine import DatabaseManager, get_db_manager
from seamus.persistence.db.tables import (
    agents_table,
    attempts_table,
    diff_cache_table,
    git_outbox_table,
    git_sync_state_table,
    lg_blob_data_table,
    lg_checkpoint_blobs_table,
    lg_checkpoint_writes_table,
    lg_checkpoints_table,
    llm_usage_table,
    mounted_repo_prs_table,
    sessions_table,
    system_state_table,
    thread_comments_table,
    thread_events_table,
    thread_external_checkpoints_table,
    threads_table,
)


def _dialect_upsert(conn: AsyncConnection, table: Any) -> Any:
    """Return a dialect-aware insert statement supporting on_conflict_do_update."""
    if conn.dialect.name == "postgresql":
        return pg_insert(table)
    return sqlite_insert(table)


def _strip_nul_bytes(value: Any) -> Any:
    """Recursively strip NUL (\\x00) bytes from JSON-serializable values.

    PostgreSQL ``JSONB`` rejects ``\\u0000`` escape sequences with
    ``UntranslatableCharacter``; model outputs or binary-ish tool arguments
    restored from ``BYTEA`` checkpoints can contain them.
    """
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {
            (_strip_nul_bytes(k) if isinstance(k, str) else k): _strip_nul_bytes(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_strip_nul_bytes(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_strip_nul_bytes(item) for item in value)
    return value


class SqlPersistenceRepository:
    """Async repository encapsulating SQL reads/writes for Seamus persistence."""

    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db_manager()

    # ------------------------------------------------------------------
    # Agents, Sessions, Threads
    # ------------------------------------------------------------------

    async def upsert_agent(
        self,
        conn: AsyncConnection,
        *,
        agent_id: UUID,
        custom_name: str | None,
        generated_name: str,
        config_json: dict[str, Any],
        credentials_snapshot_json: dict[str, Any] | None = None,
        metadata_json: dict[str, Any] | None = None,
        archived: bool,
        created_at: datetime,
        updated_at: datetime,
        position: int | None = None,
    ) -> None:
        stmt = _dialect_upsert(conn, agents_table).values(
            id=agent_id,
            custom_name=custom_name,
            generated_name=generated_name,
            config_json=config_json,
            credentials_snapshot_json=credentials_snapshot_json,
            metadata_json=metadata_json,
            archived=archived,
            created_at=created_at,
            position=0 if position is None else position,
            updated_at=updated_at,
        )
        update_values: dict[str, Any] = {
            "custom_name": stmt.excluded.custom_name,
            "generated_name": stmt.excluded.generated_name,
            "config_json": stmt.excluded.config_json,
            "credentials_snapshot_json": func.coalesce(
                stmt.excluded.credentials_snapshot_json,
                agents_table.c.credentials_snapshot_json,
            ),
            "metadata_json": func.coalesce(
                stmt.excluded.metadata_json,
                agents_table.c.metadata_json,
            ),
            "archived": stmt.excluded.archived,
            "updated_at": stmt.excluded.updated_at,
        }
        if position is not None:
            update_values["position"] = stmt.excluded.position
        stmt = stmt.on_conflict_do_update(
            index_elements=[agents_table.c.id],
            set_=update_values,
        )
        await conn.execute(stmt)

    async def upsert_session(
        self,
        conn: AsyncConnection,
        *,
        session_id: UUID,
        agent_id: UUID,
        custom_name: str | None,
        daemon_name: str | None,
        config_json: dict[str, Any],
        status: str,
        active_plan_id: str | None,
        provenance_json: dict[str, Any] | None,
        lineage_json: list[dict[str, Any]],
        total_exchange_count: int,
        archived: bool,
        created_at: datetime,
        touched_at: datetime,
        head_attempt_id: UUID | None = None,
        paused: bool = False,
        pinned: bool = False,
        position: int | None = None,
        metadata_json: dict[str, Any] | None = None,
        past_ids_json: list[str] | None = None,
    ) -> None:
        stmt = _dialect_upsert(conn, sessions_table).values(
            id=session_id,
            agent_id=agent_id,
            custom_name=custom_name,
            daemon_name=daemon_name,
            config_json=config_json,
            status=status,
            paused=paused,
            pinned=pinned,
            position=0 if position is None else position,
            active_plan_id=active_plan_id,
            provenance_json=provenance_json,
            lineage_json=lineage_json,
            past_ids_json=past_ids_json,
            head_attempt_id=head_attempt_id,
            total_exchange_count=total_exchange_count,
            archived=archived,
            metadata_json=metadata_json,
            created_at=created_at,
            touched_at=touched_at,
        )
        # Ownership (agent_id) is deliberately write-once here: only the dedicated move update
        # may reassign a session, so a stale writer cannot resurrect it under its old agent.
        # position joins the conflict set only when supplied, so a caller that forgets it cannot
        # silently reset manual ordering to the column default.
        update_values: dict[str, Any] = {
            "custom_name": stmt.excluded.custom_name,
            "daemon_name": stmt.excluded.daemon_name,
            "config_json": stmt.excluded.config_json,
            "status": stmt.excluded.status,
            "paused": stmt.excluded.paused,
            "pinned": stmt.excluded.pinned,
            "active_plan_id": stmt.excluded.active_plan_id,
            "provenance_json": stmt.excluded.provenance_json,
            "lineage_json": stmt.excluded.lineage_json,
            "past_ids_json": func.coalesce(
                stmt.excluded.past_ids_json, sessions_table.c.past_ids_json
            ),
            "head_attempt_id": func.coalesce(
                stmt.excluded.head_attempt_id, sessions_table.c.head_attempt_id
            ),
            "total_exchange_count": stmt.excluded.total_exchange_count,
            "archived": stmt.excluded.archived,
            "metadata_json": func.coalesce(
                stmt.excluded.metadata_json, sessions_table.c.metadata_json
            ),
            "touched_at": stmt.excluded.touched_at,
        }
        if position is not None:
            update_values["position"] = stmt.excluded.position
        stmt = stmt.on_conflict_do_update(
            index_elements=[sessions_table.c.id],
            set_=update_values,
        )
        await conn.execute(stmt)

    async def update_session_paused(
        self,
        conn: AsyncConnection,
        *,
        session_id: UUID,
        paused: bool,
        touched_at: datetime,
    ) -> None:
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(paused=paused, touched_at=touched_at)
        )

    async def update_session_pinned(
        self,
        conn: AsyncConnection,
        *,
        session_id: UUID,
        pinned: bool,
        touched_at: datetime,
    ) -> None:
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(pinned=pinned, touched_at=touched_at)
        )

    async def update_agent_positions(
        self,
        conn: AsyncConnection,
        assignments: Sequence[tuple[UUID, int]],
    ) -> None:
        """Persist manual agent ordering as one UPDATE per agent."""
        for agent_id, position in assignments:
            await conn.execute(
                update(agents_table).where(agents_table.c.id == agent_id).values(position=position)
            )

    async def update_session_positions(
        self,
        conn: AsyncConnection,
        assignments: Sequence[tuple[UUID, int]],
    ) -> None:
        """Persist manual session ordering as one UPDATE per session."""
        for session_id, position in assignments:
            await conn.execute(
                update(sessions_table)
                .where(sessions_table.c.id == session_id)
                .values(position=position)
            )

    async def reassign_session_agent_sql(
        self,
        conn: AsyncConnection,
        *,
        session_id: UUID,
        target_agent_id: UUID,
        custom_name: str | None,
        position: int,
        repo_path: str,
        touched_at: datetime,
    ) -> None:
        """Reassign a session (and its dependants) to another agent inside one transaction."""
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(
                agent_id=target_agent_id,
                custom_name=custom_name,
                position=position,
                touched_at=touched_at,
            )
        )
        await conn.execute(
            update(llm_usage_table)
            .where(llm_usage_table.c.session_id == session_id)
            .values(agent_id=target_agent_id)
        )
        repo_key = f"session:{session_id}"
        await conn.execute(
            update(git_sync_state_table)
            .where(git_sync_state_table.c.repo_key == repo_key)
            .values(repo_path=repo_path, sync_pr_number=None)
        )
        pending_rows = (
            await conn.execute(
                select(git_outbox_table.c.id, git_outbox_table.c.payload_json).where(
                    and_(
                        (git_outbox_table.c.session_id == session_id)
                        | (git_outbox_table.c.repo_key == repo_key),
                        git_outbox_table.c.status == "PENDING",
                    )
                )
            )
        ).all()
        for row_id, payload in pending_rows:
            if not isinstance(payload, dict):
                continue
            rewritten = dict(payload)
            rewritten["agent_id"] = str(target_agent_id)
            if "repo_path" in rewritten:
                rewritten["repo_path"] = repo_path
            await conn.execute(
                update(git_outbox_table)
                .where(git_outbox_table.c.id == row_id)
                .values(payload_json=rewritten)
            )

    async def upsert_attempt(
        self,
        conn: AsyncConnection,
        *,
        attempt_id: UUID,
        session_id: UUID,
        index: int,
        parent_attempt_id: UUID | None,
        status: str,
        trigger: str,
        trigger_reason: str | None,
        failure_reason: str | None,
        config_json: dict[str, Any],
        credentials_snapshot_json: dict[str, Any] | None = None,
        active_plan_id: str | None,
        secret_versions_json: dict[str, int],
        provenance_json: dict[str, Any] | None,
        tip_commit: str | None,
        created_at: datetime,
        touched_at: datetime,
    ) -> None:
        stmt = _dialect_upsert(conn, attempts_table).values(
            id=attempt_id,
            session_id=session_id,
            index=index,
            parent_attempt_id=parent_attempt_id,
            status=status,
            trigger=trigger,
            trigger_reason=trigger_reason,
            failure_reason=failure_reason,
            config_json=config_json,
            credentials_snapshot_json=credentials_snapshot_json,
            active_plan_id=active_plan_id,
            secret_versions_json=secret_versions_json,
            provenance_json=provenance_json,
            tip_commit=tip_commit,
            created_at=created_at,
            touched_at=touched_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[attempts_table.c.id],
            set_={
                "status": stmt.excluded.status,
                "trigger_reason": stmt.excluded.trigger_reason,
                "failure_reason": stmt.excluded.failure_reason,
                "config_json": stmt.excluded.config_json,
                "credentials_snapshot_json": func.coalesce(
                    stmt.excluded.credentials_snapshot_json,
                    attempts_table.c.credentials_snapshot_json,
                ),
                "active_plan_id": stmt.excluded.active_plan_id,
                "secret_versions_json": stmt.excluded.secret_versions_json,
                "provenance_json": stmt.excluded.provenance_json,
                "tip_commit": func.coalesce(stmt.excluded.tip_commit, attempts_table.c.tip_commit),
                "touched_at": stmt.excluded.touched_at,
            },
        )
        await conn.execute(stmt)

    async def upsert_thread(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        session_id: UUID,
        attempt_id: UUID | None = None,
        parent_thread_id: UUID | None = None,
        parent_event_cutoff: int | None = None,
        base_commit_sha: str | None = None,
        custom_name: str | None,
        daemon_name: str | None,
        mode: str,
        phase: str | None,
        status: str,
        is_open: bool,
        exchange_count: int,
        event_count: int | None = None,
        active_skills_json: list[str],
        todos_json: list[dict[str, Any]],
        pending_wait_json: dict[str, Any] | None = None,
        metadata_json: dict[str, Any] | None = None,
        created_at: datetime,
        touched_at: datetime,
    ) -> None:
        if is_open:
            # Maintain INV-005 before inserting/updating an open thread.
            await conn.execute(
                update(threads_table)
                .where(
                    and_(
                        threads_table.c.session_id == session_id,
                        threads_table.c.id != thread_id,
                        threads_table.c.is_open.is_(True),
                    )
                )
                .values(is_open=False)
            )
        stmt = _dialect_upsert(conn, threads_table).values(
            id=thread_id,
            session_id=session_id,
            attempt_id=attempt_id,
            parent_thread_id=parent_thread_id,
            parent_event_cutoff=parent_event_cutoff,
            base_commit_sha=base_commit_sha,
            custom_name=custom_name,
            daemon_name=daemon_name,
            mode=mode,
            phase=phase,
            status=status,
            is_open=is_open,
            exchange_count=exchange_count,
            event_count=event_count if event_count is not None else 0,
            active_skills_json=active_skills_json,
            todos_json=todos_json,
            pending_wait_json=pending_wait_json,
            metadata_json=metadata_json,
            created_at=created_at,
            touched_at=touched_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[threads_table.c.id],
            set_={
                "attempt_id": func.coalesce(stmt.excluded.attempt_id, threads_table.c.attempt_id),
                "parent_thread_id": func.coalesce(
                    stmt.excluded.parent_thread_id, threads_table.c.parent_thread_id
                ),
                "parent_event_cutoff": func.coalesce(
                    stmt.excluded.parent_event_cutoff, threads_table.c.parent_event_cutoff
                ),
                "base_commit_sha": func.coalesce(
                    stmt.excluded.base_commit_sha, threads_table.c.base_commit_sha
                ),
                "custom_name": stmt.excluded.custom_name,
                "daemon_name": stmt.excluded.daemon_name,
                "mode": stmt.excluded.mode,
                "phase": stmt.excluded.phase,
                "status": stmt.excluded.status,
                "is_open": stmt.excluded.is_open,
                "exchange_count": stmt.excluded.exchange_count,
                "event_count": (
                    stmt.excluded.event_count
                    if event_count is not None
                    else threads_table.c.event_count
                ),
                "active_skills_json": stmt.excluded.active_skills_json,
                "todos_json": stmt.excluded.todos_json,
                "pending_wait_json": func.coalesce(
                    stmt.excluded.pending_wait_json, threads_table.c.pending_wait_json
                ),
                "metadata_json": func.coalesce(
                    stmt.excluded.metadata_json, threads_table.c.metadata_json
                ),
                "touched_at": stmt.excluded.touched_at,
            },
        )
        await conn.execute(stmt)

    async def update_thread_todos(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        todos_json: list[dict[str, Any]],
    ) -> None:
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(todos_json=todos_json, touched_at=datetime.now(UTC))
        )

    async def set_thread_pending_wait(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        pending_wait_json: dict[str, Any] | None,
    ) -> None:
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(pending_wait_json=pending_wait_json, touched_at=datetime.now(UTC))
        )

    async def update_thread_status(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        status: str,
    ) -> None:
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(status=status, touched_at=datetime.now(UTC))
        )

    async def update_agent_metadata(
        self,
        conn: AsyncConnection,
        *,
        agent_id: UUID,
        metadata_json: dict[str, Any],
        updated_at: datetime,
    ) -> None:
        await conn.execute(
            update(agents_table)
            .where(agents_table.c.id == agent_id)
            .values(metadata_json=metadata_json, updated_at=updated_at)
        )

    async def update_session_metadata(
        self,
        conn: AsyncConnection,
        *,
        session_id: UUID,
        metadata_json: dict[str, Any],
        touched_at: datetime,
    ) -> None:
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(metadata_json=metadata_json, touched_at=touched_at)
        )

    async def update_thread_metadata(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        metadata_json: dict[str, Any],
        touched_at: datetime,
    ) -> None:
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(metadata_json=metadata_json, touched_at=touched_at)
        )

    # ------------------------------------------------------------------
    # Thread Comments
    # ------------------------------------------------------------------

    async def list_thread_comments(self, thread_id: UUID) -> list[dict[str, Any]]:
        async with self.db.connection() as conn:
            return await self.list_thread_comments_on_conn(conn, thread_id)

    async def list_thread_comments_on_conn(
        self, conn: AsyncConnection, thread_id: UUID
    ) -> list[dict[str, Any]]:
        res = await conn.execute(
            select(thread_comments_table)
            .where(thread_comments_table.c.thread_id == thread_id)
            .order_by(
                thread_comments_table.c.anchor_seq,
                thread_comments_table.c.sort_order,
                thread_comments_table.c.created_at,
                thread_comments_table.c.id,
            )
        )
        return [dict(r._mapping) for r in res]

    async def create_thread_comment(
        self,
        conn: AsyncConnection,
        *,
        comment_id: UUID,
        thread_id: UUID,
        text: str,
        anchor_seq: int,
        sort_order: int,
        created_at: datetime,
        updated_at: datetime,
    ) -> None:
        await conn.execute(
            insert(thread_comments_table).values(
                id=comment_id,
                thread_id=thread_id,
                text=text,
                anchor_seq=anchor_seq,
                sort_order=sort_order,
                created_at=created_at,
                updated_at=updated_at,
            )
        )

    async def upsert_thread_comment(
        self,
        conn: AsyncConnection,
        *,
        comment_id: UUID,
        thread_id: UUID,
        text: str,
        anchor_seq: int,
        sort_order: int,
        created_at: datetime,
        updated_at: datetime,
    ) -> None:
        stmt = _dialect_upsert(conn, thread_comments_table).values(
            id=comment_id,
            thread_id=thread_id,
            text=text,
            anchor_seq=anchor_seq,
            sort_order=sort_order,
            created_at=created_at,
            updated_at=updated_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[thread_comments_table.c.id],
            set_={
                "text": stmt.excluded.text,
                "anchor_seq": stmt.excluded.anchor_seq,
                "sort_order": stmt.excluded.sort_order,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        await conn.execute(stmt)

    async def update_thread_comment(
        self,
        conn: AsyncConnection,
        *,
        comment_id: UUID,
        thread_id: UUID,
        text: str | None = None,
        anchor_seq: int | None = None,
        sort_order: int | None = None,
        updated_at: datetime,
    ) -> bool:
        values: dict[str, Any] = {"updated_at": updated_at}
        if text is not None:
            values["text"] = text
        if anchor_seq is not None:
            values["anchor_seq"] = anchor_seq
        if sort_order is not None:
            values["sort_order"] = sort_order
        res = await conn.execute(
            update(thread_comments_table)
            .where(
                and_(
                    thread_comments_table.c.id == comment_id,
                    thread_comments_table.c.thread_id == thread_id,
                )
            )
            .values(**values)
        )
        return bool(res.rowcount)

    async def delete_thread_comment(
        self,
        conn: AsyncConnection,
        *,
        comment_id: UUID,
        thread_id: UUID,
    ) -> bool:
        res = await conn.execute(
            delete(thread_comments_table).where(
                and_(
                    thread_comments_table.c.id == comment_id,
                    thread_comments_table.c.thread_id == thread_id,
                )
            )
        )
        return bool(res.rowcount)

    async def purge_thread_comments_for_session(
        self, conn: AsyncConnection, thread_ids: Sequence[UUID]
    ) -> None:
        if not thread_ids:
            return
        await conn.execute(
            delete(thread_comments_table).where(
                thread_comments_table.c.thread_id.in_(list(thread_ids))
            )
        )

    async def delete_agent(self, conn: AsyncConnection, agent_id: UUID) -> None:
        await self.purge_agent_sql(conn, agent_id)

    async def delete_session(self, conn: AsyncConnection, session_id: UUID) -> None:
        await self.purge_session_sql(conn, session_id)

    async def archive_session_sql(self, conn: AsyncConnection, session_id: UUID) -> None:
        """Mark session archived, close open threads, clear diff cache, and drop pending jobs."""
        now = datetime.now(UTC)
        repo_key = f"session:{session_id}"
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(archived=True, touched_at=now)
        )
        await conn.execute(
            update(threads_table)
            .where(
                and_(
                    threads_table.c.session_id == session_id,
                    threads_table.c.is_open.is_(True),
                )
            )
            .values(is_open=False, touched_at=now)
        )
        await conn.execute(
            diff_cache_table.delete().where(diff_cache_table.c.session_id == session_id)
        )
        await conn.execute(
            delete(git_outbox_table).where(
                and_(
                    (git_outbox_table.c.session_id == session_id)
                    | (git_outbox_table.c.repo_key == repo_key),
                    git_outbox_table.c.status == "PENDING",
                    git_outbox_table.c.op_type.notin_(
                        ["ARCHIVE_SESSION_GITEA", "CLOSE_SYNC_PR", "DELETE_SESSION_GITEA"]
                    ),
                )
            )
        )

    async def archive_agent_sql(self, conn: AsyncConnection, agent_id: UUID) -> list[UUID]:
        """Mark agent and all its sessions archived; return child session UUIDs."""
        now = datetime.now(UTC)
        await conn.execute(
            update(agents_table)
            .where(agents_table.c.id == agent_id)
            .values(archived=True, updated_at=now)
        )
        s_rows = (
            await conn.execute(
                select(sessions_table.c.id).where(sessions_table.c.agent_id == agent_id)
            )
        ).all()
        session_ids = [r[0] for r in s_rows]
        for sid in session_ids:
            await self.archive_session_sql(conn, sid)
        await conn.execute(
            delete(git_outbox_table).where(
                and_(
                    git_outbox_table.c.repo_key == f"agent:{agent_id}",
                    git_outbox_table.c.status == "PENDING",
                    git_outbox_table.c.op_type.notin_(
                        ["ARCHIVE_AGENT_GITEA", "DELETE_AGENT_GITEA"]
                    ),
                )
            )
        )
        return session_ids

    async def _sweep_unreferenced_blobs(self, conn: AsyncConnection) -> None:
        referenced = select(lg_checkpoint_blobs_table.c.blob_hash).where(
            lg_checkpoint_blobs_table.c.blob_hash.is_not(None)
        )
        await conn.execute(
            delete(lg_blob_data_table).where(lg_blob_data_table.c.blob_hash.notin_(referenced))
        )

    async def purge_session_sql(self, conn: AsyncConnection, session_id: UUID) -> None:
        """Hard-delete a session and all un-FK'd checkpoints, sync state, and orphaned blobs."""
        t_rows = (
            await conn.execute(
                select(threads_table.c.id).where(threads_table.c.session_id == session_id)
            )
        ).all()
        thread_keys: list[str] = []
        for (tid,) in t_rows:
            thread_keys.append(str(tid))
            if isinstance(tid, UUID):
                thread_keys.append(tid.hex)
            else:
                try:
                    thread_keys.append(UUID(str(tid)).hex)
                except ValueError:
                    pass

        if thread_keys:
            await conn.execute(
                delete(lg_checkpoints_table).where(
                    lg_checkpoints_table.c.thread_id.in_(thread_keys)
                )
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id.in_(thread_keys)
                )
            )
            await conn.execute(
                delete(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id.in_(thread_keys)
                )
            )

        thread_ids: list[UUID] = [r[0] for r in t_rows]
        if thread_ids:
            await conn.execute(
                delete(thread_comments_table).where(
                    thread_comments_table.c.thread_id.in_(thread_ids)
                )
            )
            await conn.execute(
                delete(thread_events_table).where(thread_events_table.c.thread_id.in_(thread_ids))
            )
            await conn.execute(
                delete(thread_external_checkpoints_table).where(
                    thread_external_checkpoints_table.c.thread_id.in_(thread_ids)
                )
            )
        await conn.execute(
            delete(diff_cache_table).where(diff_cache_table.c.session_id == session_id)
        )

        repo_key = f"session:{session_id}"
        await conn.execute(
            delete(git_sync_state_table).where(git_sync_state_table.c.repo_key == repo_key)
        )
        await conn.execute(
            delete(git_outbox_table).where(
                and_(
                    (git_outbox_table.c.session_id == session_id)
                    | (git_outbox_table.c.repo_key == repo_key),
                    git_outbox_table.c.op_type != "DELETE_SESSION_GITEA",
                )
            )
        )
        await conn.execute(
            delete(llm_usage_table).where(llm_usage_table.c.session_id == session_id)
        )
        await conn.execute(delete(threads_table).where(threads_table.c.session_id == session_id))
        await conn.execute(delete(attempts_table).where(attempts_table.c.session_id == session_id))
        await conn.execute(delete(sessions_table).where(sessions_table.c.id == session_id))
        await self._sweep_unreferenced_blobs(conn)

    async def purge_agent_sql(self, conn: AsyncConnection, agent_id: UUID) -> None:
        """Hard-delete an agent, all child sessions/threads/checkpoints, and orphaned blobs."""
        s_rows = (
            await conn.execute(
                select(sessions_table.c.id).where(sessions_table.c.agent_id == agent_id)
            )
        ).all()
        session_ids = [r[0] for r in s_rows]
        for sid in session_ids:
            await self.purge_session_sql(conn, sid)

        await conn.execute(
            delete(git_sync_state_table).where(
                git_sync_state_table.c.repo_key == f"agent:{agent_id}"
            )
        )
        await conn.execute(
            delete(git_outbox_table).where(
                and_(
                    git_outbox_table.c.repo_key == f"agent:{agent_id}",
                    git_outbox_table.c.op_type != "DELETE_AGENT_GITEA",
                )
            )
        )
        await conn.execute(delete(llm_usage_table).where(llm_usage_table.c.agent_id == agent_id))
        await conn.execute(delete(agents_table).where(agents_table.c.id == agent_id))
        await self._sweep_unreferenced_blobs(conn)

    async def purge_outbox_for_repo(self, repo_key: str) -> None:
        """Remove all outbox rows for a hard-deleted repository after Gitea cleanup succeeds."""
        async with self.db.transaction() as conn:
            await conn.execute(
                delete(git_outbox_table).where(git_outbox_table.c.repo_key == repo_key)
            )

    async def count_agents(self) -> int:
        async with self.db.connection() as conn:
            res = await conn.execute(select(func.count()).select_from(agents_table))
            return int(res.scalar_one())

    async def load_all_active_entities(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Load all non-archived agents, sessions, and threads in 3 indexed queries."""
        async with self.db.connection() as conn:
            agents_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(agents_table)
                    .where(~agents_table.c.archived)
                    .order_by(agents_table.c.position, agents_table.c.created_at, agents_table.c.id)
                )
            ]
            sessions_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(sessions_table)
                    .where(~sessions_table.c.archived)
                    .order_by(sessions_table.c.position, sessions_table.c.created_at)
                )
            ]
            threads_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(threads_table).order_by(threads_table.c.created_at)
                )
            ]
            return agents_rows, sessions_rows, threads_rows

    async def load_archived_entities(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Load archived sessions, their threads, and the owning agent rows.

        The agent rows include archived agents and active agents that still own archived
        sessions; each row's ``archived`` flag distinguishes them.
        """
        async with self.db.connection() as conn:
            archived_session_agent_ids = select(sessions_table.c.agent_id).where(
                sessions_table.c.archived
            )
            agents_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(agents_table)
                    .where(
                        or_(
                            agents_table.c.archived,
                            agents_table.c.id.in_(archived_session_agent_ids),
                        )
                    )
                    .order_by(agents_table.c.created_at)
                )
            ]
            sessions_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(sessions_table)
                    .where(sessions_table.c.archived)
                    .order_by(sessions_table.c.created_at)
                )
            ]
            session_ids = [sr["id"] for sr in sessions_rows]
            threads_rows: list[dict[str, Any]] = []
            if session_ids:
                threads_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(threads_table)
                        .where(threads_table.c.session_id.in_(session_ids))
                        .order_by(threads_table.c.created_at)
                    )
                ]
            return agents_rows, sessions_rows, threads_rows

    async def load_all_active_attempts(self) -> list[dict[str, Any]]:
        """Load all attempts ordered by session_id, index, created_at."""
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(attempts_table).order_by(
                    attempts_table.c.index,
                    attempts_table.c.created_at,
                )
            )
            return [dict(r._mapping) for r in res]

    async def load_attempts_for_sessions(self, session_ids: Sequence[UUID]) -> list[dict[str, Any]]:
        """Load attempts of the given sessions ordered by session_id, index, created_at."""
        if not session_ids:
            return []
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(attempts_table)
                .where(attempts_table.c.session_id.in_(list(session_ids)))
                .order_by(
                    attempts_table.c.index,
                    attempts_table.c.created_at,
                )
            )
            return [dict(r._mapping) for r in res]

    async def get_session_attempts(self, session_id: UUID) -> list[dict[str, Any]]:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(attempts_table)
                .where(attempts_table.c.session_id == session_id)
                .order_by(attempts_table.c.index, attempts_table.c.created_at)
            )
            return [dict(r._mapping) for r in res]

    # ------------------------------------------------------------------
    # Thread Events (Append-Only)
    # ------------------------------------------------------------------

    async def append_thread_event(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        seq: int,
        event_type: str,
        payload_json: dict[str, Any],
        git_commit_sha: str | None = None,
        checkpoint_id: str | None = None,
    ) -> None:
        await self.append_thread_events_batch(
            conn,
            thread_id=thread_id,
            rows=[(seq, event_type, payload_json, git_commit_sha, checkpoint_id)],
        )

    async def append_thread_events_batch(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        rows: Sequence[tuple[int, str, dict[str, Any], str | None, str | None]],
        total_event_count: int | None = None,
    ) -> None:
        """Upsert a batch of thread events in chunked multi-row SQL statements."""
        if not rows:
            return
        now = datetime.now(UTC)
        max_seq = max(seq for seq, *_ in rows)
        chunk_size = 100
        for start in range(0, len(rows), chunk_size):
            chunk = rows[start : start + chunk_size]
            values = [
                {
                    "thread_id": thread_id,
                    "seq": seq,
                    "event_type": ev_type,
                    "payload_json": _strip_nul_bytes(payload),
                    "git_commit_sha": sha,
                    "checkpoint_id": cp_id,
                    "created_at": now,
                }
                for seq, ev_type, payload, sha, cp_id in chunk
            ]
            stmt = _dialect_upsert(conn, thread_events_table).values(values)
            stmt = stmt.on_conflict_do_update(
                index_elements=[thread_events_table.c.thread_id, thread_events_table.c.seq],
                set_={
                    "event_type": stmt.excluded.event_type,
                    "payload_json": stmt.excluded.payload_json,
                    "git_commit_sha": func.coalesce(
                        stmt.excluded.git_commit_sha, thread_events_table.c.git_commit_sha
                    ),
                    "checkpoint_id": func.coalesce(
                        stmt.excluded.checkpoint_id, thread_events_table.c.checkpoint_id
                    ),
                },
            )
            await conn.execute(stmt)

        effective_count = total_event_count if total_event_count is not None else (max_seq + 1)
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(
                event_count=func.max(threads_table.c.event_count, effective_count)
                if conn.dialect.name == "sqlite"
                else func.greatest(threads_table.c.event_count, effective_count),
                touched_at=now,
            )
        )

    async def replace_thread_events(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        events: Sequence[
            tuple[int, str, dict[str, Any], str | None]
            | tuple[int, str, dict[str, Any], str | None, str | None]
        ],
    ) -> None:
        await conn.execute(
            delete(thread_events_table).where(thread_events_table.c.thread_id == thread_id)
        )
        now = datetime.now(UTC)
        if not events:
            await conn.execute(
                update(threads_table)
                .where(threads_table.c.id == thread_id)
                .values(event_count=0, touched_at=now)
            )
            return
        formatted: list[dict[str, Any]] = []
        for item in events:
            if len(item) == 4:
                seq, ev_type, payload, sha = item
                cp_id = None
            else:
                seq, ev_type, payload, sha, cp_id = item
            formatted.append(
                {
                    "thread_id": thread_id,
                    "seq": seq,
                    "event_type": ev_type,
                    "payload_json": _strip_nul_bytes(payload),
                    "git_commit_sha": sha,
                    "checkpoint_id": cp_id,
                    "created_at": now,
                }
            )
        chunk_size = 100
        for start in range(0, len(formatted), chunk_size):
            await conn.execute(thread_events_table.insert(), formatted[start : start + chunk_size])
        await conn.execute(
            update(threads_table)
            .where(threads_table.c.id == thread_id)
            .values(event_count=len(formatted), touched_at=now)
        )

    async def update_event_git_sha(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        seq: int,
        git_commit_sha: str,
    ) -> None:
        await conn.execute(
            update(thread_events_table)
            .where(
                and_(
                    thread_events_table.c.thread_id == thread_id,
                    thread_events_table.c.seq == seq,
                )
            )
            .values(git_commit_sha=git_commit_sha)
        )

    async def get_thread_events(self, thread_id: UUID) -> list[dict[str, Any]]:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(thread_events_table)
                .where(thread_events_table.c.thread_id == thread_id)
                .order_by(thread_events_table.c.seq)
            )
            return [dict(r._mapping) for r in res]

    async def get_thread_events_resolved(
        self, thread_id: UUID, *, conn: AsyncConnection | None = None
    ) -> list[dict[str, Any]]:
        """Resolve full chronological event rows walking ``parent_thread_id``/``cutoff``."""

        async def _load(c: AsyncConnection) -> list[dict[str, Any]]:
            chain: list[tuple[UUID, int | None]] = []
            visited: set[UUID] = set()
            curr_id: UUID | None = thread_id
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                t_row = (
                    await c.execute(
                        select(
                            threads_table.c.parent_thread_id,
                            threads_table.c.parent_event_cutoff,
                        ).where(threads_table.c.id == curr_id)
                    )
                ).first()
                if t_row is None:
                    chain.append((curr_id, None))
                    break
                p_id = t_row._mapping["parent_thread_id"]
                cutoff = t_row._mapping["parent_event_cutoff"]
                chain.append((curr_id, int(cutoff) if cutoff is not None else None))
                curr_id = p_id

            chain.reverse()
            resolved: list[dict[str, Any]] = []
            for idx, (tid, cutoff) in enumerate(chain):
                ev_rows = [
                    dict(r._mapping)
                    for r in await c.execute(
                        select(thread_events_table)
                        .where(thread_events_table.c.thread_id == tid)
                        .order_by(thread_events_table.c.seq)
                    )
                ]
                if idx == 0:
                    resolved = ev_rows
                else:
                    prefix = resolved[:cutoff] if cutoff is not None else resolved
                    resolved = [*prefix, *ev_rows]
            return resolved

        if conn is not None:
            return await _load(conn)
        async with self.db.connection() as ro_conn:
            return await _load(ro_conn)

    async def resolve_git_commit_sha_at_slice(
        self, thread_id: UUID, slice_index: int
    ) -> str | None:
        """Resolve exact workspace ``git_commit_sha`` at ``slice_index`` in O(1) SQL queries."""
        async with self.db.connection() as conn:
            visited: set[UUID] = set()
            curr_id: UUID | None = thread_id
            remaining_slice = max(0, slice_index)
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                t_row = (
                    await conn.execute(
                        select(
                            threads_table.c.parent_thread_id,
                            threads_table.c.parent_event_cutoff,
                            threads_table.c.base_commit_sha,
                        ).where(threads_table.c.id == curr_id)
                    )
                ).first()
                if t_row is None:
                    return None
                p_id = t_row._mapping["parent_thread_id"]
                cutoff = t_row._mapping["parent_event_cutoff"]
                base_sha = t_row._mapping["base_commit_sha"]

                if p_id is not None and cutoff is not None:
                    cut = int(cutoff)
                    if remaining_slice > cut:
                        own_limit = remaining_slice - cut
                        ev_res = (
                            await conn.execute(
                                select(thread_events_table.c.git_commit_sha)
                                .where(
                                    and_(
                                        thread_events_table.c.thread_id == curr_id,
                                        thread_events_table.c.seq < own_limit,
                                        thread_events_table.c.git_commit_sha.is_not(None),
                                    )
                                )
                                .order_by(thread_events_table.c.seq.desc())
                                .limit(1)
                            )
                        ).first()
                        if ev_res and ev_res[0]:
                            return str(ev_res[0])
                        if base_sha:
                            return str(base_sha)
                        remaining_slice = cut
                    curr_id = p_id
                    continue

                if remaining_slice > 0:
                    ev_res = (
                        await conn.execute(
                            select(thread_events_table.c.git_commit_sha)
                            .where(
                                and_(
                                    thread_events_table.c.thread_id == curr_id,
                                    thread_events_table.c.seq < remaining_slice,
                                    thread_events_table.c.git_commit_sha.is_not(None),
                                )
                            )
                            .order_by(thread_events_table.c.seq.desc())
                            .limit(1)
                        )
                    ).first()
                    if ev_res and ev_res[0]:
                        return str(ev_res[0])
                return str(base_sha) if base_sha else None
        return None

    async def resolve_checkpoint_id_at_slice(self, thread_id: UUID, slice_index: int) -> str | None:
        """Resolve latest ``checkpoint_id`` recorded at or before ``slice_index``."""
        async with self.db.connection() as conn:
            visited: set[UUID] = set()
            curr_id: UUID | None = thread_id
            remaining_slice = max(0, slice_index)
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                t_row = (
                    await conn.execute(
                        select(
                            threads_table.c.parent_thread_id,
                            threads_table.c.parent_event_cutoff,
                        ).where(threads_table.c.id == curr_id)
                    )
                ).first()
                if t_row is None:
                    return None
                p_id = t_row._mapping["parent_thread_id"]
                cutoff = t_row._mapping["parent_event_cutoff"]

                if p_id is not None and cutoff is not None:
                    cut = int(cutoff)
                    if remaining_slice > cut:
                        own_limit = remaining_slice - cut
                        ev_res = (
                            await conn.execute(
                                select(thread_events_table.c.checkpoint_id)
                                .where(
                                    and_(
                                        thread_events_table.c.thread_id == curr_id,
                                        thread_events_table.c.seq < own_limit,
                                        thread_events_table.c.checkpoint_id.is_not(None),
                                    )
                                )
                                .order_by(thread_events_table.c.seq.desc())
                                .limit(1)
                            )
                        ).first()
                        if ev_res and ev_res[0]:
                            return str(ev_res[0])
                        remaining_slice = cut
                    curr_id = p_id
                    continue

                if remaining_slice > 0:
                    ev_res = (
                        await conn.execute(
                            select(thread_events_table.c.checkpoint_id)
                            .where(
                                and_(
                                    thread_events_table.c.thread_id == curr_id,
                                    thread_events_table.c.seq < remaining_slice,
                                    thread_events_table.c.checkpoint_id.is_not(None),
                                )
                            )
                            .order_by(thread_events_table.c.seq.desc())
                            .limit(1)
                        )
                    ).first()
                    if ev_res and ev_res[0]:
                        return str(ev_res[0])
                return None
        return None

    async def copy_resolved_events_to_thread(
        self,
        conn: AsyncConnection,
        *,
        source_thread_id: UUID,
        slice_index: int,
        target_thread_id: UUID,
        strip_attempt_transitions: bool = True,
    ) -> int:
        """Copy sliced resolved events (with git/checkpoint anchors) into a branched thread."""
        rows = await self.get_thread_events_resolved(source_thread_id, conn=conn)
        sliced = rows[: max(0, slice_index)]
        formatted: list[tuple[int, str, dict[str, Any], str | None, str | None]] = []
        for er in sliced:
            ev_type = str(er.get("event_type") or "")
            if ev_type.upper().startswith("EVENTTYPE."):
                ev_type = ev_type[len("EVENTTYPE.") :]
            if strip_attempt_transitions and ev_type.upper() == "ATTEMPT_TRANSITION":
                continue
            formatted.append(
                (
                    len(formatted),
                    ev_type,
                    dict(er["payload_json"]),
                    er.get("git_commit_sha"),
                    er.get("checkpoint_id"),
                )
            )
        await self.replace_thread_events(conn, thread_id=target_thread_id, events=formatted)
        return len(formatted)

    async def upsert_external_checkpoint(
        self,
        conn: AsyncConnection,
        *,
        thread_id: UUID,
        checkpoint_id: str,
        manifest_json: dict[str, Any],
    ) -> None:
        now = datetime.now(UTC)
        stmt = _dialect_upsert(conn, thread_external_checkpoints_table).values(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            manifest_json=manifest_json,
            created_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                thread_external_checkpoints_table.c.thread_id,
                thread_external_checkpoints_table.c.checkpoint_id,
            ],
            set_={
                "manifest_json": stmt.excluded.manifest_json,
                "created_at": now,
            },
        )
        await conn.execute(stmt)

    async def get_external_checkpoint(
        self,
        thread_id: UUID,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch external repo checkpoint manifest for exact ``checkpoint_id`` or latest."""
        async with self.db.connection() as conn:
            visited: set[UUID] = set()
            curr_id: UUID | None = thread_id
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                if checkpoint_id:
                    exact = (
                        await conn.execute(
                            select(thread_external_checkpoints_table.c.manifest_json).where(
                                and_(
                                    thread_external_checkpoints_table.c.thread_id == curr_id,
                                    thread_external_checkpoints_table.c.checkpoint_id
                                    == checkpoint_id,
                                )
                            )
                        )
                    ).first()
                    if exact and isinstance(exact[0], dict):
                        return dict(exact[0])

                latest = (
                    await conn.execute(
                        select(thread_external_checkpoints_table.c.manifest_json)
                        .where(thread_external_checkpoints_table.c.thread_id == curr_id)
                        .order_by(thread_external_checkpoints_table.c.created_at.desc())
                        .limit(1)
                    )
                ).first()
                if latest and isinstance(latest[0], dict):
                    return dict(latest[0])

                t_row = (
                    await conn.execute(
                        select(threads_table.c.parent_thread_id).where(
                            threads_table.c.id == curr_id
                        )
                    )
                ).first()
                curr_id = t_row[0] if t_row else None
        return None

    async def find_event_git_commit_sha(
        self,
        thread_id: UUID,
        search_ids: list[str],
    ) -> str | None:
        """Return recorded git_commit_sha for any thread event matching search_ids."""
        if not search_ids:
            return None
        target_set = set(search_ids)
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(
                    thread_events_table.c.payload_json,
                    thread_events_table.c.git_commit_sha,
                )
                .where(
                    and_(
                        thread_events_table.c.thread_id == thread_id,
                        thread_events_table.c.git_commit_sha.is_not(None),
                    )
                )
                .order_by(thread_events_table.c.seq.desc())
            )
            for row in res:
                payload = row._mapping["payload_json"]
                if isinstance(payload, dict):
                    for key in ("tool_call_id", "toolCallId", "message_id", "messageId", "id"):
                        val = payload.get(key)
                        if val and str(val) in target_set:
                            sha = row._mapping["git_commit_sha"]
                            if sha:
                                return str(sha)
        return None

    # ------------------------------------------------------------------
    # Git Sync State & Transactional Outbox
    # ------------------------------------------------------------------

    async def get_sync_state(self, repo_key: str) -> dict[str, Any] | None:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(git_sync_state_table).where(git_sync_state_table.c.repo_key == repo_key)
            )
            row = res.first()
            return dict(row._mapping) if row else None

    async def upsert_sync_state(
        self,
        conn: AsyncConnection,
        *,
        repo_key: str,
        repo_path: str,
        local_head_sha: str | None = None,
        remote_head_sha: str | None = None,
        sync_pr_number: int | None = None,
        dirty_local: bool | None = None,
        sql_config_version: int | None = None,
        last_error: str | None = None,
    ) -> None:
        now = datetime.now(UTC)
        stmt = _dialect_upsert(conn, git_sync_state_table).values(
            repo_key=repo_key,
            repo_path=repo_path,
            sql_config_version=sql_config_version or 0,
            local_head_sha=local_head_sha,
            remote_head_sha=remote_head_sha,
            sync_pr_number=sync_pr_number,
            dirty_local=bool(dirty_local) if dirty_local is not None else False,
            last_reconciled_at=now,
            last_error=last_error,
        )
        update_cols: dict[str, Any] = {
            "repo_path": stmt.excluded.repo_path,
            "last_reconciled_at": now,
            "last_error": last_error,
        }
        if local_head_sha is not None:
            update_cols["local_head_sha"] = local_head_sha
        if remote_head_sha is not None:
            update_cols["remote_head_sha"] = remote_head_sha
        if sync_pr_number is not None:
            update_cols["sync_pr_number"] = sync_pr_number
        if dirty_local is not None:
            update_cols["dirty_local"] = dirty_local
        if sql_config_version is not None:
            update_cols["sql_config_version"] = sql_config_version

        stmt = stmt.on_conflict_do_update(
            index_elements=[git_sync_state_table.c.repo_key],
            set_=update_cols,
        )
        await conn.execute(stmt)

    async def enqueue_outbox_job(
        self,
        conn: AsyncConnection,
        *,
        repo_key: str,
        op_type: str,
        idempotency_key: str,
        payload_json: dict[str, Any],
        session_id: UUID | None = None,
        unpushed_bundle: bytes | None = None,
    ) -> None:
        now = datetime.now(UTC)
        stmt = _dialect_upsert(conn, git_outbox_table).values(
            repo_key=repo_key,
            session_id=session_id,
            op_type=op_type,
            idempotency_key=idempotency_key,
            payload_json=payload_json,
            unpushed_bundle=unpushed_bundle,
            status="PENDING",
            attempts=0,
            next_retry_at=now,
            created_at=now,
        )
        stmt = stmt.on_conflict_do_nothing(index_elements=[git_outbox_table.c.idempotency_key])
        await conn.execute(stmt)

    async def reset_stale_in_progress_jobs(self) -> int:
        """Reset IN_PROGRESS outbox rows left by a crash back to PENDING."""
        async with self.db.transaction() as conn:
            res = await conn.execute(
                update(git_outbox_table)
                .where(git_outbox_table.c.status == "IN_PROGRESS")
                .values(status="PENDING")
            )
            return int(res.rowcount or 0)

    async def has_pending_op(self, repo_key: str, op_type: str) -> bool:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(func.count())
                .select_from(git_outbox_table)
                .where(
                    and_(
                        git_outbox_table.c.repo_key == repo_key,
                        git_outbox_table.c.op_type == op_type,
                        git_outbox_table.c.status.in_(["PENDING", "IN_PROGRESS"]),
                    )
                )
            )
            return int(res.scalar_one()) > 0

    async def has_pending_for_session(self, session_id: UUID) -> bool:
        """Return True if any PENDING or IN_PROGRESS outbox jobs exist for session_id."""
        repo_key = f"session:{session_id}"
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(func.count())
                .select_from(git_outbox_table)
                .where(
                    and_(
                        (git_outbox_table.c.session_id == session_id)
                        | (git_outbox_table.c.repo_key == repo_key),
                        git_outbox_table.c.status.in_(["PENDING", "IN_PROGRESS"]),
                    )
                )
            )
            return int(res.scalar_one()) > 0

    async def make_session_outbox_due_now(self, session_id: UUID) -> None:
        """Reset next_retry_at to now for PENDING outbox jobs of session_id."""
        repo_key = f"session:{session_id}"
        now = datetime.now(UTC)
        async with self.db.transaction() as conn:
            await conn.execute(
                update(git_outbox_table)
                .where(
                    and_(
                        (git_outbox_table.c.session_id == session_id)
                        | (git_outbox_table.c.repo_key == repo_key),
                        git_outbox_table.c.status == "PENDING",
                    )
                )
                .values(next_retry_at=now)
            )

    async def fetch_due_outbox_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch due PENDING jobs while preserving per-repo head-of-line ordering."""
        now = datetime.now(UTC)
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(git_outbox_table)
                .where(git_outbox_table.c.status.in_(["PENDING", "IN_PROGRESS"]))
                .order_by(git_outbox_table.c.id)
                .limit(limit * 4)
            )
            blocked_repos: set[str] = set()
            due_jobs: list[dict[str, Any]] = []
            for r in res:
                row = dict(r._mapping)
                rk = str(row["repo_key"])
                if rk in blocked_repos:
                    continue
                next_retry = row["next_retry_at"]
                if next_retry.tzinfo is None:
                    next_retry = next_retry.replace(tzinfo=UTC)
                if row["status"] != "PENDING" or next_retry > now:
                    blocked_repos.add(rk)
                    continue
                due_jobs.append(row)
                if len(due_jobs) >= limit:
                    break
            return due_jobs

    async def mark_outbox_in_progress(self, job_id: int) -> bool:
        async with self.db.transaction() as conn:
            res = await conn.execute(
                update(git_outbox_table)
                .where(
                    and_(
                        git_outbox_table.c.id == job_id,
                        git_outbox_table.c.status == "PENDING",
                    )
                )
                .values(status="IN_PROGRESS")
            )
            return bool(res.rowcount and res.rowcount > 0)

    async def mark_outbox_completed(
        self,
        job_id: int,
        *,
        resulting_sha: str | None = None,
        clear_bundle: bool = False,
    ) -> None:
        values: dict[str, Any] = {
            "status": "COMPLETED",
            "resulting_sha": resulting_sha,
            "completed_at": datetime.now(UTC),
            "error_message": None,
        }
        if clear_bundle:
            values["unpushed_bundle"] = None
        async with self.db.transaction() as conn:
            await conn.execute(
                update(git_outbox_table).where(git_outbox_table.c.id == job_id).values(**values)
            )

    async def clear_bundles_for_repo(self, repo_key: str) -> None:
        """Clear unpushed_bundle WAL blobs once Gitea push succeeds."""
        async with self.db.transaction() as conn:
            await conn.execute(
                update(git_outbox_table)
                .where(
                    and_(
                        git_outbox_table.c.repo_key == repo_key,
                        git_outbox_table.c.unpushed_bundle.is_not(None),
                    )
                )
                .values(unpushed_bundle=None)
            )

    async def get_latest_unpushed_bundle(self, repo_key: str) -> bytes | None:
        """Return the newest unpushed_bundle WAL blob for a repo, if any."""
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(git_outbox_table.c.unpushed_bundle)
                .where(
                    and_(
                        git_outbox_table.c.repo_key == repo_key,
                        git_outbox_table.c.unpushed_bundle.is_not(None),
                    )
                )
                .order_by(git_outbox_table.c.id.desc())
                .limit(1)
            )
            row = res.first()
            return bytes(row[0]) if row and row[0] is not None else None

    async def mark_outbox_retry(
        self,
        job_id: int,
        *,
        attempts: int,
        error_message: str,
        max_backoff_s: float = 60.0,
    ) -> None:
        delay = min(max_backoff_s, 0.5 * (2 ** min(attempts, 8)))
        next_retry = datetime.now(UTC) + timedelta(seconds=delay)
        async with self.db.transaction() as conn:
            await conn.execute(
                update(git_outbox_table)
                .where(git_outbox_table.c.id == job_id)
                .values(
                    status="PENDING",
                    attempts=attempts + 1,
                    next_retry_at=next_retry,
                    error_message=error_message[:2000],
                )
            )

    # ------------------------------------------------------------------
    # Diff Cache & System State
    # ------------------------------------------------------------------

    async def get_cached_diff(self, session_id: UUID, base_sha: str, head_sha: str) -> str | None:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(diff_cache_table.c.diff_text).where(
                    and_(
                        diff_cache_table.c.session_id == session_id,
                        diff_cache_table.c.base_sha == base_sha,
                        diff_cache_table.c.head_sha == head_sha,
                    )
                )
            )
            row = res.first()
            return str(row[0]) if row else None

    async def put_cached_diff(
        self, session_id: UUID, base_sha: str, head_sha: str, diff_text: str
    ) -> None:
        now = datetime.now(UTC)
        async with self.db.transaction() as conn:
            stmt = _dialect_upsert(conn, diff_cache_table).values(
                session_id=session_id,
                base_sha=base_sha,
                head_sha=head_sha,
                diff_text=diff_text,
                updated_at=now,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[diff_cache_table.c.session_id],
                set_={
                    "base_sha": stmt.excluded.base_sha,
                    "head_sha": stmt.excluded.head_sha,
                    "diff_text": stmt.excluded.diff_text,
                    "updated_at": now,
                },
            )
            await conn.execute(stmt)

    async def get_system_value(self, key: str) -> dict[str, Any] | None:
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(system_state_table.c.value_json).where(system_state_table.c.key == key)
            )
            row = res.first()
            return dict(row[0]) if row and isinstance(row[0], dict) else None

    async def set_system_value(
        self, conn: AsyncConnection, key: str, value_json: dict[str, Any]
    ) -> None:
        now = datetime.now(UTC)
        stmt = _dialect_upsert(conn, system_state_table).values(
            key=key,
            value_json=value_json,
            version=1,
            updated_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[system_state_table.c.key],
            set_={
                "value_json": stmt.excluded.value_json,
                "version": system_state_table.c.version + 1,
                "updated_at": now,
            },
        )
        await conn.execute(stmt)

    # ------------------------------------------------------------------
    # LLM Usage & Cost Accounting
    # ------------------------------------------------------------------

    @staticmethod
    def _to_decimal_8dp(value: Any) -> Decimal | None:
        if value is None:
            return None
        return Decimal(str(value)).quantize(QUANT_8DP)

    async def append_llm_usage_batch(
        self,
        conn: AsyncConnection,
        *,
        records: Sequence[UsageRecord],
    ) -> None:
        """Append normalized LLM usage records in chunked multi-row SQL inserts."""
        if not records:
            return
        chunk_size = 200
        for start in range(0, len(records), chunk_size):
            chunk = records[start : start + chunk_size]
            values = [
                {
                    "agent_id": r.agent_id,
                    "session_id": r.session_id,
                    "attempt_id": r.attempt_id,
                    "thread_id": r.thread_id,
                    "role": r.role,
                    "daemon_kind": r.daemon_kind,
                    "model": r.model,
                    "provider_format": r.provider_format,
                    "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens,
                    "cached_input_tokens": r.cached_input_tokens,
                    "reasoning_tokens": r.reasoning_tokens,
                    "cost_usd": r.cost_usd,
                    "cost_source": r.cost_source,
                    "usage_source": r.usage_source,
                    "provider_generation_id": r.provider_generation_id,
                    "created_at": r.created_at,
                }
                for r in chunk
            ]
            await conn.execute(insert(llm_usage_table).values(values))

    async def _query_usage_scope_buckets(
        self,
        conn: AsyncConnection,
        where_clause: Any,
        *,
        join_sessions: bool = False,
    ) -> list[dict[str, Any]]:
        u = llm_usage_table
        stmt = select(
            u.c.role,
            u.c.cost_source,
            func.coalesce(func.sum(u.c.input_tokens), 0),
            func.coalesce(func.sum(u.c.output_tokens), 0),
            func.coalesce(func.sum(u.c.cached_input_tokens), 0),
            func.coalesce(func.sum(u.c.reasoning_tokens), 0),
            func.sum(u.c.cost_usd),
            func.count(),
        )
        if join_sessions:
            stmt = stmt.select_from(u.join(sessions_table, u.c.session_id == sessions_table.c.id))
        stmt = stmt.where(where_clause).group_by(u.c.role, u.c.cost_source)
        res = await conn.execute(stmt)
        buckets: list[dict[str, Any]] = []
        for row in res.all():
            cost_dec = self._to_decimal_8dp(row[6])
            buckets.append(
                {
                    "role": str(row[0]),
                    "cost_source": str(row[1]),
                    "input_tokens": int(row[2] or 0),
                    "output_tokens": int(row[3] or 0),
                    "cached_input_tokens": int(row[4] or 0),
                    "reasoning_tokens": int(row[5] or 0),
                    "cost_usd": float(cost_dec) if cost_dec is not None else None,
                    "call_count": int(row[7] or 0),
                }
            )
        return buckets

    async def get_usage_report(
        self,
        *,
        agent_id: UUID,
        session_id: UUID,
        attempt_id: UUID | None,
        thread_id: UUID | None,
    ) -> dict[str, Any]:
        """Return multi-scope usage buckets and session by-model breakdowns."""
        u = llm_usage_table
        async with self.db.connection() as conn:
            thread_buckets = (
                await self._query_usage_scope_buckets(conn, u.c.thread_id == thread_id)
                if thread_id is not None
                else []
            )
            attempt_buckets = (
                await self._query_usage_scope_buckets(conn, u.c.attempt_id == attempt_id)
                if attempt_id is not None
                else []
            )
            attempt_chain_buckets = await self._query_usage_scope_buckets(
                conn, and_(u.c.session_id == session_id, u.c.attempt_id.is_not(None))
            )
            session_buckets = await self._query_usage_scope_buckets(
                conn, u.c.session_id == session_id
            )
            agent_active_buckets = await self._query_usage_scope_buckets(
                conn,
                and_(sessions_table.c.agent_id == agent_id, ~sessions_table.c.archived),
                join_sessions=True,
            )
            agent_all_buckets = await self._query_usage_scope_buckets(
                conn, sessions_table.c.agent_id == agent_id, join_sessions=True
            )

            by_model_res = await conn.execute(
                select(
                    u.c.model,
                    u.c.role,
                    u.c.cost_source,
                    func.coalesce(func.sum(u.c.input_tokens), 0),
                    func.coalesce(func.sum(u.c.output_tokens), 0),
                    func.coalesce(func.sum(u.c.cached_input_tokens), 0),
                    func.coalesce(func.sum(u.c.reasoning_tokens), 0),
                    func.sum(u.c.cost_usd),
                    func.count(),
                )
                .where(u.c.session_id == session_id)
                .group_by(u.c.model, u.c.role, u.c.cost_source)
                .order_by(u.c.model.asc(), u.c.role.asc(), u.c.cost_source.asc())
            )
            by_model: list[dict[str, Any]] = []
            for row in by_model_res.all():
                cost_dec = self._to_decimal_8dp(row[7])
                by_model.append(
                    {
                        "model": str(row[0]),
                        "role": str(row[1]),
                        "cost_source": str(row[2]),
                        "input_tokens": int(row[3] or 0),
                        "output_tokens": int(row[4] or 0),
                        "cached_input_tokens": int(row[5] or 0),
                        "reasoning_tokens": int(row[6] or 0),
                        "cost_usd": float(cost_dec) if cost_dec is not None else None,
                        "call_count": int(row[8] or 0),
                    }
                )

        return {
            "thread": thread_buckets,
            "attempt": attempt_buckets,
            "attempt_chain": attempt_chain_buckets,
            "session": session_buckets,
            "agent": agent_active_buckets,
            "agent_including_archived": agent_all_buckets,
            "by_model": by_model,
        }

    async def get_budget_totals(
        self,
        *,
        agent_id: UUID | None = None,
        session_id: UUID | None = None,
        attempt_id: UUID | None = None,
        thread_ids: Sequence[UUID] | None = None,
        mode: str | None = None,
        include_daemons: bool = True,
    ) -> dict[str, Any]:
        """Return plain usage sums for one budget scope.

        The caller selects exactly one scope selector (``session_id``, ``attempt_id``,
        ``thread_ids``, ``mode``, or ``agent_id``).  ``agent_id`` joins ``sessions`` and
        excludes archived sessions, mirroring :meth:`get_usage_report` (INV-093).  Cost is
        summed from provider-reported and estimated rows only; ``unavailable_cost_calls``
        reports how many rows carried no usable cost at all.
        """
        u = llm_usage_table
        conditions: list[Any] = []
        if agent_id is not None:
            conditions.extend((sessions_table.c.agent_id == agent_id, ~sessions_table.c.archived))
        if session_id is not None:
            conditions.append(u.c.session_id == session_id)
        if attempt_id is not None:
            conditions.append(u.c.attempt_id == attempt_id)
        if thread_ids is not None:
            conditions.append(u.c.thread_id.in_(list(thread_ids)))
        if mode is not None:
            conditions.append(threads_table.c.mode == mode)
        if not include_daemons:
            conditions.append(u.c.role != "daemon")

        stmt = select(
            func.coalesce(func.sum(u.c.input_tokens), 0),
            func.coalesce(func.sum(u.c.output_tokens), 0),
            func.coalesce(func.sum(u.c.cached_input_tokens), 0),
            func.coalesce(func.sum(u.c.reasoning_tokens), 0),
            func.sum(case((u.c.cost_source.in_(("provider", "estimated")), u.c.cost_usd))),
            func.count(),
            func.coalesce(func.sum(case((u.c.cost_source == "unavailable", 1), else_=0)), 0),
        )
        join_sessions = agent_id is not None
        join_threads = mode is not None
        if join_sessions and join_threads:
            stmt = stmt.select_from(
                u.join(sessions_table, u.c.session_id == sessions_table.c.id).join(
                    threads_table, u.c.thread_id == threads_table.c.id
                )
            )
        elif join_sessions:
            stmt = stmt.select_from(u.join(sessions_table, u.c.session_id == sessions_table.c.id))
        elif join_threads:
            stmt = stmt.select_from(u.join(threads_table, u.c.thread_id == threads_table.c.id))
        if conditions:
            stmt = stmt.where(and_(*conditions))

        async with self.db.connection() as conn:
            res = await conn.execute(stmt)
            row = res.first()
        if row is None:
            return {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "reasoning_tokens": 0,
                "cost_usd": None,
                "call_count": 0,
                "unavailable_cost_calls": 0,
            }
        return {
            "input_tokens": int(row[0] or 0),
            "output_tokens": int(row[1] or 0),
            "cached_input_tokens": int(row[2] or 0),
            "reasoning_tokens": int(row[3] or 0),
            "cost_usd": self._to_decimal_8dp(row[4]),
            "call_count": int(row[5] or 0),
            "unavailable_cost_calls": int(row[6] or 0),
        }

    async def get_agent_cost_totals(
        self,
    ) -> dict[UUID, tuple[Decimal | None, Decimal | None]]:
        """Return ``{agent_id: (active_sessions_cost, all_sessions_cost)}`` across all agents."""
        u = llm_usage_table
        active_cost_expr = func.sum(case((~sessions_table.c.archived, u.c.cost_usd), else_=None))
        total_cost_expr = func.sum(u.c.cost_usd)
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(sessions_table.c.agent_id, active_cost_expr, total_cost_expr)
                .select_from(u.join(sessions_table, u.c.session_id == sessions_table.c.id))
                .group_by(sessions_table.c.agent_id)
            )
            totals: dict[UUID, tuple[Decimal | None, Decimal | None]] = {}
            for row in res.all():
                agent_id = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                active_dec = self._to_decimal_8dp(row[1])
                total_dec = self._to_decimal_8dp(row[2])
                if total_dec is not None and active_dec is None:
                    active_dec = Decimal("0").quantize(QUANT_8DP)
                totals[agent_id] = (active_dec, total_dec)
            return totals

    async def get_session_costs(self, session_ids: Sequence[UUID]) -> dict[UUID, Decimal | None]:
        """Return ``{session_id: cost_usd}`` for the requested sessions."""
        if not session_ids:
            return {}
        u = llm_usage_table
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(u.c.session_id, func.sum(u.c.cost_usd))
                .where(u.c.session_id.in_(list(session_ids)))
                .group_by(u.c.session_id)
            )
            costs: dict[UUID, Decimal | None] = {}
            for row in res.all():
                sid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                costs[sid] = self._to_decimal_8dp(row[1])
            return costs

    async def get_thread_costs(self, thread_ids: Sequence[UUID]) -> dict[UUID, Decimal | None]:
        """Return ``{thread_id: cost_usd}`` for the requested threads."""
        if not thread_ids:
            return {}
        u = llm_usage_table
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(u.c.thread_id, func.sum(u.c.cost_usd))
                .where(u.c.thread_id.in_(list(thread_ids)))
                .group_by(u.c.thread_id)
            )
            costs: dict[UUID, Decimal | None] = {}
            for row in res.all():
                if row[0] is None:
                    continue
                tid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                costs[tid] = self._to_decimal_8dp(row[1])
            return costs

    async def get_session_usage_rows(self, session_id: UUID) -> list[dict[str, Any]]:
        """Return ordered ``llm_usage`` rows for ``session_id`` joined with thread mode/phase."""
        u = llm_usage_table
        t = threads_table
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(
                    u.c.thread_id,
                    u.c.role,
                    u.c.daemon_kind,
                    u.c.model,
                    u.c.input_tokens,
                    u.c.output_tokens,
                    u.c.cached_input_tokens,
                    u.c.cost_usd,
                    t.c.mode,
                    t.c.phase,
                )
                .select_from(u.outerjoin(t, u.c.thread_id == t.c.id))
                .where(u.c.session_id == session_id)
                .order_by(u.c.created_at.asc(), u.c.id.asc())
            )
            rows: list[dict[str, Any]] = []
            for r in res.all():
                rows.append(
                    {
                        "thread_id": r[0],
                        "role": str(r[1]),
                        "daemon_kind": str(r[2]) if r[2] is not None else None,
                        "model": str(r[3]),
                        "input_tokens": int(r[4] or 0),
                        "output_tokens": int(r[5] or 0),
                        "cached_input_tokens": int(r[6] or 0),
                        "cost_usd": self._to_decimal_8dp(r[7]),
                        "thread_mode": str(r[8]) if r[8] is not None else None,
                        "thread_phase": str(r[9]) if r[9] is not None else None,
                    }
                )
            return rows

    @staticmethod
    def _row_to_mounted_repo_pr(row: Any) -> dict[str, Any]:
        return {
            "session_id": row.session_id,
            "repo_id": row.repo_id,
            "forge_id": row.forge_id,
            "number": int(row.pr_number),
            "url": row.pr_url,
            "title": row.title,
            "body": row.body,
            "head_branch": row.head_branch,
            "base_branch": row.base_branch,
            "state": row.state,
            "gitea_pr_number": int(row.gitea_pr_number)
            if row.gitea_pr_number is not None
            else None,
            "gitea_pr_url": row.gitea_pr_url,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    async def get_mounted_repo_pr(self, session_id: UUID, repo_id: str) -> dict[str, Any] | None:
        """Return the tracked PR record for ``(session_id, repo_id)``, if any."""
        t = mounted_repo_prs_table
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(t).where(and_(t.c.session_id == session_id, t.c.repo_id == repo_id))
            )
            row = res.first()
            return self._row_to_mounted_repo_pr(row) if row is not None else None

    async def list_session_mounted_repo_prs(self, session_id: UUID) -> dict[str, dict[str, Any]]:
        """Return ``{repo_id: pr_record}`` for all mounted repo PRs in ``session_id``."""
        t = mounted_repo_prs_table
        async with self.db.connection() as conn:
            res = await conn.execute(select(t).where(t.c.session_id == session_id))
            return {row.repo_id: self._row_to_mounted_repo_pr(row) for row in res.all()}

    async def upsert_mounted_repo_pr(
        self,
        *,
        session_id: UUID,
        repo_id: str,
        forge_id: str,
        pr_number: int,
        pr_url: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        state: str = "open",
        gitea_pr_number: int | None = None,
        gitea_pr_url: str | None = None,
    ) -> dict[str, Any]:
        """Insert or replace the tracked PR record for ``(session_id, repo_id)``."""
        t = mounted_repo_prs_table
        now = datetime.now(UTC)
        values = {
            "session_id": session_id,
            "repo_id": repo_id,
            "forge_id": forge_id,
            "pr_number": int(pr_number),
            "pr_url": pr_url,
            "title": title,
            "body": body,
            "head_branch": head_branch,
            "base_branch": base_branch,
            "state": state,
            "gitea_pr_number": int(gitea_pr_number) if gitea_pr_number is not None else None,
            "gitea_pr_url": gitea_pr_url,
            "created_at": now,
            "updated_at": now,
        }
        async with self.db.transaction() as conn:
            stmt = _dialect_upsert(conn, t).values(**values)
            stmt = stmt.on_conflict_do_update(
                index_elements=["session_id", "repo_id"],
                set_={
                    "forge_id": stmt.excluded.forge_id,
                    "pr_number": stmt.excluded.pr_number,
                    "pr_url": stmt.excluded.pr_url,
                    "title": stmt.excluded.title,
                    "body": stmt.excluded.body,
                    "head_branch": stmt.excluded.head_branch,
                    "base_branch": stmt.excluded.base_branch,
                    "state": stmt.excluded.state,
                    "gitea_pr_number": stmt.excluded.gitea_pr_number,
                    "gitea_pr_url": stmt.excluded.gitea_pr_url,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await conn.execute(stmt)
        return {
            "session_id": session_id,
            "repo_id": repo_id,
            "forge_id": forge_id,
            "number": int(pr_number),
            "url": pr_url,
            "title": title,
            "body": body,
            "head_branch": head_branch,
            "base_branch": base_branch,
            "state": state,
            "gitea_pr_number": int(gitea_pr_number) if gitea_pr_number is not None else None,
            "gitea_pr_url": gitea_pr_url,
            "created_at": now,
            "updated_at": now,
        }

    async def update_mounted_repo_pr_state(
        self, session_id: UUID, repo_id: str, state: str
    ) -> None:
        """Update the cached ``state`` of a tracked mounted repo PR."""
        t = mounted_repo_prs_table
        async with self.db.transaction() as conn:
            await conn.execute(
                update(t)
                .where(and_(t.c.session_id == session_id, t.c.repo_id == repo_id))
                .values(state=state, updated_at=datetime.now(UTC))
            )

    async def update_mounted_repo_pr_gitea(
        self,
        session_id: UUID,
        repo_id: str,
        *,
        gitea_pr_number: int | None,
        gitea_pr_url: str | None,
    ) -> None:
        """Update the paired Gitea fork PR number and URL for a tracked mounted repo PR."""
        t = mounted_repo_prs_table
        async with self.db.transaction() as conn:
            await conn.execute(
                update(t)
                .where(and_(t.c.session_id == session_id, t.c.repo_id == repo_id))
                .values(
                    gitea_pr_number=gitea_pr_number,
                    gitea_pr_url=gitea_pr_url,
                    updated_at=datetime.now(UTC),
                )
            )

    # ------------------------------------------------------------------
    # Session Archive Export / Import
    # ------------------------------------------------------------------

    async def session_exists_sql(self, session_id: UUID) -> bool:
        """Return True if a session with ``session_id`` exists in SQL (active or archived)."""
        async with self.db.connection() as conn:
            row = (
                await conn.execute(
                    select(sessions_table.c.id).where(sessions_table.c.id == session_id)
                )
            ).first()
            return row is not None

    async def any_attempt_or_thread_exists_sql(
        self, attempt_ids: Sequence[UUID], thread_ids: Sequence[UUID]
    ) -> bool:
        """Return True if any attempt or thread ID already exists in SQL."""
        async with self.db.connection() as conn:
            if attempt_ids:
                a_row = (
                    await conn.execute(
                        select(attempts_table.c.id)
                        .where(attempts_table.c.id.in_(list(attempt_ids)))
                        .limit(1)
                    )
                ).first()
                if a_row is not None:
                    return True
            if thread_ids:
                t_row = (
                    await conn.execute(
                        select(threads_table.c.id)
                        .where(threads_table.c.id.in_(list(thread_ids)))
                        .limit(1)
                    )
                ).first()
                if t_row is not None:
                    return True
        return False

    async def export_session_sql_data(
        self, session_id: UUID, thread_ids: Sequence[UUID]
    ) -> dict[str, Any]:
        """Collect all SQL-persisted auxiliary rows for a session export."""
        t_ids = list(thread_ids)
        t_key_variants: list[str] = []
        for tid in t_ids:
            t_key_variants.append(str(tid))
            t_key_variants.append(tid.hex)

        async with self.db.connection() as conn:
            events_rows: list[dict[str, Any]] = []
            comments_rows: list[dict[str, Any]] = []
            ext_cp_rows: list[dict[str, Any]] = []
            if t_ids:
                events_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(thread_events_table)
                        .where(thread_events_table.c.thread_id.in_(t_ids))
                        .order_by(thread_events_table.c.thread_id, thread_events_table.c.seq)
                    )
                ]
                comments_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(thread_comments_table)
                        .where(thread_comments_table.c.thread_id.in_(t_ids))
                        .order_by(
                            thread_comments_table.c.thread_id,
                            thread_comments_table.c.anchor_seq,
                            thread_comments_table.c.sort_order,
                            thread_comments_table.c.created_at,
                            thread_comments_table.c.id,
                        )
                    )
                ]
                ext_cp_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(thread_external_checkpoints_table)
                        .where(thread_external_checkpoints_table.c.thread_id.in_(t_ids))
                        .order_by(thread_external_checkpoints_table.c.created_at)
                    )
                ]

            prs_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(mounted_repo_prs_table).where(
                        mounted_repo_prs_table.c.session_id == session_id
                    )
                )
            ]
            usage_rows = [
                dict(r._mapping)
                for r in await conn.execute(
                    select(llm_usage_table)
                    .where(llm_usage_table.c.session_id == session_id)
                    .order_by(llm_usage_table.c.created_at, llm_usage_table.c.id)
                )
            ]

            cp_rows: list[dict[str, Any]] = []
            cp_write_rows: list[dict[str, Any]] = []
            cp_blob_rows: list[dict[str, Any]] = []
            blob_data_rows: list[dict[str, Any]] = []
            if t_key_variants:
                cp_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(lg_checkpoints_table).where(
                            lg_checkpoints_table.c.thread_id.in_(t_key_variants)
                        )
                    )
                ]
                cp_write_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(lg_checkpoint_writes_table).where(
                            lg_checkpoint_writes_table.c.thread_id.in_(t_key_variants)
                        )
                    )
                ]
                cp_blob_rows = [
                    dict(r._mapping)
                    for r in await conn.execute(
                        select(lg_checkpoint_blobs_table).where(
                            lg_checkpoint_blobs_table.c.thread_id.in_(t_key_variants)
                        )
                    )
                ]
                blob_hashes = sorted(
                    {str(r["blob_hash"]) for r in cp_blob_rows if r.get("blob_hash") is not None}
                )
                if blob_hashes:
                    blob_data_rows = [
                        dict(r._mapping)
                        for r in await conn.execute(
                            select(lg_blob_data_table).where(
                                lg_blob_data_table.c.blob_hash.in_(blob_hashes)
                            )
                        )
                    ]

        return {
            "thread_events": events_rows,
            "thread_comments": comments_rows,
            "thread_external_checkpoints": ext_cp_rows,
            "mounted_repo_prs": prs_rows,
            "llm_usage": usage_rows,
            "lg_checkpoints": cp_rows,
            "lg_checkpoint_writes": cp_write_rows,
            "lg_checkpoint_blobs": cp_blob_rows,
            "lg_blob_data": blob_data_rows,
        }

    async def import_session_sql_data(
        self,
        *,
        session_row: dict[str, Any],
        attempt_rows: Sequence[dict[str, Any]],
        thread_rows: Sequence[dict[str, Any]],
        event_rows: Sequence[dict[str, Any]],
        comment_rows: Sequence[dict[str, Any]],
        ext_checkpoint_rows: Sequence[dict[str, Any]],
        mounted_pr_rows: Sequence[dict[str, Any]],
        usage_rows: Sequence[dict[str, Any]],
        lg_blob_data_rows: Sequence[dict[str, Any]],
        lg_checkpoint_rows: Sequence[dict[str, Any]],
        lg_checkpoint_write_rows: Sequence[dict[str, Any]],
        lg_checkpoint_blob_rows: Sequence[dict[str, Any]],
    ) -> None:
        """Atomically insert an imported session and all associated SQL records."""
        async with self.db.transaction() as conn:
            await self.upsert_session(conn, **session_row)
            for att_row in attempt_rows:
                await self.upsert_attempt(conn, **att_row)
            for th_row in thread_rows:
                await self.upsert_thread(conn, **th_row)

            if event_rows:
                await conn.execute(
                    insert(thread_events_table),
                    [
                        {
                            **row,
                            "payload_json": _strip_nul_bytes(row["payload_json"]),
                        }
                        for row in event_rows
                    ],
                )
            if comment_rows:
                await conn.execute(insert(thread_comments_table), list(comment_rows))
            if ext_checkpoint_rows:
                await conn.execute(
                    insert(thread_external_checkpoints_table), list(ext_checkpoint_rows)
                )
            if mounted_pr_rows:
                await conn.execute(insert(mounted_repo_prs_table), list(mounted_pr_rows))
            if usage_rows:
                await conn.execute(insert(llm_usage_table), list(usage_rows))

            for bd in lg_blob_data_rows:
                bd_stmt = (
                    _dialect_upsert(conn, lg_blob_data_table)
                    .values(**bd)
                    .on_conflict_do_nothing(index_elements=[lg_blob_data_table.c.blob_hash])
                )
                await conn.execute(bd_stmt)

            if lg_checkpoint_rows:
                await conn.execute(insert(lg_checkpoints_table), list(lg_checkpoint_rows))
            if lg_checkpoint_write_rows:
                await conn.execute(
                    insert(lg_checkpoint_writes_table), list(lg_checkpoint_write_rows)
                )
            if lg_checkpoint_blob_rows:
                await conn.execute(insert(lg_checkpoint_blobs_table), list(lg_checkpoint_blob_rows))
