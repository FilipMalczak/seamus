"""Tests for the DeepAgent inspector service and endpoint."""

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import (
    AgentConfig,
    InferenceConfig,
    InferenceFormat,
    SkillsImplementation,
    TodoImplementation,
    WebSearchImplementation,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.harness.artifacts import PlanBuilder
from seamus.harness.inspector import (
    BudgetInspectInfo,
    BudgetRuleInspectInfo,
    build_agent_inspect_report,
    get_default_tools_inspect_info,
)
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.persistence import get_workspace_manager
from seamus.server.app import create_app


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    """Ensure clean isolation between tests."""
    template = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
        system_prompt="You are a specialized code reviewer.",
    )
    reset_config_template_store(ConfigTemplateStore(initial_template=template))
    reset_harness_store(HarnessStore())
    reset_runner_registry()


@pytest.fixture
def client() -> TestClient:
    app = create_app()
    return TestClient(app)


def test_get_default_tools_inspect_info() -> None:
    """Verify that default tools are extracted with expected tool names and backend annotations."""
    tools = get_default_tools_inspect_info()
    assert len(tools) >= 8
    tool_names = {t.name for t in tools}
    expected_tools = [
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "delete",
        "glob",
        "grep",
        "execute",
        "task",
        "write_todos",
    ]
    for expected in expected_tools:
        assert expected in tool_names

    # Mode transition tools are exposed with their renamed/added names
    assert "resume_discussing" in tool_names
    assert "enter_plan_mode" in tool_names
    assert "discard" not in tool_names

    # Filesystem and execute tools should target opensandbox
    sandbox_tools = {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "delete",
        "glob",
        "grep",
        "execute",
    }
    for tool in tools:
        if tool.name in sandbox_tools:
            assert tool.backend == "opensandbox"
        elif tool.name in {"web_search", "fetch_web_page"}:
            assert tool.backend == "web"
        elif tool.name in {"task", "write_todos"}:
            assert tool.backend == "harness"


def test_budget_block_present_live_and_none_for_read_only() -> None:
    """The budget block reaches live reports but is never derived in read-only mode."""
    store = HarnessStore()
    reset_harness_store(store)
    config = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(config=config, name="agent-budget-inspector")
    session = list(agent.sessions.values())[0]
    thread = session.get_open_thread()

    budget = BudgetInspectInfo(
        rules=[
            BudgetRuleInspectInfo(
                rule_id="rule-1",
                scope="session",
                unit="total",
                limit=1000.0,
                counter=750.0,
                fraction=0.75,
                thresholds_fired=[0.5],
            )
        ],
        spend_total_usd=0.0,
        allowance_offset_usd=0.0,
    )

    live = build_agent_inspect_report(str(agent.id), str(session.id), budget=budget)
    assert live.budget is not None
    assert live.budget.rules[0].rule_id == "rule-1"
    assert live.budget.rules[0].fraction == pytest.approx(0.75)

    from seamus.harness.inspector import build_inspect_report

    archived = build_inspect_report(
        agent=agent,
        session=session,
        thread=thread,
        read_only=True,
    )
    assert archived.budget is None


def test_build_agent_inspect_report(tmp_path: pytest.MonkeyPatch) -> None:
    """Verify build_agent_inspect_report assembles identity, prompt, and git state."""
    store = HarnessStore()
    reset_harness_store(store)

    config = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
        system_prompt="Always write tests before code.",
    )

    agent = store.create_agent(config=config, name="agent-inspector-test")
    session = list(agent.sessions.values())[0]

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.agent_id == agent.id
    assert report.agent_name == "agent-inspector-test"
    assert report.session_id == session.id
    assert report.status.value == "AWAITING_USER"

    # Verify sensitive inference API key is NOT exposed
    assert report.inference.model_name == "openai/gpt-oss-120b"
    assert report.inference.base_url == "https://openrouter.ai/api/v1"
    assert report.inference.credential is not None
    assert report.inference.credential.id == "sk-secret-key-12345"
    assert report.inference.credential.status == "ok"

    # Verify prompt decomposition
    assert "Always write tests before code." in report.prompts.custom
    assert "/workspace" in report.prompts.scaffold
    assert "<identity>" in report.prompts.scaffold
    assert "<custom_instructions>" in report.prompts.composite
    assert "Always write tests before code." in report.prompts.composite
    assert "<operating_environment>" in report.prompts.composite

    # Verify tools
    assert len(report.tools) >= 8
    assert any(t.name == "execute" for t in report.tools)
    assert any(t.name == "read_file" for t in report.tools)

    # Verify git branch
    assert report.git.branch == "main"
    assert report.git.repo_name == f"session-{session.id}"


def _write_plan_file(data_dir: Path, name: str, content: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / name).write_text(content, encoding="utf-8")


