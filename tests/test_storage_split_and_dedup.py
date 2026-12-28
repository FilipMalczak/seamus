"""Tests for Storage Architecture Split (Git vs. SQL), Event Dedup, Zero-Copy Slicing, and GC."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from ag_ui.core.events import (
    RawEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import func, select

from seamus.config.models import (
    AgentConfig,
    InferenceConfig,
    InferenceFormat,
)
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Attempt,
    AttemptTrigger,
    Session,
    Thread,
)
from seamus.domain.tool_events import TOOL_OUTPUT_CHUNK_EVENT
from seamus.harness.messages import build_attempt_chat_messages
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.backfill import (
    BACKFILL_SCHEMA_VERSION,
    BACKFILL_STATE_KEY,
    run_schema_v3_compaction_migration,
)
from seamus.persistence.config import DatabaseSettings, PersistenceSettings
from seamus.persistence.db.engine import DatabaseManager, reset_db_manager
from seamus.persistence.db.repository import SqlPersistenceRepository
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
    sessions_table,
    thread_events_table,
    thread_external_checkpoints_table,
    threads_table,
)
from seamus.persistence.events import (
    compact_event_list,
    is_persisted_event,
    serialize_event_for_storage,
)
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver
from seamus.persistence.workspace import GitWorkspaceManager, reset_workspace_manager


def _make_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="http://localhost:8000/v1",
        ),
        model_name="test-model",
    )


async def _init_sqlite_db(tmp_path: Path) -> tuple[DatabaseManager, SqlPersistenceRepository]:
    db_file = tmp_path / "storage_split.db"
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{db_file}"))
    reset_db_manager(db)
    await db.init_schema()
    return db, SqlPersistenceRepository(db=db)


async def _seed_session_in_sql(
    repo: SqlPersistenceRepository,
    *,
    agent_id: Any = None,
    session_id: Any = None,
    thread_id: Any = None,
    base_commit_sha: str | None = None,
) -> tuple[Agent, Session, Attempt, Thread]:
    cfg = _make_config()
    agent = Agent(id=agent_id or uuid4(), name=f"agent-{uuid4().hex[:6]}", config=cfg)
    session = Session(id=session_id or uuid4(), agent_id=agent.id, config=cfg)
    att = session.head_attempt
    th = Thread(
        id=thread_id or uuid4(),
        is_open=True,
        status=AgentStatus.AWAITING_USER,
        base_commit_sha=base_commit_sha,
    )
    att.threads = {th.id: th}
    agent.sessions[session.id] = session

    async with repo.db.transaction() as conn:
        await repo.upsert_agent(
            conn,
            agent_id=agent.id,
            custom_name=agent.custom_name,
            generated_name=agent.generated_name or "gen",
            config_json=cfg.model_dump(mode="json"),
            archived=False,
            created_at=agent.created_at,
            updated_at=agent.last_touched_at,
        )
        await repo.upsert_session(
            conn,
            session_id=session.id,
            agent_id=agent.id,
            custom_name=session.custom_name,
            daemon_name=session.daemon_name,
            head_attempt_id=att.id,
            config_json=cfg.model_dump(mode="json"),
            status=session.status.value,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=False,
            created_at=session.created_at,
            touched_at=session.last_touched_at,
        )
        await repo.upsert_attempt(
            conn,
            attempt_id=att.id,
            session_id=session.id,
            index=att.index,
            parent_attempt_id=None,
            status=att.status.value,
            trigger=att.trigger.value,
            trigger_reason=None,
            failure_reason=None,
            config_json=cfg.model_dump(mode="json"),
            active_plan_id=None,
            secret_versions_json={},
            provenance_json=None,
            tip_commit=None,
            created_at=att.created_at,
            touched_at=att.last_touched_at,
        )
        await repo.upsert_thread(
            conn,
            thread_id=th.id,
            session_id=session.id,
            attempt_id=att.id,
            custom_name=th.custom_name,
            daemon_name=th.daemon_name,
            mode=th.mode,
            phase=th.phase,
            status=th.status.value,
            is_open=th.is_open,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            base_commit_sha=base_commit_sha,
            created_at=th.created_at,
            touched_at=th.last_touched_at,
        )
    return agent, session, att, th


def test_event_filtering_and_delta_coalescing() -> None:
    """Non-persisted transport events are dropped and streaming deltas coalesce cleanly."""
    from seamus.domain.tool_events import EARLY_TOOL_RESULT_EVENT

    assert not is_persisted_event(RawEvent(event={"kind": "on_chat_model_stream"}))
    assert not is_persisted_event(
        {"type": "CUSTOM", "name": EARLY_TOOL_RESULT_EVENT, "value": {"result": "ok"}}
    )
    assert not is_persisted_event(
        {"type": "CUSTOM", "name": TOOL_OUTPUT_CHUNK_EVENT, "value": {"text": "chunk"}}
    )
    assert is_persisted_event({"type": "CUSTOM", "name": "other-custom", "value": {}})
    assert not is_persisted_event(StateSnapshotEvent(snapshot={"foo": "bar"}))
    assert not is_persisted_event({"type": "MESSAGES_SNAPSHOT", "messages": []})
    assert is_persisted_event(TextMessageContentEvent(message_id="m1", delta="hi"))

    th = Thread()
    events_in = [
        RunStartedEvent(thread_id=th.id.hex, run_id="r1"),
        ReasoningMessageStartEvent(message_id="rs1"),
        ReasoningMessageContentEvent(message_id="rs1", delta="Let me "),
        ReasoningMessageContentEvent(message_id="rs1", delta="think..."),
        ReasoningMessageEndEvent(message_id="rs1"),
        ToolCallStartEvent(tool_call_id="tc1", tool_call_name="write_file"),
        ToolCallArgsEvent(tool_call_id="tc1", delta='{"path":'),
        ToolCallArgsEvent(tool_call_id="tc1", delta='"a.txt"}'),
        ToolCallEndEvent(tool_call_id="tc1"),
        TextMessageStartEvent(message_id="m1", role="assistant"),
        TextMessageContentEvent(message_id="m1", delta="Hello "),
        TextMessageContentEvent(message_id="m1", delta="world"),
        TextMessageContentEvent(message_id="m1", delta="!"),
        TextMessageEndEvent(message_id="m1"),
        RunFinishedEvent(thread_id=th.id.hex, run_id="r1"),
    ]
    for ev in events_in:
        th.append_event(ev, coalesce=True)

    # 3 reasoning chunks -> 1, 2 tool args -> 1, 3 text chunks -> 1 (15 -> 11)
    assert len(th.events) == 11
    assert th.events[2].delta == "Let me think..."
    assert th.events[5].delta == '{"path":"a.txt"}'
    assert th.events[8].delta == "Hello world!"


@pytest.mark.asyncio
async def test_arbitrary_point_sql_time_travel_and_external_repo_anchors(tmp_path: Path) -> None:
    """Every slice point resolves exact git_commit_sha, checkpoint_id, and external repo state."""
    db, repo = await _init_sqlite_db(tmp_path)
    try:
        _agent, _session, _att, th = await _seed_session_in_sql(repo, base_commit_sha="sha_base_0")
        rows = [
            (0, "RUN_STARTED", {"type": "RUN_STARTED"}, "sha_base_0", "cp_0"),
            (
                1,
                "TEXT_MESSAGE_START",
                {"type": "TEXT_MESSAGE_START", "message_id": "m1"},
                "sha_base_0",
                "cp_0",
            ),
            (
                2,
                "TEXT_MESSAGE_CONTENT",
                {"type": "TEXT_MESSAGE_CONTENT", "message_id": "m1", "delta": "step 1"},
                "sha_step_1",
                "cp_1",
            ),
            (
                3,
                "TOOL_CALL_RESULT",
                {"type": "TOOL_CALL_RESULT", "tool_call_id": "t1", "content": "ok"},
                "sha_tool_1",
                "cp_1",
            ),
            (
                4,
                "TEXT_MESSAGE_CONTENT",
                {"type": "TEXT_MESSAGE_CONTENT", "message_id": "m2", "delta": "step 2"},
                "sha_step_2",
                "cp_2",
            ),
        ]
        async with repo.db.transaction() as conn:
            await repo.append_thread_events_batch(
                conn, thread_id=th.id, rows=rows, total_event_count=len(rows)
            )
            await repo.upsert_external_checkpoint(
                conn,
                thread_id=th.id,
                checkpoint_id="cp_1",
                manifest_json={
                    "checkpoint_id": "cp_1",
                    "repositories": {"r1": {"commit_sha": "ext_1"}},
                },
            )
            await repo.upsert_external_checkpoint(
                conn,
                thread_id=th.id,
                checkpoint_id="cp_2",
                manifest_json={
                    "checkpoint_id": "cp_2",
                    "repositories": {"r1": {"commit_sha": "ext_2"}},
                },
            )

        assert await repo.resolve_git_commit_sha_at_slice(th.id, 0) == "sha_base_0"
        assert await repo.resolve_git_commit_sha_at_slice(th.id, 2) == "sha_base_0"
        assert await repo.resolve_git_commit_sha_at_slice(th.id, 4) == "sha_tool_1"
        assert await repo.resolve_checkpoint_id_at_slice(th.id, 4) == "cp_1"
        assert await repo.resolve_git_commit_sha_at_slice(th.id, 5) == "sha_step_2"
        assert await repo.resolve_checkpoint_id_at_slice(th.id, 5) == "cp_2"

        # Historical external repo manifest remains addressable by cp_1 even after cp_2 exists
        ext_cp_1 = await repo.get_external_checkpoint(th.id, "cp_1")
        assert ext_cp_1 is not None
        assert ext_cp_1["repositories"]["r1"]["commit_sha"] == "ext_1"
    finally:
        await db.close()
        reset_db_manager()


@pytest.mark.asyncio
async def test_zero_copy_attempt_chaining_and_path_compression(tmp_path: Path) -> None:
    """Chained Attempt forks share prefix rows zero-copy and support depth-1 path compression."""
    db, repo = await _init_sqlite_db(tmp_path)
    try:
        agent, session, att1, th1 = await _seed_session_in_sql(repo, base_commit_sha="sha_init")
        th1_events = [
            TextMessageStartEvent(message_id="u1", role="user"),
            TextMessageContentEvent(message_id="u1", delta="hi"),
            TextMessageEndEvent(message_id="u1"),
            TextMessageStartEvent(message_id="a1", role="assistant"),
            TextMessageContentEvent(message_id="a1", delta="hello"),
            TextMessageEndEvent(message_id="a1"),
        ]
        th1.events = list(th1_events)
        th1.persisted_event_count = len(th1_events)
        async with repo.db.transaction() as conn:
            batch = [
                (idx, *serialize_event_for_storage(ev), "sha_init", "cp_root")
                for idx, ev in enumerate(th1_events)
            ]
            await repo.append_thread_events_batch(
                conn, thread_id=th1.id, rows=batch, total_event_count=len(th1_events)
            )

        # Attempt 2 forks after u1 (slice=3), stores ONLY ATTEMPT_TRANSITION + new assistant reply
        th2 = Thread(
            is_open=True,
            parent_thread_id=th1.id,
            parent_event_cutoff=3,
            base_commit_sha="sha_init",
            events=[
                {
                    "type": "ATTEMPT_TRANSITION",
                    "to_attempt_index": 2,
                    "from_attempt_index": 1,
                    "from_attempt_id": str(att1.id),
                    "to_attempt_id": "00000000-0000-0000-0000-000000000002",
                    "trigger": "retry",
                },
                TextMessageStartEvent(message_id="a2", role="assistant"),
                TextMessageContentEvent(message_id="a2", delta="alt"),
                TextMessageEndEvent(message_id="a2"),
            ],
        )
        att2 = Attempt(
            session_id=session.id,
            index=2,
            parent_attempt_id=att1.id,
            trigger=AttemptTrigger.RETRY,
            config=agent.config,
            threads={th2.id: th2},
        )
        session.attempts[att2.id] = att2
        session.head_attempt_id = att2.id

        # Attempt 3 forks inside th2 AFTER th2's transition (resolved index = 3 + 4 = 7)
        th3 = Thread(
            is_open=True,
            parent_thread_id=th2.id,
            parent_event_cutoff=7,
            base_commit_sha="sha_att2",
            events=[
                {
                    "type": "ATTEMPT_TRANSITION",
                    "to_attempt_index": 3,
                    "from_attempt_index": 2,
                    "from_attempt_id": str(att2.id),
                    "to_attempt_id": "00000000-0000-0000-0000-000000000003",
                    "trigger": "retry",
                },
            ],
        )
        att3 = Attempt(
            session_id=session.id,
            index=3,
            parent_attempt_id=att2.id,
            trigger=AttemptTrigger.RETRY,
            config=agent.config,
            threads={th3.id: th3},
        )
        session.attempts[att3.id] = att3

        async with repo.db.transaction() as conn:
            await repo.upsert_attempt(
                conn,
                attempt_id=att2.id,
                session_id=session.id,
                index=2,
                parent_attempt_id=att1.id,
                status=att2.status.value,
                trigger="retry",
                trigger_reason=None,
                failure_reason=None,
                config_json=agent.config.model_dump(mode="json"),
                active_plan_id=None,
                secret_versions_json={},
                provenance_json=None,
                tip_commit=None,
                created_at=att2.created_at,
                touched_at=att2.last_touched_at,
            )
            await repo.upsert_thread(
                conn,
                thread_id=th2.id,
                session_id=session.id,
                attempt_id=att2.id,
                custom_name=None,
                daemon_name=None,
                mode=th2.mode,
                phase=th2.phase,
                status=th2.status.value,
                is_open=True,
                exchange_count=0,
                active_skills_json=[],
                todos_json=[],
                parent_thread_id=th2.parent_thread_id,
                parent_event_cutoff=th2.parent_event_cutoff,
                base_commit_sha=th2.base_commit_sha,
                created_at=th2.created_at,
                touched_at=th2.last_touched_at,
            )
            await repo.append_thread_events_batch(
                conn,
                thread_id=th2.id,
                rows=[
                    (i, *serialize_event_for_storage(ev), "sha_att2", "cp_att2")
                    for i, ev in enumerate(th2.events)
                ],
                total_event_count=len(th2.events),
            )

        resolved_2 = session.resolve_thread_events(th2.id)
        assert len(resolved_2) == 7  # 3 from th1 + 4 own
        assert len(th2.events) == 4  # zero-copy: did not store th1's 3 events inside th2!
        resolved_3 = session.resolve_thread_events(th3.id)
        assert len(resolved_3) == 8  # 3 (th1) + 4 (th2) + 1 (th3)

        sql_resolved_2 = await repo.get_thread_events_resolved(th2.id)
        assert len(sql_resolved_2) == 7

        # build_attempt_chat_messages resolves across zero-copy Attempts seamlessly
        chat_msgs = build_attempt_chat_messages(
            att2, attempts_by_id={str(a.id): a for a in session.attempts.values()}, session=session
        )
        texts = [m.text for m in chat_msgs if m.role in ("user", "assistant")]
        assert texts == ["hi", "alt"]
    finally:
        await db.close()
        reset_db_manager()


@pytest.mark.asyncio
async def test_content_addressed_blobs_and_full_sql_delete_gc(tmp_path: Path) -> None:
    """Blobs deduplicate by SHA-256 across forks; purge_session_sql cleans un-FK'd tables."""
    db, repo = await _init_sqlite_db(tmp_path)
    try:
        agent, s1, _a1, th1 = await _seed_session_in_sql(repo)
        _agent2, s2, _a2, th2 = await _seed_session_in_sql(repo, agent_id=agent.id)

        saver = AsyncSqlCheckpointSaver(db=db)
        shared_cp = empty_checkpoint()
        shared_cp["channel_values"] = {"messages": ["x" * 2048]}

        await saver.aput(
            {"configurable": {"thread_id": th1.id.hex, "checkpoint_ns": ""}},
            shared_cp,
            {"source": "loop", "step": 1, "parents": {}},
            {"messages": "001"},
        )
        # Copy th1 -> th2 (same identical blob payload)
        await saver.copy_and_rewind_thread_sql(
            th1.id.hex,
            th2.id.hex,
            keep_checkpoint_ids={shared_cp["id"]},
            head_checkpoint_id=shared_cp["id"],
        )

        async with db.connection() as conn:
            blob_data_count = (
                await conn.execute(select(func.count()).select_from(lg_blob_data_table))
            ).scalar_one()
            blob_ref_count = (
                await conn.execute(select(func.count()).select_from(lg_checkpoint_blobs_table))
            ).scalar_one()
            assert blob_data_count >= 1
            assert blob_ref_count == blob_data_count * 2

        # Purge ONLY session s1 -> shared blobs referenced by s2 MUST survive!
        async with db.transaction() as conn:
            await repo.purge_session_sql(conn, s1.id)

        async with db.connection() as conn:
            surviving_blobs = (
                await conn.execute(select(func.count()).select_from(lg_blob_data_table))
            ).scalar_one()
            assert surviving_blobs == blob_data_count

        # Archive agent -> purge agent -> ZERO orphan rows across all SQL tables!
        async with db.transaction() as conn:
            archived_sids = await repo.archive_agent_sql(conn, agent.id)
            assert s2.id in archived_sids
            await repo.purge_agent_sql(conn, agent.id)
        await repo.purge_outbox_for_repo(f"agent:{agent.id}")
        await repo.purge_outbox_for_repo(f"session:{s2.id}")

        async with db.connection() as conn:
            for tbl in (
                agents_table,
                sessions_table,
                attempts_table,
                threads_table,
                thread_events_table,
                thread_external_checkpoints_table,
                lg_checkpoints_table,
                lg_checkpoint_writes_table,
                lg_checkpoint_blobs_table,
                lg_blob_data_table,
                diff_cache_table,
                git_sync_state_table,
                git_outbox_table,
            ):
                cnt = (await conn.execute(select(func.count()).select_from(tbl))).scalar_one()
                assert cnt == 0, f"Orphan rows remaining in {tbl.name}: {cnt}"
    finally:
        await db.close()
        reset_db_manager()


