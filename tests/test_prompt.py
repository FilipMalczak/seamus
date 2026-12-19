"""Unit tests for structured XML system prompt engineering and dynamic runtime middleware."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from seamus.config.models import AgentConfig, InferenceConfig, ToolchainManifest
from seamus.domain.entities import Agent
from seamus.harness.prompt import (
    DEFAULT_OPERATIONAL_DIR,
    DynamicSystemPromptMiddleware,
    build_communication_style,
    build_default_identity,
    build_dynamic_context,
    build_effective_system_prompt,
    build_engineering_discipline,
    build_operating_environment,
    build_scaffold_prompt,
    build_tool_usage,
    build_toolchain_catalog_section,
)
from seamus.harness.runner import SessionAgentRunner
from seamus.harness.toolchains import build_declarative_catalog


def test_build_default_identity() -> None:
    identity = build_default_identity()
    assert "Seamus" in identity
    assert "autonomous AI software engineering agent" in identity


def test_build_operating_environment() -> None:
    env_default = build_operating_environment()
    assert env_default.workspace_directory == DEFAULT_OPERATIONAL_DIR
    assert DEFAULT_OPERATIONAL_DIR in env_default.filesystem_persistence
    assert "transient" in env_default.filesystem_persistence.lower()
    assert "sandbox" in env_default.execution_sandbox.lower()

    custom_dir = "/app/workdir"
    env_custom = build_operating_environment(custom_dir)
    assert env_custom.workspace_directory == custom_dir
    assert custom_dir in env_custom.filesystem_persistence

    mounted = build_operating_environment(mounted_projects=["/projects/seamus"])
    for env in (env_default, mounted):
        text = env.filesystem_persistence
        assert "harness-mediated RPC shim" in text
        assert "native Git elsewhere" in text
        assert "never install a client to bypass" in text


def test_build_engineering_discipline() -> None:
    discipline = build_engineering_discipline()
    assert len(discipline) >= 6
    text = " ".join(discipline).lower()
    assert "investigate before modifying" in text
    assert "surgical" in text
    assert "commentary policy" in text
    assert "scratchpad" in text
    assert "verification before completion" in text


def test_build_tool_usage() -> None:
    tools = build_tool_usage()
    assert len(tools) >= 4
    text = " ".join(tools).lower()
    assert "dedicated tools first" in text
    assert "reserve shell execution" in text
    assert "managed Git governance" in text
    assert "native Git when available" in text
    assert "bypass managed-directory governance" in text
    assert "no colon before tool calls" in text
    assert "direct communication" in text


def test_build_communication_style() -> None:
    styles = build_communication_style()
    assert len(styles) >= 4
    text = " ".join(styles).lower()
    assert "concise" in text
    assert "emoji policy" in text
    assert "markdown" in text
    assert "code citations" in text


def test_build_dynamic_context() -> None:
    fixed_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
    ctx = build_dynamic_context(
        workdir="/workspace",
        session_id="sess-123",
        agent_id="agent-456",
        timestamp=fixed_time,
    )
    assert ctx.current_timestamp == "2026-11-01T12:00:00+00:00"
    assert ctx.operational_workdir == "/workspace"
    assert ctx.session_id == "sess-123"
    assert ctx.agent_id == "agent-456"


def test_build_scaffold_prompt() -> None:
    scaffold = build_scaffold_prompt("/workspace")
    assert "<identity>" in scaffold
    assert "</identity>" in scaffold
    assert "<operating_environment>" in scaffold
    assert "<workspace_directory>/workspace</workspace_directory>" in scaffold
    assert "<engineering_discipline>" in scaffold
    assert "<list>" in scaffold
    assert '<item index="0">' in scaffold
    assert "<tool_usage>" in scaffold
    assert "<communication_style>" in scaffold
    assert "<custom_instructions>" not in scaffold
    assert "<dynamic_context>" not in scaffold


def test_build_effective_system_prompt_with_custom_and_dynamic() -> None:
    fixed_time = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
    prompt = build_effective_system_prompt(
        workdir="/custom/dir",
        custom_prompt="Always write docstrings.",
        session_id="sess-abc",
        agent_id="agent-def",
        include_dynamic_context=True,
        timestamp=fixed_time,
    )
    assert "<identity>" in prompt
    assert "<workspace_directory>/custom/dir</workspace_directory>" in prompt
    assert "<dynamic_context>" in prompt
    assert "<current_timestamp>2026-11-01T12:00:00+00:00</current_timestamp>" in prompt
    assert "<session_id>sess-abc</session_id>" in prompt
    assert "<agent_id>agent-def</agent_id>" in prompt
    assert "<custom_instructions>" in prompt
    assert "Always write docstrings." in prompt


def test_build_effective_system_prompt_omits_empty_custom() -> None:
    prompt = build_effective_system_prompt(
        workdir="/workspace",
        custom_prompt="",
        include_dynamic_context=False,
    )
    assert "<custom_instructions>" not in prompt
    assert "<dynamic_context>" not in prompt


def test_git_shim_disclosure_in_effective_prompt() -> None:
    prompt = build_effective_system_prompt(
        include_dynamic_context=False,
        mounted_projects=["/projects/seamus"],
    )
    assert "harness-mediated RPC shim" in prompt
    assert "native Git elsewhere" in prompt
    assert "never install a client to bypass" in prompt


def test_scaffold_prompt_omits_toolchain_catalog_without_sandbox() -> None:
    scaffold = build_scaffold_prompt("/workspace")
    assert "<toolchain_catalog>" not in scaffold


def test_scaffold_prompt_renders_toolchain_catalog_with_git_shim() -> None:
    catalog = build_declarative_catalog(ToolchainManifest(python="3.14.4"))
    scaffold = build_scaffold_prompt("/workspace", toolchain_catalog=catalog)

    assert "<toolchain_catalog>" in scaffold
    assert "<manager>pyenv</manager>" in scaffold
    assert "3.14.4" in scaffold
    # The Git shim entry is always present and never advertises a rejected verb.
    assert "<name>git</name>" in scaffold
    assert "seamus-shim" in scaffold
    assert "permitted verbs" in scaffold


def test_toolchain_catalog_section_is_capped() -> None:
    base = build_declarative_catalog(ToolchainManifest())
    fat = base.tools[0].model_copy(update={"usage": "x" * 5000})
    catalog = base.model_copy(update={"tools": [base.tools[1], fat, base.tools[2]]})

    section = build_toolchain_catalog_section(catalog)
    assert section is not None
    assert section.truncated is True
    assert [tool.name for tool in section.tools] == ["git", base.tools[1].name]


def test_effective_prompt_includes_toolchain_catalog() -> None:
    catalog = build_declarative_catalog(ToolchainManifest())
    prompt = build_effective_system_prompt(workdir="/workspace", toolchain_catalog=catalog)
    assert "<toolchain_catalog>" in prompt
    assert "<manager>sdkman</manager>" in prompt
    assert "<manager>nvm</manager>" in prompt


class _FakeChatModel(BaseChatModel):
    captured_messages: list[list[Any]] = []

    def _generate(
        self,
        messages: list[Any],
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.captured_messages.append(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="reply"))])

    async def _agenerate(
        self,
        messages: list[Any],
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.captured_messages.append(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="async reply"))])

    @property
    def _llm_type(self) -> str:
        return "fake-chat"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        return self


def test_dynamic_system_prompt_middleware_sync() -> None:
    call_count = 0

    def provider(_req: ModelRequest[Any]) -> str:
        nonlocal call_count
        call_count += 1
        return f"<prompt><turn>{call_count}</turn></prompt>"

    mw = DynamicSystemPromptMiddleware(prompt_provider=provider)
    model = _FakeChatModel()

    req = ModelRequest(
        model=model,
        messages=[HumanMessage(content="hello")],
        system_prompt="initial",
    )

    def handler(overridden_req: ModelRequest[Any]) -> ModelResponse[Any]:
        assert overridden_req.system_message is not None
        assert overridden_req.system_message.content == "<prompt><turn>1</turn></prompt>"
        return ModelResponse([AIMessage(content="done")])

    res = mw.wrap_model_call(req, handler)
    assert isinstance(res, ModelResponse)
    assert res.result[0].content == "done"
    assert call_count == 1


@pytest.mark.asyncio
async def test_dynamic_system_prompt_middleware_async() -> None:
    call_count = 0

    def provider(_req: ModelRequest[Any]) -> str:
        nonlocal call_count
        call_count += 1
        return f"<prompt><turn>{call_count}</turn></prompt>"

    mw = DynamicSystemPromptMiddleware(prompt_provider=provider)
    model = _FakeChatModel()

    req = ModelRequest(
        model=model,
        messages=[HumanMessage(content="hello")],
        system_prompt="initial",
    )

    async def ahandler(overridden_req: ModelRequest[Any]) -> ModelResponse[Any]:
        assert overridden_req.system_message is not None
        assert overridden_req.system_message.content == "<prompt><turn>1</turn></prompt>"
        return ModelResponse([AIMessage(content="async done")])

    res = await mw.awrap_model_call(req, ahandler)
    assert isinstance(res, ModelResponse)
    assert res.result[0].content == "async done"
    assert call_count == 1


def test_session_agent_runner_system_prompts() -> None:
    config = AgentConfig(
        model_name="openai/gpt-4o",
        inference=InferenceConfig(credential="sk-test", base_url="https://api.openai.com/v1"),
        system_prompt="Custom project instructions.",
    )
    agent = Agent(config=config, name="prompt-test-agent")
    session = agent.create_session(name="prompt-test-session")

    captured_kwargs: dict[str, Any] = {}

    def fake_create_deep_agent(**kwargs: Any) -> MagicMock:
        captured_kwargs.update(kwargs)
        return MagicMock()

    from unittest.mock import patch

    with patch("seamus.harness.runner.create_deep_agent", side_effect=fake_create_deep_agent):
        runner = SessionAgentRunner(session=session, agent_entity=agent)

    # Verify properties
    assert "<identity>" in runner.sandbox_system_prompt
    assert "<workspace_directory>/workspace</workspace_directory>" in runner.sandbox_system_prompt
    assert "<custom_instructions>" not in runner.sandbox_system_prompt

    effective = runner.effective_system_prompt
    assert "<identity>" in effective
    assert "<dynamic_context>" in effective
    assert "<custom_instructions>" in effective
    assert "Custom project instructions." in effective

    # Verify create_deep_agent arguments
    assert "<identity>" in captured_kwargs["system_prompt"]
    assert any(isinstance(m, DynamicSystemPromptMiddleware) for m in captured_kwargs["middleware"])


@pytest.mark.asyncio
async def test_dynamic_prompt_with_todo_list_middleware_composition() -> None:
    """Verify DynamicSystemPromptMiddleware + TodoListMiddleware prompt composition."""
    from langchain.agents.middleware import TodoListMiddleware

    dynamic_mw = DynamicSystemPromptMiddleware(prompt_provider=lambda _req: "<seamus_prompt/>")
    todo_mw = TodoListMiddleware()

    captured_requests: list[ModelRequest[Any]] = []

    async def fake_handler(req: ModelRequest[Any]) -> ModelResponse[Any]:
        captured_requests.append(req)
        return ModelResponse([AIMessage(content="done")])

    req = ModelRequest(
        model=_FakeChatModel(),
        messages=[HumanMessage(content="test")],
        system_prompt="base",
    )

    async def call_todo(r: ModelRequest[Any]) -> ModelResponse[Any]:
        res = await todo_mw.awrap_model_call(r, fake_handler)
        assert isinstance(res, ModelResponse)
        return res

    res = await dynamic_mw.awrap_model_call(req, call_todo)
    assert isinstance(res, ModelResponse)
    assert len(captured_requests) == 1
    final_sys = captured_requests[0].system_message
    assert final_sys is not None

    content_str = str(final_sys.content)
    assert "<seamus_prompt/>" in content_str
    assert "write_todos" in content_str


def test_discover_context_files_ordering_and_deduplication(tmp_path: Path) -> None:
    """Verify discover_context_files ordering, sorting, and deduplication."""
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.harness.prompt import (
        DEFAULT_RULES_PATTERNS,
        discover_context_files,
    )

    workspace_dir = tmp_path / "workspace"
    projects_dir = tmp_path / "projects"
    workspace_dir.mkdir(parents=True)
    projects_dir.mkdir(parents=True)

    # 1. Setup workspace files (with leading/trailing newlines to verify stripping)
    (workspace_dir / "AGENTS.md").write_text(
        "\n\nWorkspace AGENTS instructions\n\n", encoding="utf-8"
    )
    rules_dir = workspace_dir / ".seamus" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "02-testing.md").write_text("Test rules", encoding="utf-8")
    (rules_dir / "01-architecture.md").write_text("Architecture rules", encoding="utf-8")

    # .git directory in workspace should be ignored
    git_dir = workspace_dir / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "config").write_text("git config", encoding="utf-8")

    # 2. Setup project files
    repo1_dir = projects_dir / "repo-alpha"
    repo1_dir.mkdir(parents=True)
    (repo1_dir / "AGENTS.md").write_text("Repo Alpha AGENTS", encoding="utf-8")
    repo1_rules = repo1_dir / ".seamus" / "rules"
    repo1_rules.mkdir(parents=True)
    (repo1_rules / "style.md").write_text("Alpha style", encoding="utf-8")

    repo2_dir = projects_dir / "repo-beta"
    repo2_dir.mkdir(parents=True)
    (repo2_dir / "AGENTS.md").write_text("Repo Beta AGENTS", encoding="utf-8")

    repos = [
        ExternalRepositoryConfig(
            id="alpha", url="https://github.com/org/repo-alpha.git", branch="main"
        ),
        ExternalRepositoryConfig(
            id="beta", url="https://github.com/org/repo-beta.git", branch="main"
        ),
    ]

    discovered = discover_context_files(
        workspace_data_dir=workspace_dir,
        repositories=repos,
        projects_dir=projects_dir,
        rules_patterns=DEFAULT_RULES_PATTERNS,
    )

    expected_paths = [
        "/workspace/AGENTS.md",
        "/workspace/.seamus/rules/01-architecture.md",
        "/workspace/.seamus/rules/02-testing.md",
        "/projects/repo-alpha/AGENTS.md",
        "/projects/repo-alpha/.seamus/rules/style.md",
        "/projects/repo-beta/AGENTS.md",
    ]
    actual_paths = [item.path for item in discovered]
    assert actual_paths == expected_paths

    assert discovered[0].content == "Workspace AGENTS instructions"
    assert discovered[1].content == "Architecture rules"
    assert discovered[2].content == "Test rules"
    assert discovered[3].content == "Repo Alpha AGENTS"
    assert discovered[4].content == "Alpha style"
    assert discovered[5].content == "Repo Beta AGENTS"

    # Test deduplication: overlapping patterns should keep earliest match
    overlapping = discover_context_files(
        workspace_data_dir=workspace_dir,
        repositories=repos,
        projects_dir=projects_dir,
        rules_patterns=["AGENTS.md", "**/*.md"],
    )
    # /workspace/AGENTS.md should appear only once (under AGENTS.md, not again under **/*.md)
    ws_agents_matches = [item for item in overlapping if item.path == "/workspace/AGENTS.md"]
    assert len(ws_agents_matches) == 1


def test_discover_context_files_size_and_binary_safeguards(tmp_path: Path) -> None:
    """Verify large files (> max_file_size_bytes) and binary files are skipped safely."""
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir(parents=True)

    # Valid file
    (workspace_dir / "AGENTS.md").write_text("Valid text", encoding="utf-8")

    # Binary file that fails utf-8 decoding
    rules_dir = workspace_dir / ".seamus" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "binary.bin").write_bytes(b"\x80\xff\xfe\x00\x01\x02")

    # Oversized file
    (rules_dir / "large.md").write_text("X" * 200, encoding="utf-8")

    discovered = discover_context_files(
        workspace_data_dir=workspace_dir,
        rules_patterns=["AGENTS.md", ".seamus/rules/**"],
        max_file_size_bytes=100,  # lower limit for test
    )

    paths = [item.path for item in discovered]
    assert paths == ["/workspace/AGENTS.md"]


def test_discover_context_files_injects_workspace_plan_fallback(tmp_path: Path) -> None:
    """The workspace plan document is injected even when no rules pattern matches."""
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir(parents=True)
    (workspace_dir / "plan.md").write_text("\n\n# Plan\n\nDo the thing.\n", encoding="utf-8")
    (workspace_dir / "plan.txt").write_text("Plain text plan", encoding="utf-8")

    discovered = discover_context_files(
        workspace_data_dir=workspace_dir,
        rules_patterns=["AGENTS.md"],
    )

    assert [item.path for item in discovered] == ["/workspace/plan.md"]
    assert discovered[0].content == "# Plan\n\nDo the thing."


def test_discover_context_files_plan_txt_used_when_md_missing_or_blank(tmp_path: Path) -> None:
    """plan.txt is the fallback when plan.md is absent or blank."""
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir(parents=True)
    (workspace_dir / "plan.txt").write_text("Plain text plan", encoding="utf-8")

    only_txt = discover_context_files(
        workspace_data_dir=workspace_dir, rules_patterns=["AGENTS.md"]
    )
    assert [item.path for item in only_txt] == ["/workspace/plan.txt"]
    assert only_txt[0].content == "Plain text plan"

    (workspace_dir / "plan.md").write_text("   \n\t\n", encoding="utf-8")
    blank_md = discover_context_files(
        workspace_data_dir=workspace_dir, rules_patterns=["AGENTS.md"]
    )
    assert [item.path for item in blank_md] == ["/workspace/plan.txt"]


def test_discover_context_files_plan_fallback_is_least_important(tmp_path: Path) -> None:
    """A user pattern matching plan.md keeps the earliest (pattern) position."""
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    projects_dir = tmp_path / "projects"
    workspace_dir.mkdir(parents=True)
    repo_dir = projects_dir / "repo-alpha"
    repo_dir.mkdir(parents=True)
    (workspace_dir / "plan.md").write_text("Workspace plan", encoding="utf-8")
    (repo_dir / "AGENTS.md").write_text("Repo Alpha AGENTS", encoding="utf-8")
    (repo_dir / "plan.md").write_text("Repo plan", encoding="utf-8")

    repos = [
        ExternalRepositoryConfig(
            id="alpha", url="https://github.com/org/repo-alpha.git", branch="main"
        ),
    ]

    discovered = discover_context_files(
        workspace_data_dir=workspace_dir,
        repositories=repos,
        projects_dir=projects_dir,
        rules_patterns=["**/*.md"],
    )

    paths = [item.path for item in discovered]
    assert paths.count("/workspace/plan.md") == 1
    assert paths[0] == "/workspace/plan.md"
    assert paths[1:] == [
        "/projects/repo-alpha/AGENTS.md",
        "/projects/repo-alpha/plan.md",
    ]


def test_discover_context_files_plan_fallback_ignores_project_plans(tmp_path: Path) -> None:
    """Mounted repositories' own plan.md files are never discovered."""
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    projects_dir = tmp_path / "projects"
    workspace_dir.mkdir(parents=True)
    repo_dir = projects_dir / "repo-alpha"
    repo_dir.mkdir(parents=True)
    (repo_dir / "plan.md").write_text("Repo plan", encoding="utf-8")

    repos = [
        ExternalRepositoryConfig(
            id="alpha", url="https://github.com/org/repo-alpha.git", branch="main"
        ),
    ]

    discovered = discover_context_files(
        workspace_data_dir=workspace_dir,
        repositories=repos,
        projects_dir=projects_dir,
        rules_patterns=["AGENTS.md"],
    )

    assert discovered == []


