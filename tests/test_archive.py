"""Integration tests for the read-only archived agents and sessions browser."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from seamus.config.models import AgentConfig, InferenceConfig
from seamus.domain.entities import (
    Agent,
    Attempt,
    AttemptProvenance,
    AttemptStatus,
    AttemptTrigger,
    Session,
    Thread,
    deterministic_legacy_attempt_id,
)
from seamus.harness.archive import (
    ArchiveWorkspaceCache,
    build_archive_graph,
    load_archive_index,
    load_thread_events,
    resolve_display_thread,
)
from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager, reset_db_manager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.workspace import GitWorkspaceManager, reset_workspace_manager
from seamus.server.app import create_app

CONFIG = AgentConfig(model_name="test-model", inference=InferenceConfig(credential="test-key"))


def _config_json() -> dict[str, Any]:
    return CONFIG.model_dump(mode="json")


def _without_id(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "id"}


def _row_agent(
    agent_id: UUID,
    *,
    name: str,
    archived: bool,
    now: datetime,
) -> dict[str, Any]:
    return {
        "id": agent_id,
        "custom_name": name,
        "generated_name": name,
        "config_json": _config_json(),
        "archived": archived,
        "created_at": now,
        "updated_at": now,
    }


def _row_session(
    session_id: UUID,
    agent_id: UUID,
    *,
    name: str | None = None,
    archived: bool,
    status: str,
    head_attempt_id: UUID | None,
    now: datetime,
    pinned: bool = False,
) -> dict[str, Any]:
    return {
        "id": session_id,
        "agent_id": agent_id,
        "custom_name": name,
        "daemon_name": None,
        "config_json": _config_json(),
        "status": status,
        "paused": False,
        "pinned": pinned,
        "active_plan_id": None,
        "provenance_json": None,
        "lineage_json": [],
        "head_attempt_id": head_attempt_id,
        "archived": archived,
        "created_at": now,
        "touched_at": now,
        "total_exchange_count": 0,
    }


def _row_attempt(
    attempt_id: UUID,
    session_id: UUID,
    *,
    index: int,
    status: str,
    now: datetime,
) -> dict[str, Any]:
    return {
        "id": attempt_id,
        "session_id": session_id,
        "index": index,
        "parent_attempt_id": None,
        "status": status,
        "trigger": "initial",
        "trigger_reason": None,
        "failure_reason": None,
        "config_json": _config_json(),
        "active_plan_id": None,
        "secret_versions_json": {},
        "provenance_json": None,
        "tip_commit": None,
        "created_at": now,
        "touched_at": now,
    }


def _row_thread(
    thread_id: UUID,
    session_id: UUID,
    attempt_id: UUID,
    *,
    name: str | None,
    is_open: bool,
    event_count: int,
    now: datetime,
) -> dict[str, Any]:
    return {
        "id": thread_id,
        "session_id": session_id,
        "attempt_id": attempt_id,
        "parent_thread_id": None,
        "parent_event_cutoff": None,
        "base_commit_sha": None,
        "custom_name": name,
        "daemon_name": None,
        "mode": "plan",
        "phase": "discuss",
        "status": "AWAITING_USER",
        "is_open": is_open,
        "exchange_count": 0,
        "event_count": event_count,
        "active_skills_json": [],
        "todos_json": [],
        "pending_wait_json": None,
        "created_at": now,
        "touched_at": now,
    }


class ArchivedFixture:
    """Directly-seeded SQL catalog plus an ASGI client for /archive routes."""

    def __init__(self) -> None:
        now = datetime.now(UTC) - timedelta(days=3)
        self.now = now
        self.archived_agent_id = uuid4()
        self.archived_session_id = uuid4()
        self.archived_attempt_id = uuid4()
        self.archived_thread_id = uuid4()

        self.live_agent_id = uuid4()
        self.live_session_id = uuid4()  # archived session under a live agent
        self.live_attempt_id = uuid4()
        self.live_thread_id = uuid4()
        self.active_session_id = uuid4()
        self.active_attempt_id = uuid4()
        self.active_thread_id = uuid4()

        self.agent_rows = [
            _row_agent(self.archived_agent_id, name="old-agent", archived=True, now=now),
            _row_agent(self.live_agent_id, name="live-agent", archived=False, now=now),
        ]
        self.session_rows = [
            _row_session(
                self.archived_session_id,
                self.archived_agent_id,
                name="old-session",
                archived=True,
                pinned=True,
                status="KILLED",
                head_attempt_id=self.archived_attempt_id,
                now=now,
            ),
            _row_session(
                self.live_session_id,
                self.live_agent_id,
                name="retired-session",
                archived=True,
                status="ACTIVE",
                head_attempt_id=self.live_attempt_id,
                now=now,
            ),
            _row_session(
                self.active_session_id,
                self.live_agent_id,
                name="active-session",
                archived=False,
                status="ACTIVE",
                head_attempt_id=self.active_attempt_id,
                now=now,
            ),
        ]
        self.attempt_rows = [
            _row_attempt(
                self.archived_attempt_id,
                self.archived_session_id,
                index=1,
                status="ABANDONED",
                now=now,
            ),
            _row_attempt(
                self.live_attempt_id, self.live_session_id, index=1, status="ACTIVE", now=now
            ),
            _row_attempt(
                self.active_attempt_id, self.active_session_id, index=1, status="ACTIVE", now=now
            ),
        ]
        self.thread_rows = [
            _row_thread(
                self.archived_thread_id,
                self.archived_session_id,
                self.archived_attempt_id,
                name="old-thread",
                is_open=False,
                event_count=2,
                now=now,
            ),
            _row_thread(
                self.live_thread_id,
                self.live_session_id,
                self.live_attempt_id,
                name="retired-thread",
                is_open=False,
                event_count=2,
                now=now,
            ),
            # INV-005 requires at most one open thread per session, so the live session keeps
            # its thread open while the archived sessions have all threads closed.
            _row_thread(
                self.active_thread_id,
                self.active_session_id,
                self.active_attempt_id,
                name="active-thread",
                is_open=True,
                event_count=2,
                now=now,
            ),
        ]
        # The archived ACTIVE session deliberately has no open thread: touching
        # Session.get_open_thread() here would fabricate one.
        self.events: dict[UUID, list[tuple[int, str, dict[str, Any]]]] = {
            self.archived_thread_id: [
                (0, "USER_MESSAGE", {"type": "USER_MESSAGE", "id": "a-1", "content": "first"}),
                (1, "USER_MESSAGE", {"type": "USER_MESSAGE", "id": "a-2", "content": "second"}),
            ],
            self.live_thread_id: [
                (0, "USER_MESSAGE", {"type": "USER_MESSAGE", "id": "l-1", "content": "retired"}),
            ],
            self.active_thread_id: [
                (0, "USER_MESSAGE", {"type": "USER_MESSAGE", "id": "x-1", "content": "active"}),
            ],
        }

    async def seed(self, repo: SqlPersistenceRepository) -> None:
        async with repo.db.transaction() as conn:
            for row in self.agent_rows:
                await repo.upsert_agent(conn, **{**_without_id(row), "agent_id": row["id"]})
            for row in self.session_rows:
                await repo.upsert_session(conn, **{**_without_id(row), "session_id": row["id"]})
            for row in self.attempt_rows:
                await repo.upsert_attempt(conn, **{**_without_id(row), "attempt_id": row["id"]})
            for row in self.thread_rows:
                await repo.upsert_thread(conn, **{**_without_id(row), "thread_id": row["id"]})
            for thread_id, rows in self.events.items():
                for seq, event_type, payload in rows:
                    await repo.append_thread_event(
                        conn,
                        thread_id=thread_id,
                        seq=seq,
                        event_type=event_type,
                        payload_json=payload,
                    )


@pytest.fixture
async def archive_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[ArchivedFixture, AsyncClient]]:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/archive.db")
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path / "workspaces"
    ws_mgr.workspace_root.mkdir(parents=True, exist_ok=True)
    reset_workspace_manager(ws_mgr)

    db = DatabaseManager(
        DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path}/archive.db")
    )
    await db.init_schema()
    reset_db_manager(db)
    repo = SqlPersistenceRepository(db)
    fixture = ArchivedFixture()
    await fixture.seed(repo)

    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield fixture, client

    await db.close()
    reset_db_manager(None)
    reset_workspace_manager(None)


def _archived_base(fixture: ArchivedFixture) -> str:
    return (
        f"/api/v-alpha/archive/agent/{fixture.archived_agent_id}"
        f"/session/{fixture.archived_session_id}"
    )


async def test_archive_tree_scopes_archived_entities(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    res = await client.get("/api/v-alpha/archive/tree")
    assert res.status_code == 200
    tree = res.json()

    by_id = {node["id"]: node for node in tree}
    assert str(fixture.archived_agent_id) in by_id
    assert str(fixture.live_agent_id) in by_id
    assert by_id[str(fixture.archived_agent_id)]["archived"] is True
    assert by_id[str(fixture.live_agent_id)]["archived"] is False

    archived_sessions = {s["id"]: s for s in by_id[str(fixture.archived_agent_id)]["sessions"]}
    assert set(archived_sessions) == {str(fixture.archived_session_id)}
    archived_session = archived_sessions[str(fixture.archived_session_id)]
    assert archived_session["archived"] is True
    assert archived_session["inference_provider"] == "openrouter"
    assert archived_session["model_name"] == "test-model"

    live_sessions = {s["id"]: s for s in by_id[str(fixture.live_agent_id)]["sessions"]}
    assert set(live_sessions) == {str(fixture.live_session_id)}
    assert str(fixture.active_session_id) not in live_sessions


async def test_archive_tree_aggregates_prior_attempt_thread_costs(
    archive_env: tuple[ArchivedFixture, AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal

    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.server.routes import archive as archive_routes

    fixture, client = archive_env
    index = await load_archive_index()
    archived_agent = index.find_agent(fixture.archived_agent_id)
    assert archived_agent is not None
    session = archived_agent.sessions[fixture.archived_session_id]
    head_thread = session.resolve_attempt_threads()[0]
    prior_attempt_id = uuid4()
    prior_thread_id = uuid4()
    prior_attempt = Attempt(
        id=prior_attempt_id,
        session_id=session.id,
        index=0,
        status=AttemptStatus.SUPERSEDED,
        trigger=AttemptTrigger.INITIAL,
        config=session.head_attempt.config,
    )
    prior_attempt.parent_attempt_id = session.head_attempt.parent_attempt_id
    prior_attempt.created_at = session.head_attempt.created_at
    prior_attempt.last_touched_at = session.head_attempt.last_touched_at
    session.head_attempt.parent_attempt_id = prior_attempt_id
    session.head_attempt.provenance = AttemptProvenance(
        parent_attempt_id=prior_attempt_id,
        parent_thread_id=head_thread.id,
        parent_target_id="target",
        parent_slice_index=0,
    )
    prior_attempt.threads[head_thread.id] = Thread(
        id=head_thread.id, is_open=False, created_at=head_thread.created_at
    )
    prior_attempt.threads[prior_thread_id] = Thread(
        id=prior_thread_id,
        parent_thread_id=head_thread.id,
        is_open=False,
        created_at=head_thread.created_at,
    )
    session.attempts[prior_attempt_id] = prior_attempt

    async def fake_thread_costs(_self: object, ids: list[UUID]) -> dict[UUID, Decimal | None]:
        assert {fixture.archived_thread_id, prior_thread_id}.issubset(set(ids))
        assert ids.count(fixture.archived_thread_id) == 1
        return {
            fixture.archived_thread_id: Decimal("0.01"),
            prior_thread_id: Decimal("0.02"),
        }

    async def use_fixture_index() -> Any:
        return index

    monkeypatch.setattr(archive_routes, "_archive_index", use_fixture_index)
    monkeypatch.setattr(SqlPersistenceRepository, "get_thread_costs", fake_thread_costs)
    response = await client.get("/api/v-alpha/archive/tree")

    assert response.status_code == 200
    tree = response.json()
    agent = next(node for node in tree if node["id"] == str(fixture.archived_agent_id))
    archived_session = agent["sessions"][0]
    visible_thread = next(
        thread
        for thread in archived_session["threads"]
        if thread["id"] == str(fixture.archived_thread_id)
    )
    assert visible_thread["cost_usd"] == pytest.approx(0.03)
    assert len(archived_session["threads"]) == 1


async def test_archived_session_resolution_by_slug_uuid_and_unknown(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    by_slug = await client.get("/api/v-alpha/archive/agent/old-agent/session/old-session")
    assert by_slug.status_code == 200
    body = by_slug.json()
    assert body["id"] == str(fixture.archived_session_id)
    assert body["archived"] is True
    assert body["workspace"]["available"] is False
    assert "disabled" in (body["workspace"]["reason"] or "")
    assert body["runnability"]["ok"] is True
    assert body["runnability"]["reason"] is None

    by_uuid = await client.get(
        f"/api/v-alpha/archive/agent/{fixture.archived_agent_id}"
        f"/session/{fixture.archived_session_id}"
    )
    assert by_uuid.status_code == 200

    missing = await client.get("/api/v-alpha/archive/agent/old-agent/session/nope")
    assert missing.status_code == 404

    unknown_agent = await client.get("/api/v-alpha/archive/agent/nope/session/old-session")
    assert unknown_agent.status_code == 404

    # Live (non-archived) sessions are not visible through the archive surface.
    active = await client.get(
        f"/api/v-alpha/archive/agent/{fixture.live_agent_id}/session/{fixture.active_session_id}"
    )
    assert active.status_code == 404


async def test_ambiguous_archived_slug_returns_conflict(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    duplicate_session_id = uuid4()
    duplicate_thread_id = uuid4()
    duplicate_attempt_id = uuid4()
    repo = SqlPersistenceRepository()
    async with repo.db.transaction() as conn:
        await repo.upsert_session(
            conn,
            **{
                **_without_id(
                    _row_session(
                        duplicate_session_id,
                        fixture.live_agent_id,
                        name="retired-session",
                        archived=True,
                        status="KILLED",
                        head_attempt_id=duplicate_attempt_id,
                        now=fixture.now,
                    )
                ),
                "session_id": duplicate_session_id,
            },
        )
        await repo.upsert_attempt(
            conn,
            **{
                **_without_id(
                    _row_attempt(
                        duplicate_attempt_id,
                        duplicate_session_id,
                        index=1,
                        status="ABANDONED",
                        now=fixture.now,
                    )
                ),
                "attempt_id": duplicate_attempt_id,
            },
        )
        await repo.upsert_thread(
            conn,
            **{
                **_without_id(
                    _row_thread(
                        duplicate_thread_id,
                        duplicate_session_id,
                        duplicate_attempt_id,
                        name="dup-thread",
                        is_open=False,
                        event_count=0,
                        now=fixture.now,
                    )
                ),
                "thread_id": duplicate_thread_id,
            },
        )

    res = await client.get("/api/v-alpha/archive/agent/live-agent/session/retired-session")
    assert res.status_code == 409
    assert "UUID" in res.json()["detail"]


async def test_archived_messages_and_thread_messages(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    base = _archived_base(fixture)

    messages = await client.get(f"{base}/messages")
    assert messages.status_code == 200
    payload = messages.json()
    assert payload["attempt_id"] == str(fixture.archived_attempt_id)
    assert payload["attempt_index"] == 1
    assert payload["total_bubbles"] == 3
    assert payload["oldest_bubble_id"] == f"transition-{fixture.archived_thread_id}"
    assert payload["newest_bubble_id"] == "a-2"

    thread_messages = await client.get(f"{base}/thread/{fixture.archived_thread_id}/messages")
    assert thread_messages.status_code == 200
    assert thread_messages.json()["total_bubbles"] == 2
    focused_session = await client.get(
        f"{base}/messages", params={"focus_only": "true", "limit": 1, "tail": "true"}
    )
    assert focused_session.status_code == 200
    assert focused_session.json()["total_bubbles"] == 3
    assert focused_session.json()["oldest_bubble_id"] == "a-2"
    focused_thread = await client.get(
        f"{base}/thread/{fixture.archived_thread_id}/messages",
        params={"focus_only": "true", "limit": 1, "tail": "true"},
    )
    assert focused_thread.status_code == 200
    assert focused_thread.json()["oldest_bubble_id"] == "a-2"
    focused_attempt = await client.get(
        f"{base}/messages",
        params={
            "focus_only": "true",
            "limit": 1,
            "tail": "true",
            "attempt_id": str(fixture.archived_attempt_id),
        },
    )
    assert focused_attempt.status_code == 200
    assert focused_attempt.json()["attempt_id"] == str(fixture.archived_attempt_id)
    assert focused_attempt.json()["oldest_bubble_id"] == "a-2"

    tail = await client.get(f"{base}/messages", params={"tail": "true", "limit": 1})
    assert tail.status_code == 200
    # ``total_bubbles`` always reports the whole conversation, not the page length.
    assert tail.json()["total_bubbles"] == 3
    assert tail.json()["has_more_before"] is True
    assert [m["id"] for m in tail.json()["messages"]] == ["a-2"]


async def test_archived_attempts_match_live_serializers(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    base = _archived_base(fixture)

    attempts = await client.get(f"{base}/attempts")
    assert attempts.status_code == 200
    body = attempts.json()
    assert [a["id"] for a in body] == [str(fixture.archived_attempt_id)]
    assert body[0]["status"] == "ABANDONED"

    detail = await client.get(f"{base}/attempts/1")
    assert detail.status_code == 200
    assert detail.json()["id"] == str(fixture.archived_attempt_id)
    assert [t["id"] for t in detail.json()["threads"]] == [str(fixture.archived_thread_id)]


async def test_archived_inspect_is_read_only(
    archive_env: tuple[ArchivedFixture, AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, client = archive_env

    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("archived inspection must not touch live runtime state")

    from seamus.credentials import get_credential_resolver
    from seamus.harness import steerable
    from seamus.harness.runner import RunnerRegistry

    monkeypatch.setattr(RunnerRegistry, "get_runner", _forbidden)
    monkeypatch.setattr(type(get_credential_resolver()), "check_status_sync", _forbidden)
    monkeypatch.setattr(
        type(get_credential_resolver()), "evaluate_config_runnability_sync", _forbidden
    )
    monkeypatch.setattr(steerable, "get_steerable_registry", _forbidden)

    res = await client.get(f"{_archived_base(fixture)}/inspect")
    assert res.status_code == 200
    report = res.json()
    assert report["thread_id"] == str(fixture.archived_thread_id)
    assert report["steerable_models"] == []
    assert report["inference"]["credential"]["status"] == "unknown"
    assert report["git"]["commit_sha"] is None


async def test_archived_active_session_never_fabricates_thread(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    base = f"/api/v-alpha/archive/agent/{fixture.live_agent_id}/session/{fixture.live_session_id}"

    inspect = await client.get(f"{base}/inspect")
    assert inspect.status_code == 200
    assert inspect.json()["thread_id"] == str(fixture.live_thread_id)

    messages = await client.get(f"{base}/messages")
    assert messages.status_code == 200

    repo = SqlPersistenceRepository()
    _, _, threads_rows = await repo.load_archived_entities()
    session_threads = [t for t in threads_rows if t["session_id"] == fixture.live_session_id]
    assert [t["id"] for t in session_threads] == [fixture.live_thread_id]


async def test_archived_unavailable_artifacts_and_diff(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    base = _archived_base(fixture)

    artifacts = await client.get(f"{base}/artifact")
    assert artifacts.status_code == 404
    assert "disabled" in artifacts.json()["detail"]

    artifact = await client.get(f"{base}/artifact/questionnaires/q-1")
    assert artifact.status_code == 404

    diff = await client.get(f"{base}/diff")
    assert diff.status_code == 200
    payload = diff.json()
    assert payload["available"] is False
    assert payload["diff"] == ""
    assert payload["note"]


async def test_archive_router_has_no_entity_mutations(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, client = archive_env
    base = _archived_base(fixture)
    # GET-only routes reject entity writes with 405; paths the archive surface never
    # exposes at all answer 404 because no route matches them.
    for path in (
        f"{base}/messages",
        f"{base}/inspect",
        f"{base}/diff",
        f"{base}/attempts",
        f"{base}/refresh",
    ):
        res = await client.post(path, json={})
        if path.endswith("/refresh"):
            assert res.status_code != 405, path
            continue
        assert res.status_code == 405, path

    for path in (
        f"{base}/artifact/questionnaires/q-1/click",
        f"{base}/accept",
    ):
        res = await client.post(path, json={})
        assert res.status_code == 404, path


def test_build_archive_graph_wraps_legacy_attempts_and_head() -> None:
    now = datetime.now(UTC)
    agent_id = uuid4()
    session_id = uuid4()
    thread_id = uuid4()
    legacy_attempt_id = deterministic_legacy_attempt_id(session_id)
    index = build_archive_graph(
        [_row_agent(agent_id, name="legacy-agent", archived=True, now=now)],
        [
            _row_session(
                session_id,
                agent_id,
                name="legacy-session",
                archived=True,
                status="FAILED",
                head_attempt_id=None,
                now=now,
            )
        ],
        [
            _row_thread(
                thread_id,
                session_id,
                legacy_attempt_id,
                name=None,
                is_open=False,
                event_count=3,
                now=now,
            )
        ],
        [],
    )

    session = index.agents[0].sessions[session_id]
    assert session.head_attempt_id == legacy_attempt_id
    assert session.head_attempt.status.value == "FAILED"
    thread = session.all_threads()[thread_id]
    assert thread.persisted_event_count == 3
    assert thread.events_loaded is False


def test_resolve_display_thread_never_mutates() -> None:
    now = datetime.now(UTC)
    agent_id = uuid4()
    session_id = uuid4()
    attempt_id = uuid4()
    thread_id = uuid4()
    index = build_archive_graph(
        [_row_agent(agent_id, name="display-agent", archived=True, now=now)],
        [
            _row_session(
                session_id,
                agent_id,
                name="display-session",
                archived=True,
                status="ACTIVE",
                head_attempt_id=attempt_id,
                now=now,
            )
        ],
        [
            _row_thread(
                thread_id,
                session_id,
                attempt_id,
                name=None,
                is_open=False,
                event_count=0,
                now=now,
            )
        ],
        [_row_attempt(attempt_id, session_id, index=1, status="ACTIVE", now=now)],
    )
    session = index.agents[0].sessions[session_id]
    before = session.all_threads()

    resolved = resolve_display_thread(session, None)

    assert resolved is not None
    assert resolved.id == thread_id
    assert session.all_threads() == before
    assert len(session.all_threads()) == 1


def test_archive_cache_paths_are_three_levels_deep(tmp_path: Path) -> None:
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path
    cache = ArchiveWorkspaceCache(_manager=ws_mgr)
    agent = Agent(name="cache-agent", config=CONFIG)
    session = Session(agent_id=agent.id, name="cache-session", config=CONFIG)

    for path in (cache.session_dir(agent, session), cache.agent_dir(agent)):
        assert len(path.relative_to(tmp_path).parts) == 3


async def test_archive_cache_degrades_without_gitea(tmp_path: Path) -> None:
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    try:
        ws_mgr = GitWorkspaceManager()
        ws_mgr.workspace_root = tmp_path
        reset_workspace_manager(ws_mgr)
        cache = ArchiveWorkspaceCache(_manager=ws_mgr)
        agent = Agent(name="degraded-agent", config=CONFIG)
        session = Session(agent_id=agent.id, name="degraded-session", config=CONFIG)

        dirs = await cache.ensure(agent, session, agent_archived=True)
        assert dirs.available is False
        assert dirs.reason is not None
        assert dirs.data_dir == dirs.session_dir / "data"
        assert dirs.artifacts_dir == dirs.session_dir / "artifacts"
    finally:
        reset_workspace_manager(None)
        monkeypatch.undo()


async def test_load_thread_events_is_idempotent(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    fixture, _client = archive_env
    index = build_archive_graph(
        fixture.agent_rows, fixture.session_rows, fixture.thread_rows, fixture.attempt_rows
    )
    agent = index.find_agent(fixture.archived_agent_id)
    assert agent is not None
    session = agent.sessions[fixture.archived_session_id]

    await load_thread_events(session, fixture.archived_thread_id)
    thread = session.all_threads()[fixture.archived_thread_id]
    first = len(thread.events)
    assert first == 2
    assert thread.events_loaded is True

    await asyncio.sleep(0)
    await load_thread_events(session, fixture.archived_thread_id)
    assert len(thread.events) == first


async def test_archiving_preserves_pinned_and_archive_tree_echoes_it(
    archive_env: tuple[ArchivedFixture, AsyncClient],
) -> None:
    """Archiving never clears ``pinned`` (D1); /archive/tree echoes the flag."""
    fixture, client = archive_env

    # The seeded archived session was pinned before archiving; the flag survived.
    res = await client.get("/api/v-alpha/archive/tree")
    assert res.status_code == 200
    by_id = {node["id"]: node for node in res.json()}
    archived_sessions = {s["id"]: s for s in by_id[str(fixture.archived_agent_id)]["sessions"]}
    assert archived_sessions[str(fixture.archived_session_id)]["pinned"] is True
    assert archived_sessions[str(fixture.archived_session_id)]["archived"] is True
    # Sessions without the flag echo False.
    live_sessions = {s["id"]: s for s in by_id[str(fixture.live_agent_id)]["sessions"]}
    assert live_sessions[str(fixture.live_session_id)]["pinned"] is False

    # End-to-end: pin a live session in SQL, archive it, flag must survive in SQL.
    repo = SqlPersistenceRepository()
    active_id = fixture.active_session_id
    async with repo.db.transaction() as conn:
        await repo.update_session_pinned(
            conn, session_id=active_id, pinned=True, touched_at=datetime.now(UTC)
        )
    res = await client.post(
        f"/api/v-alpha/agent/{fixture.live_agent_id}/session/{active_id}/archive"
    )
    assert res.status_code == 204
    async with repo.db.connection() as conn:
        from seamus.persistence.db.tables import sessions_table

        row = (
            await conn.execute(sessions_table.select().where(sessions_table.c.id == active_id))
        ).first()
    assert row is not None
    assert dict(row._mapping)["archived"] is True
    assert dict(row._mapping)["pinned"] is True

    # Hydration of the archived graph keeps the pinned flag too.
    index = await load_archive_index(repo)
    hydrated_session = next(
        s for a in index.agents for s in a.sessions.values() if s.id == active_id
    )
    assert hydrated_session.pinned is True
