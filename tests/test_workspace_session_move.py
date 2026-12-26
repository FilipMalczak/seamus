"""Tests for relocating a session's workspace and Gitea repos between agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
from seamus.domain.entities import Agent, Session
from seamus.persistence.workspace import GitWorkspaceError, GitWorkspaceManager


@pytest.fixture
def agent_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceProvider.OPENAI,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-test-key",
        ),
        model_name="openai/gpt-oss-120b",
    )


def _manager(tmp_path: Path, *, enabled: bool, client: Any = None) -> GitWorkspaceManager:
    from seamus.persistence.config import PersistenceSettings

    return GitWorkspaceManager(
        settings=PersistenceSettings(workspace_dir=tmp_path / "workspaces", enabled=enabled),
        client=client if client is not None else MagicMock(),
    )


def _seeded_session_dir(manager: GitWorkspaceManager, agent: Agent, session: Session) -> Path:
    session_dir = manager.get_session_workspace_path(agent.id, session.id)
    (session_dir / "data").mkdir(parents=True)
    (session_dir / "data" / "notes.txt").write_text("payload\n", encoding="utf-8")
    return session_dir


def test_move_relocates_workspace_without_gitea(tmp_path: Path, agent_config: AgentConfig) -> None:
    """With persistence disabled the move is a guarded local directory relocation."""
    manager = _manager(tmp_path, enabled=False)
    source = Agent(name="source-agent", config=agent_config)
    target = Agent(name="target-agent", config=agent_config)
    session = source.create_session(name="movable")
    src_dir = _seeded_session_dir(manager, source, session)

    new_dir = manager.move_session_between_agents(session, source_agent=source, target_agent=target)

    assert new_dir == manager.get_session_workspace_path(target.id, session.id)
    assert not src_dir.exists()
    assert (new_dir / "data" / "notes.txt").read_text() == "payload\n"


def test_move_refuses_to_nest_when_both_directories_exist(
    tmp_path: Path, agent_config: AgentConfig
) -> None:
    manager = _manager(tmp_path, enabled=False)
    source = Agent(name="source-agent", config=agent_config)
    target = Agent(name="target-agent", config=agent_config)
    session = source.create_session(name="movable")
    _seeded_session_dir(manager, source, session)
    dst_dir = manager.get_session_workspace_path(target.id, session.id)
    dst_dir.mkdir(parents=True)

    with pytest.raises(GitWorkspaceError, match="refusing to nest"):
        manager.move_session_between_agents(session, source_agent=source, target_agent=target)


def test_move_transfers_repos_after_closing_sync_pr(
    tmp_path: Path, agent_config: AgentConfig
) -> None:
    """Every session repo transfers to the target org; the Sync PR closes first."""
    order: list[str] = []
    client = MagicMock()
    client.transfer_repo.return_value = True

    manager = _manager(tmp_path, enabled=True, client=client)
    source = Agent(name="source-agent", config=agent_config)
    target = Agent(name="target-agent", config=agent_config)
    session = source.create_session(name="movable")
    _seeded_session_dir(manager, source, session)
    fork_name = f"project-repo-abc12345-{session.id.hex[:8]}"
    client.list_org_repos.return_value = [{"name": "agent"}, {"name": fork_name}]

    def _record_close(*_args: Any, **_kwargs: Any) -> bool:
        order.append("close_sync_pr")
        return True

    def _record_transfer(repo_name: str, owner: str, new_owner: str) -> bool:
        order.append(f"transfer:{repo_name}:{owner}:{new_owner}")
        return True

    manager.close_sync_pr = _record_close  # type: ignore[method-assign]
    client.transfer_repo.side_effect = _record_transfer

    manager.move_session_between_agents(session, source_agent=source, target_agent=target)

    source_org = f"agent-{source.id.hex}"
    target_org = f"agent-{target.id.hex}"
    assert order == [
        "close_sync_pr",
        f"transfer:session-{session.id}:{source_org}:{target_org}",
        f"transfer:{fork_name}:{source_org}:{target_org}",
    ]
    client.get_or_create_org.assert_called_once()
    assert client.get_or_create_org.call_args.kwargs["org_name"] == target_org
    client.update_org_avatar.assert_called_once()
    assert client.update_org_avatar.call_args.args[0] == target_org
    assert client.update_org_avatar.call_args.args[1].startswith(b"<svg")


def test_move_rolls_back_directory_when_transfer_fails(
    tmp_path: Path, agent_config: AgentConfig
) -> None:
    client = MagicMock()
    client.get_or_create_org.side_effect = RuntimeError("gitea unavailable")
    manager = _manager(tmp_path, enabled=True, client=client)
    source = Agent(name="source-agent", config=agent_config)
    target = Agent(name="target-agent", config=agent_config)
    session = source.create_session(name="movable")
    src_dir = _seeded_session_dir(manager, source, session)
    manager.close_sync_pr = lambda *a, **k: True  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="gitea unavailable"):
        manager.move_session_between_agents(session, source_agent=source, target_agent=target)

    assert (src_dir / "data" / "notes.txt").exists()
    assert not manager.get_session_workspace_path(target.id, session.id).exists()


def test_movable_repos_include_only_this_sessions_forks(
    tmp_path: Path, agent_config: AgentConfig
) -> None:
    client = MagicMock()
    session_id = uuid4()
    other_session_id = uuid4()
    client.list_org_repos.return_value = [
        {"name": "agent"},
        {"name": f"project-alpha-11111111-{session_id.hex[:8]}"},
        {"name": f"project-beta-22222222-{other_session_id.hex[:8]}"},
    ]
    manager = _manager(tmp_path, enabled=True, client=client)

    repos = manager.get_movable_session_repos("agent-abc", session_id)

    assert repos == [
        f"session-{session_id}",
        f"project-alpha-11111111-{session_id.hex[:8]}",
    ]