def _plan_test_config() -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
    )


def test_inspect_report_renders_markdown_plan_document() -> None:
    """Verify /workspace/plan.md is surfaced as a markdown plan document."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-doc-agent")
    session = list(agent.sessions.values())[0]
    ws_mgr = get_workspace_manager()
    _write_plan_file(
        ws_mgr.get_session_data_dir(agent.id, session.id),
        "plan.md",
        "# Plan\n\nDo the thing.",
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.path == "/workspace/plan.md"
    assert report.plan_document.format == "markdown"
    assert report.plan_document.content is not None
    assert "Do the thing." in report.plan_document.content
    assert report.plan_document.oversized is False


def test_inspect_report_prefers_markdown_over_text_plan() -> None:
    """Verify plan.md wins when both plan.md and plan.txt exist."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-doc-precedence-agent")
    session = list(agent.sessions.values())[0]
    data_dir = get_workspace_manager().get_session_data_dir(agent.id, session.id)
    _write_plan_file(data_dir, "plan.md", "# Markdown plan")
    _write_plan_file(data_dir, "plan.txt", "Text plan")

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.format == "markdown"
    assert report.plan_document.path == "/workspace/plan.md"
    assert report.plan_document.content is not None
    assert "Markdown plan" in report.plan_document.content


def test_inspect_report_renders_text_plan_document() -> None:
    """Verify a lone /workspace/plan.txt is surfaced as a text plan document."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-txt-agent")
    session = list(agent.sessions.values())[0]
    _write_plan_file(
        get_workspace_manager().get_session_data_dir(agent.id, session.id),
        "plan.txt",
        "1. Do the thing.",
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.format == "text"
    assert report.plan_document.path == "/workspace/plan.txt"
    assert report.plan_document.content is not None
    assert "Do the thing." in report.plan_document.content


def test_inspect_report_omits_absent_plan_document() -> None:
    """Verify plan_document is None when no workspace plan file exists."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="no-plan-agent")
    session = list(agent.sessions.values())[0]

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is None


