"""Comprehensive tests for operational modes, plan mode phases, and artifacts tools."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from seamus.config.models import (
    AgentConfig,
    ArtifactsImplementation,
    DaemonNamingConfig,
    DaemonsConfig,
    InferenceConfig,
    InferenceProvider,
)
from seamus.domain.modes import (
    ModeName,
    get_mode_descriptor,
    normalize_mode_and_phase,
    resolve_available_harness_tools,
)
from seamus.harness.artifacts import PlanBuilder
from seamus.harness.prompt import (
    build_scaffold_prompt,
)
from seamus.harness.runner import SessionAgentRunner
from seamus.harness.store import HarnessStore


def make_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceProvider.OPENAI,
            base_url="https://api.openai.com/v1",
            credential="test-key",
        ),
        model_name="gpt-4o",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_wake", [False, True])
async def test_transition_to_phase_schedules_thread_naming_without_message(
    monkeypatch: pytest.MonkeyPatch, auto_wake: bool
) -> None:
    """New execution threads receive an initial naming attempt independent of auto-wake."""
    import asyncio

    from seamus.domain.entities import Agent

    config = make_config()
    config.daemons = DaemonsConfig(
        naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")
    )
    agent = Agent(config=config, name="transition-naming-agent")
    session = agent.create_session(name="transition-naming-session")
    runner = SessionAgentRunner(session=session)
    scheduled: list[str] = []

    async def fake_thread_naming(runner: SessionAgentRunner, thread: Any) -> str:
        scheduled.append(str(thread.id))
        return "mock-slug"

    async def fake_run_loop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr("seamus.harness.daemons.naming.execute_thread_naming", fake_thread_naming)
    monkeypatch.setattr(runner, "_run_loop", fake_run_loop)

    new_thread = await runner.transition_to_phase("plan", "execute", auto_wake=auto_wake)
    await asyncio.sleep(0)

    assert new_thread.exchange_count == 0
    assert scheduled == [str(new_thread.id)]


@pytest.mark.asyncio
async def test_transition_to_phase_defers_naming_while_paused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paused transitions queue thread naming without starting daemon work."""
    from seamus.domain.entities import Agent

    config = make_config()
    config.daemons = DaemonsConfig(
        naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")
    )
    agent = Agent(config=config, name="paused-transition-naming-agent")
    session = agent.create_session(name="paused-transition-naming-session")
    session.paused = True
    runner = SessionAgentRunner(session=session)
    scheduled: list[str] = []

    async def fake_thread_naming(runner: SessionAgentRunner, thread: Any) -> str:
        scheduled.append(str(thread.id))
        return "mock-slug"

    monkeypatch.setattr("seamus.harness.daemons.naming.execute_thread_naming", fake_thread_naming)

    new_thread = await runner.transition_to_phase("plan", "execute", auto_wake=True)

    assert scheduled == []
    assert runner._pending_pause_naming_threads == [new_thread.id]


