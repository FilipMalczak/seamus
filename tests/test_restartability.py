"""Comprehensive unit and integration tests for Seamus restartability and crash resilience."""

from __future__ import annotations

import asyncio
import json
import mmap
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.graph import MessagesState, StateGraph
from opensandbox.exceptions.sandbox import SandboxApiException, SandboxError

from seamus.config.models import (
    AgentConfig,
    ExternalRepositoryConfig,
    InferenceConfig,
    InferenceFormat,
)
from seamus.domain.entities import Agent, Session
from seamus.harness.messages import aggregate_events_to_chat_messages
from seamus.harness.sandbox import SeamusOpenSandboxBackend
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.persistence import (
    GitCheckpointSaver,
    GitWorkspaceManager,
    PersistenceSettings,
    atomic_write_json,
    extract_readable_messages,
    reconstruct_agui_events_from_messages,
    resolve_checkpoint_messages,
    sweep_temp_files,
    sweep_workspace_stale_locks,
)
from seamus.persistence.atomic import TEMP_FILE_MARKER
from seamus.persistence.external_repo import ExternalRepositoryManager
from seamus.vault.client import VaultClient
from seamus.vault.models import VaultSettings


def _test_agent_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            format=InferenceFormat.OPENAI,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-test-key",
        ),
        model_name="openai/gpt-oss-120b",
    )


def _init_local_git_env(tmp_path: Path) -> tuple[GitWorkspaceManager, MagicMock, Path]:
    bare_root = tmp_path / "remotes"
    bare_root.mkdir(parents=True, exist_ok=True)
    ws_root = tmp_path / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)

    settings = PersistenceSettings(
        gitea_url="http://localhost:3001",
        gitea_admin_user="seamus",
        gitea_admin_password="secret",
        workspace_dir=ws_root,
        enabled=True,
    )
    mock_client = MagicMock()
    mock_client.is_healthy.return_value = True

    def get_bare(owner: str | None, repo_name: str) -> Path:
        org = owner or "seamus"
        bare = bare_root / org / f"{repo_name}.git"
        if not bare.exists():
            bare.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)
        return bare

    def fake_clone_url(repo_name: str, owner: str | None = None) -> str:
        return str(get_bare(owner, repo_name))

    def fake_fork(
        source_owner: str,
        source_repo: str,
        target_org: str,
        fork_name: str,
        default_branch: str = "main",
    ) -> dict[str, Any]:
        src = get_bare(source_owner, source_repo)
        dst = bare_root / target_org / f"{fork_name}.git"
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "clone", "--bare", str(src), str(dst)], check=True)
        return {"name": fork_name}

    def fake_get_repo(repo_name: str, owner: str | None = None) -> dict[str, Any] | None:
        org = owner or "seamus"
        candidate = bare_root / org / f"{repo_name}.git"
        return {"name": repo_name} if candidate.exists() else None

    mock_client.get_authenticated_clone_url.side_effect = fake_clone_url
    mock_client.fork_repo.side_effect = fake_fork
    mock_client.get_repo.side_effect = fake_get_repo
    mock_client.get_or_create_org.return_value = {"username": "org"}
    mock_client.get_or_create_repo.side_effect = lambda repo_name, **kw: {
        "name": get_bare(kw.get("owner"), repo_name).stem
    }
    mock_client.list_branches.return_value = []

    manager = GitWorkspaceManager(settings=settings, client=mock_client)
    return manager, mock_client, bare_root


