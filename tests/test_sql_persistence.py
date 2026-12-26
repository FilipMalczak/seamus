"""Tests for two-tiered async SQL + Git persistence, outbox WAL, and reconciler."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint

from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.db.tables import agents_table
from seamus.persistence.outbox import (
    GitOutboxWorker,
    GitReconciler,
    OutboxOpType,
    apply_bundle_if_needed,
    create_delta_bundle,
    get_local_head_sha,
)
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver


@pytest.fixture
async def sql_repo(tmp_path: Path) -> AsyncIterator[SqlPersistenceRepository]:
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path}/test.db"))
    await db.init_schema()
    try:
        yield SqlPersistenceRepository(db)
    finally:
        await db.close()


async def test_single_open_thread_invariant_and_events(sql_repo: SqlPersistenceRepository) -> None:
    agent_id = uuid4()
    session_id = uuid4()
    t1_id = uuid4()
    t2_id = uuid4()
    now = datetime.now(UTC)

    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=agent_id,
            custom_name="coder",
            generated_name="brave-otter",
            config_json={"model_name": "gpt-4o"},
            archived=False,
            created_at=now,
            updated_at=now,
        )
        await sql_repo.upsert_session(
            conn,
            session_id=session_id,
            agent_id=agent_id,
            custom_name=None,
            daemon_name=None,
            config_json={"model_name": "gpt-4o"},
            status="ACTIVE",
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=False,
            created_at=now,
            touched_at=now,
        )
        await sql_repo.upsert_thread(
            conn,
            thread_id=t1_id,
            session_id=session_id,
            custom_name=None,
            daemon_name=None,
            mode="plan",
            phase="discuss",
            status="AWAITING_USER",
            is_open=True,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=now,
            touched_at=now,
        )
        # Opening t2 must close t1 to preserve INV-005.
        await sql_repo.upsert_thread(
            conn,
            thread_id=t2_id,
            session_id=session_id,
            custom_name=None,
            daemon_name=None,
            mode="chat",
            phase=None,
            status="AWAITING_USER",
            is_open=True,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=now,
            touched_at=now,
        )
        await sql_repo.append_thread_event(
            conn,
            thread_id=t2_id,
            seq=0,
            event_type="RUN_STARTED",
            payload_json={"type": "RUN_STARTED"},
            git_commit_sha="deadbeef",
        )

    _agents, _sessions, threads = await sql_repo.load_all_active_entities()
    by_id = {t["id"]: t for t in threads}
    assert by_id[t1_id]["is_open"] is False
    assert by_id[t2_id]["is_open"] is True

    events = await sql_repo.get_thread_events(t2_id)
    assert len(events) == 1
    assert events[0]["git_commit_sha"] == "deadbeef"


async def test_async_sql_checkpointer_roundtrip_copy_and_prune(
    sql_repo: SqlPersistenceRepository,
) -> None:
    saver = AsyncSqlCheckpointSaver(db=sql_repo.db)
    t1 = uuid4().hex
    t2 = uuid4().hex

    cp1 = empty_checkpoint()
    cfg1: RunnableConfig = {"configurable": {"thread_id": t1, "checkpoint_ns": ""}}
    res1 = await saver.aput(cfg1, cp1, {"source": "input", "step": 1, "parents": {}}, {})
    await saver.aput_writes(res1, [("messages", ["hello"])], task_id="task-1")

    # Fresh saver instance with empty in-memory cache must hydrate from SQL.
    saver2 = AsyncSqlCheckpointSaver(db=sql_repo.db)
    loaded = await saver2.aget_tuple(res1)
    assert loaded is not None
    assert loaded.checkpoint["id"] == cp1["id"]
    assert len(loaded.pending_writes or []) == 1

    await saver2.copy_thread_sql(t1, t2)
    saver3 = AsyncSqlCheckpointSaver(db=sql_repo.db)
    await saver3.load_thread_from_sql(t2)
    copied = await saver3.aget_tuple({"configurable": {"thread_id": t2, "checkpoint_ns": ""}})
    assert copied is not None
    assert copied.checkpoint["id"] == cp1["id"]

    await saver3.prune_checkpoints_sql(t2, set())
    saver4 = AsyncSqlCheckpointSaver(db=sql_repo.db)
    assert await saver4.aget_tuple({"configurable": {"thread_id": t2, "checkpoint_ns": ""}}) is None


async def test_outbox_worker_coalescing_retry_and_crash_recovery(
    sql_repo: SqlPersistenceRepository,
) -> None:
    executed: list[int] = []
    fail_first = {"flag": True}

    async def executor(job: dict[str, Any]) -> str | None:
        if job["op_type"] == OutboxOpType.COMMIT_STATE_SNAPSHOT and fail_first["flag"]:
            fail_first["flag"] = False
            raise RuntimeError("transient gitea error")
        executed.append(int(job["id"]))
        return "abc123"

    worker = GitOutboxWorker(sql_repo, executor)
    async with sql_repo.db.transaction() as conn:
        await sql_repo.enqueue_outbox_job(
            conn,
            repo_key="session:1",
            op_type=OutboxOpType.COMMIT_STATE_SNAPSHOT,
            idempotency_key="k1",
            payload_json={},
        )
        await sql_repo.enqueue_outbox_job(
            conn,
            repo_key="session:1",
            op_type=OutboxOpType.PUSH_BRANCH,
            idempotency_key="k2",
            payload_json={},
        )
        await sql_repo.enqueue_outbox_job(
            conn,
            repo_key="session:1",
            op_type=OutboxOpType.PUSH_BRANCH,
            idempotency_key="k3",
            payload_json={},
        )

    # First drain fails on k1 and stops processing session:1 in order.
    assert await worker.drain_once() == 0
    # k2 and k3 must remain blocked behind k1 while k1 is in backoff.
    assert await sql_repo.fetch_due_outbox_jobs() == []

    # Simulate crash recovery of an IN_PROGRESS row + immediate retry readiness.
    from sqlalchemy import update

    from seamus.persistence.db.tables import git_outbox_table

    async with sql_repo.db.transaction() as conn:
        await conn.execute(
            update(git_outbox_table).values(next_retry_at=datetime.now(UTC), status="IN_PROGRESS")
        )
    assert await sql_repo.reset_stale_in_progress_jobs() == 3

    # Second drain executes k1, coalesces k2, and executes k3 -> 3 completed, 2 executor calls.
    processed = await worker.drain_once()
    assert processed == 3
    assert len(executed) == 2


async def test_unpushed_bundle_wal_recovery_and_reconciler(
    sql_repo: SqlPersistenceRepository, tmp_path: Path
) -> None:
    remote_dir = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote_dir)], check=True, capture_output=True)

    work_dir = tmp_path / "work"
    subprocess.run(
        ["git", "clone", str(remote_dir), str(work_dir)], check=True, capture_output=True
    )
    subprocess.run(["git", "config", "user.email", "test@seamus.local"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=work_dir, check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=work_dir, check=True, capture_output=True)
    (work_dir / "a.txt").write_text("v1\n")
    subprocess.run(["git", "add", "."], cwd=work_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "push", "-u", "origin", "main"], cwd=work_dir, check=True, capture_output=True
    )
    remote_sha = get_local_head_sha(work_dir)
    assert remote_sha is not None

    # Make an unpushed local commit and capture WAL bundle.
    (work_dir / "b.txt").write_text("unpushed\n")
    subprocess.run(["git", "add", "."], cwd=work_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "local work"], cwd=work_dir, check=True, capture_output=True
    )
    bundle = create_delta_bundle(work_dir, remote_sha)
    assert bundle is not None

    # Simulate total local workspace loss and recovery from Gitea + SQL WAL bundle.
    recovered_dir = tmp_path / "recovered"
    subprocess.run(
        ["git", "clone", str(remote_dir), str(recovered_dir)], check=True, capture_output=True
    )
    assert not (recovered_dir / "b.txt").exists()
    assert apply_bundle_if_needed(recovered_dir, bundle) is True
    assert (recovered_dir / "b.txt").read_text() == "unpushed\n"

    # Reconciler fast-path when remote matches sync_state.
    sid = uuid4()
    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_sync_state(
            conn,
            repo_key=f"session:{sid}",
            repo_path=str(work_dir),
            local_head_sha=remote_sha,
            remote_head_sha=remote_sha,
        )
    reconciler = GitReconciler(sql_repo)
    assert (
        await reconciler.reconcile_session_if_diverged(session_id=sid, repo_dir=work_dir) is False
    )


async def test_crash_safe_backfill_recovers_after_mid_indexing_outage(
    sql_repo: SqlPersistenceRepository,
) -> None:
    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.harness.store import HarnessStore
    from seamus.persistence.backfill import BACKFILL_STATE_KEY, backfill_store_to_sql

    store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    a1 = store.create_agent(cfg, name="agent-one")
    a2 = store.create_agent(cfg, name="agent-two")
    s2 = next(iter(a2.sessions.values()))
    t2 = next(iter(s2.threads.values()))
    assert t2 is not None
    t2.append_event({"type": "RUN_STARTED", "threadId": t2.id.hex})

    # Simulate an outage mid-indexing after a1 was written: completed=False in system_state.
    now = datetime.now(UTC)
    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=a1.id,
            custom_name=a1.custom_name,
            generated_name=a1.generated_name or "",
            config_json=a1.config.model_dump(mode="json"),
            archived=False,
            created_at=now,
            updated_at=now,
        )
        await sql_repo.set_system_value(
            conn,
            BACKFILL_STATE_KEY,
            {"completed": False, "started_at": now.isoformat()},
        )

    # Next startup sees completed=False and catches up on a2, s2, t2, and its events.
    ran = await backfill_store_to_sql(store, repo=sql_repo)
    assert ran is True

    agents_rows, sessions_rows, threads_rows = await sql_repo.load_all_active_entities()
    assert {r["id"] for r in agents_rows} == {a1.id, a2.id}
    assert len(sessions_rows) == 2
    assert len(threads_rows) == 2
    events = await sql_repo.get_thread_events(t2.id)
    assert len(events) == 1
    assert events[0]["event_type"] == "RUN_STARTED"

    status = await sql_repo.get_system_value(BACKFILL_STATE_KEY)
    assert status is not None and status["completed"] is True

    # Subsequent startup is a fast no-op once completed=True.
    assert await backfill_store_to_sql(store, repo=sql_repo) is False


async def test_async_hard_delete_enqueues_gitea_cleanup_and_returns_immediately(
    sql_repo: SqlPersistenceRepository,
) -> None:
    from unittest.mock import MagicMock

    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.harness.store import HarnessStore
    from seamus.persistence.db.engine import reset_db_manager
    from seamus.persistence.outbox import default_outbox_executor

    reset_db_manager(sql_repo.db)
    store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    agent = store.create_agent(cfg, name="del-agent")
    s1 = store.create_session(str(agent.id), name="del-sess")

    await store.delete_session_async(str(agent.id), str(s1.id))
    assert s1.id not in agent.sessions

    due_after_sess = await sql_repo.fetch_due_outbox_jobs()
    assert len(due_after_sess) == 1
    assert due_after_sess[0]["op_type"] == OutboxOpType.DELETE_SESSION_GITEA

    await store.delete_agent_async(str(agent.id))
    assert agent.id not in store._agents

    due_after_agent = await sql_repo.fetch_due_outbox_jobs()
    assert len(due_after_agent) == 2
    assert due_after_agent[1]["op_type"] == OutboxOpType.DELETE_AGENT_GITEA

    # Drain outbox with mocked Gitea client to verify both cleanup jobs execute cleanly.
    mock_ws = MagicMock()
    mock_ws.settings.enabled = True
    mock_ws.client.is_healthy.return_value = True
    mock_ws.client.list_org_repos.return_value = [{"name": "agent"}, {"name": f"session-{s1.id}"}]
    mock_ws.get_agent_org_name.return_value = f"agent-{agent.id.hex}"
    mock_ws.get_session_repo_name.return_value = f"session-{s1.id}"

    from unittest.mock import patch

    with patch("seamus.persistence.workspace.get_workspace_manager", return_value=mock_ws):
        worker = GitOutboxWorker(sql_repo, default_outbox_executor)
        assert await worker.drain_once() == 2

    assert mock_ws.client.delete_repo.call_count >= 2
    mock_ws.client.delete_org.assert_called_once_with(f"agent-{agent.id.hex}")


async def test_async_update_and_kill_enqueue_outbox_jobs(
    sql_repo: SqlPersistenceRepository,
) -> None:
    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.harness.store import HarnessStore
    from seamus.persistence.db.engine import reset_db_manager

    reset_db_manager(sql_repo.db)
    store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    agent = store.create_agent(cfg, name="upd-agent")
    sess = store.create_session(str(agent.id), name="upd-sess")

    await store.update_agent_async(str(agent.id), cfg, name="upd-agent-2")
    await store.update_session_async(str(agent.id), str(sess.id), cfg, name="upd-sess-2")
    await store.kill_session_async(str(agent.id), str(sess.id))

    jobs = await sql_repo.fetch_due_outbox_jobs()
    op_types = [j["op_type"] for j in jobs]
    assert OutboxOpType.COMMIT_AGENT_CONFIG not in op_types
    assert OutboxOpType.COMMIT_SESSION_CONFIG not in op_types
    assert OutboxOpType.CLOSE_SYNC_PR in op_types

    agents_rows, sessions_rows, _threads_rows = await sql_repo.load_all_active_entities()
    assert next(a for a in agents_rows if a["id"] == agent.id)["custom_name"] == "upd-agent-2"
    assert next(s for s in sessions_rows if s["id"] == sess.id)["custom_name"] == "upd-sess-2"


async def test_sql_first_startup_hydration_reconstructs_store(
    sql_repo: SqlPersistenceRepository,
) -> None:
    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.harness.store import HarnessStore
    from seamus.persistence.backfill import backfill_store_to_sql
    from seamus.persistence.db.engine import reset_db_manager

    reset_db_manager(sql_repo.db)
    src_store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    a = src_store.create_agent(cfg, name="sql-agent")
    s = src_store.create_session(str(a.id), name="sql-session")
    t = next(iter(s.threads.values()))
    t.append_event({"type": "USER_MESSAGE", "id": "u1", "content": "hi"})

    assert await backfill_store_to_sql(src_store, repo=sql_repo) is True

    hydrated_store = HarnessStore()
    assert await hydrated_store.hydrate_from_sql() is True
    assert hydrated_store._hydrated is True
    assert a.id in hydrated_store._agents
    restored_s = hydrated_store._agents[a.id].sessions[s.id]
    assert restored_s.name == "sql-session"
    assert len(restored_s.threads[t.id].events) == 1
    assert restored_s.threads[t.id].events[0]["id"] == "u1"


async def test_enqueue_session_branch_push_deduplicates_by_sha(
    sql_repo: SqlPersistenceRepository,
    tmp_path: Path,
) -> None:
    from seamus.persistence.outbox import enqueue_session_branch_push

    agent_id = uuid4()
    session_id = uuid4()
    sha = "abc123def456"

    await enqueue_session_branch_push(
        sql_repo,
        agent_id=agent_id,
        session_id=session_id,
        session_dir=tmp_path / "ws",
        commit_sha=sha,
    )
    # Second enqueue for the same SHA is idempotent.
    await enqueue_session_branch_push(
        sql_repo,
        agent_id=agent_id,
        session_id=session_id,
        session_dir=tmp_path / "ws",
        commit_sha=sha,
    )

    jobs = await sql_repo.fetch_due_outbox_jobs()
    assert len(jobs) == 1
    assert jobs[0]["op_type"] == OutboxOpType.PUSH_BRANCH
    assert jobs[0]["repo_key"] == f"session:{session_id}"
    assert jobs[0]["idempotency_key"] == f"push:{session_id}:{sha}"


async def test_flush_unpersisted_events_and_leading_gap_recovery(
    sql_repo: SqlPersistenceRepository,
    tmp_path: Path,
) -> None:
    from unittest.mock import MagicMock

    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.harness.runner import SessionAgentRunner
    from seamus.harness.store import HarnessStore
    from seamus.persistence.backfill import backfill_store_to_sql
    from seamus.persistence.db.engine import reset_db_manager

    reset_db_manager(sql_repo.db)
    src_store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    agent = src_store.create_agent(cfg, name="gap-agent")
    sess = src_store.create_session(str(agent.id), name="gap-session")
    thread = sess.get_open_thread()
    assert await backfill_store_to_sql(src_store, repo=sql_repo) is True

    # Simulate dispatch_user_input appending seq=0,1,2 and flushing via runner helper
    thread.append_event({"type": "TEXT_MESSAGE_START", "messageId": "u-0", "role": "user"})
    thread.append_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": "u-0", "delta": "Hello"})
    thread.append_event({"type": "TEXT_MESSAGE_END", "messageId": "u-0"})

    fake_agent = MagicMock()
    fake_agent.config = {}
    runner = SessionAgentRunner(sess, agent=fake_agent, agent_entity=agent)
    runner._sql_flushed_seq[thread.id] = 0
    await runner._flush_unpersisted_events_to_sql(thread)

    ev_rows = await sql_repo.get_thread_events(thread.id)
    assert [r["seq"] for r in ev_rows] == [0, 1, 2]

    # Now simulate a crashed thread whose SQL thread_events only has initial seq=0
    # while SQL checkpoints hold the full conversation turn.
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.base import empty_checkpoint

    from seamus.persistence.checkpointer import GitCheckpointSaver

    sess2 = src_store.create_session(str(agent.id), name="gap-session-2")
    thread2 = sess2.get_open_thread()
    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_session(
            conn,
            session_id=sess2.id,
            agent_id=agent.id,
            custom_name=sess2.custom_name,
            daemon_name=sess2.daemon_name,
            config_json=sess2.config.model_dump(mode="json"),
            status=sess2.status.value,
            active_plan_id=sess2.active_plan_id,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=False,
            created_at=sess2.created_at,
            touched_at=sess2.last_touched_at,
        )
        await sql_repo.upsert_thread(
            conn,
            thread_id=thread2.id,
            session_id=sess2.id,
            custom_name=thread2.custom_name,
            daemon_name=thread2.daemon_name,
            mode=thread2.mode,
            phase=thread2.phase,
            status=thread2.status.value,
            is_open=thread2.is_open,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=thread2.created_at,
            touched_at=thread2.last_touched_at,
        )
        await sql_repo.append_thread_event(
            conn,
            thread_id=thread2.id,
            seq=0,
            event_type="TEXT_MESSAGE_START",
            payload_json={"type": "TEXT_MESSAGE_START", "message_id": "u-sql", "role": "user"},
        )

    saver2 = GitCheckpointSaver(agent_id=agent.id, session_id=sess2.id, session=sess2)
    cp2 = empty_checkpoint()
    cp2["id"] = "cp-recover-1"
    cp2["channel_values"] = {
        "messages": [
            HumanMessage(content="Recovered prompt", id="u-sql"),
            AIMessage(content="Recovered reply", id="a-sql"),
        ]
    }
    cp2["channel_versions"] = {"messages": "1"}
    await saver2.aput(
        {"configurable": {"thread_id": thread2.id.hex, "checkpoint_ns": ""}},
        cp2,
        {"source": "loop", "step": 1, "parents": {}},
        {"messages": "1"},
    )

    hydrated = HarnessStore()
    assert await hydrated.hydrate_from_sql() is True

    restored_t2 = hydrated._agents[agent.id].sessions[sess2.id].threads[thread2.id]
    assert len(restored_t2.events) > 1
    repaired_rows = await sql_repo.get_thread_events(thread2.id)
    assert len(repaired_rows) == len(restored_t2.events)
    assert [r["seq"] for r in repaired_rows] == list(range(len(repaired_rows)))


async def test_pre_0087_additive_sql_migration_and_multi_attempt_roundtrip(
    tmp_path: Path,
) -> None:
    """Upgrading a pre-0087 SQLite schema adds columns/attempts table losslessly."""
    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.domain.entities import (
        Attempt,
        AttemptProvenance,
        AttemptStatus,
        AttemptTrigger,
        Thread,
        deterministic_legacy_attempt_id,
    )
    from seamus.harness.store import HarnessStore
    from seamus.persistence.backfill import BACKFILL_SCHEMA_VERSION, backfill_store_to_sql
    from seamus.persistence.db.engine import reset_db_manager

    legacy_db_url = f"sqlite+aiosqlite:///{tmp_path}/legacy.db"
    legacy_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))

    a_id = uuid4()
    s_id = uuid4()
    t_id = uuid4()
    now_iso = datetime.now(UTC).isoformat()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="legacy-model",
    )

    # Create pre-0087 tables (no attempts table, no head_attempt_id, no attempt_id)
    async with legacy_db.engine.begin() as conn:
        await conn.exec_driver_sql(
            """
            CREATE TABLE agents (
                id CHAR(32) PRIMARY KEY,
                custom_name TEXT,
                generated_name TEXT NOT NULL,
                config_json JSON NOT NULL,
                archived BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        await conn.exec_driver_sql(
            """
            CREATE TABLE sessions (
                id CHAR(32) PRIMARY KEY,
                agent_id CHAR(32) NOT NULL,
                custom_name TEXT,
                daemon_name TEXT,
                config_json JSON NOT NULL,
                status TEXT NOT NULL,
                active_plan_id TEXT,
                provenance_json JSON,
                lineage_json JSON NOT NULL,
                total_exchange_count INTEGER NOT NULL DEFAULT 0,
                archived BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                touched_at DATETIME NOT NULL
            )
            """
        )
        await conn.exec_driver_sql(
            """
            CREATE TABLE threads (
                id CHAR(32) PRIMARY KEY,
                session_id CHAR(32) NOT NULL,
                custom_name TEXT,
                daemon_name TEXT,
                mode TEXT NOT NULL,
                phase TEXT,
                status TEXT NOT NULL,
                is_open BOOLEAN NOT NULL DEFAULT 1,
                exchange_count INTEGER NOT NULL DEFAULT 0,
                active_skills_json JSON NOT NULL,
                todos_json JSON NOT NULL,
                created_at DATETIME NOT NULL,
                touched_at DATETIME NOT NULL
            )
            """
        )
        import json

        await conn.exec_driver_sql(
            "INSERT INTO agents "
            "(id, custom_name, generated_name, config_json, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 0, ?, ?)",
            (a_id.hex, "legacy-agent", "calm-fox", json.dumps(cfg.model_dump()), now_iso, now_iso),
        )
        await conn.exec_driver_sql(
            "INSERT INTO sessions "
            "(id, agent_id, custom_name, daemon_name, config_json, status, active_plan_id, "
            "provenance_json, lineage_json, total_exchange_count, archived, "
            "created_at, touched_at) "
            "VALUES (?, ?, ?, NULL, ?, 'ACTIVE', NULL, NULL, '[]', 2, 0, ?, ?)",
            (s_id.hex, a_id.hex, "legacy-session", json.dumps(cfg.model_dump()), now_iso, now_iso),
        )
        await conn.exec_driver_sql(
            "INSERT INTO threads "
            "(id, session_id, custom_name, daemon_name, mode, phase, status, is_open, "
            "exchange_count, active_skills_json, todos_json, created_at, touched_at) "
            "VALUES (?, ?, 't1', NULL, 'chat', NULL, 'AWAITING_USER', 1, 2, '[]', '[]', ?, ?)",
            (t_id.hex, s_id.hex, now_iso, now_iso),
        )
    await legacy_db.close()

    # Re-open with current DatabaseManager: init_schema must apply additive migrations cleanly
    upgraded_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await upgraded_db.init_schema()
    reset_db_manager(upgraded_db)
    try:
        sql_repo = SqlPersistenceRepository(upgraded_db)
        store = HarnessStore()
        assert await store.hydrate_from_sql() is True

        restored_session = store._agents[a_id].sessions[s_id]
        expected_att_id = deterministic_legacy_attempt_id(s_id)
        assert restored_session.head_attempt_id == expected_att_id
        assert expected_att_id in restored_session.attempts
        assert t_id in restored_session.threads

        # Backfill persists the synthesized attempt and marks schema_version=2
        assert await backfill_store_to_sql(store, repo=sql_repo, force=True) is True
        bf_status = await sql_repo.get_system_value("sql_backfill_status")
        assert bf_status is not None
        assert bf_status["schema_version"] == BACKFILL_SCHEMA_VERSION

        # Add a second Attempt and verify full SQL round-trip
        a1 = restored_session.head_attempt
        a1.status = AttemptStatus.FAILED
        restored_session.threads[t_id].is_open = False
        t2 = Thread(name="retry-thread", mode="chat", phase=None, is_open=True)
        a2 = Attempt(
            session_id=s_id,
            index=2,
            parent_attempt_id=a1.id,
            status=AttemptStatus.ACTIVE,
            trigger=AttemptTrigger.RETRY,
            trigger_reason="transient timeout",
            config=cfg.model_copy(update={"model_name": "upgraded-model"}),
            provenance=AttemptProvenance(
                parent_attempt_id=a1.id,
                parent_thread_id=t_id,
                parent_target_id="u-1",
                parent_slice_index=3,
                position="after",
                item_type="user_message",
                commit_sha="abc12345",
            ),
            threads={t2.id: t2},
        )
        restored_session.attempts[a2.id] = a2
        restored_session.head_attempt_id = a2.id
        assert await backfill_store_to_sql(store, repo=sql_repo, force=True) is True

        rehydrated = HarnessStore()
        assert await rehydrated.hydrate_from_sql() is True
        s2 = rehydrated._agents[a_id].sessions[s_id]
        assert s2.head_attempt_id == a2.id
        assert len(s2.attempts) == 2
        assert s2.attempts[a1.id].status == AttemptStatus.FAILED
        assert s2.attempts[a2.id].config.model_name == "upgraded-model"
        att2_prov = s2.attempts[a2.id].provenance
        assert att2_prov is not None
        assert att2_prov.parent_slice_index == 3
        assert t_id in s2.attempts[a1.id].threads
        assert t2.id in s2.threads
        assert t_id not in s2.threads

        # User metadata columns and the thread_comments table are added additively.
        from sqlalchemy import inspect as sa_inspect

        async with upgraded_db.engine.connect() as conn:
            columns = await conn.run_sync(
                lambda sync_conn: {
                    table: {col["name"] for col in sa_inspect(sync_conn).get_columns(table)}
                    for table in ("agents", "sessions", "threads")
                }
            )
            table_names = await conn.run_sync(
                lambda sync_conn: set(sa_inspect(sync_conn).get_table_names())
            )
        assert "metadata_json" in columns["agents"]
        assert "metadata_json" in columns["sessions"]
        assert "metadata_json" in columns["threads"]
        assert "thread_comments" in table_names
    finally:
        await upgraded_db.close()


async def test_metadata_and_comments_sql_roundtrip(
    sql_repo: SqlPersistenceRepository,
) -> None:
    """User metadata and thread comments survive a backfill -> hydrate round trip."""
    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.domain.entities import ThreadComment
    from seamus.harness.store import HarnessStore
    from seamus.persistence.backfill import backfill_store_to_sql
    from seamus.persistence.db.engine import reset_db_manager

    reset_db_manager(sql_repo.db)
    store = HarnessStore()
    cfg = AgentConfig(
        inference=InferenceConfig(provider=InferenceProvider.STEERABLE, base_url="http://steerable"),
        model_name="test-model",
    )
    agent = store.create_agent(cfg, name="meta-agent")
    session = store.create_session(str(agent.id), name="meta-session")
    thread = session.get_open_thread()
    thread.append_event({"type": "USER_MESSAGE", "id": "u1", "content": "hi"})

    agent.metadata.notes = "agent note"
    agent.metadata.labels = ["infra"]
    agent.metadata.properties = {"priority": 3, "pinned": True, "owner": None}
    session.metadata.labels = ["needs-review"]
    thread.metadata.notes = "thread note"
    comment = ThreadComment(thread_id=thread.id, text="anchored", anchor_seq=1)
    thread.comments.append(comment)

    assert await backfill_store_to_sql(store, repo=sql_repo) is True

    hydrated = HarnessStore()
    assert await hydrated.hydrate_from_sql() is True
    restored_agent = hydrated._agents[agent.id]
    restored_session = restored_agent.sessions[session.id]
    restored_thread = restored_session.threads[thread.id]

    assert restored_agent.metadata.notes == "agent note"
    assert restored_agent.metadata.labels == ["infra"]
    assert restored_agent.metadata.properties == {"priority": 3, "pinned": True, "owner": None}
    assert restored_session.metadata.labels == ["needs-review"]
    assert restored_thread.metadata.notes == "thread note"

    # Comments hydrate lazily on first access, never on the cold hydration path.
    assert restored_thread.comments_loaded is False
    await hydrated.ensure_thread_events_loaded(restored_session, restored_thread.id)
    assert restored_thread.comments_loaded is True
    assert [c.text for c in restored_thread.comments] == ["anchored"]
    assert restored_thread.comments[0].anchor_seq == 1

    # Purging a session removes its comments.
    async with sql_repo.db.transaction() as conn:
        await sql_repo.purge_thread_comments_for_session(conn, [thread.id])
    rows = await sql_repo.list_thread_comments(thread.id)
    assert rows == []


async def test_session_position_additive_migration_backfills_once(tmp_path: Path) -> None:
    """A legacy schema gains ``position`` seeded from creation order exactly once."""
    import json

    from seamus.persistence.db.tables import sessions_table

    legacy_db_url = f"sqlite+aiosqlite:///{tmp_path}/position.db"
    cfg = {"model_name": "legacy-model"}
    a_id = uuid4()
    s_ids = [uuid4() for _ in range(3)]
    created = [datetime(2024, 1, day, tzinfo=UTC) for day in (1, 2, 3)]

    legacy_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    async with legacy_db.engine.begin() as conn:
        await conn.exec_driver_sql(
            """
            CREATE TABLE sessions (
                id CHAR(32) PRIMARY KEY,
                agent_id CHAR(32) NOT NULL,
                custom_name TEXT,
                daemon_name TEXT,
                config_json JSON NOT NULL,
                status TEXT NOT NULL,
                active_plan_id TEXT,
                provenance_json JSON,
                lineage_json JSON NOT NULL,
                total_exchange_count INTEGER NOT NULL DEFAULT 0,
                archived BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                touched_at DATETIME NOT NULL
            )
            """
        )
        # Insert in reverse creation order so the backfill cannot accidentally rely on rowid.
        for s_id, created_at in reversed(list(zip(s_ids, created, strict=True))):
            await conn.exec_driver_sql(
                "INSERT INTO sessions (id, agent_id, custom_name, daemon_name, config_json, "
                "status, active_plan_id, provenance_json, lineage_json, total_exchange_count, "
                "archived, created_at, touched_at) "
                "VALUES (?, ?, ?, NULL, ?, 'ACTIVE', NULL, NULL, '[]', 0, 0, ?, ?)",
                (
                    s_id.hex,
                    a_id.hex,
                    f"legacy-{s_id.hex[:4]}",
                    json.dumps(cfg),
                    created_at.isoformat(),
                    created_at.isoformat(),
                ),
            )
    await legacy_db.close()

    upgraded_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await upgraded_db.init_schema()

    async def _positions(db: DatabaseManager) -> dict[str, int]:
        async with db.connection() as conn:
            res = await conn.execute(sessions_table.select())
            return {str(row.id): int(row.position) for row in res.all()}

    first = await _positions(upgraded_db)
    assert [first[str(sid)] for sid in s_ids] == [0, 1, 2]

    # Manual ordering written afterwards must survive future boots untouched.
    async with upgraded_db.transaction() as conn:
        await conn.exec_driver_sql("UPDATE sessions SET position = 7 WHERE id = ?", (s_ids[0].hex,))
    await upgraded_db.close()

    reopened_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await reopened_db.init_schema()
    final = await _positions(reopened_db)
    await reopened_db.close()

    assert final[str(s_ids[0])] == 7
    assert final[str(s_ids[1])] == 1
    assert final[str(s_ids[2])] == 2


async def test_agent_position_migration_and_atomic_reorder(tmp_path: Path) -> None:
    """Agent positions backfill once and batch assignments persist as one transaction."""
    import json

    database_url = f"sqlite+aiosqlite:///{tmp_path}/agent-position.db"
    legacy_db = DatabaseManager(DatabaseSettings(database_url=database_url))
    now = datetime.now(UTC)
    agent_ids = [uuid4() for _ in range(3)]
    async with legacy_db.engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE agents (id CHAR(32) PRIMARY KEY, custom_name TEXT, "
            "generated_name TEXT NOT NULL, config_json JSON NOT NULL, "
            "credentials_snapshot_json JSON, archived BOOLEAN NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        for index, agent_id in reversed(list(enumerate(agent_ids))):
            await conn.exec_driver_sql(
                "INSERT INTO agents (id, generated_name, config_json, archived, created_at, "
                "updated_at) VALUES (?, ?, ?, 0, ?, ?)",
                (
                    agent_id.hex,
                    f"agent-{index}",
                    json.dumps({}),
                    datetime(2024, 1, index + 1, tzinfo=UTC).isoformat(),
                    now.isoformat(),
                ),
            )
    await legacy_db.close()

    db = DatabaseManager(DatabaseSettings(database_url=database_url))
    await db.init_schema()
    repo = SqlPersistenceRepository(db)
    async with db.connection() as conn:
        rows = await conn.execute(agents_table.select().order_by(agents_table.c.position))
        assert [row.id for row in rows] == agent_ids

    assignments = [(agent_ids[2], 0), (agent_ids[0], 1), (agent_ids[1], 2)]
    async with db.transaction() as conn:
        await repo.update_agent_positions(conn, assignments)
    active, _, _ = await repo.load_all_active_entities()
    assert [row["id"] for row in active] == [agent_ids[2], agent_ids[0], agent_ids[1]]

    async with db.transaction() as conn:
        await repo.upsert_agent(
            conn,
            agent_id=agent_ids[2],
            custom_name=None,
            generated_name="agent-2",
            config_json={},
            archived=False,
            created_at=now,
            updated_at=now,
        )
    active, _, _ = await repo.load_all_active_entities()
    assert [row["id"] for row in active] == [agent_ids[2], agent_ids[0], agent_ids[1]]
    await db.close()


async def test_agent_position_migration_backfills_once(tmp_path: Path) -> None:
    """A legacy agents table gains creation-order positions without later overwrites."""
    import json

    legacy_db_url = f"sqlite+aiosqlite:///{tmp_path}/agent-position.db"
    ids = [uuid4() for _ in range(3)]
    legacy_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    async with legacy_db.engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE agents (id CHAR(32) PRIMARY KEY, custom_name TEXT, "
            "generated_name TEXT NOT NULL, config_json JSON NOT NULL, archived BOOLEAN NOT NULL "
            "DEFAULT 0, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        for index, agent_id in reversed(list(enumerate(ids))):
            created = datetime(2024, 1, index + 1, tzinfo=UTC).isoformat()
            await conn.exec_driver_sql(
                "INSERT INTO agents (id, custom_name, generated_name, config_json, archived, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
                (agent_id.hex, None, f"agent-{index}", json.dumps({}), created, created),
            )
    await legacy_db.close()

    upgraded = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await upgraded.init_schema()
    async with upgraded.connection() as conn:
        first = (
            await conn.exec_driver_sql("SELECT id, position FROM agents ORDER BY position")
        ).all()
    assert [row.id for row in first] == [agent_id.hex for agent_id in ids]
    async with upgraded.transaction() as conn:
        await conn.exec_driver_sql("UPDATE agents SET position = 9 WHERE id = ?", (ids[0].hex,))
    await upgraded.close()

    reopened = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await reopened.init_schema()
    async with reopened.connection() as conn:
        final = (await conn.exec_driver_sql("SELECT id, position FROM agents")).all()
    await reopened.close()
    assert {row.id: row.position for row in final}[ids[0].hex] == 9


async def test_agent_positions_upsert_preservation_and_atomic_reorder(
    sql_repo: SqlPersistenceRepository,
) -> None:
    """Agent position updates persist as one transaction and routine upserts preserve order."""
    ids = [uuid4() for _ in range(3)]
    now = datetime.now(UTC)
    for position, agent_id in enumerate(ids):
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=agent_id,
                custom_name=None,
                generated_name=f"agent-{position}",
                config_json={},
                archived=False,
                created_at=now,
                updated_at=now,
                position=position,
            )

    async with sql_repo.db.transaction() as conn:
        await sql_repo.update_agent_positions(conn, [(ids[2], 0), (ids[0], 1), (ids[1], 2)])
    async with sql_repo.db.connection() as conn:
        rows = (await conn.execute(agents_table.select().order_by(agents_table.c.position))).all()
    assert [row.id for row in rows] == ids[2:] + ids[:2]

    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=ids[0],
            custom_name=None,
            generated_name="agent-updated",
            config_json={},
            archived=False,
            created_at=now,
            updated_at=now,
        )
    async with sql_repo.db.connection() as conn:
        positions = {
            row.id: row.position for row in (await conn.execute(agents_table.select())).all()
        }
    assert positions[ids[0]] == 1


async def test_upsert_session_position_round_trip_and_default_guard(
    sql_repo: SqlPersistenceRepository,
) -> None:
    """``position`` round-trips, orders loads, and is never reset by a caller that omits it."""
    agent_id = uuid4()
    session_a = uuid4()
    session_b = uuid4()
    now = datetime.now(UTC)

    async def _upsert(session_id: UUID, created_at: datetime, position: int | None) -> None:
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=session_id,
                agent_id=agent_id,
                custom_name=None,
                daemon_name=None,
                config_json={"model_name": "gpt-4o"},
                status="ACTIVE",
                active_plan_id=None,
                provenance_json=None,
                lineage_json=[],
                total_exchange_count=0,
                archived=False,
                created_at=created_at,
                touched_at=created_at,
                position=position,
            )

    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=agent_id,
            custom_name=None,
            generated_name="position-agent",
            config_json={"model_name": "gpt-4o"},
            archived=False,
            created_at=now,
            updated_at=now,
        )

    # session_b is created later but ordered first.
    await _upsert(session_a, now, 1)
    await _upsert(session_b, now, 0)

    _agents, sessions_rows, _threads = await sql_repo.load_all_active_entities()
    assert [r["id"] for r in sessions_rows] == [session_b, session_a]

    # Upserting again without ``position`` must not reset ordering to the column default.
    await _upsert(session_a, now, None)
    _agents, sessions_rows, _threads = await sql_repo.load_all_active_entities()
    assert [r["id"] for r in sessions_rows] == [session_b, session_a]
    assert {r["id"]: r["position"] for r in sessions_rows}[session_a] == 1