def test_git_repo_data_only_and_sync_pr_empty_branch(tmp_path: Path) -> None:
    """Git repos contain ONLY data/ and artifacts/, never agent/config or agent/state."""
    cfg = _make_config()
    agent = Agent(name="clean-agent", config=cfg)
    session = agent.create_session(name="clean-session")

    ws_root = tmp_path / "workspaces"
    ws_mgr = GitWorkspaceManager(settings=PersistenceSettings(enabled=True, workspace_dir=ws_root))
    reset_workspace_manager(ws_mgr)

    try:
        agent_dir = ws_mgr.get_agent_workspace_path(agent.id)
        agent_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "init", "-b", "main"], cwd=agent_dir, check=True, capture_output=True
        )
        ws_mgr._configure_git_identity(agent_dir)
        (agent_dir / "data").mkdir()
        (agent_dir / "data" / ".gitkeep").touch()
        subprocess.run(["git", "add", "-A"], cwd=agent_dir, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "workspace: init"],
            cwd=agent_dir,
            check=True,
            capture_output=True,
        )

        sess_bare = tmp_path / "sess_bare.git"
        subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(sess_bare)], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "push", str(sess_bare), "main:main"],
            cwd=agent_dir,
            check=True,
            capture_output=True,
        )

        sess_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
        sess_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", str(sess_bare), sess_dir.name],
            cwd=sess_dir.parent,
            check=True,
            capture_output=True,
        )
        ws_mgr._configure_git_identity(sess_dir)

        assert not (agent_dir / "agent").exists()
        assert not (sess_dir / "agent").exists()

        # No-diff commit creates nothing on pure chat turns
        sha = ws_mgr.commit_local_data_changes(agent.id, session.id, session.get_open_thread().id)
        assert sha is None

        agent_head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=agent_dir, text=True
        ).strip()
        # Sync PR empty marker advances session branch cleanly when heads match
        created = ws_mgr.ensure_sync_pr_branch_commit(agent.id, session.id)
        assert created is True
        count = subprocess.check_output(
            ["git", "rev-list", "--count", f"{agent_head}..HEAD"], cwd=sess_dir, text=True
        ).strip()
        assert count == "1"

        # Workspace deliverable write creates a commit containing only data/
        (sess_dir / "data" / "result.txt").write_text("hello", encoding="utf-8")
        sha2 = ws_mgr.commit_local_data_changes(agent.id, session.id, session.get_open_thread().id)
        assert sha2 is not None
        assert not (sess_dir / "agent").exists()
    finally:
        reset_workspace_manager()