def test_inspect_report_marks_oversized_plan_document() -> None:
    """Verify a plan document above the byte ceiling is reported, not silently clipped."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-oversized-agent")
    session = list(agent.sessions.values())[0]
    body = "x" * (2 * 1024 * 1024 + 10)
    _write_plan_file(
        get_workspace_manager().get_session_data_dir(agent.id, session.id),
        "plan.md",
        body,
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.oversized is True
    assert report.plan_document.content is None
    assert report.plan_document.size_bytes == len(body.encode("utf-8"))


def test_inspect_report_renders_plan_document_untrimmed() -> None:
    """Verify a long plan is rendered in full, without a truncation marker."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-untrimmed-agent")
    session = list(agent.sessions.values())[0]
    body = "# Plan\n\n" + ("step\n" * 5000) + "END-OF-PLAN-MARKER"
    _write_plan_file(
        get_workspace_manager().get_session_data_dir(agent.id, session.id),
        "plan.md",
        body,
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.content == body
    assert report.plan_document.oversized is False
    assert "... [truncated]" not in report.plan_document.content


def test_inspect_report_reads_active_plan_artifact() -> None:
    """Verify the active plan artifact is surfaced when no workspace plan exists."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-artifact-agent")
    session = list(agent.sessions.values())[0]
    session.active_plan_id = "plan-1"
    artifacts_dir = get_workspace_manager().get_session_artifacts_dir(agent.id, session.id)
    PlanBuilder.create_plan(artifacts_dir, "plan-1", "# Artifact plan\n\nShip it.", title="T")

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.path == "/artifacts/plans/plan-1/plan.md (T)"
    assert report.plan_document.format == "markdown"
    assert report.plan_document.content is not None
    assert "Ship it." in report.plan_document.content


def test_inspect_report_prefers_workspace_plan_over_artifact() -> None:
    """Verify /workspace/plan.md wins over an approved plan artifact."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-precedence-agent")
    session = list(agent.sessions.values())[0]
    session.active_plan_id = "plan-2"
    artifacts_dir = get_workspace_manager().get_session_artifacts_dir(agent.id, session.id)
    PlanBuilder.create_plan(artifacts_dir, "plan-2", "ARTIFACT-MARKER", title="T")
    _write_plan_file(
        get_workspace_manager().get_session_data_dir(agent.id, session.id),
        "plan.md",
        "WORKSPACE-MARKER",
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.path == "/workspace/plan.md"
    assert report.plan_document.content is not None
    assert "WORKSPACE-MARKER" in report.plan_document.content
    assert "ARTIFACT-MARKER" not in report.plan_document.content


def test_inspect_report_skips_blank_plan_md_for_plan_txt() -> None:
    """Verify a blank plan.md falls through to plan.txt."""
    store = HarnessStore()
    reset_harness_store(store)
    agent = store.create_agent(config=_plan_test_config(), name="plan-blank-fallthrough-agent")
    session = list(agent.sessions.values())[0]
    data_dir = get_workspace_manager().get_session_data_dir(agent.id, session.id)
    _write_plan_file(data_dir, "plan.md", "\n\n")
    _write_plan_file(data_dir, "plan.txt", "real plan")

    report = build_agent_inspect_report(str(agent.id), str(session.id))

    assert report.plan_document is not None
    assert report.plan_document.path == "/workspace/plan.txt"
    assert report.plan_document.format == "text"
    assert report.plan_document.content == "real plan"


def test_inspect_endpoint_http(client: TestClient) -> None:
    """Verify GET /api/v-alpha/agent/{agent}/session/{session}/inspect endpoint via HTTP."""
    # 1. Create an agent
    create_res = client.post(
        "/api/v-alpha/agents",
        json={"name": "inspect-http-agent"},
    )
    assert create_res.status_code == 201
    agent_id = create_res.json()["id"]

    agent_detail = client.get(f"/api/v-alpha/agent/{agent_id}").json()
    session_id = agent_detail["sessions"][0]["id"]

    # 2. Inspect session
    inspect_res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/inspect")
    assert inspect_res.status_code == 200
    data = inspect_res.json()

    assert data["agent_id"] == agent_id
    assert data["session_id"] == session_id
    assert data["status"] == "AWAITING_USER"
    assert "inference" in data
    assert "prompts" in data
    assert "tools" in data
    assert "todos" in data
    assert isinstance(data["todos"], list)
    assert "git" in data
    assert "history" in data
    assert "workspace" in data
    assert data["plan_document"] is None
    assert data["git"]["branch"] == "main"
    assert data["git"]["repo_name"] == f"session-{session_id}"


def test_inspect_endpoint_not_found(client: TestClient) -> None:
    """Verify 404 response for unknown agent or session."""
    random_id = str(uuid4())
    res = client.get(f"/api/v-alpha/agent/{random_id}/session/{random_id}/inspect")
    assert res.status_code == 404


def test_inspect_workspace_files(client: TestClient) -> None:
    """Verify that files created in session data/ directory are listed in inspect report."""
    create_res = client.post(
        "/api/v-alpha/agents",
        json={"name": "files-inspect-agent"},
    )
    agent_id = create_res.json()["id"]
    agent_detail = client.get(f"/api/v-alpha/agent/{agent_id}").json()
    session_id = agent_detail["sessions"][0]["id"]

    # Write a test file in session data/ directory
    ws_mgr = get_workspace_manager()
    from uuid import UUID

    data_dir = ws_mgr.get_session_data_dir(UUID(agent_id), UUID(session_id))
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "output.txt").write_text("Hello from sandbox", encoding="utf-8")
    sub = data_dir / "src"
    sub.mkdir(exist_ok=True)
    (sub / "main.py").write_text("print('hello')", encoding="utf-8")

    res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/inspect")
    assert res.status_code == 200
    data = res.json()
    files = data["workspace"]["files"]
    assert "output.txt" in files
    assert "src/main.py" in files


def test_inspect_endpoint_returns_plan_document(client: TestClient) -> None:
    """Verify the inspect endpoint exposes the workspace plan document."""
    create_res = client.post("/api/v-alpha/agents", json={"name": "plan-doc-http-agent"})
    agent_id = create_res.json()["id"]
    agent_detail = client.get(f"/api/v-alpha/agent/{agent_id}").json()
    session_id = agent_detail["sessions"][0]["id"]

    from uuid import UUID

    data_dir = get_workspace_manager().get_session_data_dir(UUID(agent_id), UUID(session_id))
    _write_plan_file(data_dir, "plan.md", "# Approved plan")

    res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/inspect")
    assert res.status_code == 200
    plan_document = res.json()["plan_document"]
    assert plan_document["path"] == "/workspace/plan.md"
    assert plan_document["format"] == "markdown"
    assert "Approved plan" in plan_document["content"]
    assert plan_document["oversized"] is False


