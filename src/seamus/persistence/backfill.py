"""Crash-safe, idempotent startup backfill from hydrated store/Gitea into SQL."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.outbox import get_local_head_sha
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver
from seamus.persistence.workspace import get_workspace_manager

if TYPE_CHECKING:
    from seamus.harness.store import HarnessStore

logger = logging.getLogger(__name__)

BACKFILL_STATE_KEY = "sql_backfill_status"
BACKFILL_SCHEMA_VERSION = 2


def _event_type_and_payload(event: Any) -> tuple[str, dict[str, Any]]:
    ev_type = getattr(event, "type", None) or (
        event.get("type") if isinstance(event, Mapping) else "UNKNOWN"
    )
    if hasattr(event, "model_dump"):
        payload = event.model_dump(mode="json")
    elif isinstance(event, Mapping):
        payload = dict(event)
    else:
        payload = {"raw": str(event)}
    return str(ev_type), payload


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
                archived=getattr(agent, "archived", False),
                created_at=agent.created_at,
                updated_at=getattr(agent, "updated_at", agent.created_at),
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
                    active_plan_id=session.active_plan_id,
                    provenance_json=(
                        session.provenance.model_dump(mode="json") if session.provenance else None
                    ),
                    lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                    head_attempt_id=session.head_attempt_id,
                    total_exchange_count=session.total_exchange_count,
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
                            created_at=thread.created_at,
                            touched_at=thread.last_touched_at,
                        )
                        existing_events = await sql_repo.get_thread_events(thread.id)
                        if len(thread.events) > len(existing_events):
                            formatted: list[tuple[int, str, dict[str, Any], str | None]] = []
                            for seq, ev in enumerate(thread.events):
                                ev_type, payload = _event_type_and_payload(ev)
                                formatted.append((seq, ev_type, payload, None))
                            await sql_repo.replace_thread_events(
                                conn,
                                thread_id=thread.id,
                                events=formatted,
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
            archived=getattr(agent, "archived", False),
            created_at=agent.created_at,
            updated_at=getattr(agent, "last_touched_at", agent.created_at),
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
                active_plan_id=session.active_plan_id,
                provenance_json=(
                    session.provenance.model_dump(mode="json") if session.provenance else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in session.lineage],
                head_attempt_id=session.head_attempt_id,
                total_exchange_count=session.total_exchange_count,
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
                    created_at=th.created_at,
                    touched_at=th.last_touched_at,
                )
                if th.events:
                    existing = await sql_repo.get_thread_events(th.id)
                    if len(th.events) != len(existing):
                        formatted: list[tuple[int, str, dict[str, Any], str | None]] = []
                        for seq, ev in enumerate(th.events):
                            ev_type, payload = _event_type_and_payload(ev)
                            formatted.append((seq, ev_type, payload, None))
                        await sql_repo.replace_thread_events(
                            conn,
                            thread_id=th.id,
                            events=formatted,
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