@pytest.mark.asyncio
async def test_lazy_hydration_and_lru_eviction(tmp_path: Path) -> None:
    """Closed threads start unloaded in RAM and evict beyond _cold_thread_limit on access."""
    db, repo = await _init_sqlite_db(tmp_path)
    store = HarnessStore()
    store._cold_thread_limit = 2
    reset_harness_store(store)
    try:
        agent, session, _att, th_open = await _seed_session_in_sql(repo)
        th_closed_1 = Thread(is_open=False, custom_name="c1")
        th_closed_2 = Thread(is_open=False, custom_name="c2")
        th_closed_3 = Thread(is_open=False, custom_name="c3")

        async with repo.db.transaction() as conn:
            for idx_c, th_c in enumerate((th_closed_1, th_closed_2, th_closed_3), start=1):
                await repo.upsert_thread(
                    conn,
                    thread_id=th_c.id,
                    session_id=session.id,
                    attempt_id=session.head_attempt_id,
                    custom_name=th_c.custom_name,
                    daemon_name=None,
                    mode=th_c.mode,
                    phase=th_c.phase,
                    status=th_c.status.value,
                    is_open=False,
                    exchange_count=0,
                    active_skills_json=[],
                    todos_json=[],
                    created_at=th_c.created_at,
                    touched_at=th_c.last_touched_at,
                )
                await repo.append_thread_events_batch(
                    conn,
                    thread_id=th_c.id,
                    rows=[
                        (
                            0,
                            "TEXT_MESSAGE_CONTENT",
                            {
                                "type": "TEXT_MESSAGE_CONTENT",
                                "message_id": f"m{idx_c}",
                                "delta": f"c{idx_c}",
                            },
                            None,
                            None,
                        )
                    ],
                    total_event_count=1,
                )
            await repo.append_thread_events_batch(
                conn,
                thread_id=th_open.id,
                rows=[(0, "RUN_STARTED", {"type": "RUN_STARTED"}, None, None)],
                total_event_count=1,
            )

        await store.hydrate_from_sql()
        h_sess = store._agents[agent.id].sessions[session.id]
        h_threads = h_sess.all_threads()

        assert h_threads[th_open.id].events_loaded is True
        assert len(h_threads[th_open.id].events) == 1
        for tid in (th_closed_1.id, th_closed_2.id, th_closed_3.id):
            assert h_threads[tid].events_loaded is False
            assert h_threads[tid].events == []

        # Load 3 closed threads with LRU limit 2 -> th_closed_1 gets evicted!
        await store.ensure_thread_events_loaded(h_sess, th_closed_1.id)
        await store.ensure_thread_events_loaded(h_sess, th_closed_2.id)
        await store.ensure_thread_events_loaded(h_sess, th_closed_3.id)

        assert h_threads[th_closed_1.id].events_loaded is False
        assert h_threads[th_closed_1.id].events == []
        assert h_threads[th_closed_2.id].events_loaded is True
        assert h_threads[th_closed_3.id].events_loaded is True
    finally:
        await db.close()
        reset_db_manager()
        reset_harness_store()