def test_inspect_extracts_todos_from_workspace() -> None:
    """Verify that todos saved to thread state are extracted into inspect report."""
    store = HarnessStore()
    reset_harness_store(store)
    ws_mgr = get_workspace_manager()

    config = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
        todo_implementation=TodoImplementation.DEEPAGENTS,
    )
    agent = store.create_agent(config=config, name="todos-inspect-agent")
    session = list(agent.sessions.values())[0]
    thread = session.get_open_thread()

    from seamus.domain.entities import TodoItem, TodoStatus

    _ = ws_mgr
    thread.todos = [
        TodoItem(id="0001", content="Step 1: Write tests", status=TodoStatus.DONE, position=1),
        TodoItem(id="0002", content="Step 2: Implement feature", status=TodoStatus.WIP, position=2),
        TodoItem(
            id="0003", content="Step 3: Document changes", status=TodoStatus.PENDING, position=3
        ),
    ]

    report = build_agent_inspect_report(str(agent.id), str(session.id), str(thread.id))
    assert len(report.todos) == 3
    assert report.todos[0].content == "Step 1: Write tests"
    assert report.todos[0].status == "done"
    assert report.todos[1].content == "Step 2: Implement feature"
    assert report.todos[1].status == "wip"
    assert report.todos[2].content == "Step 3: Document changes"
    assert report.todos[2].status == "pending"


def test_extract_thread_todos_from_jsonplus_checkpoints() -> None:
    """Verify that checkpoint blobs encoded with JsonPlusSerializer (msgpack) decode from SQL."""
    from langgraph.checkpoint.base import empty_checkpoint

    from seamus.harness.inspector import extract_thread_messages, extract_thread_todos
    from seamus.persistence.checkpointer import GitCheckpointSaver

    store = HarnessStore()
    reset_harness_store(store)
    ws_mgr = get_workspace_manager()

    config = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
        todo_implementation=TodoImplementation.DEEPAGENTS,
    )
    agent = store.create_agent(config=config, name="jsonplus-checkpoint-agent")
    session = list(agent.sessions.values())[0]
    thread = session.get_open_thread()

    saver = GitCheckpointSaver(
        agent_id=agent.id,
        session_id=session.id,
        workspace_manager=ws_mgr,
        session=session,
    )
    cp = empty_checkpoint()
    cp["id"] = "cp-1"
    cp["channel_values"] = {
        "todos": [
            {"content": "Fix bug", "status": "completed"},
            {"content": "Write docs", "status": "in_progress"},
        ],
        "messages": [
            {"role": "user", "content": "Start work"},
            {"role": "assistant", "content": "Working on it"},
        ],
    }
    cp["channel_versions"] = {"todos": "1", "messages": "1"}
    saver.put(
        {"configurable": {"thread_id": str(thread.id), "checkpoint_ns": ""}},
        cp,
        {"source": "loop", "step": 1, "parents": {}},
        {"todos": "1", "messages": "1"},
    )

    # 1. extract_thread_todos must succeed and not raise unpickling error
    todos = extract_thread_todos(agent.id, session.id, thread)
    assert len(todos) == 2
    assert todos[0].content == "Fix bug"
    assert todos[0].status == "completed"
    assert todos[1].content == "Write docs"
    assert todos[1].status == "in_progress"

    # 2. extract_thread_messages must succeed and not raise unpickling error
    messages, cp_count = extract_thread_messages(agent.id, session.id, thread)
    assert cp_count == 1
    assert len(messages) == 2
    assert messages[0].role == "user"
    assert messages[0].content == "Start work"
    assert messages[1].role == "assistant"
    assert messages[1].content == "Working on it"


def test_default_tools_inspect_info_includes_todos_schema() -> None:
    """Verify that default tools inspect list contains write_todos with schemas."""
    from seamus.harness.inspector import get_default_tools_inspect_info

    tools = get_default_tools_inspect_info()
    write_todos_tool = next((t for t in tools if t.name == "write_todos"), None)
    assert write_todos_tool is not None
    assert write_todos_tool.backend == "harness"
    assert "todos" in write_todos_tool.parameters.get("properties", {})


def test_inspector_todo_implementation_toggle() -> None:
    """Verify inspector tools and todos reflect session todo_implementation setting."""
    store = HarnessStore()
    reset_harness_store(store)

    config_none = AgentConfig(
        inference=InferenceConfig(credential="key"),
        model_name="test-model",
        todo_implementation=TodoImplementation.NONE,
    )
    agent = store.create_agent(config=config_none, name="toggle-agent")
    session = list(agent.sessions.values())[0]

    report_none = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report_none.todo_implementation == TodoImplementation.NONE
    assert not any(t.name == "write_todos" for t in report_none.tools)
    assert len(report_none.todos) == 0

    # Update session to deepagents and reload runner
    session.config.todo_implementation = TodoImplementation.DEEPAGENTS
    reset_runner_registry()
    report_deep = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report_deep.todo_implementation == TodoImplementation.DEEPAGENTS
    assert any(t.name == "write_todos" for t in report_deep.tools)
    assert not any(t.name == "create_todo_item" for t in report_deep.tools)

    # Update session to seamus and add todos to active thread
    from seamus.domain.entities import TodoItem

    session.config.todo_implementation = TodoImplementation.SEAMUS
    thread = session.get_open_thread()
    assert thread is not None
    thread.todos = [
        TodoItem(id="abcd", content="Root task", status="wip", position=1),
        TodoItem(id="1234", content="Child task", status="done", parent_id="abcd", position=1),
    ]
    reset_runner_registry()
    report_seamus = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report_seamus.todo_implementation == TodoImplementation.SEAMUS
    assert not any(t.name == "write_todos" for t in report_seamus.tools)
    assert any(t.name == "create_todo_item" for t in report_seamus.tools)
    assert any(t.name == "edit_todo_item" for t in report_seamus.tools)
    assert any(t.name == "delete_todo_item" for t in report_seamus.tools)
    assert len(report_seamus.todos) == 2
    assert report_seamus.todos[0].path == "1."
    assert report_seamus.todos[0].depth == 0
    assert report_seamus.todos[1].path == "1.1."
    assert report_seamus.todos[1].depth == 1