def test_atomic_write_preserves_open_mmap_inode_and_sweeps_orphans(tmp_path: Path) -> None:
    """Atomic write swaps directory entries without truncating mmap'd inodes (SIGBUS defense)."""
    target = tmp_path / "checkpoints.json"
    initial_payload = {"data": "A" * 65536}
    atomic_write_json(target, initial_payload)

    with target.open("rb") as reader:
        old_inode = target.stat().st_ino
        mapped = mmap.mmap(reader.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            # Overwrite with a much smaller file while mmap is active on the old inode
            atomic_write_json(target, {"data": "tiny"})
            new_inode = target.stat().st_ino
            assert new_inode != old_inode
            # Reading the end of the old mmap must NEVER raise SIGBUS or ValueError
            tail_bytes = mapped[-64:]
            assert b"AAAA" in tail_bytes
        finally:
            mapped.close()

    assert json.loads(target.read_text(encoding="utf-8")) == {"data": "tiny"}

    # Simulate orphaned crash temp files and stale git lock
    repo_dir = tmp_path / "repo"
    (repo_dir / ".git").mkdir(parents=True)
    stale_lock = repo_dir / ".git" / "index.lock"
    stale_lock.write_text("lock", encoding="utf-8")
    orphan_tmp = repo_dir / f".events.json{TEMP_FILE_MARKER}99999.1.deadbeef"
    orphan_tmp.write_text("{partial", encoding="utf-8")

    removed_locks = sweep_workspace_stale_locks(tmp_path)
    assert removed_locks == 1
    assert not stale_lock.exists()
    assert not orphan_tmp.exists()
    assert sweep_temp_files(tmp_path) == 0


@pytest.mark.asyncio
async def test_concurrent_checkpoint_aput_and_aput_writes_no_sigbus(tmp_path: Path) -> None:
    """Concurrent aput, aput_writes, and event flushes serialize cleanly with zero corruption."""
    manager, _mock_client, _bare = _init_local_git_env(tmp_path)
    cfg = _test_agent_config()
    agent = Agent(name="stress-agent", config=cfg)
    manager.initialize_agent_repo(agent)
    session = Session(agent_id=agent.id, name="stress-session", config=cfg)
    thread = session.create_thread(name="t1")
    session_dir = manager.create_session_workspace(session, agent)

    saver = GitCheckpointSaver(
        agent_id=agent.id,
        session_id=session.id,
        workspace_manager=manager,
        session=session,
    )
    run_cfg: RunnableConfig = {"configurable": {"thread_id": thread.id.hex, "checkpoint_ns": ""}}
    large_blob = "X" * 120_000

    async def writer_put(step: int) -> None:
        cp = empty_checkpoint()
        cp["channel_values"] = {
            "messages": [
                HumanMessage(content=f"prompt-{step}-{large_blob}", id=f"u-{step}"),
                AIMessage(content=f"answer-{step}", id=f"a-{step}"),
            ]
        }
        thread.append_event({"type": "TEXT_MESSAGE_START", "message_id": f"a-{step}"})
        await saver.aput(run_cfg, cp, {"source": "loop", "step": step}, {})

    async def writer_pending(step: int) -> None:
        write_cfg: RunnableConfig = {
            "configurable": {
                "thread_id": thread.id.hex,
                "checkpoint_ns": "",
                "checkpoint_id": f"cp-{step}",
            }
        }
        await saver.aput_writes(
            write_cfg,
            [("messages", [AIMessage(content=f"delta-{step}", id=f"d-{step}")])],
            task_id=f"task-{step}",
        )

    await asyncio.gather(
        *(writer_put(i) for i in range(6)),
        *(writer_pending(i) for i in range(12)),
    )

    # Verify SQL checkpoints & writes exist while no legacy files or lock artifacts remain.
    assert await saver._sql_saver.count_thread_checkpoints_sql(thread.id) >= 6
    saver2 = GitCheckpointSaver(
        agent_id=agent.id,
        session_id=session.id,
        workspace_manager=manager,
        session=session,
    )
    restored = await saver2.aget_tuple(run_cfg)
    assert restored is not None
    assert not list(session_dir.rglob(f"*{TEMP_FILE_MARKER}*"))
    assert not list((session_dir / ".git").rglob("*.lock"))


def test_delta_snapshot_resolution_agui_reconstruction_and_checkpoint_rewind(
    tmp_path: Path,
) -> None:
    """Verify >55-step _DeltaSnapshot decoding, AG-UI reconstruction, and branch rewind."""
    manager, _mock_client, _bare = _init_local_git_env(tmp_path)
    cfg = _test_agent_config()
    agent = Agent(name="delta-agent", config=cfg)
    manager.initialize_agent_repo(agent)
    session = Session(agent_id=agent.id, name="delta-session", config=cfg)
    thread = session.create_thread(name="t1")
    manager.create_session_workspace(session, agent)

    saver = GitCheckpointSaver(
        agent_id=agent.id,
        session_id=session.id,
        workspace_manager=manager,
        session=session,
    )

    def model_node(state: MessagesState) -> dict[str, Any]:
        msgs = state["messages"]
        last = msgs[-1]
        step = len(msgs)
        if isinstance(last, HumanMessage) and last.content == "run-tool-turn":
            return {
                "messages": [
                    AIMessage(
                        content="",
                        id="ai-tool-req",
                        additional_kwargs={"reasoning_content": "Need to inspect files first."},
                        tool_calls=[{"name": "ls", "args": {"path": "/workspace"}, "id": "tc-55"}],
                    )
                ]
            }
        if isinstance(last, ToolMessage):
            return {
                "messages": [
                    AIMessage(
                        content="Inspected workspace successfully.",
                        id="ai-tool-final",
                        additional_kwargs={"reasoning_content": "Tool output looks clean."},
                    )
                ]
            }
        return {"messages": [AIMessage(content=f"ack-{step}", id=f"ai-{step}")]}

    def tools_node(state: MessagesState) -> dict[str, Any]:
        last_ai = state["messages"][-1]
        assert isinstance(last_ai, AIMessage)
        tc = last_ai.tool_calls[0]
        return {
            "messages": [
                ToolMessage(content="notes/\nreport.md", tool_call_id=tc["id"], id="tm-55")
            ]
        }

    def route_after_model(state: MessagesState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "tools"
        return "__end__"

    builder = StateGraph(MessagesState)
    builder.add_node("model", model_node)
    builder.add_node("tools", tools_node)
    builder.set_entry_point("model")
    builder.add_conditional_edges("model", route_after_model)
    builder.add_edge("tools", "model")
    graph = builder.compile(checkpointer=saver)

    lg_cfg: RunnableConfig = {"configurable": {"thread_id": thread.id.hex}}
    # Push past the 50-step _DeltaSnapshot boundary!
    for idx in range(54):
        graph.invoke({"messages": [HumanMessage(content=f"msg-{idx}", id=f"hu-{idx}")]}, lg_cfg)
    graph.invoke({"messages": [HumanMessage(content="run-tool-turn", id="hu-tool")]}, lg_cfg)

    # 1. Verify fresh saver reloads decoded messages cleanly from SQL (never role='unknown')
    reloaded_saver = GitCheckpointSaver(
        agent_id=agent.id,
        session_id=session.id,
        workspace_manager=manager,
        session=session,
    )
    resolved = resolve_checkpoint_messages(reloaded_saver, thread.id.hex)
    assert len(resolved) == 112
    latest_tuple = reloaded_saver.get_tuple(lg_cfg)
    assert latest_tuple is not None
    extracted = extract_readable_messages(
        latest_tuple.checkpoint, saver=reloaded_saver, config=latest_tuple.config
    )
    assert len(extracted) == 112
    assert all(m["role"] != "unknown" for m in extracted)
    assert extracted[-1]["content"] == "Inspected workspace successfully."
    assert extracted[-1]["reasoning"] == "Tool output looks clean."

    # 2. Simulate exact 231feb90 failure: events.json only had initial 3 user events + 402 error
    stale_events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "hu-0", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "hu-0", "delta": "msg-0"},
        {"type": "TEXT_MESSAGE_END", "message_id": "hu-0"},
    ]
    reconciled, changed = reconstruct_agui_events_from_messages(
        resolved,
        stale_events,
        thread_id=thread.id.hex,
        error_message="Error code: 402 - Insufficient credits",
    )
    assert changed is True
    chat_msgs = aggregate_events_to_chat_messages(reconciled)
    assert len(chat_msgs) >= 109
    assert chat_msgs[0].id == "hu-0"
    assert chat_msgs[-2].text == "Inspected workspace successfully."
    assert any(tc.id == "tc-55" and tc.status == "done" for tc in (chat_msgs[-2].toolCalls or []))
    assert chat_msgs[-1].runError is not None
    assert "402" in chat_msgs[-1].runError.message
    assert getattr(reconciled[-1], "type", None) == "RUN_ERROR"

    # 3. Verify rewind_thread_to_events before tool result lands on pending ('tools',) node!
    idx_before_tool_res = next(
        i
        for i, ev in enumerate(reconciled)
        if getattr(ev, "type", None) == "TOOL_CALL_RESULT"
        and getattr(ev, "tool_call_id", None) == "tc-55"
    )
    branch_before_tool_id = uuid4().hex
    reloaded_saver.copy_thread(thread.id.hex, branch_before_tool_id)
    reloaded_saver.rewind_thread_to_events(branch_before_tool_id, reconciled[:idx_before_tool_res])
    rewound_graph = builder.compile(checkpointer=reloaded_saver)
    state_before_tool = rewound_graph.get_state(
        {"configurable": {"thread_id": branch_before_tool_id}}
    )
    assert tuple(state_before_tool.next) == ("tools",)
    assert len(state_before_tool.values["messages"]) == 110

    # Verify rewind_thread_to_events after tool result lands on pending ('model',) node!
    branch_after_tool_id = uuid4().hex
    reloaded_saver.copy_thread(thread.id.hex, branch_after_tool_id)
    reloaded_saver.rewind_thread_to_events(
        branch_after_tool_id, reconciled[: idx_before_tool_res + 1]
    )
    state_after_tool = rewound_graph.get_state(
        {"configurable": {"thread_id": branch_after_tool_id}}
    )
    assert tuple(state_after_tool.next) == ("model",)
    assert len(state_after_tool.values["messages"]) == 111