@pytest.mark.asyncio
async def test_schema_v3_compaction_migration(tmp_path: Path) -> None:
    """v3 migration compacts deltas, strips RAW, promotes humans, imports disk JSON."""
    db, repo = await _init_sqlite_db(tmp_path)
    ws_mgr = GitWorkspaceManager(
        settings=PersistenceSettings(enabled=False, workspace_dir=tmp_path / "ws")
    )
    reset_workspace_manager(ws_mgr)
    try:
        agent, session, _att, th = await _seed_session_in_sql(repo)
        # Seed legacy disk pending_wait.json and external_checkpoints.json
        state_dir = ws_mgr.get_thread_state_dir(agent.id, session.id, th.id)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "pending_wait.json").write_text(
            json.dumps({"artifact_id": "art1", "button_id": "ok", "tool_call_id": "call_1"}),
            encoding="utf-8",
        )
        (state_dir / "external_checkpoints.json").write_text(
            json.dumps(
                {"checkpoint_id": "cp_leg", "repositories": {"repoA": {"commit_sha": "abc123"}}}
            ),
            encoding="utf-8",
        )

        # Insert legacy bloated events (RAW + human on_chain_start + deltas + STATE_SNAPSHOT)
        raw_legacy_rows: list[tuple[int, str, dict[str, Any], str | None, str | None]] = [
            (
                0,
                "RAW",
                {"type": "RAW", "event": {"event": "on_chat_model_stream", "data": {}}},
                None,
                None,
            ),
            (
                1,
                "RAW",
                {
                    "type": "RAW",
                    "event": {
                        "event": "on_chain_start",
                        "name": "LangGraph",
                        "data": {
                            "input": {
                                "messages": [{"type": "human", "id": "h1", "content": "hi there"}]
                            }
                        },
                    },
                },
                None,
                None,
            ),
            (
                2,
                "TEXT_MESSAGE_START",
                {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
                None,
                None,
            ),
            (
                3,
                "TEXT_MESSAGE_CONTENT",
                {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "part1 "},
                "sha1",
                "cp1",
            ),
            (
                4,
                "TEXT_MESSAGE_CONTENT",
                {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "part2"},
                "sha1",
                "cp1",
            ),
            (
                5,
                "TEXT_MESSAGE_END",
                {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
                "sha1",
                "cp1",
            ),
            (6, "STATE_SNAPSHOT", {"type": "STATE_SNAPSHOT", "snapshot": {}}, None, None),
        ]
        async with repo.db.transaction() as conn:
            await repo.replace_thread_events(conn, thread_id=th.id, events=raw_legacy_rows)
            await conn.execute(
                lg_checkpoint_blobs_table.insert().values(
                    thread_id=th.id.hex,
                    checkpoint_ns="",
                    channel="messages",
                    version="001",
                    blob_type="msgpack",
                    blob_hash=None,
                    blob_data=b"legacy-inline-payload",
                )
            )
            await repo.set_system_value(
                conn, BACKFILL_STATE_KEY, {"completed": True, "schema_version": 2}
            )

        stats = await run_schema_v3_compaction_migration(repo=repo)
        assert stats["threads_compacted"] == 1
        assert stats["blobs_deduped"] == 1
        assert stats["external_cp_imported"] == 1

        compacted = await repo.get_thread_events(th.id)
        # h1 (start, content, end) = 3 + a1 (start, coalesced content, end) = 3 -> total 6
        assert len(compacted) == 6
        assert compacted[1]["payload_json"]["delta"] == "hi there"
        assert compacted[4]["payload_json"]["delta"] == "part1 part2"

        ext_cp = await repo.get_external_checkpoint(th.id, "cp_leg")
        assert ext_cp is not None
        assert ext_cp["repositories"]["repoA"]["commit_sha"] == "abc123"

        async with db.connection() as conn:
            t_pw = (
                await conn.execute(
                    select(threads_table.c.pending_wait_json).where(threads_table.c.id == th.id)
                )
            ).scalar_one()
            assert t_pw["artifact_id"] == "art1"

        status = await repo.get_system_value(BACKFILL_STATE_KEY)
        assert status is not None
        assert status["schema_version"] == BACKFILL_SCHEMA_VERSION

        # Verify pure unit helper compact_event_list retains sequence contiguity
        direct = compact_event_list(raw_legacy_rows)
        assert [row[0] for row in direct] == list(range(len(direct)))
    finally:
        reset_workspace_manager()
        await db.close()
        reset_db_manager()


@pytest.mark.asyncio
async def test_thread_events_strip_nul_bytes(tmp_path: Path) -> None:
    """append_thread_events_batch and replace_thread_events strip NUL bytes for JSONB."""
    db, repo = await _init_sqlite_db(tmp_path)
    try:
        _agent, _session, _att, th = await _seed_session_in_sql(repo)
        dirty_payload = {
            "type": "TOOL_CALL_ARGS",
            "delta": "prefix\x00suffix",
            "nested": {"key\x00name": ["a\x00b", 123, {"deep": "x\x00y"}]},
        }
        async with repo.db.transaction() as conn:
            await repo.append_thread_events_batch(
                conn,
                thread_id=th.id,
                rows=[(0, "TOOL_CALL_ARGS", dirty_payload, None, None)],
            )
        stored = await repo.get_thread_events(th.id)
        assert len(stored) == 1
        assert stored[0]["payload_json"] == {
            "type": "TOOL_CALL_ARGS",
            "delta": "prefixsuffix",
            "nested": {"keyname": ["ab", 123, {"deep": "xy"}]},
        }

        async with repo.db.transaction() as conn:
            await repo.replace_thread_events(
                conn,
                thread_id=th.id,
                events=[(0, "TOOL_CALL_ARGS", dirty_payload, None, None)],
            )
        replaced = await repo.get_thread_events(th.id)
        assert len(replaced) == 1
        assert replaced[0]["payload_json"] == {
            "type": "TOOL_CALL_ARGS",
            "delta": "prefixsuffix",
            "nested": {"keyname": ["ab", 123, {"deep": "xy"}]},
        }
    finally:
        await db.close()
        reset_db_manager()