@pytest.mark.asyncio
async def test_transition_to_phase_skips_naming_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transition naming respects daemon enablement and model configuration."""
    from seamus.domain.entities import Agent

    agent = Agent(config=make_config(), name="disabled-transition-naming-agent")
    session = agent.create_session(name="disabled-transition-naming-session")
    runner = SessionAgentRunner(session=session)
    scheduled: list[str] = []

    async def fake_thread_naming(runner: SessionAgentRunner, thread: Any) -> str:
        scheduled.append(str(thread.id))
        return "mock-slug"

    monkeypatch.setattr("seamus.harness.daemons.naming.execute_thread_naming", fake_thread_naming)

    await runner.transition_to_phase("plan", "execute")

    assert scheduled == []
    assert runner._pending_pause_naming_threads == []


def test_modes_domain_registration_and_normalization() -> None:
    chat_desc = get_mode_descriptor("chat")
    assert chat_desc.name == "chat"
    assert "make_artifact" in chat_desc.tools
    assert "make_questionnaire" in chat_desc.tools
    assert "wait_for_click" in chat_desc.tools
    assert "enter_plan_mode" in chat_desc.tools
    assert "resume_discussing" not in chat_desc.tools

    plan_desc = get_mode_descriptor("plan")
    assert plan_desc.name == "plan"
    assert len(plan_desc.phases) == 3

    # Normalization defaults
    m, p = normalize_mode_and_phase("chat", None)
    assert m == "chat" and p is None

    m, p = normalize_mode_and_phase("plan", None)
    assert m == "plan" and p == "discuss"

    m, p = normalize_mode_and_phase("plan", "make")
    assert m == "plan" and p == "make"

    m, p = normalize_mode_and_phase("plan", "execute")
    assert m == "plan" and p == "execute"

    # Unknown mode safely falls back to Plan
    unknown_m, unknown_p = normalize_mode_and_phase("unknown_mode")
    assert unknown_m == "plan" and unknown_p == "discuss"


def test_mode_descriptors_have_no_mount_policy() -> None:
    chat_desc = get_mode_descriptor("chat")
    assert not hasattr(chat_desc, "mount_policy")

    plan_desc = get_mode_descriptor("plan")
    assert not hasattr(plan_desc, "mount_policy")
    assert [p.name for p in plan_desc.phases] == ["discuss", "make", "execute"]
    for phase in plan_desc.phases:
        assert not hasattr(phase, "mount_policy")


def test_available_harness_tools_resolution() -> None:
    # Chat
    chat_tools = resolve_available_harness_tools("chat")
    assert "make_artifact" in chat_tools
    assert "make_questionnaire" in chat_tools
    assert "wait_for_click" in chat_tools
    assert "plan" not in chat_tools
    assert "make_plan" not in chat_tools
    assert "resume_discussing" not in chat_tools
    assert "enter_plan_mode" in chat_tools

    # Plan/Discuss
    disc_tools = resolve_available_harness_tools("plan", "discuss")
    assert "make_artifact" in disc_tools
    assert "make_questionnaire" in disc_tools
    assert "make_form" in disc_tools
    assert "plan" in disc_tools
    assert "resume_discussing" in disc_tools
    assert "enter_plan_mode" not in disc_tools
    assert "wait_for_click" in disc_tools
    assert "make_plan" not in disc_tools

    # Plan/Make without active plan: make_plan is exposed, update/edit are not
    make_no_plan = resolve_available_harness_tools("plan", "make", has_active_plan=False)
    assert "make_plan" in make_no_plan
    assert "update_plan" not in make_no_plan
    assert "edit_plan" not in make_no_plan
    assert "resume_discussing" in make_no_plan
    assert "wait_for_click" in make_no_plan

    # Plan/Make with active plan: make_plan disappears, update/edit appear
    make_with_plan = resolve_available_harness_tools("plan", "make", has_active_plan=True)
    assert "make_plan" not in make_with_plan
    assert "update_plan" in make_with_plan
    assert "edit_plan" in make_with_plan
    assert "resume_discussing" in make_with_plan

    # Plan/Execute: no special inquiry or plan authoring tools, only resume_discussing
    exec_tools = resolve_available_harness_tools("plan", "execute")
    assert "resume_discussing" in exec_tools
    assert "make_artifact" not in exec_tools
    assert "make_questionnaire" not in exec_tools
    assert "make_form" not in exec_tools
    assert "plan" not in exec_tools
    assert "make_plan" not in exec_tools
    assert "wait_for_click" not in exec_tools


def test_available_harness_tools_resolution_artifacts_none() -> None:
    # When artifacts_implementation is NONE, all artifact tools and wait_for_click are removed
    chat_tools = resolve_available_harness_tools(
        "chat", artifacts_implementation=ArtifactsImplementation.NONE
    )
    assert chat_tools == {"enter_plan_mode"}

    disc_tools = resolve_available_harness_tools(
        "plan", "discuss", artifacts_implementation=ArtifactsImplementation.NONE
    )
    assert disc_tools == {"plan", "resume_discussing"}

    make_tools_no_plan = resolve_available_harness_tools(
        "plan", "make", has_active_plan=False, artifacts_implementation=ArtifactsImplementation.NONE
    )
    assert make_tools_no_plan == {"start_executing", "resume_discussing"}

    make_tools_with_plan = resolve_available_harness_tools(
        "plan", "make", has_active_plan=True, artifacts_implementation=ArtifactsImplementation.NONE
    )
    assert make_tools_with_plan == {"start_executing", "resume_discussing"}

    assert "start_executing" not in chat_tools
    assert "start_executing" not in disc_tools

    exec_tools = resolve_available_harness_tools(
        "plan", "execute", artifacts_implementation=ArtifactsImplementation.NONE
    )
    assert exec_tools == {"resume_discussing"}

    # When artifacts_implementation is SEAMUS, start_executing is never exposed
    assert "start_executing" not in resolve_available_harness_tools(
        "plan",
        "make",
        has_active_plan=False,
        artifacts_implementation=ArtifactsImplementation.SEAMUS,
    )
    assert "start_executing" not in resolve_available_harness_tools(
        "plan",
        "make",
        has_active_plan=True,
        artifacts_implementation=ArtifactsImplementation.SEAMUS,
    )


def test_plan_builder_lifecycle(tmp_path: Path) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    # Create plan
    plan_path = PlanBuilder.create_plan(
        artifacts_dir,
        "test-plan",
        content="# Initial Plan\n\n- Step 1",
        title="Custom Architecture Plan",
    )
    assert plan_path.exists()
    assert (plan_path / "manifest.json").exists()
    assert (plan_path / "body.json").exists()
    assert (plan_path / "state.json").exists()
    assert (plan_path / "plan.md").exists()
    assert (plan_path / "plan.md").read_text(encoding="utf-8") == "# Initial Plan\n\n- Step 1"

    # Read plan
    read_content, title = PlanBuilder.read_plan(artifacts_dir, "test-plan")
    assert read_content == "# Initial Plan\n\n- Step 1"
    assert title == "Custom Architecture Plan"

    # Update plan
    PlanBuilder.update_plan(artifacts_dir, "test-plan", "# Updated Plan\n\n- Step 1\n- Step 2")
    updated_content, _ = PlanBuilder.read_plan(artifacts_dir, "test-plan")
    assert updated_content == "# Updated Plan\n\n- Step 1\n- Step 2"

    # Edit plan
    PlanBuilder.edit_plan(artifacts_dir, "test-plan", "- Step 2", "- Step 2 (verified)")
    edited_content, _ = PlanBuilder.read_plan(artifacts_dir, "test-plan")
    assert "- Step 2 (verified)" in edited_content

    # Approve plan (touches closed.marker)
    PlanBuilder.approve_plan(artifacts_dir, "test-plan")
    assert (plan_path / "closed.marker").exists()

    # Close plan (writes closed.marker)
    # Plan is already closed by approve_plan, so close_plan returns False
    assert PlanBuilder.close_plan(artifacts_dir, "test-plan") is False
    assert (plan_path / "closed.marker").exists()


def test_system_prompt_lmxml_composition() -> None:
    # Verify scaffold prompt includes mode section
    scaffold_chat = build_scaffold_prompt("/workspace", mode="chat")
    assert "<operational_mode>" in scaffold_chat
    assert "<mode_slug>chat</mode_slug>" in scaffold_chat

    scaffold_disc = build_scaffold_prompt("/workspace", mode="plan", phase="discuss")
    assert "<operational_mode>" in scaffold_disc
    assert "<mode_slug>plan</mode_slug>" in scaffold_disc
    assert "<phase_slug>discuss</phase_slug>" in scaffold_disc

    scaffold_make = build_scaffold_prompt("/workspace", mode="plan", phase="make")
    assert "<operational_mode>" in scaffold_make
    assert "<phase_slug>make</phase_slug>" in scaffold_make
    assert "<plan_document_specification>" in scaffold_make

    scaffold_exec = build_scaffold_prompt(
        "/workspace",
        mode="plan",
        phase="execute",
        active_plan_id="my-plan-id",
        active_plan_title="Engine Overhaul",
    )
    assert "<operational_mode>" in scaffold_exec
    assert "<phase_slug>execute</phase_slug>" in scaffold_exec
    assert "<active_plan_context>" in scaffold_exec
    assert "my-plan-id" in scaffold_exec
    assert "Engine Overhaul" in scaffold_exec
    assert "/artifacts/plans/my-plan-id/plan.md" in scaffold_exec
    assert "updateDataModel.json" not in scaffold_exec


def test_archive_session_plan_files_numbering(tmp_path: Path) -> None:
    """Verify plan files move into past-plans/ with monotonic numbering and no gap reuse."""
    from uuid import UUID

    from seamus.persistence import get_workspace_manager

    ws_mgr = get_workspace_manager()
    agent_id, session_id = uuid4(), uuid4()
    data_dir = ws_mgr.get_session_data_dir(agent_id, session_id)
    data_dir.mkdir(parents=True, exist_ok=True)

    assert ws_mgr.archive_session_plan_files(agent_id, session_id) == []

    (data_dir / "plan.md").write_text("# Plan one", encoding="utf-8")
    archived = ws_mgr.archive_session_plan_files(agent_id, session_id)
    assert [p.name for p in archived] == ["plan-1.md"]
    assert (data_dir / "past-plans" / "plan-1.md").read_text(encoding="utf-8") == "# Plan one"
    assert not (data_dir / "plan.md").exists()

    (data_dir / "plan.md").write_text("# Plan two", encoding="utf-8")
    (data_dir / "plan.txt").write_text("Plan two text", encoding="utf-8")
    archived = ws_mgr.archive_session_plan_files(agent_id, session_id)
    assert sorted(p.name for p in archived) == ["plan-2.md", "plan-2.txt"]
    assert not (data_dir / "plan.md").exists()
    assert not (data_dir / "plan.txt").exists()

    # Pre-existing high numbers are never reused, and gaps are not filled.
    (data_dir / "past-plans" / "plan-7.md").write_text("old", encoding="utf-8")
    (data_dir / "PLAN.MD").write_text("# Nine", encoding="utf-8")
    archived = ws_mgr.archive_session_plan_files(agent_id, session_id)
    assert [p.name for p in archived] == ["plan-8.md"]
    assert (data_dir / "past-plans" / "plan-8.md").read_text(encoding="utf-8") == "# Nine"
    assert not (data_dir / "PLAN.MD").exists()

    # A session without a data/ directory is a no-op.
    assert ws_mgr.archive_session_plan_files(agent_id, UUID(int=0)) == []


@pytest.mark.asyncio
async def test_accept_thread_archives_plan_files() -> None:
    """Verify accepting a plan-mode thread archives the workspace plan files."""
    from seamus.persistence import get_workspace_manager

    store = HarnessStore()
    agent = store.create_agent(config=make_config(), name="agent-accept-plan")
    session = store.create_session(agent_identifier=str(agent.id), name="session-accept-plan")
    thread = session.get_open_thread()
    assert thread.mode == ModeName.PLAN.value

    data_dir = get_workspace_manager().get_session_data_dir(agent.id, session.id)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "plan.md").write_text("# Accepted plan", encoding="utf-8")

    new_thread = store.accept_thread(str(agent.id), str(session.id), str(thread.id))

    assert new_thread.id != thread.id
    archived = data_dir / "past-plans" / "plan-1.md"
    assert archived.read_text(encoding="utf-8") == "# Accepted plan"
    assert not (data_dir / "plan.md").exists()


@pytest.mark.asyncio
async def test_session_mode_switch_and_phase_transitions() -> None:
    store = HarnessStore()
    config = make_config()
    agent = store.create_agent(config=config, name="agent-modes")
    session = store.create_session(agent_identifier=str(agent.id), name="session-modes")

    runner = SessionAgentRunner(session=session)

    # Initial state is plan (discuss)
    open_thread = session.get_open_thread()
    assert open_thread.mode == "plan"
    assert open_thread.phase == "discuss"
    assert open_thread.mode_label == "plan/discuss"
    assert session.config.mode == "plan"

    # Switch session mode to chat via store with empty initial thread (reuses empty thread)
    from seamus.persistence import get_workspace_manager

    ws_mgr = get_workspace_manager()
    data_dir = ws_mgr.get_session_data_dir(agent.id, session.id)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "plan.md").write_text("# Approved plan", encoding="utf-8")

    updated_session = store.switch_session_mode(
        str(agent.id),
        str(session.id),
        mode=ModeName.CHAT.value,
    )
    archived_plan = data_dir / "past-plans" / "plan-1.md"
    assert archived_plan.read_text(encoding="utf-8") == "# Approved plan"
    assert not (data_dir / "plan.md").exists()
    chat_thread = updated_session.get_open_thread()
    assert chat_thread.mode == "chat"
    assert chat_thread.phase is None
    assert chat_thread.mode_label == "chat"
    assert updated_session.config.mode == "chat"
    assert chat_thread.id == open_thread.id
    assert open_thread.is_open

    # Switch session mode back to plan
    updated_session = store.switch_session_mode(
        str(agent.id),
        str(session.id),
        mode=ModeName.PLAN.value,
    )
    new_thread = updated_session.get_open_thread()
    assert new_thread.mode == "plan"
    assert new_thread.phase == "discuss"
    assert new_thread.mode_label == "plan/discuss"
    assert updated_session.config.mode == "plan"
    assert new_thread.id == open_thread.id
    assert open_thread.is_open

    # Simulate messages in thread so it becomes non-empty
    new_thread.append_event({"type": "TEXT_MESSAGE_CHUNK", "delta": "Discussing..."})
    assert not new_thread.is_empty

    # Calling plan tool in runner queues discuss -> make
    res = runner.handle_plan()
    assert "Transitioning session to Plan/Make phase" in res
    assert runner._pending_phase_transition == ("plan", "make", True)

    # Execute transition to make
    mode, phase, auto_wake = runner._pending_phase_transition
    runner._pending_phase_transition = None
    make_thread = await runner.transition_to_phase(mode, phase, auto_wake=auto_wake)
    assert make_thread.phase == "make"
    assert session.config.mode == "plan"

    # Calling make_plan sets active_plan_id and tab title
    plan_res = runner.handle_make_plan(
        content="# Plan\n\nRefactor",
        name="Backend Refactor",
    )
    assert "Created plan" in plan_res
    assert session.active_plan_id is not None

    # Resuming discussing resets to discuss and clears active plan
    (data_dir / "plan.md").write_text("# Discarded plan", encoding="utf-8")
    resume_res = runner.handle_resume_discussing()
    assert "Closed the active plan" in resume_res
    assert session.active_plan_id is None
    assert runner._pending_phase_transition == ("plan", "discuss", False)
    assert (data_dir / "past-plans" / "plan-2.md").read_text(encoding="utf-8") == "# Discarded plan"
    assert not (data_dir / "plan.md").exists()

    # Execute transition to discuss
    mode, phase, auto_wake = runner._pending_phase_transition
    runner._pending_phase_transition = None
    disc_thread = await runner.transition_to_phase(mode, phase, auto_wake=auto_wake)
    assert disc_thread.phase == "discuss"
    assert session.config.mode == "plan"

    # Chat mode can escalate back into Plan/Discuss via enter_plan_mode()
    updated_session = store.switch_session_mode(
        str(agent.id),
        str(session.id),
        mode=ModeName.CHAT.value,
    )
    chat_thread = updated_session.get_open_thread()
    assert chat_thread.mode == "chat"
    assert chat_thread.phase is None
    assert updated_session.config.mode == "chat"
    chat_thread.append_event({"type": "TEXT_MESSAGE_CHUNK", "delta": "Let's plan this."})

    enter_res = runner.handle_enter_plan_mode()
    assert "Plan/Discuss" in enter_res
    assert runner._pending_phase_transition == ("plan", "discuss", True)

    mode, phase, auto_wake = runner._pending_phase_transition
    runner._pending_phase_transition = None
    entered_thread = await runner.transition_to_phase(mode, phase, auto_wake=auto_wake)
    assert entered_thread.mode == "plan"
    assert entered_thread.phase == "discuss"
    assert session.config.mode == "plan"


def test_workspace_and_repo_volumes_always_read_write(tmp_path: Path) -> None:
    """Verify workspace and repo volumes are RW, artifacts are RO, and no notes overlay exists."""
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.harness.sandbox import SeamusOpenSandboxBackend
    from seamus.persistence.workspace import filter_sync_pr_diff

    agent_id = uuid4()
    session_id = uuid4()

    # Files in data/notes/ remain captured by filter_sync_pr_diff for legacy Changes diffs
    mock_diff = (
        "diff --git a/data/notes/architecture.md b/data/notes/architecture.md\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/data/notes/architecture.md\n"
        "@@ -0,0 +1,5 @@\n"
        "+# Architecture Notes\n"
        "diff --git a/agent/state/checkpoint.json b/agent/state/checkpoint.json\n"
        "--- a/agent/state/checkpoint.json\n"
        "+++ b/agent/state/checkpoint.json\n"
        "@@ -1 +1 @@\n"
    )
    kept_diff = filter_sync_pr_diff(mock_diff)
    assert "data/notes/architecture.md" in kept_diff
    assert "agent/state/checkpoint.json" not in kept_diff

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    repo_cfg = ExternalRepositoryConfig(
        id="repo1",
        url="https://github.com/example/demo.git",
        branch="main",
    )
    backend = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        workspace_root=tmp_path,
        repositories=[repo_cfg],
    )
    assert not hasattr(backend, "build_notes_volume")
    assert not hasattr(backend, "reconfigure_mounts")

    ws_vol = backend.build_workspace_volume()
    assert ws_vol.mount_path == "/workspace"
    assert ws_vol.read_only is False

    art_vol = backend.build_artifact_volume()
    assert art_vol.mount_path == "/artifacts"
    assert art_vol.read_only is True

    repo_vols = backend.build_repository_volumes()
    assert len(repo_vols) == 1
    assert repo_vols[0].mount_path == "/projects/demo"
    assert repo_vols[0].read_only is False


def test_plan_tool_preconditions_duplicate_plan_and_edit_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U-012, U-013, U-014, E-010: handle_plan/make_plan preconditions and edit_plan behavior."""
    from seamus.domain.modes import PlanPhase
    from seamus.persistence import GitWorkspaceManager, reset_workspace_manager

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path
    reset_workspace_manager(ws_mgr)

    store = HarnessStore()
    config = AgentConfig(
        model_name="gpt-4o",
        inference=InferenceConfig(credential="test-key"),
    )
    agent = store.create_agent(config=config, name="plan-precond-agent")
    session = store.create_session(
        agent_identifier=str(agent.id),
        name="plan-precond-session",
    )
    thread = session.get_open_thread()
    thread.mode = ModeName.CHAT.value
    runner = SessionAgentRunner(session=session)

    # U-012: handle_plan outside Plan/Discuss raises ValueError
    with pytest.raises(ValueError, match="Plan/Discuss"):
        runner.handle_plan()

    # Transition thread to Plan/Make
    thread.mode = ModeName.PLAN.value
    thread.phase = PlanPhase.MAKE.value

    runner.handle_make_plan(content="Step 1: {{TODO}}\nStep 2: {{TODO}}\n", title="My Plan")

    # U-013: duplicate make_plan raises ValueError
    with pytest.raises(ValueError, match="already exists"):
        runner.handle_make_plan(content="Another plan", title="Dup")

    # U-014: edit_plan with ambiguous old_string (appears twice) raises ValueError
    with pytest.raises(ValueError):
        runner.handle_edit_plan(old_string="{{TODO}}", new_string="Done")

    # E-010: unique old_string succeeds and updates plan.md on disk
    runner.handle_edit_plan(old_string="Step 1: {{TODO}}", new_string="Step 1: Implemented")
    artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)
    assert session.active_plan_id is not None
    plan_md = artifacts_dir / "plans" / session.active_plan_id / "plan.md"
    assert "Step 1: Implemented" in plan_md.read_text(encoding="utf-8")