async def test_pinned_additive_migration_and_round_trip(tmp_path: Path) -> None:
    """A legacy schema gains ``pinned`` (default FALSE) and the flag round-trips."""
    import json

    from seamus.persistence.db.tables import sessions_table

    legacy_db_url = f"sqlite+aiosqlite:///{tmp_path}/pinned.db"
    cfg = {"model_name": "legacy-model"}
    a_id = uuid4()
    s_id = uuid4()
    now = datetime(2024, 1, 1, tzinfo=UTC)

    legacy_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    async with legacy_db.engine.begin() as conn:
        await conn.exec_driver_sql(
            """
            CREATE TABLE sessions (
                id CHAR(32) PRIMARY KEY,
                agent_id CHAR(32) NOT NULL,
                custom_name TEXT,
                daemon_name TEXT,
                config_json JSON NOT NULL,
                status TEXT NOT NULL,
                paused BOOLEAN NOT NULL DEFAULT 0,
                active_plan_id TEXT,
                provenance_json JSON,
                lineage_json JSON NOT NULL,
                total_exchange_count INTEGER NOT NULL DEFAULT 0,
                archived BOOLEAN NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL,
                touched_at DATETIME NOT NULL
            )
            """
        )
        await conn.exec_driver_sql(
            "INSERT INTO sessions (id, agent_id, custom_name, daemon_name, config_json, "
            "status, paused, active_plan_id, provenance_json, lineage_json, total_exchange_count, "
            "archived, created_at, touched_at) "
            "VALUES (?, ?, NULL, NULL, ?, 'ACTIVE', 0, NULL, NULL, '[]', 0, 0, ?, ?)",
            (s_id.hex, a_id.hex, json.dumps(cfg), now.isoformat(), now.isoformat()),
        )
    await legacy_db.close()

    upgraded_db = DatabaseManager(DatabaseSettings(database_url=legacy_db_url))
    await upgraded_db.init_schema()
    repo = SqlPersistenceRepository(upgraded_db)

    async with upgraded_db.connection() as conn:
        first = (await conn.execute(sessions_table.select())).first()
    assert first is not None
    assert dict(first._mapping)["pinned"] is False

    # Dedicated flag update persists, then an upsert repeating the value keeps it.
    async with upgraded_db.transaction() as conn:
        await repo.update_session_pinned(conn, session_id=s_id, pinned=True, touched_at=now)
    async with upgraded_db.transaction() as conn:
        await repo.upsert_session(
            conn,
            session_id=s_id,
            agent_id=a_id,
            custom_name=None,
            daemon_name=None,
            config_json=cfg,
            status="ACTIVE",
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=False,
            created_at=now,
            touched_at=now,
            paused=False,
            pinned=True,
        )
    async with upgraded_db.connection() as conn:
        res = await conn.execute(sessions_table.select().where(sessions_table.c.id == s_id))
        pinned_row = res.first()
    assert pinned_row is not None
    assert dict(pinned_row._mapping)["pinned"] is True

    # A conflicting upsert omitting the flag must not silently reset it via the column
    # default: the value comes from the caller's pinned argument, so pass it explicitly.
    async with upgraded_db.transaction() as conn:
        await repo.update_session_pinned(conn, session_id=s_id, pinned=False, touched_at=now)
    _agents, sessions_rows, _threads = await repo.load_all_active_entities()
    assert {r["id"]: r["pinned"] for r in sessions_rows}[s_id] is False

    await upgraded_db.close()