def test_nested_git_directories_in_data_never_halt_checkpoint_commits(tmp_path: Path) -> None:
    """Corrupt and unborn nested .git directories in data/ never abort git add -A."""
    manager, _mock_client, _bare = _init_local_git_env(tmp_path)
    cfg = _test_agent_config()
    agent = Agent(name="lean-agent", config=cfg)
    manager.initialize_agent_repo(agent)
    session = Session(agent_id=agent.id, name="lean-session", config=cfg)
    thread = session.create_thread(name="t1")
    session_dir = manager.create_session_workspace(session, agent)

    # 1. Corrupt half-created .git directory inside a non-ignored subproject
    corrupt_pkg = session_dir / "data" / "subproj" / "vendor" / "Qq"
    (corrupt_pkg / ".git" / "objects").mkdir(parents=True)
    (corrupt_pkg / "Qq.lean").write_text("-- cached pkg", encoding="utf-8")

    # 2. Unborn git repository (git init with zero commits)
    unborn_repo = session_dir / "data" / "scratch-repo"
    unborn_repo.mkdir(parents=True)
    subprocess.run(["git", "init", str(unborn_repo)], check=True)
    (unborn_repo / "draft.txt").write_text("unborn", encoding="utf-8")

    # 3. Valid deliverable only (agent/state/ is no longer written or tracked in Git)
    deliverable = session_dir / "data" / "pythagoras-thales" / "Basic.lean"
    deliverable.parent.mkdir(parents=True)
    deliverable.write_text("theorem thales : True := trivial\n", encoding="utf-8")

    assert manager.commit_local_data_changes(agent.id, session.id, thread.id) is not None
    tracked = subprocess.check_output(
        ["git", "-C", str(session_dir), "ls-files"], text=True
    ).splitlines()
    assert "data/pythagoras-thales/Basic.lean" in tracked
    assert not any(p.startswith("agent/state/") for p in tracked)


