"""Tests for moving sessions between agents and persisting manual session order."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
from seamus.domain.entities import Agent, AgentStatus, Session
from seamus.domain.resolution import EntityNotFoundError
from seamus.harness.runner import (
    SessionBusyError,
    get_runner_registry,
    reset_runner_registry,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.workspace import get_workspace_manager, reset_workspace_manager


def _config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceProvider.STEERABLE,
            base_url="http://steerable",
            credential="sk-test-key",
        ),
        model_name="test-model",
    )


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    reset_runner_registry()
    reset_workspace_manager(None)
    created = HarnessStore()
    reset_harness_store(created)
    yield created
    reset_runner_registry()
    reset_harness_store(None)


def _mock_workspace_manager() -> MagicMock:
    mock_ws = MagicMock()
    mock_ws.create_session_workspace.side_effect = lambda session, agent: (
        Path("/nonexistent") / str(agent.id) / str(session.id)
    )
    mock_ws.get_session_workspace_path.side_effect = lambda a_id, s_id: (
        Path("/nonexistent") / str(a_id) / str(s_id)
    )
    return mock_ws


def _two_agents(store: HarnessStore) -> tuple[Agent, Agent]:
    with patch(
        "seamus.harness.store.get_workspace_manager", return_value=_mock_workspace_manager()
    ):
        source = store.create_agent(_config(), name="source-agent")
        target = store.create_agent(_config(), name="target-agent")
    return source, target


def _create_session(store: HarnessStore, agent: Agent, name: str) -> Session:
    with patch(
        "seamus.harness.store.get_workspace_manager", return_value=_mock_workspace_manager()
    ):
        return store.create_session(str(agent.id), config=_config(), name=name)


async def _sql_session_row(session_id: UUID) -> dict[str, Any] | None:
    repo = SqlPersistenceRepository()
    _agents, sessions, _threads = await repo.load_all_active_entities()
    return next((row for row in sessions if row["id"] == session_id), None)


async def test_reorder_agents_exact_set_and_append(store: HarnessStore) -> None:
    first, second = _two_agents(store)
    assert [agent.id for agent in store.list_agents()] == [first.id, second.id]
    ordered = await store.reorder_agents_async([second.id, first.id])
    assert [agent.id for agent in ordered] == [second.id, first.id]
    assert [agent.position for agent in ordered] == [0, 1]

    for invalid in ([second.id, second.id], [second.id], [second.id, first.id, uuid4()]):
        with pytest.raises(ValueError, match="Agent order"):
            await store.reorder_agents_async(invalid)

    with patch(
        "seamus.harness.store.get_workspace_manager", return_value=_mock_workspace_manager()
    ):
        third = store.create_agent(_config(), name="third-agent")
    assert third.position == 2
    assert [agent.id for agent in store.list_agents()] == [second.id, first.id, third.id]


async def test_move_session_between_agents_reattributes_and_renames(store: HarnessStore) -> None:
    source, target = _two_agents(store)
    moved = _create_session(store, source, "movable")
    moved.position = 4
    _create_session(store, target, "movable")

    ws_mgr = get_workspace_manager()
    new_dir = Path("/nonexistent") / str(target.id) / str(moved.id)
    with patch.object(
        type(ws_mgr), "move_session_between_agents", return_value=new_dir
    ) as relocate:
        result = await store.move_session_async(str(source.id), str(moved.id), target.id)

    assert relocate.call_count == 1
    assert result is moved
    assert moved.id not in source.sessions
    assert target.sessions[moved.id] is moved
    assert moved.agent_id == target.id
    assert moved.name == "movable1"
    assert moved.custom_name == "movable1"
    assert moved.position == target.next_session_position() - 1

    row = await _sql_session_row(moved.id)
    assert row is not None
    assert row["agent_id"] == target.id
    assert row["custom_name"] == "movable1"
    assert row["position"] == moved.position


async def test_move_session_leaves_an_unconflicted_name_untouched(store: HarnessStore) -> None:
    source, target = _two_agents(store)
    auto_named = source.create_session(config=_config(), name=None)
    original_daemon_name = auto_named.daemon_name

    ws_mgr = get_workspace_manager()
    with patch.object(
        type(ws_mgr), "move_session_between_agents", return_value=Path("/nonexistent/x")
    ):
        await store.move_session_async(str(source.id), str(auto_named.id), target.id)

    assert auto_named.custom_name is None
    assert auto_named.daemon_name == original_daemon_name
    assert auto_named.name == original_daemon_name


async def test_move_refuses_busy_session_but_allows_paused(store: HarnessStore) -> None:
    source, target = _two_agents(store)
    session = _create_session(store, source, "busy")

    runner = get_runner_registry().get_runner(session, agent=source)
    task = asyncio.get_running_loop().create_task(asyncio.sleep(30))
    runner._active_task = task
    try:
        with pytest.raises(SessionBusyError, match="pause or kill it first"):
            await store.move_session_async(str(source.id), str(session.id), target.id)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    # A finished task no longer marks the session busy.
    finished = asyncio.get_running_loop().create_task(asyncio.sleep(0))
    await finished
    runner._active_task = finished
    ws_mgr = get_workspace_manager()
    with patch.object(
        type(ws_mgr), "move_session_between_agents", return_value=Path("/nonexistent/x")
    ):
        await store.move_session_async(str(source.id), str(session.id), target.id)
    assert session.agent_id == target.id


async def test_move_allows_paused_session_with_active_thread(store: HarnessStore) -> None:
    source, target = _two_agents(store)
    session = _create_session(store, source, "paused")
    session.paused = True
    session.get_open_thread().status = AgentStatus.AWAITING_LLM

    ws_mgr = get_workspace_manager()
    with patch.object(
        type(ws_mgr), "move_session_between_agents", return_value=Path("/nonexistent/x")
    ):
        await store.move_session_async(str(source.id), str(session.id), target.id)

    assert session.agent_id == target.id


async def test_move_rejects_same_agent_and_unknown_target(store: HarnessStore) -> None:
    source, _target = _two_agents(store)
    session = _create_session(store, source, "stays")

    with pytest.raises(ValueError, match="already belongs"):
        await store.move_session_async(str(source.id), str(session.id), source.id)

    with pytest.raises(EntityNotFoundError):
        await store.move_session_async(str(source.id), str(session.id), uuid4())


async def test_move_preserves_session_state(store: HarnessStore) -> None:
    source, target = _two_agents(store)
    session = _create_session(store, source, "preserved")
    config_before = session.config.model_dump(mode="json")
    head_before = session.head_attempt_id
    attempts_before = set(session.attempts)
    provenance_before = session.provenance
    lineage_before = list(session.lineage)

    ws_mgr = get_workspace_manager()
    with patch.object(
        type(ws_mgr), "move_session_between_agents", return_value=Path("/nonexistent/x")
    ):
        await store.move_session_async(str(source.id), str(session.id), target.id)

    assert session.config.model_dump(mode="json") == config_before
    assert session.head_attempt_id == head_before
    assert set(session.attempts) == attempts_before
    assert session.provenance == provenance_before
    assert session.lineage == lineage_before


async def test_move_rolls_back_and_reopens_sync_pr_on_relocation_failure(
    store: HarnessStore,
) -> None:
    source, target = _two_agents(store)
    session = _create_session(store, source, "failing")

    ws_mgr = get_workspace_manager()
    with (
        patch.object(
            type(ws_mgr),
            "move_session_between_agents",
            side_effect=RuntimeError("gitea is down"),
        ),
        pytest.raises(RuntimeError, match="gitea is down"),
    ):
        await store.move_session_async(str(source.id), str(session.id), target.id)

    assert session.agent_id == source.id
    assert session.id in source.sessions
    assert session.id not in target.sessions

    repo = SqlPersistenceRepository()
    pending = await repo.fetch_due_outbox_jobs()
    restore = [job for job in pending if job["session_id"] == session.id]
    assert restore, "a rollback must re-open the Sync PR under the source agent"
    assert restore[0]["payload_json"]["agent_id"] == str(source.id)


async def test_reorder_sessions_persists_and_validates(store: HarnessStore) -> None:
    with patch(
        "seamus.harness.store.get_workspace_manager", return_value=_mock_workspace_manager()
    ):
        agent = store.create_agent(_config(), name="ordering-agent")
    sessions = list(agent.ordered_sessions())
    assert len(sessions) == 1
    sessions.extend(_create_session(store, agent, f"s{index}") for index in range(2))
    reversed_ids = [sessions[2].id, sessions[0].id, sessions[1].id]

    await store.reorder_sessions_async(str(agent.id), reversed_ids)
    assert [s.id for s in agent.ordered_sessions()] == reversed_ids
    assert [s.position for s in sessions] == [1, 2, 0]

    repo = SqlPersistenceRepository()
    _agents, rows, _threads = await repo.load_all_active_entities()
    positions = {row["id"]: row["position"] for row in rows if row["id"] in set(reversed_ids)}
    assert positions == {sessions[2].id: 0, sessions[0].id: 1, sessions[1].id: 2}

    with pytest.raises(ValueError, match="does not match"):
        await store.reorder_sessions_async(str(agent.id), reversed_ids[:2])
    with pytest.raises(ValueError, match="duplicate"):
        await store.reorder_sessions_async(str(agent.id), [reversed_ids[0], reversed_ids[0]])