def test_enter_plan_mode_gating_and_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """enter_plan_mode() is chat-only and queues a Plan/Discuss transition with auto-wake."""
    from seamus.persistence import GitWorkspaceManager, reset_workspace_manager

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path
    reset_workspace_manager(ws_mgr)

    store = HarnessStore()
    agent = store.create_agent(config=make_config(), name="agent-enter-plan")
    session = store.create_session(agent_identifier=str(agent.id), name="session-enter-plan")
    runner = SessionAgentRunner(session=session)
    thread = session.get_open_thread()

    # Default Plan mode rejects the chat-only tool
    with pytest.raises(ValueError, match="Chat mode"):
        runner.handle_enter_plan_mode()

    thread.mode = ModeName.CHAT.value
    thread.phase = None
    result = runner.handle_enter_plan_mode(retained_skills=["browser"])
    assert "Plan/Discuss" in result
    assert runner._pending_phase_transition == ("plan", "discuss", True)
    assert runner._pending_retained_skills == ["browser"]


def test_resume_discussing_rejects_chat_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """resume_discussing() stays restricted to Plan mode."""
    from seamus.persistence import GitWorkspaceManager, reset_workspace_manager

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    ws_mgr = GitWorkspaceManager()
    ws_mgr.workspace_root = tmp_path
    reset_workspace_manager(ws_mgr)

    store = HarnessStore()
    agent = store.create_agent(config=make_config(), name="agent-resume-chat")
    session = store.create_session(agent_identifier=str(agent.id), name="session-resume-chat")
    thread = session.get_open_thread()
    thread.mode = ModeName.CHAT.value
    thread.phase = None
    runner = SessionAgentRunner(session=session)

    with pytest.raises(ValueError, match="Plan mode"):
        runner.handle_resume_discussing()