def test_hydrate_from_gitea_is_empty_404_fallback_and_zero_phantom_sessions(
    tmp_path: Path,
) -> None:
    """When Gitea /raw/ returns 404 (is_empty), legacy Git repos still hydrate via clone."""
    manager, mock_client, _bare = _init_local_git_env(tmp_path)
    cfg = _test_agent_config()
    agent = Agent(name="hound-agent", config=cfg)
    agent_dir = manager.initialize_agent_repo(agent)
    session = Session(agent_id=agent.id, name="original-session", config=cfg)
    thread = session.create_thread(name="t1")
    session_dir = manager.create_session_workspace(session, agent)

    # Seed pre-0088 legacy files directly in Git repos & push to bare remotes (404 fallback)
    (agent_dir / "agent" / "config").mkdir(parents=True, exist_ok=True)
    (agent_dir / "agent" / "config" / "config.json").write_text(
        json.dumps(
            {
                "id": str(agent.id),
                "name": agent.name,
                "created_at": agent.created_at.isoformat(),
                "config": cfg.model_dump(mode="json"),
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(agent_dir), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(agent_dir), "commit", "-m", "legacy agent cfg"], check=True)
    subprocess.run(["git", "-C", str(agent_dir), "push", "origin", "main"], check=True)

    legacy_t_dir = session_dir / "agent" / "state" / "threads" / str(thread.id)
    legacy_t_dir.mkdir(parents=True, exist_ok=True)
    (legacy_t_dir / "events.json").write_text(
        json.dumps(
            [
                {"type": "TEXT_MESSAGE_START", "message_id": "u1", "role": "user"},
                {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u1", "delta": "Prove Thales"},
                {"type": "TEXT_MESSAGE_END", "message_id": "u1"},
            ]
        ),
        encoding="utf-8",
    )
    (session_dir / "agent" / "config").mkdir(parents=True, exist_ok=True)
    (session_dir / "agent" / "config" / "config.json").write_text(
        json.dumps(
            {
                "id": str(session.id),
                "name": session.name,
                "created_at": session.created_at.isoformat(),
                "config": cfg.model_dump(mode="json"),
                "threads": [
                    {"id": str(thread.id), "name": thread.name, "mode": "chat", "is_open": True}
                ],
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(session_dir), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(session_dir), "commit", "-m", "legacy session cfg"], check=True
    )
    subprocess.run(["git", "-C", str(session_dir), "push", "origin", "main"], check=True)

    # Wipe local session clone so hydration MUST recover when Gitea /raw/ returns None (404)!
    import shutil

    shutil.rmtree(session_dir)
    shutil.rmtree(agent_dir)

    org_name = manager.get_agent_org_name(agent.id)
    mock_client.list_orgs.return_value = [{"name": org_name}]
    mock_client.list_org_repos.return_value = [
        {"name": "agent", "archived": False},
        {"name": f"session-{session.id}", "archived": False},
    ]
    # Simulate Gitea's stale is_empty=true bug returning None on all REST /raw/ calls!
    mock_client.get_file_content.return_value = None

    store = HarnessStore()
    with patch("seamus.harness.store.get_workspace_manager", return_value=manager):
        store.hydrate_from_gitea()

    assert agent.id in store._agents
    hydrated_agent = store._agents[agent.id]
    assert list(hydrated_agent.sessions.keys()) == [session.id]
    hydrated_thread = hydrated_agent.sessions[session.id].threads[thread.id]
    assert len(hydrated_thread.events) == 3

    # Even if a session-* repo is genuinely empty/unreadable, NEVER fabricate a phantom session!
    broken_agent_id = uuid4()
    broken_session_id = uuid4()
    mock_client.list_orgs.return_value = [{"name": f"agent-{broken_agent_id.hex}"}]
    mock_client.list_org_repos.return_value = [
        {"name": "agent", "archived": False},
        {"name": f"session-{broken_session_id}", "archived": False},
    ]
    mock_client.get_file_content.side_effect = lambda repo, branch, path, owner=None: (
        json.dumps(
            {
                "id": str(broken_agent_id),
                "name": "broken-session-agent",
                "created_at": "2026-11-25T19:00:00Z",
                "config": cfg.model_dump(),
            }
        )
        if repo == "agent"
        else None
    )

    store2 = HarnessStore()
    with patch("seamus.harness.store.get_workspace_manager", return_value=manager):
        store2.hydrate_from_gitea()

    assert broken_agent_id in store2._agents
    assert len(store2._agents[broken_agent_id].sessions) == 0


def test_staggered_wakeup_hydration_retry_and_unpushed_commit_sync(tmp_path: Path) -> None:
    """Store retries hydration once Gitea becomes healthy and pushes offline local commits."""
    manager, mock_client, bare_root = _init_local_git_env(tmp_path)
    cfg = _test_agent_config()
    agent = Agent(name="staggered-agent", config=cfg)
    agent_dir = manager.initialize_agent_repo(agent)
    session = Session(agent_id=agent.id, name="staggered-session", config=cfg)
    thread = session.create_thread(name="t1")
    session_dir = manager.create_session_workspace(session, agent)

    # Seed legacy agent/session config files for fallback Gitea hydration test
    (agent_dir / "agent" / "config").mkdir(parents=True, exist_ok=True)
    (agent_dir / "agent" / "config" / "config.json").write_text(
        json.dumps(
            {
                "id": str(agent.id),
                "name": agent.name,
                "created_at": agent.created_at.isoformat(),
                "config": cfg.model_dump(mode="json"),
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(agent_dir), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(agent_dir), "commit", "-m", "legacy agent cfg"], check=True)
    subprocess.run(["git", "-C", str(agent_dir), "push", "origin", "main"], check=True)

    (session_dir / "agent" / "config").mkdir(parents=True, exist_ok=True)
    (session_dir / "agent" / "config" / "config.json").write_text(
        json.dumps(
            {
                "id": str(session.id),
                "name": session.name,
                "created_at": session.created_at.isoformat(),
                "config": cfg.model_dump(mode="json"),
                "threads": [
                    {"id": str(thread.id), "name": thread.name, "mode": "chat", "is_open": True}
                ],
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(session_dir), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(session_dir), "commit", "-m", "legacy session cfg"], check=True
    )
    subprocess.run(["git", "-C", str(session_dir), "push", "origin", "main"], check=True)

    # Simulate Gitea going offline while agent creates a local deliverable commit
    (session_dir / "data" / "offline_note.md").write_text("# Created while Gitea down\n")
    orig_clone_url = mock_client.get_authenticated_clone_url.side_effect
    subprocess.run(
        [
            "git",
            "-C",
            str(session_dir),
            "remote",
            "set-url",
            "origin",
            "http://127.0.0.1:1/dead.git",
        ],
        check=True,
    )
    # Local commit succeeds without raising even though origin is unreachable!
    assert manager.commit_local_data_changes(agent.id, session.id, thread.id) is not None

    # Restore valid remote URL and verify sync_unpushed_local_commits pushes it when Gitea wakes up
    real_remote = orig_clone_url(
        f"session-{session.id}", owner=manager.get_agent_org_name(agent.id)
    )
    subprocess.run(
        ["git", "-C", str(session_dir), "remote", "set-url", "origin", real_remote],
        check=True,
    )

    # Start backend while Gitea is unhealthy (piece-by-piece wakeup)
    mock_client.is_healthy.return_value = False
    org_name = manager.get_agent_org_name(agent.id)
    mock_client.list_orgs.return_value = [{"name": org_name}]
    mock_client.list_org_repos.return_value = [
        {"name": "agent", "archived": False},
        {"name": f"session-{session.id}", "archived": False},
    ]
    mock_client.get_file_content.return_value = None

    with patch("seamus.harness.store.get_workspace_manager", return_value=manager):
        reset_harness_store(None)
        boot_store = get_harness_store()
        assert boot_store._hydrated is False
        assert boot_store.list_agents() == []

        # Now Gitea comes online! Next get_harness_store() syncs offline commits & hydrates!
        mock_client.is_healthy.return_value = True
        ready_store = get_harness_store()
        assert ready_store._hydrated is True
        assert len(ready_store.list_agents()) == 1
        assert session.id in ready_store.list_agents()[0].sessions

    bare_session_repo = bare_root / org_name / f"session-{session.id}.git"
    bare_files = subprocess.check_output(
        ["git", f"--git-dir={bare_session_repo}", "ls-tree", "-r", "--name-only", "main"],
        text=True,
    ).splitlines()
    assert "data/offline_note.md" in bare_files
    reset_harness_store(None)


def test_external_repo_409_fallback_with_master_branch_and_branch_restore(tmp_path: Path) -> None:
    """409 multi-fork empty repo with branch='master' seeds cleanly and restores snapshots."""
    _ws_mgr, mock_client, bare_root = _init_local_git_env(tmp_path)
    ext_mgr = ExternalRepositoryManager(
        workspace_root=tmp_path / "workspaces",
        settings=PersistenceSettings(
            gitea_url="http://localhost:3001",
            gitea_admin_user="seamus",
            gitea_admin_password="secret",
            workspace_dir=tmp_path / "workspaces",
            enabled=True,
        ),
        client=mock_client,
    )

    # Seed upstream mirror with a 'master' branch (NOT 'main'!)
    repo_cfg = ExternalRepositoryConfig(
        id="seamus-repo",
        url="https://github.com/example/seamus.git",
        branch="master",
    )
    mirror_name = ext_mgr.get_mirror_repo_name(repo_cfg.url)
    mirror_bare = bare_root / "mirrors" / f"{mirror_name}.git"
    mirror_bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", "-b", "master", str(mirror_bare)], check=True)

    seed_clone = tmp_path / "seed_upstream"
    subprocess.run(["git", "clone", str(mirror_bare), str(seed_clone)], check=True)
    subprocess.run(["git", "-C", str(seed_clone), "checkout", "-B", "master"], check=True)
    subprocess.run(["git", "-C", str(seed_clone), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(seed_clone), "config", "user.email", "t@t.local"], check=True)
    (seed_clone / "README.md").write_text("# Master branch repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(seed_clone), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(seed_clone), "commit", "-m", "init master"], check=True)
    subprocess.run(["git", "-C", str(seed_clone), "push", "-u", "origin", "master"], check=True)

    mock_client.list_branches.side_effect = lambda repo_name, owner=None: (
        ["master"] if repo_name == mirror_name else []
    )

    agent_id = uuid4()
    s1_id = uuid4()
    s2_id = uuid4()

    # Provision session 1 (normal fork) and capture a working-copy checkpoint with edits
    wc1 = ext_mgr.provision_session_working_copy(agent_id, s1_id, repo_cfg, "seamus")
    (wc1 / "README.md").write_text("# Modified in session 1\n", encoding="utf-8")
    (wc1 / "untracked.py").write_text("VALUE = 42\n", encoding="utf-8")
    rec = ext_mgr.checkpoint_working_copy(agent_id, s1_id, repo_cfg, "seamus", "cp-1")

    # Simulate Gitea 409 multi-fork fallback for session 2: creates an EMPTY bare repo on 'main'!
    def fork_409_empty(
        source_owner: str,
        source_repo: str,
        target_org: str,
        fork_name: str,
        default_branch: str = "main",
    ) -> dict[str, Any]:
        dst = bare_root / target_org / f"{fork_name}.git"
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Deliberately initialize unborn HEAD -> main (exact Gitea 409 fallback behavior)
        subprocess.run(["git", "init", "--bare", "-b", "main", str(dst)], check=True)
        return {"name": fork_name}

    mock_client.fork_repo.side_effect = fork_409_empty

    wc2 = ext_mgr.restore_working_copy_checkpoint(agent_id, s2_id, rec, parent_session_id=s1_id)
    assert (wc2 / "README.md").read_text(encoding="utf-8") == "# Modified in session 1\n"
    assert (wc2 / "untracked.py").read_text(encoding="utf-8") == "VALUE = 42\n"


@pytest.mark.asyncio
async def test_sandbox_dead_container_recovery_and_vault_unseal_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sandbox recovers from stopped/dead execd errors, and VaultClient retries transient 503s."""
    # 1. Dead/stopped container returning 502 proxy error triggers zombie destroy + fresh sandbox
    zombie_sbx = MagicMock()
    zombie_sbx.id = "zombie-sbx"
    zombie_sbx.commands.run.side_effect = SandboxApiException(
        message="Failed to proxy to execd: connection refused",
        status_code=502,
        error=SandboxError(code="PROXY_ERROR", message="execd connection refused"),
    )

    fresh_exec = MagicMock()
    fresh_exec.logs.stdout = [MagicMock(text="recovered")]
    fresh_exec.logs.stderr = []
    fresh_exec.exit_code = 0
    fresh_sbx = MagicMock()
    fresh_sbx.id = "fresh-sbx"
    fresh_sbx.commands.run.return_value = fresh_exec

    create_calls = 0

    def flaky_create(*args: Any, **kwargs: Any) -> Any:
        nonlocal create_calls
        create_calls += 1
        if create_calls == 1:
            raise httpx.ConnectError("opensandbox restarting")
        return fresh_sbx

    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", flaky_create)
    monkeypatch.setattr("seamus.harness.sandbox.time.sleep", lambda _s: None)

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=zombie_sbx,
    )
    res = backend.execute("echo recovered")
    assert res.output == "recovered"
    zombie_sbx.destroy.assert_called_once()
    assert create_calls == 2

    # 2. VaultClient retries through transient 503 (OpenBao unsealing) and succeeds
    token_file = tmp_path / "root_token"
    token_file.write_text("s.root\n", encoding="utf-8")
    attempts = 0

    def vault_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, json={"errors": ["Vault is sealed"]})
        return httpx.Response(
            200,
            json={"data": {"data": {"value": "sk-live"}, "metadata": {"version": 1}}},
        )

    transport = httpx.MockTransport(vault_handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://openbao:8200") as aclient:
        vc = VaultClient(
            settings=VaultSettings(
                base_url="http://openbao:8200",
                external_url="http://localhost:8200",
                token_file=token_file,
            ),
            client=aclient,
            max_retries=4,
        )
        secret_val = await vc.get_secret_field("/api-key/openrouter", "value")
        assert secret_val == "sk-live"
        assert attempts == 3
