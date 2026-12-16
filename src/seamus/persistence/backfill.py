"""Crash-safe, idempotent startup backfill from hydrated store/Gitea into SQL."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, select, update

from seamus.persistence.db.repository import SqlPersistenceRepository, _dialect_upsert
from seamus.persistence.db.tables import (
    lg_blob_data_table,
    lg_checkpoint_blobs_table,
    sessions_table,
    thread_events_table,
    threads_table,
)
from seamus.persistence.events import compact_event_list, serialize_event_for_storage
from seamus.persistence.outbox import get_local_head_sha
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver
from seamus.persistence.workspace import get_workspace_manager

if TYPE_CHECKING:
    from seamus.harness.store import HarnessStore

logger = logging.getLogger(__name__)

BACKFILL_STATE_KEY = "sql_backfill_status"
BACKFILL_SCHEMA_VERSION = 4


def _event_type_and_payload(event: Any) -> tuple[str, dict[str, Any]]:
    return serialize_event_for_storage(event)


def _credentials_snapshot_dict(config: Any) -> dict[str, Any] | None:
    try:
        from seamus.credentials.resolver import build_credential_snapshot

        return build_credential_snapshot(config).model_dump(mode="json", by_alias=True)
    except Exception:
        return None


async def backfill_store_to_sql(
    store: HarnessStore,
    *,
    repo: SqlPersistenceRepository | None = None,
    force: bool = False,
) -> bool:
    """Idempotently index hydrated agents, sessions, threads, events, and checkpoints into SQL.

    Uses ``system_state['sql_backfill_status']`` as an explicit completion marker:
    if an outage interrupts indexing mid-way, ``completed`` remains ``False`` and the
    next startup automatically catches up on all remaining entities.
    """
    sql_repo = repo or SqlPersistenceRepository()
    await sql_repo.db.init_schema()

    if not force:
        status = await sql_repo.get_system_value(BACKFILL_STATE_KEY)
        if (
            status
            and status.get("completed") is True
            and int(status.get("schema_version") or 1) >= BACKFILL_SCHEMA_VERSION
        ):
            return False

    now_iso = datetime.now(UTC).isoformat()
    async with sql_repo.db.transaction() as conn:
        await sql_repo.set_system_value(
            conn,
            BACKFILL_STATE_KEY,
            {"completed": False, "started_at": now_iso},
        )

    ws_mgr = get_workspace_manager()
    sql_saver = AsyncSqlCheckpointSaver(db=sql_repo.db)

    for agent in list(store._agents.values()):
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=agent.id,
                custom_name=agent.custom_name,
                generated_name=agent.generated_name or "",
                config_json=agent.config.model_dump(mode="json"),
                credentials_snapshot_json=_credentials_snapshot_dict(agent.config),
                metadata_json=agent.metadata.model_dump(mode="json"),
                archived=getattr(agent, "archived", False),
                created_at=agent.created_at,
                updated_at=getattr(agent, "updated_at", agent.created_at),
                position=getattr(agent, "position", None),
            )

        for session in list(agent.sessions.values()):
            session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
            local_sha = get_local_head_sha(session_dir)

            async with sql_repo.db.transaction() as conn:
                await sql_repo.upsert_session(
                    conn,
                    session_id=session.id,
                    agent_id=agent.id,
                    custom_name=session.custom_name,
                    daemon_name=session.daemon_name,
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
                    head_attempt_id=session.head_attempt_id,
                    total_exchange_count=session.total_exchange_count,
                    metadata_json=session.metadata.model_dump(mode="json"),
                    archived=getattr(session, "archived", False),
                    created_at=session.created_at,
                    touched_at=session.last_touched_at,
                )
                await sql_repo.upsert_sync_state(
                    conn,
                    repo_key=f"session:{session.id}",
                    repo_path=str(session_dir),
                    local_head_sha=local_sha,
                    remote_head_sha=local_sha,
                )

                for attempt in session.ordered_attempts():
                    await sql_repo.upsert_attempt(
                        conn,
                        attempt_id=attempt.id,
                        session_id=session.id,
                        index=attempt.index,
                        parent_attempt_id=attempt.parent_attempt_id,
                        status=attempt.status.value,
                        trigger=attempt.trigger.value,
                        trigger_reason=attempt.trigger_reason,
                        failure_reason=attempt.failure_reason,
                        config_json=attempt.config.model_dump(mode="json"),
                        active_plan_id=attempt.active_plan_id,
                        secret_versions_json=dict(attempt.secret_versions),
                        credentials_snapshot_json=_credentials_snapshot_dict(attempt.config),
                        provenance_json=(
                            attempt.provenance.model_dump(mode="json")
                            if attempt.provenance
                            else None
                        ),
                        tip_commit=attempt.tip_commit,
                        created_at=attempt.created_at,
                        touched_at=attempt.last_touched_at,
                    )
                    for thread in list(attempt.threads.values()):
                        mode_val = (
                            thread.mode.value if hasattr(thread.mode, "value") else str(thread.mode)
                        )
                        phase_val = (
                            thread.phase.value
                            if thread.phase is not None and hasattr(thread.phase, "value")
                            else (str(thread.phase) if thread.phase is not None else None)
                        )
                        await sql_repo.upsert_thread(
                            conn,
                            thread_id=thread.id,
                            session_id=session.id,
                            attempt_id=attempt.id,
                            custom_name=thread.custom_name,
                            daemon_name=thread.daemon_name,
                            mode=mode_val,
                            phase=phase_val,
                            status=thread.status.value,
                            is_open=thread.is_open,
                            exchange_count=thread.exchange_count,
                            active_skills_json=list(thread.active_skills),
                            todos_json=[t.model_dump(mode="json") for t in thread.todos],
                            parent_thread_id=thread.parent_thread_id,
                            parent_event_cutoff=thread.parent_event_cutoff,
                            base_commit_sha=thread.base_commit_sha,
                            event_count=(
                                len(thread.events)
                                if thread.events_loaded
                                else thread.persisted_event_count
                            ),
                            pending_wait_json=thread.pending_wait,
                            metadata_json=thread.metadata.model_dump(mode="json"),
                            created_at=thread.created_at,
                            touched_at=thread.last_touched_at,
                        )
                        if thread.comments_loaded:
                            for comment in thread.comments:
                                await sql_repo.upsert_thread_comment(
                                    conn,
                                    comment_id=comment.id,
                                    thread_id=thread.id,
                                    text=comment.text,
                                    anchor_seq=comment.anchor_seq,
                                    sort_order=comment.sort_order,
                                    created_at=comment.created_at,
                                    updated_at=comment.updated_at,
                                )
                        existing_events = await sql_repo.get_thread_events(thread.id)
                        if len(thread.events) > len(existing_events):
                            tail_rows: list[
                                tuple[int, str, dict[str, Any], str | None, str | None]
                            ] = []
                            for seq in range(len(existing_events), len(thread.events)):
                                ev_type, payload = _event_type_and_payload(thread.events[seq])
                                tail_rows.append(
                                    (seq, ev_type, payload, thread.base_commit_sha, None)
                                )
                            await sql_repo.append_thread_events_batch(
                                conn,
                                thread_id=thread.id,
                                rows=tail_rows,
                                total_event_count=len(thread.events),
                            )

            # Best-effort import of any legacy checkpoints.json from disk into SQL.
            try:
                from langgraph.checkpoint.base import empty_checkpoint

                from seamus.persistence.checkpointer import GitCheckpointSaver

                if ws_mgr.settings.enabled and (session_dir / "agent" / "state").exists():
                    legacy = GitCheckpointSaver(
                        agent_id=agent.id,
                        session_id=session.id,
                        workspace_manager=ws_mgr,
                    )
                    for t_id, ns_dict in list(legacy.storage.items()):
                        for ns, cp_dict in list(ns_dict.items()):
                            for cp_id, (cp_tb, meta_tb, parent_id) in list(cp_dict.items()):
                                sql_saver._cache.storage[t_id][ns][cp_id] = (
                                    cp_tb,
                                    meta_tb,
                                    parent_id,
                                )
                                cp_stub = empty_checkpoint()
                                cp_stub["id"] = cp_id
                                await sql_saver._persist_put_sql(
                                    {
                                        "configurable": {
                                            "thread_id": t_id,
                                            "checkpoint_ns": ns,
                                            "checkpoint_id": cp_id,
                                        }
                                    },
                                    {},
                                    cp_stub,
                                    {},
                                )
            except Exception:
                logger.debug(
                    "Legacy checkpoint backfill skipped for session %s", session.id, exc_info=True
                )

    async with sql_repo.db.transaction() as conn:
        await sql_repo.set_system_value(
            conn,
            BACKFILL_STATE_KEY,
            {
                "completed": True,
                "schema_version": BACKFILL_SCHEMA_VERSION,
                "completed_at": datetime.now(UTC).isoformat(),
            },
        )
    logger.info("Completed crash-safe SQL backfill for %d agents", len(store._agents))
    return True


async def run_schema_v3_compaction_migration(
    repo: SqlPersistenceRepository | None = None,
) -> dict[str, int]:
    """Compact historical SQL events, import legacy disk state files, and dedup inline blobs.

    Safe and idempotent across restarts: updates each thread and blob batch inside focused
    transactions, leaving ``schema_version = 3`` in ``system_state`` upon completion.
    """
    sql_repo = repo or SqlPersistenceRepository()
    await sql_repo.db.init_schema()
    ws_mgr = get_workspace_manager()

    stats = {
        "threads_compacted": 0,
        "events_before": 0,
        "events_after": 0,
        "blobs_deduped": 0,
        "external_cp_imported": 0,
    }

    async with sql_repo.db.connection() as conn:
        t_rows = [
            dict(r._mapping)
            for r in await conn.execute(
                select(
                    threads_table.c.id,
                    threads_table.c.session_id,
                    threads_table.c.pending_wait_json,
                    sessions_table.c.agent_id,
                ).select_from(
                    threads_table.join(
                        sessions_table, threads_table.c.session_id == sessions_table.c.id
                    )
                )
            )
        ]

    for tr in t_rows:
        tid = tr["id"]
        sid = tr["session_id"]
        aid = tr["agent_id"]
        async with sql_repo.db.transaction() as conn:
            ev_rows = [
                (
                    int(r._mapping["seq"]),
                    str(r._mapping["event_type"]),
                    dict(r._mapping["payload_json"] or {}),
                    r._mapping["git_commit_sha"],
                    r._mapping["checkpoint_id"],
                )
                for r in await conn.execute(
                    select(thread_events_table)
                    .where(thread_events_table.c.thread_id == tid)
                    .order_by(thread_events_table.c.seq)
                )
            ]
            if ev_rows:
                stats["events_before"] += len(ev_rows)
                compacted = compact_event_list(ev_rows)
                stats["events_after"] += len(compacted)
                changed = len(compacted) != len(ev_rows) or any(
                    compacted[i][1] != ev_rows[i][1] or compacted[i][2] != ev_rows[i][2]
                    for i in range(len(compacted))
                )
                if changed:
                    await sql_repo.replace_thread_events(conn, thread_id=tid, events=compacted)
                    stats["threads_compacted"] += 1

            # Import legacy disk pending_wait.json & external_checkpoints.json if present
            if aid is not None and sid is not None:
                thread_dir = ws_mgr.get_thread_state_dir(aid, sid, tid)
                if tr.get("pending_wait_json") is None:
                    pw_file = thread_dir / "pending_wait.json"
                    if pw_file.is_file():
                        try:
                            pw_data = json.loads(pw_file.read_text(encoding="utf-8"))
                            if isinstance(pw_data, dict):
                                await sql_repo.set_thread_pending_wait(
                                    conn, thread_id=tid, pending_wait_json=pw_data
                                )
                        except Exception:
                            logger.debug("v3 migration: skipping unreadable %s", pw_file)

                ext_file = thread_dir / "external_checkpoints.json"
                if ext_file.is_file():
                    try:
                        ext_data = json.loads(ext_file.read_text(encoding="utf-8"))
                        if isinstance(ext_data, dict) and ext_data.get("repositories"):
                            cp_id = str(ext_data.get("checkpoint_id") or "legacy")
                            await sql_repo.upsert_external_checkpoint(
                                conn, thread_id=tid, checkpoint_id=cp_id, manifest_json=ext_data
                            )
                            stats["external_cp_imported"] += 1
                    except Exception:
                        logger.debug("v3 migration: skipping unreadable %s", ext_file)

    # Deduplicate legacy inline lg_checkpoint_blobs rows into content-addressed lg_blob_data
    async with sql_repo.db.transaction() as conn:
        is_sqlite = conn.dialect.name == "sqlite"
        inline_rows = (
            await conn.execute(
                select(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.blob_hash.is_(None)
                )
            )
        ).all()
        for row in inline_rows:
            r = row._mapping
            raw = bytes(r["blob_data"] or b"")
            blob_hash = hashlib.sha256(raw).hexdigest()
            data_stmt = _dialect_upsert(conn, lg_blob_data_table).values(
                blob_hash=blob_hash,
                blob_type=r["blob_type"],
                blob_data=raw,
            )
            data_stmt = data_stmt.on_conflict_do_nothing(
                index_elements=[lg_blob_data_table.c.blob_hash]
            )
            await conn.execute(data_stmt)
            await conn.execute(
                update(lg_checkpoint_blobs_table)
                .where(
                    and_(
                        lg_checkpoint_blobs_table.c.thread_id == r["thread_id"],
                        lg_checkpoint_blobs_table.c.checkpoint_ns == r["checkpoint_ns"],
                        lg_checkpoint_blobs_table.c.channel == r["channel"],
                        lg_checkpoint_blobs_table.c.version == r["version"],
                    )
                )
                .values(
                    blob_hash=blob_hash,
                    blob_data=b"" if is_sqlite else None,
                )
            )
            stats["blobs_deduped"] += 1

    async with sql_repo.db.transaction() as conn:
        await sql_repo.set_system_value(
            conn,
            BACKFILL_STATE_KEY,
            {
                "completed": True,
                "schema_version": BACKFILL_SCHEMA_VERSION,
                "completed_at": datetime.now(UTC).isoformat(),
            },
        )
    logger.info("Completed SQL v3 compaction migration: %s", stats)
    return stats


async def persist_entities_to_sql(
    agent: Any,
    session: Any = None,
    threads: list[Any] | None = None,
) -> None:
    """Persist an agent (and optional session/threads/events) into SQL idempotently."""
    sql_repo = SqlPersistenceRepository()
    ws_mgr = get_workspace_manager()
    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=agent.id,
            custom_name=agent.custom_name,
            generated_name=agent.generated_name or "",
            config_json=agent.config.model_dump(mode="json"),
            credentials_snapshot_json=_credentials_snapshot_dict(agent.config),
            metadata_json=agent.metadata.model_dump(mode="json"),
            archived=getattr(agent, "archived", False),
            created_at=agent.created_at,
            updated_at=getattr(agent, "last_touched_at", agent.created_at),
            position=getattr(agent, "position", None),
        )
        if session is not None:
            session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
            local_sha = get_local_head_sha(session_dir)
            await sql_repo.upsert_session(
                conn,
                session_id=session.id,
                agent_id=agent.id,
                custom_name=session.custom_name,
                daemon_name=session.daemon_name,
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
                head_attempt_id=session.head_attempt_id,
                total_exchange_count=session.total_exchange_count,
                metadata_json=session.metadata.model_dump(mode="json"),
                archived=getattr(session, "archived", False),
                created_at=session.created_at,
                touched_at=session.last_touched_at,
            )
            await sql_repo.upsert_sync_state(
                conn,
                repo_key=f"session:{session.id}",
                repo_path=str(session_dir),
                local_head_sha=local_sha,
                remote_head_sha=local_sha,
            )
            thread_to_attempt: dict[Any, Any] = {}
            for attempt in session.ordered_attempts():
                await sql_repo.upsert_attempt(
                    conn,
                    attempt_id=attempt.id,
                    session_id=session.id,
                    index=attempt.index,
                    parent_attempt_id=attempt.parent_attempt_id,
                    status=attempt.status.value,
                    trigger=attempt.trigger.value,
                    trigger_reason=attempt.trigger_reason,
                    failure_reason=attempt.failure_reason,
                    config_json=attempt.config.model_dump(mode="json"),
                    active_plan_id=attempt.active_plan_id,
                    secret_versions_json=dict(attempt.secret_versions),
                    credentials_snapshot_json=_credentials_snapshot_dict(attempt.config),
                    provenance_json=(
                        attempt.provenance.model_dump(mode="json") if attempt.provenance else None
                    ),
                    tip_commit=attempt.tip_commit,
                    created_at=attempt.created_at,
                    touched_at=attempt.last_touched_at,
                )
                for th in attempt.threads.values():
                    thread_to_attempt[th.id] = attempt.id
            for th in threads or []:
                mode_val = th.mode.value if hasattr(th.mode, "value") else str(th.mode)
                phase_val = (
                    th.phase.value
                    if th.phase is not None and hasattr(th.phase, "value")
                    else (str(th.phase) if th.phase is not None else None)
                )
                await sql_repo.upsert_thread(
                    conn,
                    thread_id=th.id,
                    session_id=session.id,
                    attempt_id=thread_to_attempt.get(th.id, session.head_attempt_id),
                    custom_name=th.custom_name,
                    daemon_name=th.daemon_name,
                    mode=mode_val,
                    phase=phase_val,
                    status=th.status.value,
                    is_open=th.is_open,
                    exchange_count=th.exchange_count,
                    active_skills_json=list(th.active_skills),
                    todos_json=[t.model_dump(mode="json") for t in th.todos],
                    parent_thread_id=th.parent_thread_id,
                    parent_event_cutoff=th.parent_event_cutoff,
                    base_commit_sha=th.base_commit_sha,
                    event_count=(len(th.events) if th.events_loaded else th.persisted_event_count),
                    pending_wait_json=th.pending_wait,
                    metadata_json=th.metadata.model_dump(mode="json"),
                    created_at=th.created_at,
                    touched_at=th.last_touched_at,
                )
                if th.comments_loaded:
                    for comment in th.comments:
                        await sql_repo.upsert_thread_comment(
                            conn,
                            comment_id=comment.id,
                            thread_id=th.id,
                            text=comment.text,
                            anchor_seq=comment.anchor_seq,
                            sort_order=comment.sort_order,
                            created_at=comment.created_at,
                            updated_at=comment.updated_at,
                        )
                if th.events:
                    existing = await sql_repo.get_thread_events(th.id)
                    if len(th.events) > len(existing):
                        tail_rows: list[
                            tuple[int, str, dict[str, Any], str | None, str | None]
                        ] = []
                        for seq in range(len(existing), len(th.events)):
                            ev_type, payload = _event_type_and_payload(th.events[seq])
                            tail_rows.append((seq, ev_type, payload, th.base_commit_sha, None))
                        await sql_repo.append_thread_events_batch(
                            conn,
                            thread_id=th.id,
                            rows=tail_rows,
                            total_event_count=len(th.events),
                        )


def persist_entities_to_sql_sync(
    agent: Any,
    session: Any = None,
    threads: list[Any] | None = None,
) -> None:
    """Thread-safe synchronous wrapper for persist_entities_to_sql."""
    import asyncio
    import concurrent.futures

    try:
        try:
            asyncio.get_running_loop()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    asyncio.run,
                    persist_entities_to_sql(agent, session=session, threads=threads),
                ).result()
        except RuntimeError:
            asyncio.run(persist_entities_to_sql(agent, session=session, threads=threads))
    except Exception:
        logger.debug("Failed to persist entities to SQL", exc_info=True)
