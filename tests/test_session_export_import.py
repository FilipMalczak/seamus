"""Tests for portable session archive export, import, and transcript derivation."""

from __future__ import annotations

import io
import json
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from ag_ui.core import EventType
from sqlalchemy import insert

from seamus.config.models import (
    AgentConfig,
    ExternalRepositoryConfig,
    InferenceConfig,
    InferenceFormat,
)
from seamus.credentials.models import ApiTokenCredential, LiteralLeaf, SecretLeaf, SecretRefPayload
from seamus.credentials.store import CredentialStore
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    Session,
    SessionStatus,
    Thread,
    ThreadComment,
)
from seamus.export.archive import (
    SessionArchiveError,
    export_session_archive_bytes,
    import_session_archive,
)
from seamus.git import get_git_client
from seamus.harness.daemon_messages import build_daemon_answer_events
from seamus.persistence.config import DatabaseSettings, PersistenceSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.db.tables import thread_comments_table
from seamus.persistence.events import serialize_event_for_storage
from seamus.persistence.workspace import GitWorkspaceManager


def _make_config(
    *, cred_id: str = "custom-cred", repos: list[ExternalRepositoryConfig] | None = None
) -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            credential=cred_id,
        ),
        model_name="openai/gpt-oss-120b",
        repositories=repos or [],
    )


async def _setup_env(
    tmp_path: Path,
) -> tuple[DatabaseManager, SqlPersistenceRepository, GitWorkspaceManager, CredentialStore]:
    db_path = tmp_path / "test.db"
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{db_path}"))
    await db.init_schema()
    sql_repo = SqlPersistenceRepository(db)
    ws_mgr = GitWorkspaceManager(
        settings=PersistenceSettings(
            enabled=False,
            workspace_dir=tmp_path / "workspaces",
        )
    )
    cred_store = CredentialStore(workspace_manager=ws_mgr)
    return db, sql_repo, ws_mgr, cred_store