def test_discover_context_files_plan_fallback_respects_empty_patterns(
    tmp_path: Path,
) -> None:
    """The plan fallback runs even when rules_patterns is an explicit empty list."""
    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir(parents=True)
    (workspace_dir / "plan.md").write_text("Workspace plan", encoding="utf-8")

    discovered = discover_context_files(workspace_data_dir=workspace_dir, rules_patterns=[])
    assert [item.path for item in discovered] == ["/workspace/plan.md"]

    empty_workspace = tmp_path / "empty-workspace"
    empty_workspace.mkdir(parents=True)
    assert discover_context_files(workspace_data_dir=empty_workspace, rules_patterns=[]) == []


def test_discover_context_files_plan_fallback_skips_oversized(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An oversized plan.md is skipped with a warning and plan.txt is used instead."""
    import logging

    from seamus.harness.prompt import discover_context_files

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir(parents=True)
    (workspace_dir / "plan.md").write_text("X" * 200, encoding="utf-8")
    (workspace_dir / "plan.txt").write_text("small plan", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="seamus.harness.prompt"):
        discovered = discover_context_files(
            workspace_data_dir=workspace_dir,
            rules_patterns=["AGENTS.md"],
            max_file_size_bytes=50,
        )

    assert [item.path for item in discovered] == ["/workspace/plan.txt"]
    assert "Skipping context file /workspace/plan.md" in caplog.text

    (workspace_dir / "plan.txt").unlink()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="seamus.harness.prompt"):
        oversized_only = discover_context_files(
            workspace_data_dir=workspace_dir,
            rules_patterns=["AGENTS.md"],
            max_file_size_bytes=50,
        )
    assert oversized_only == []
    assert "Skipping context file /workspace/plan.md" in caplog.text


def test_discovered_context_prompt_xml_serialization() -> None:
    """Verify system prompt includes <discovered_context> when items exist, omitted when empty."""
    from seamus.harness.prompt import DiscoveredContextItem, build_effective_system_prompt

    # 1. With items
    items = [
        DiscoveredContextItem(path="/workspace/AGENTS.md", content="Follow rules."),
        DiscoveredContextItem(path="/projects/repo/style.md", content="Use snake_case."),
    ]
    prompt_with_items = build_effective_system_prompt(
        discovered_context=items,
        include_dynamic_context=False,
    )
    assert "<discovered_context>" in prompt_with_items
    assert "<path>/workspace/AGENTS.md</path>" in prompt_with_items
    assert "<content>Follow rules.</content>" in prompt_with_items
    assert "<path>/projects/repo/style.md</path>" in prompt_with_items
    assert "<content>Use snake_case.</content>" in prompt_with_items

    # 2. With empty list or None
    prompt_none = build_effective_system_prompt(
        discovered_context=None, include_dynamic_context=False
    )
    assert "<discovered_context>" not in prompt_none

    prompt_empty = build_effective_system_prompt(
        discovered_context=[], include_dynamic_context=False
    )
    assert "<discovered_context>" not in prompt_empty


def test_plan_prompt_xml_serialization() -> None:
    """Verify system prompt includes <plan> when plan is provided, omitted when empty."""
    from seamus.domain.entities import TodoItem
    from seamus.harness.prompt import build_effective_system_prompt
    from seamus.harness.todos import render_plan_text

    # 1. With plan items
    items = [
        TodoItem(id="abcd", content="Implement authentication", status="wip", position=1),
        TodoItem(id="1abc", content="Write tests", status="done", parent_id="abcd", position=1),
    ]
    plan_str = render_plan_text(items)
    prompt_with_plan = build_effective_system_prompt(
        plan=plan_str,
        include_dynamic_context=False,
    )
    assert "<plan>" in prompt_with_plan
    assert "1. (abcd) [WIP] Implement authentication" in prompt_with_plan
    assert "  1.1. (1abc) [DONE] Write tests" in prompt_with_plan
    assert "</plan>" in prompt_with_plan

    # 2. When plan is None or empty
    prompt_no_plan = build_effective_system_prompt(
        plan=None,
        include_dynamic_context=False,
    )
    assert "<plan>" not in prompt_no_plan
    assert "</plan>" not in prompt_no_plan

    prompt_empty_plan = build_effective_system_prompt(
        plan="",
        include_dynamic_context=False,
    )
    assert "<plan>" not in prompt_empty_plan


def test_prompt_artifacts_implementation_none() -> None:
    """Verify that when artifacts_implementation=none, artifact prompt pieces disappear."""
    from seamus.config.models import ArtifactsImplementation
    from seamus.harness.prompt import (
        build_effective_system_prompt,
        build_operating_environment,
        build_scaffold_prompt,
        build_user_inquiry,
    )

    # 1. user_inquiry returns None
    inquiry = build_user_inquiry(artifacts_implementation=ArtifactsImplementation.NONE)
    assert inquiry is None

    # 2. operating environment omits artifacts directory and access
    env = build_operating_environment(artifacts_implementation=ArtifactsImplementation.NONE)
    assert env.artifacts_directory is None
    assert env.artifacts_access is None
    assert "/artifacts" not in env.filesystem_persistence

    # 3. Scaffold prompt completely omits user_inquiry, artifacts mounts, and tools
    scaffold = build_scaffold_prompt(artifacts_implementation=ArtifactsImplementation.NONE)
    assert "<user_inquiry>" not in scaffold
    assert "<artifacts_directory>" not in scaffold
    assert "<artifacts_access>" not in scaffold
    assert "/artifacts" not in scaffold
    assert "make_artifact" not in scaffold
    assert "make_questionnaire" not in scaffold
    assert "make_form" not in scaffold
    assert "make_plan" not in scaffold
    assert "wait_for_click" not in scaffold

    # 4. Discuss phase prompt with artifacts_implementation=none
    discuss_prompt = build_effective_system_prompt(
        mode="plan",
        phase="discuss",
        artifacts_implementation=ArtifactsImplementation.NONE,
    )
    assert "<user_inquiry>" not in discuss_prompt
    assert "/artifacts" not in discuss_prompt
    assert "make_questionnaire" not in discuss_prompt
    assert "make_form" not in discuss_prompt
    assert "make_plan" not in discuss_prompt
    assert "start_executing" not in discuss_prompt

    # 5. Make phase prompt with artifacts_implementation=none
    make_prompt = build_effective_system_prompt(
        mode="plan",
        phase="make",
        artifacts_implementation=ArtifactsImplementation.NONE,
    )
    assert "<user_inquiry>" not in make_prompt
    assert "/artifacts" not in make_prompt
    assert "make_plan" not in make_prompt
    assert "update_plan" not in make_prompt
    assert "edit_plan" not in make_prompt
    assert "active_plan_context" not in make_prompt
    assert "start_executing" in make_prompt
    assert "CRITICAL BOUNDARY" in make_prompt
    assert "MUST NOT perform any implementation work" in make_prompt

    # 5b. Make phase prompt with artifacts_implementation=seamus uses Proceed button
    make_prompt_seamus = build_effective_system_prompt(
        mode="plan",
        phase="make",
        artifacts_implementation=ArtifactsImplementation.SEAMUS,
    )
    assert "start_executing" not in make_prompt_seamus
    assert "Proceed" in make_prompt_seamus

    # 6. Execute phase prompt with artifacts_implementation=none
    execute_prompt = build_effective_system_prompt(
        mode="plan",
        phase="execute",
        artifacts_implementation=ArtifactsImplementation.NONE,
    )
    assert "<user_inquiry>" not in execute_prompt
    assert "/artifacts" not in execute_prompt
    assert "start_executing" not in execute_prompt

    # 7. Synthetic message indicator explanation is config-independent (present even when NONE)
    from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR

    for rendered in (scaffold, discuss_prompt, make_prompt, execute_prompt):
        assert SYNTHETIC_MESSAGE_INDICATOR in rendered
        assert "authoritative harness notification" in rendered

    chat_prompt_none = build_effective_system_prompt(
        mode="chat",
        artifacts_implementation=ArtifactsImplementation.NONE,
    )
    assert SYNTHETIC_MESSAGE_INDICATOR in chat_prompt_none


def test_prompt_orders_static_sections_before_volatile_sections() -> None:
    """INV-027 / 0096: static prompt sections precede volatile skills, plan, and dynamic_context."""
    from seamus.harness.prompt import (
        AvailableSkillPromptItem,
        DiscoveredContextItem,
        SkillsPromptDocument,
    )

    catalog = build_declarative_catalog(ToolchainManifest())
    prompt = build_effective_system_prompt(
        toolchain_catalog=catalog,
        discovered_context=[DiscoveredContextItem(path="/workspace/AGENTS.md", content="rules")],
        custom_prompt="Custom prompt block.",
        skills=SkillsPromptDocument(
            available_skills=[AvailableSkillPromptItem(name="demo", description="demo skill")]
        ),
        plan="1. (abcd) [WIP] Step one",
        include_dynamic_context=True,
        session_id="sess-1",
        agent_id="agent-1",
    )

    static_tail_tags = ["<toolchain_catalog>", "<discovered_context>", "<custom_instructions>"]
    volatile_tags = ["<skills>", "<plan>", "<dynamic_context>"]
    for s_tag in static_tail_tags:
        for v_tag in volatile_tags:
            assert prompt.index(s_tag) < prompt.index(v_tag)
    assert prompt.index("<skills>") < prompt.index("<plan>") < prompt.index("<dynamic_context>")


def test_runner_freezes_timestamp_within_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-027 / 0096: consecutive prompt builds within one turn share identical timestamp."""
    from unittest.mock import patch

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    config = AgentConfig(
        model_name="openai/gpt-4o",
        inference=InferenceConfig(credential="sk-test", base_url="https://api.openai.com/v1"),
    )
    agent = Agent(config=config, name="ts-agent")
    session = agent.create_session(name="ts-session")

    with patch("seamus.harness.runner.create_deep_agent", return_value=MagicMock()):
        runner = SessionAgentRunner(session=session, agent_entity=agent)

    frozen_ts = datetime(2026, 12, 7, 15, 0, 0, tzinfo=UTC)
    runner._turn_timestamp = frozen_ts
    p1 = runner._provide_prompt_for_request(MagicMock())
    p2 = runner._provide_prompt_for_request(MagicMock())
    assert p1 == p2
    assert "<current_timestamp>2026-12-07T15:00:00+00:00</current_timestamp>" in p1


def test_conditional_mounted_projects_and_todo_guidance() -> None:
    """0096: projects omitted when unmounted, cited when mounted; todos gated on SEAMUS."""
    from seamus.config.models import TodoImplementation
    from seamus.harness.todos import SeamusTodoMiddleware
    from seamus.persistence.workspace import GitWorkspaceManager

    prompt_no_proj = build_effective_system_prompt(
        include_dynamic_context=False,
        mounted_projects=None,
    )
    assert "<projects_directory>" not in prompt_no_proj
    assert "/projects/" not in prompt_no_proj

    prompt_with_proj = build_effective_system_prompt(
        include_dynamic_context=False,
        mounted_projects=["/projects/seamus"],
    )
    assert "<projects_directory>/projects</projects_directory>" in prompt_with_proj
    assert "/projects/seamus" in prompt_with_proj

    tools_seamus = build_tool_usage(todo_implementation=TodoImplementation.SEAMUS)
    assert "create_todo_item" in " ".join(tools_seamus)

    for impl in (TodoImplementation.NONE, TodoImplementation.DEEPAGENTS):
        tools_other = build_tool_usage(todo_implementation=impl)
        assert "create_todo_item" not in " ".join(tools_other)

    # Auto-state propagation rules reside on edit_todo_item's tool description.
    from uuid import uuid4

    todo_mw = SeamusTodoMiddleware(
        get_thread=lambda: None,
        workspace_manager=GitWorkspaceManager(),
        agent_id=uuid4(),
        session_id=uuid4(),
    )
    edit_tool = next(t for t in todo_mw.tools if t.name == "edit_todo_item")
    assert "Auto-state rules" in edit_tool.description


def test_plan_phase_handoff_contracts_and_exploration_caps() -> None:
    """0096: Discuss produces self-sufficient notes; Make/Execute enforce exploration caps."""
    from seamus.config.models import ArtifactsImplementation

    discuss_prompt = build_effective_system_prompt(
        mode="plan", phase="discuss", include_dynamic_context=False
    )
    assert "self-sufficient notes" in discuss_prompt
    assert "Batch clarifying questions" in discuss_prompt

    make_seamus = build_effective_system_prompt(
        mode="plan",
        phase="make",
        artifacts_implementation=ArtifactsImplementation.SEAMUS,
        include_dynamic_context=False,
    )
    assert "Exploration cap" in make_seamus
    assert "Do NOT broadly re-explore" in make_seamus

    make_none = build_effective_system_prompt(
        mode="plan",
        phase="make",
        artifacts_implementation=ArtifactsImplementation.NONE,
        include_dynamic_context=False,
    )
    assert "/workspace/plan.md" in make_none

    exec_none = build_effective_system_prompt(
        mode="plan",
        phase="execute",
        artifacts_implementation=ArtifactsImplementation.NONE,
        include_dynamic_context=False,
    )
    assert "/workspace/plan.md" in exec_none
    assert "Exploration cap" in exec_none
    assert "Explicit newer user messages" in exec_none
    assert "update the active task" in exec_none
    assert "follow-ups are not scope creep" in exec_none
    assert "clear user follow-up remains unresolved" in exec_none
    assert "resume_discussing" in discuss_prompt
    assert "discard()" not in discuss_prompt
    assert "resume_discussing" in make_seamus
    assert "discard()" not in make_seamus
    assert "resume_discussing" in make_none
    assert "discard()" not in make_none
    assert "resume_discussing" in exec_none
    assert "discard()" not in exec_none


def test_chat_prompt_advertises_enter_plan_mode() -> None:
    """Chat mode advertises enter_plan_mode() for work that warrants the Plan workflow."""
    from seamus.config.models import ArtifactsImplementation

    for impl in (ArtifactsImplementation.SEAMUS, ArtifactsImplementation.NONE):
        chat_prompt = build_effective_system_prompt(
            mode="chat",
            artifacts_implementation=impl,
            include_dynamic_context=False,
        )
        assert "enter_plan_mode" in chat_prompt
        assert "discard()" not in chat_prompt
        assert "resume_discussing" not in chat_prompt