def test_inspector_skills_discovery_and_project_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify inspector extracts skills across precedence layers and project_rules."""
    from seamus.config.settings import (
        SystemSettings,
        SystemSettingsStore,
        reset_system_settings_store,
    )

    sys_skills_dir = tmp_path / "sys_skills"
    sys_skill_a = sys_skills_dir / "skill-a"
    sys_skill_a.mkdir(parents=True)
    (sys_skill_a / "SKILL.md").write_text(
        "---\nname: skill-a\ndescription: System skill A { key: value }\n---\nSystem A body",
        encoding="utf-8",
    )

    sys_skill_b = sys_skills_dir / "skill-b"
    sys_skill_b.mkdir(parents=True)
    (sys_skill_b / "SKILL.md").write_text(
        "---\nname: skill-b\ndescription: System skill B\n---\nSystem B body",
        encoding="utf-8",
    )

    reset_system_settings_store(
        SystemSettingsStore(
            initial_settings=SystemSettings(skill_directories=[str(sys_skills_dir)])
        )
    )

    store = HarnessStore()
    reset_harness_store(store)
    ws_mgr = get_workspace_manager()

    config = AgentConfig(
        inference=InferenceConfig(credential="key"),
        model_name="test-model",
        skills_implementation=SkillsImplementation.DEEPAGENTS,
        todo_implementation=TodoImplementation.DEEPAGENTS,
    )
    agent = store.create_agent(config=config, name="skills-inspect-agent")
    session = list(agent.sessions.values())[0]

    data_dir = ws_mgr.get_session_data_dir(agent.id, session.id)
    ws_skill_a = data_dir / "skills" / "skill-a"
    ws_skill_a.mkdir(parents=True, exist_ok=True)
    (ws_skill_a / "SKILL.md").write_text(
        "---\nname: skill-a\ndescription: Workspace override skill A\n---\nWorkspace A body",
        encoding="utf-8",
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report.skills_implementation == SkillsImplementation.DEEPAGENTS
    assert "## Skills System" in report.prompts.composite
    assert "## Skills System" in report.prompts.scaffold
    assert "write_todos" in report.prompts.composite
    assert "write_todos" in report.prompts.scaffold

    # Report includes bundled platform skills (artifacts, a2ui_components) plus the test skills
    assert len(report.skills) == 5
    assert any(s.name == "artifacts" and s.origin_layer == "Bundled" for s in report.skills)
    assert any(s.name == "a2ui_components" and s.origin_layer == "Bundled" for s in report.skills)

    # Workspace skill-a is active (mounted skill -> host_path is None)
    active_ws_a = next(s for s in report.skills if s.name == "skill-a" and s.active)
    assert active_ws_a.sandbox_path == "/workspace/skills/skill-a/SKILL.md"
    assert active_ws_a.host_path is None
    assert active_ws_a.content == "Workspace A body"

    # System skill-a is shadowed and includes host_path
    shadowed_a = [s for s in report.skills if s.name == "skill-a" and not s.active]
    assert len(shadowed_a) == 1
    assert shadowed_a[0].sandbox_path == "/skills/system/0/skill-a/SKILL.md"
    assert shadowed_a[0].host_path == str(sys_skill_a / "SKILL.md")
    assert "key: value" in shadowed_a[0].description

    # System skill-b is active and includes host_path
    active_b = [s for s in report.skills if s.name == "skill-b" and s.active]
    assert len(active_b) == 1
    assert active_b[0].sandbox_path == "/skills/system/0/skill-b/SKILL.md"
    assert active_b[0].host_path == str(sys_skill_b / "SKILL.md")

    # When implementations are NONE, skills list is empty and middleware prompt sections are omitted
    session.config.skills_implementation = SkillsImplementation.NONE
    session.config.todo_implementation = TodoImplementation.NONE
    reset_runner_registry()
    report_none = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report_none.skills_implementation == SkillsImplementation.NONE
    assert report_none.skills == []
    assert "## Skills System" not in report_none.prompts.composite
    assert "write_todos" not in report_none.prompts.composite


def test_inspector_and_backend_mounted_project_skills_precedence(tmp_path: Path) -> None:
    """Verify mounted project skills discovery, sandbox sources, and precedence hierarchy."""
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.harness.inspector import extract_session_skills
    from seamus.harness.sandbox import SandboxSettings, SeamusOpenSandboxBackend
    from seamus.persistence import get_external_repo_manager

    store = get_harness_store()
    config = AgentConfig(
        inference=InferenceConfig(credential="key"),
        model_name="test-model",
        skills_implementation=SkillsImplementation.DEEPAGENTS,
        todo_implementation=TodoImplementation.DEEPAGENTS,
    )
    agent = store.create_agent(config=config, name="repo-skills-agent")
    session = list(agent.sessions.values())[0]

    ws_mgr = get_workspace_manager()
    ext_mgr = get_external_repo_manager()

    data_dir = ws_mgr.get_session_data_dir(agent.id, session.id)
    projects_dir = ext_mgr.get_session_projects_dir(agent.id, session.id)

    # 1. Workspace defines "shared-skill"
    ws_skills_dir = data_dir / "skills" / "shared-skill"
    ws_skills_dir.mkdir(parents=True)
    (ws_skills_dir / "SKILL.md").write_text(
        "---\nname: shared-skill\ndescription: Workspace version\n---\nWorkspace body\n",
        encoding="utf-8",
    )

    # 2. Project Alpha (first in config) defines "shared-skill" and "alpha-skill"
    alpha_dir = projects_dir / "repo-alpha"
    alpha_shared = alpha_dir / "skills" / "shared-skill"
    alpha_shared.mkdir(parents=True)
    (alpha_shared / "SKILL.md").write_text(
        "---\nname: shared-skill\ndescription: Alpha version\n---\nAlpha body\n",
        encoding="utf-8",
    )
    alpha_unique = alpha_dir / ".skills" / "alpha-unique"
    alpha_unique.mkdir(parents=True)
    (alpha_unique / "SKILL.md").write_text(
        "---\nname: alpha-unique\ndescription: Alpha unique\n---\nAlpha unique body\n",
        encoding="utf-8",
    )

    # 3. Project Beta (second in config) defines "shared-skill", "alpha-unique", and "beta-unique"
    beta_dir = projects_dir / "repo-beta"
    beta_shared = beta_dir / "skills" / "shared-skill"
    beta_shared.mkdir(parents=True)
    (beta_shared / "SKILL.md").write_text(
        "---\nname: shared-skill\ndescription: Beta version\n---\nBeta body\n",
        encoding="utf-8",
    )
    beta_colliding = beta_dir / "skills" / "alpha-unique"
    beta_colliding.mkdir(parents=True)
    (beta_colliding / "SKILL.md").write_text(
        "---\nname: alpha-unique\ndescription: Beta overriding attempt\n---\nBeta colliding body\n",
        encoding="utf-8",
    )
    beta_unique = beta_dir / "skills" / "beta-unique"
    beta_unique.mkdir(parents=True)
    (beta_unique / "SKILL.md").write_text(
        "---\nname: beta-unique\ndescription: Beta unique\n---\nBeta unique body\n",
        encoding="utf-8",
    )

    repos = [
        ExternalRepositoryConfig(
            id="alpha", url="https://github.com/org/repo-alpha.git", branch="main"
        ),
        ExternalRepositoryConfig(
            id="beta", url="https://github.com/org/repo-beta.git", branch="main"
        ),
    ]
    session.config.repositories = repos

    # 4. Test extract_session_skills (Inspector discovery order: first-seen wins)
    discovered = extract_session_skills(
        agent.id,
        session.id,
        SkillsImplementation.DEEPAGENTS,
        repositories=repos,
    )

    # shared-skill: Workspace is active, Alpha and Beta are shadowed
    shared_matches = [s for s in discovered if s.name == "shared-skill"]
    assert len(shared_matches) == 3
    assert shared_matches[0].origin_layer == "Session (skills)"
    assert shared_matches[0].active is True
    assert shared_matches[1].origin_layer == "Project repo-alpha"
    assert shared_matches[1].active is False
    assert shared_matches[2].origin_layer == "Project repo-beta"
    assert shared_matches[2].active is False

    # alpha-unique: Project Alpha active, Project Beta shadowed (Alpha > Beta)
    alpha_matches = [s for s in discovered if s.name == "alpha-unique"]
    assert len(alpha_matches) == 2
    assert alpha_matches[0].origin_layer == "Project repo-alpha (.skills)"
    assert alpha_matches[0].active is True
    assert alpha_matches[1].origin_layer == "Project repo-beta"
    assert alpha_matches[1].active is False

    # beta-unique: Project Beta is active
    beta_matches = [s for s in discovered if s.name == "beta-unique"]
    assert len(beta_matches) == 1
    assert beta_matches[0].origin_layer == "Project repo-beta"
    assert beta_matches[0].active is True

    # 5. Test get_skill_sources (DeepAgents order: last-one-wins)
    backend = SeamusOpenSandboxBackend(
        agent_id=agent.id,
        session_id=session.id,
        data_dir=data_dir,
        artifacts_dir=ws_mgr.get_session_artifacts_dir(agent.id, session.id),
        settings=SandboxSettings(workdir="/workspace"),
        skill_directories=[],
        repositories=repos,
    )
    sources = backend.get_skill_sources()
    source_paths = [s[0] for s in sources]

    # Precedence order in DeepAgents (later in list overrides earlier):
    # projects[last] (.skills then skills), projects[0] (.skills then skills), workspace, bundled
    idx_beta_dot = source_paths.index("/projects/repo-beta/.skills")
    idx_beta_plain = source_paths.index("/projects/repo-beta/skills")
    idx_alpha_dot = source_paths.index("/projects/repo-alpha/.skills")
    idx_alpha_plain = source_paths.index("/projects/repo-alpha/skills")
    idx_ws_dot = source_paths.index("/workspace/.skills")
    idx_ws_plain = source_paths.index("/workspace/skills")
    idx_bundled = source_paths.index("/skills/bundled")

    # repo-beta comes before repo-alpha (so repo-alpha wins against repo-beta)
    assert idx_beta_dot < idx_beta_plain < idx_alpha_dot < idx_alpha_plain
    # repo-alpha comes before workspace (so workspace wins against projects)
    assert idx_alpha_plain < idx_ws_dot < idx_ws_plain
    # workspace comes before bundled (so bundled wins against workspace)
    assert idx_ws_plain < idx_bundled


def test_inspector_web_search_filtering() -> None:
    """Verify that web search tools are included when enabled and excluded when set to none."""
    store = HarnessStore()
    reset_harness_store(store)

    config_enabled = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
        web_search=WebSearchImplementation.DUCKDUCKGO,
    )
    agent = store.create_agent(config_enabled, name="web-search-agent")
    session_enabled = store.create_session(str(agent.id))
    thread_enabled = store.create_thread(str(agent.id), str(session_enabled.id))

    report_enabled = build_agent_inspect_report(
        str(agent.id), str(session_enabled.id), str(thread_enabled.id)
    )
    assert report_enabled.web_search == WebSearchImplementation.DUCKDUCKGO
    enabled_tool_names = {t.name for t in report_enabled.tools}
    assert "web_search" in enabled_tool_names
    assert "fetch_web_page" in enabled_tool_names

    # Create session with web_search disabled
    session_disabled = store.create_session(
        str(agent.id),
        config=AgentConfig(
            inference=InferenceConfig(
                provider=InferenceFormat.OPENROUTER,
                base_url="https://openrouter.ai/api/v1",
                credential="sk-secret-key-12345",
            ),
            model_name="openai/gpt-oss-120b",
            web_search=WebSearchImplementation.NONE,
        ),
    )
    thread_disabled = store.create_thread(str(agent.id), str(session_disabled.id))

    report_disabled = build_agent_inspect_report(
        str(agent.id), str(session_disabled.id), str(thread_disabled.id)
    )
    assert report_disabled.web_search == WebSearchImplementation.NONE
    disabled_tool_names = {t.name for t in report_disabled.tools}
    assert "web_search" not in disabled_tool_names
    assert "fetch_web_page" not in disabled_tool_names


def test_tool_labeling_resource_and_labels() -> None:
    from seamus.harness.inspector import ToolInspectInfo, get_tool_labels

    # 1. Sandbox tool
    ls_labels = get_tool_labels("ls")
    assert [lbl.title for lbl in ls_labels] == ["sandbox", "opensandbox"]
    assert all(len(lbl.color) == 6 for lbl in ls_labels)

    # 2. Planning tool
    todo_labels = get_tool_labels("create_todo_item")
    assert [lbl.title for lbl in todo_labels] == ["planning", "seamus"]

    # 3. Web tool
    web_labels = get_tool_labels("fetch_web_page")
    assert [lbl.title for lbl in web_labels] == ["web", "seamus", "duckduckgo"]

    # 4. ToolInspectInfo model validator auto-populates labels
    info = ToolInspectInfo(name="delete", description="Delete file")
    assert [lbl.title for lbl in info.labels] == ["sandbox", "opensandbox"]
    assert info.category == "Sandbox"


def test_inspector_snapshot_includes_attempts_metadata() -> None:
    """Verify build_agent_inspect_report surfaces head_attempt_id, attempt_count, and attempts."""
    from seamus.domain.entities import AttemptTrigger

    store = HarnessStore()
    reset_harness_store(store)
    reset_runner_registry()

    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-secret-key-12345",
        ),
        model_name="openai/gpt-oss-120b",
    )
    agent = store.create_agent(cfg, name="att-inspect-agent")
    session = store.create_session(str(agent.id), name="att-inspect-session")
    t1 = session.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "id": "u1", "content": "Inspect me"})

    att2 = store.fork_attempt(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        trigger_reason="Inspect second attempt",
        target_id="u1",
        position="before",
        auto_resume=False,
    )

    report = build_agent_inspect_report(str(agent.id), str(session.id))
    assert report.head_attempt_id == att2.id
    assert report.attempt_count == 2
    assert [a.index for a in report.attempts] == [1, 2]
    assert report.attempts[0].status == "SUPERSEDED"
    assert report.attempts[1].status == "ACTIVE"
    assert report.attempts[1].trigger == "retry"


def test_inspector_endpoint_includes_usage_and_degrades_on_db_error(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /inspect and PATCH /inspector/tools surface usage and degrade on DB errors."""
    from seamus.persistence.db.repository import SqlPersistenceRepository

    agent = client.post("/api/v-alpha/agents", json={"name": "usage-inspect-agent"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session",
        json={"name": "usage-inspect-session"},
    ).json()

    sample_report: dict[str, object] = {
        "thread": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 100,
                "output_tokens": 25,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0025,
                "call_count": 1,
            }
        ],
        "attempt": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 100,
                "output_tokens": 25,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0025,
                "call_count": 1,
            }
        ],
        "attempt_chain": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 200,
                "output_tokens": 50,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.005,
                "call_count": 2,
            }
        ],
        "session": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 100,
                "output_tokens": 25,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0025,
                "call_count": 1,
            },
            {
                "role": "daemon",
                "cost_source": "estimated",
                "input_tokens": 40,
                "output_tokens": 5,
                "cached_input_tokens": 0,
                "reasoning_tokens": 0,
                "cost_usd": 0.0005,
                "call_count": 1,
            },
        ],
        "agent": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 100,
                "output_tokens": 25,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0025,
                "call_count": 1,
            },
            {
                "role": "daemon",
                "cost_source": "estimated",
                "input_tokens": 40,
                "output_tokens": 5,
                "cached_input_tokens": 0,
                "reasoning_tokens": 0,
                "cost_usd": 0.0005,
                "call_count": 1,
            },
        ],
        "agent_including_archived": [
            {
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 200,
                "output_tokens": 50,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0125,
                "call_count": 2,
            },
            {
                "role": "daemon",
                "cost_source": "estimated",
                "input_tokens": 40,
                "output_tokens": 5,
                "cached_input_tokens": 0,
                "reasoning_tokens": 0,
                "cost_usd": 0.0005,
                "call_count": 1,
            },
        ],
        "by_model": [
            {
                "model": "anthropic/claude-sonnet-4",
                "role": "agent",
                "cost_source": "provider",
                "input_tokens": 100,
                "output_tokens": 25,
                "cached_input_tokens": 10,
                "reasoning_tokens": 5,
                "cost_usd": 0.0025,
                "call_count": 1,
            }
        ],
    }

    async def fake_get_usage_report(self: object, **_kwargs: object) -> dict[str, object]:
        return sample_report

    monkeypatch.setattr(SqlPersistenceRepository, "get_usage_report", fake_get_usage_report)
    res = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}/inspect")
    assert res.status_code == 200
    usage = res.json()["usage"]
    assert usage["attempt_chain"]["cost_usd"] == pytest.approx(0.005)
    assert usage["session"]["cost_usd"] == pytest.approx(0.003)
    assert usage["session_excluding_daemons"]["cost_usd"] == pytest.approx(0.0025)
    assert usage["daemons"]["cost_usd"] == pytest.approx(0.0005)
    assert usage["agent_including_archived"]["cost_usd"] == pytest.approx(0.013)
    assert len(usage["by_model"]) == 1

    patch_res = client.patch(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}/inspector/tools",
        json={"tool_name": "execute", "enabled": False},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["usage"]["session"]["cost_usd"] == pytest.approx(0.003)

    # DB failure degrades usage to None instead of 500-ing the inspector.
    async def broken_get_usage_report(self: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(SqlPersistenceRepository, "get_usage_report", broken_get_usage_report)
    degraded = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}/inspect")
    assert degraded.status_code == 200
    assert degraded.json()["usage"] is None