async def _seed_agent_and_session(
    sql_repo: SqlPersistenceRepository,
    ws_mgr: GitWorkspaceManager,
    cred_store: CredentialStore,
    *,
    thread_status: AgentStatus = AgentStatus.AWAITING_USER,
    repos: list[ExternalRepositoryConfig] | None = None,
) -> tuple[Agent, Session]:
    cred = ApiTokenCredential(
        id="custom-cred",
        description="Unresolved secret ref credential",
        token=SecretLeaf(secret=SecretRefPayload(path="/api-key/custom/test", field="value")),
    )
    cred_store.upsert(cred)

    cfg = _make_config(cred_id="custom-cred", repos=repos)
    agent = Agent(id=uuid4(), custom_name="source-agent", config=cfg)
    session_id = uuid4()
    attempt_id = uuid4()
    thread_id = uuid4()

    now = datetime.now(UTC)
    events: list[dict[str, Any]] = [
        {
            "type": EventType.TEXT_MESSAGE_START.value,
            "messageId": "m-user-1",
            "role": "user",
        },
        {
            "type": EventType.TEXT_MESSAGE_CONTENT.value,
            "messageId": "m-user-1",
            "delta": "Hello Seamus!",
        },
        {
            "type": EventType.TEXT_MESSAGE_END.value,
            "messageId": "m-user-1",
        },
        {
            "type": "USER_MESSAGE",
            "id": "m-user-1",
            "role": "user",
            "content": "Hello Seamus!",
            "attachments": [
                {
                    "filename": "photo.jpg",
                    "content_type": "image/jpeg",
                    "data": "b3JpZ2luYWwgZGF0YQ==",
                }
            ],
        },
        *[
            serialize_event_for_storage(ev)[1]
            for ev in build_daemon_answer_events(
                text="session-hello",
                kind="naming",
                scope="session",
                name="session-hello",
                model="openai/gpt-oss-20b",
            )
        ],
        {
            "type": EventType.TEXT_MESSAGE_START.value,
            "messageId": "m-asst-1",
            "role": "assistant",
        },
        {
            "type": EventType.TEXT_MESSAGE_CONTENT.value,
            "messageId": "m-asst-1",
            "delta": "Hi! Ready to help.",
        },
        {
            "type": EventType.TEXT_MESSAGE_END.value,
            "messageId": "m-asst-1",
        },
    ]

    comment = ThreadComment(
        id=uuid4(),
        thread_id=thread_id,
        text="Great greeting",
        anchor_seq=3,
        sort_order=1024,
        created_at=now,
        updated_at=now,
    )

    thread = Thread(
        id=thread_id,
        mode="chat",
        status=thread_status,
        is_open=True,
        exchange_count=1,
        events=events,
        comments=[comment],
        comments_loaded=True,
        events_loaded=True,
        created_at=now,
        last_touched_at=now,
    )
    attempt = Attempt(
        id=attempt_id,
        session_id=session_id,
        index=1,
        status=AttemptStatus.ACTIVE,
        trigger=AttemptTrigger.INITIAL,
        config=cfg,
        threads={thread_id: thread},
        created_at=now,
        last_touched_at=now,
    )
    session = Session(
        id=session_id,
        agent_id=agent.id,
        custom_name="tutorial-session",
        status=SessionStatus.ACTIVE,
        attempts={attempt_id: attempt},
        head_attempt_id=attempt_id,
        created_at=now,
        last_touched_at=now,
    )
    agent.sessions[session_id] = session

    # Create workspace git repo with a commit + uncommitted file
    session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
    (session_dir / "data").mkdir(parents=True, exist_ok=True)
    (session_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    git = get_git_client()
    git.init(session_dir, initial_branch="main")
    git.config_set(session_dir, "user.name", "Test")
    git.config_set(session_dir, "user.email", "test@example.com")
    (session_dir / "data" / "hello.txt").write_text("committed content\n", encoding="utf-8")
    git.add(session_dir, "data/hello.txt")
    git.commit(session_dir, "Initial workspace commit")
    (session_dir / "data" / "draft.txt").write_text("uncommitted content\n", encoding="utf-8")

    # Persist to SQL
    async with sql_repo.db.transaction() as conn:
        await sql_repo.upsert_agent(
            conn,
            agent_id=agent.id,
            custom_name=agent.custom_name,
            generated_name=agent.generated_name or "source-agent",
            config_json=agent.config.model_dump(mode="json"),
            archived=False,
            created_at=agent.created_at,
            updated_at=agent.last_touched_at,
        )
        await sql_repo.upsert_session(
            conn,
            session_id=session.id,
            agent_id=agent.id,
            custom_name=session.custom_name,
            daemon_name=session.daemon_name,
            config_json=session.config.model_dump(mode="json"),
            status=session.status.value,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            past_ids_json=[],
            head_attempt_id=attempt_id,
            total_exchange_count=1,
            archived=False,
            created_at=session.created_at,
            touched_at=session.last_touched_at,
        )
        await sql_repo.upsert_attempt(
            conn,
            attempt_id=attempt.id,
            session_id=session.id,
            index=1,
            parent_attempt_id=None,
            status=attempt.status.value,
            trigger=attempt.trigger.value,
            trigger_reason=None,
            failure_reason=None,
            config_json=attempt.config.model_dump(mode="json"),
            active_plan_id=None,
            secret_versions_json={},
            provenance_json=None,
            tip_commit=None,
            created_at=attempt.created_at,
            touched_at=attempt.last_touched_at,
        )
        await sql_repo.upsert_thread(
            conn,
            thread_id=thread.id,
            session_id=session.id,
            attempt_id=attempt.id,
            custom_name=None,
            daemon_name=None,
            mode=thread.mode,
            phase=thread.phase,
            status=thread.status.value,
            is_open=thread.is_open,
            exchange_count=thread.exchange_count,
            active_skills_json=[],
            todos_json=[],
            created_at=thread.created_at,
            touched_at=thread.last_touched_at,
        )
        await sql_repo.append_thread_events_batch(
            conn,
            thread_id=thread.id,
            rows=[
                (i, str(ev.get("type", "UNKNOWN")), ev, None, None) for i, ev in enumerate(events)
            ],
        )
        await conn.execute(
            insert(thread_comments_table).values(
                id=comment.id,
                thread_id=thread.id,
                text=comment.text,
                anchor_seq=comment.anchor_seq,
                sort_order=comment.sort_order,
                created_at=now,
                updated_at=now,
            )
        )
        await sql_repo.upsert_external_checkpoint(
            conn,
            thread_id=thread.id,
            checkpoint_id="cp-ext-1",
            manifest_json={"proj-123": {"checkpoint_sha": "abc123"}},
        )

    return agent, session


@pytest.mark.asyncio
async def test_export_import_roundtrip_and_collision_provenance(tmp_path: Path) -> None:
    db, sql_repo, ws_mgr, cred_store = await _setup_env(tmp_path)
    try:
        src_agent, src_session = await _seed_agent_and_session(sql_repo, ws_mgr, cred_store)

        archive_bytes, filename = await export_session_archive_bytes(
            agent=src_agent,
            session=src_session,
            sql_repo=sql_repo,
            ws_mgr=ws_mgr,
            cred_store=cred_store,
        )
        assert filename.endswith(".seamus.tar.gz")

        # Verify credentials.json preserves $secret without resolving
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            creds_raw = json.loads(tf.extractfile("credentials.json").read())  # type: ignore[union-attr]
            assert creds_raw[0]["id"] == "custom-cred"
            assert creds_raw[0]["token"]["$secret"]["path"] == "/api-key/custom/test"

        # Create a target landing agent
        target_agent = Agent(id=uuid4(), custom_name="landing-agent", config=_make_config())
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=target_agent.id,
                custom_name=target_agent.custom_name,
                generated_name=target_agent.generated_name or "landing-agent",
                config_json=target_agent.config.model_dump(mode="json"),
                archived=False,
                created_at=target_agent.created_at,
                updated_at=target_agent.last_touched_at,
            )

        # Simulate target already having "custom-cred" with a different definition -> target wins
        cred_store.upsert(
            ApiTokenCredential(
                id="custom-cred",
                description="Target existing credential",
                token=LiteralLeaf(literal="target-existing-key"),
            )
        )

        # Import while source session still exists in SQL -> triggers UUID collision & past_ids
        res1 = await import_session_archive(
            archive_bytes=archive_bytes,
            target_agent=target_agent,
            sql_repo=sql_repo,
            ws_mgr=ws_mgr,
            cred_store=cred_store,
        )
        assert res1.uuid_remapped is True
        assert res1.session.id != src_session.id
        assert res1.session.past_ids == [src_session.id]
        assert res1.credentials_reused == ["custom-cred"]
        assert cred_store.get("custom-cred").description == "Target existing credential"  # type: ignore[union-attr]

        # Verify workspace committed + uncommitted files were restored
        restored_dir = ws_mgr.get_session_workspace_path(target_agent.id, res1.session.id)
        hello_text = (restored_dir / "data" / "hello.txt").read_text(encoding="utf-8")
        draft_text = (restored_dir / "data" / "draft.txt").read_text(encoding="utf-8")
        assert hello_text == "committed content\n"
        assert draft_text == "uncommitted content\n"

        # Delete source and first import, then import again -> no collision, UUID preserved
        async with sql_repo.db.transaction() as conn:
            await sql_repo.purge_session_sql(conn, src_session.id)
            await sql_repo.purge_session_sql(conn, res1.session.id)

        res2 = await import_session_archive(
            archive_bytes=archive_bytes,
            target_agent=target_agent,
            sql_repo=sql_repo,
            ws_mgr=ws_mgr,
            cred_store=cred_store,
        )
        assert res2.uuid_remapped is False
        assert res2.session.id == src_session.id
        assert res2.session.past_ids == []
        restored_thread = res2.session.get_open_thread()
        restored_attachment_event = next(
            event
            for event in restored_thread.events
            if isinstance(event, dict) and event.get("type") == "USER_MESSAGE"
        )
        assert restored_attachment_event["attachments"][0]["data"] == "b3JpZ2luYWwgZGF0YQ=="
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_import_recoverable_external_repo_failure_and_mid_turn_safety(tmp_path: Path) -> None:
    db, sql_repo, ws_mgr, cred_store = await _setup_env(tmp_path)
    try:
        repos = [
            ExternalRepositoryConfig(
                id="12345678",
                url="https://github.com/example/private-repo.git",
                branch="main",
                credential="custom-cred",
            )
        ]
        src_agent, src_session = await _seed_agent_and_session(
            sql_repo,
            ws_mgr,
            cred_store,
            thread_status=AgentStatus.EXECUTING_TOOL,
            repos=repos,
        )
        archive_bytes, _ = await export_session_archive_bytes(
            agent=src_agent,
            session=src_session,
            sql_repo=sql_repo,
            ws_mgr=ws_mgr,
            cred_store=cred_store,
        )

        target_agent = Agent(id=uuid4(), custom_name="landing-agent", config=_make_config())
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_agent(
                conn,
                agent_id=target_agent.id,
                custom_name=target_agent.custom_name,
                generated_name=target_agent.generated_name or "landing-agent",
                config_json=target_agent.config.model_dump(mode="json"),
                archived=False,
                created_at=target_agent.created_at,
                updated_at=target_agent.last_touched_at,
            )

        fake_ext_mgr = SimpleNamespace(
            provision_session_working_copy=lambda **_kw: (_ for _ in ()).throw(
                RuntimeError("unreachable upstream")
            )
        )
        with patch("seamus.export.archive.get_external_repo_manager", return_value=fake_ext_mgr):
            res = await import_session_archive(
                archive_bytes=archive_bytes,
                target_agent=target_agent,
                sql_repo=sql_repo,
                ws_mgr=ws_mgr,
                cred_store=cred_store,
            )

        assert res.session.status == SessionStatus.FAILED
        assert res.session.head_attempt.status == AttemptStatus.FAILED
        assert "unreachable upstream" in (res.session.head_attempt.failure_reason or "")
        assert len(res.warnings) == 1
        # Mid-turn normalization: paused=True and open thread status=AWAITING_USER
        assert res.session.paused is True
        head_threads = list(res.session.head_attempt.threads.values())
        assert head_threads[0].status == AgentStatus.AWAITING_USER
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_import_rejects_corrupted_checksum(tmp_path: Path) -> None:
    db, sql_repo, ws_mgr, cred_store = await _setup_env(tmp_path)
    try:
        src_agent, src_session = await _seed_agent_and_session(sql_repo, ws_mgr, cred_store)
        archive_bytes, _ = await export_session_archive_bytes(
            agent=src_agent,
            session=src_session,
            sql_repo=sql_repo,
            ws_mgr=ws_mgr,
            cred_store=cred_store,
        )

        # Tamper with session.json inside the archive
        tampered = io.BytesIO()
        with (
            tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as src_tf,
            tarfile.open(fileobj=tampered, mode="w:gz") as dst_tf,
        ):
            for member in src_tf.getmembers():
                data = src_tf.extractfile(member).read()  # type: ignore[union-attr]
                if member.name == "session.json":
                    data = data.replace(b"tutorial-session", b"tampered-session")
                info = tarfile.TarInfo(name=member.name)
                info.size = len(data)
                dst_tf.addfile(info, io.BytesIO(data))

        target_agent = Agent(id=uuid4(), custom_name="landing", config=_make_config())
        with pytest.raises(SessionArchiveError, match="Checksum mismatch"):
            await import_session_archive(
                archive_bytes=tampered.getvalue(),
                target_agent=target_agent,
                sql_repo=sql_repo,
                ws_mgr=ws_mgr,
                cred_store=cred_store,
            )
    finally:
        await db.close()
