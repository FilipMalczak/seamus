"""Unit tests for daemons, naming daemons, loose slug parser, and exchange counting."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from seamus.config.models import (
    AgentConfig,
    DaemonNamingConfig,
    DaemonsConfig,
    HealthJudgeConfig,
    InferenceConfig,
    SessionHealthConfig,
)
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import (
    Attempt,
    AttemptStatus,
    Session,
    SessionBranchProvenance,
    Thread,
)
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.daemons.naming import (
    execute_session_naming,
    execute_thread_naming,
    is_stepback_trigger,
)
from seamus.harness.daemons.parser import parse_loose_slug
from seamus.harness.health import (
    ErrorDisposition,
    HealthJudgeAction,
    SessionHealthSupervisor,
)
from seamus.harness.health_judge import (
    find_last_successful_bubble,
    find_last_successful_bubble_across_attempts,
    format_health_judge_payload,
    invoke_health_judge,
    parse_health_judge_decision,
)


def test_daemon_config_validation() -> None:
    # 1. Default enabled with openai/gpt-oss-20b and agent-level provider
    d_cfg = DaemonNamingConfig()
    assert d_cfg.enabled is True
    assert d_cfg.provider is None
    assert d_cfg.model == "openai/gpt-oss-20b"

    # 2. Enabled without model raises ValueError
    with pytest.raises(ValueError, match="daemons.naming.model must be specified"):
        DaemonNamingConfig(enabled=True, model=None)

    # 3. Enabled with model succeeds
    valid_cfg = DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")
    assert valid_cfg.enabled is True
    assert valid_cfg.model == "openai/gpt-4o-mini"
    assert valid_cfg.provider is None

    # 4. Disabled with details provided is valid
    disabled_with_details = DaemonNamingConfig(
        enabled=False,
        provider=InferenceConfig(base_url="http://localhost:11434/v1"),
        model="llama3.2:3b",
    )
    assert disabled_with_details.enabled is False
    assert disabled_with_details.model == "llama3.2:3b"
    assert disabled_with_details.provider is not None

    # 5. AgentConfig daemons container and copy_with_overrides
    base_agent = AgentConfig(model_name="openai/gpt-oss-120b")
    assert base_agent.daemons.naming.enabled is True
    assert base_agent.daemons.naming.model == "openai/gpt-oss-20b"

    overridden_agent = base_agent.copy_with_overrides(
        AgentConfig(
            daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=False, model="llama3.2:3b"))
        )
    )
    assert overridden_agent.daemons.naming.enabled is False
    assert overridden_agent.daemons.naming.model == "llama3.2:3b"
    assert base_agent.daemons.naming.enabled is True


def test_parse_loose_slug_basic_and_normalization() -> None:
    assert parse_loose_slug(None) is None
    assert parse_loose_slug("") is None
    assert parse_loose_slug("   ") is None

    # Plain clean slug
    assert parse_loose_slug("fix-docker-networking") == "fix-docker-networking"

    # Spaces, uppercase, underscores
    assert parse_loose_slug("Fix Docker_Networking") == "fix-docker-networking"

    # Consecutive hyphens and leading/trailing punctuation
    assert parse_loose_slug("---Fix--Docker---Networking.---") == "fix-docker-networking"


def test_parse_loose_slug_markdown_and_quotes() -> None:
    # Fenced code block
    assert parse_loose_slug("```\nfix-docker-networking\n```") == "fix-docker-networking"
    assert parse_loose_slug("```text\nfix-docker-networking\n```") == "fix-docker-networking"

    # Triple quotes
    assert parse_loose_slug('"""fix-docker-networking"""') == "fix-docker-networking"
    assert parse_loose_slug("'''fix-docker-networking'''") == "fix-docker-networking"

    # Single/double quotes and backticks
    assert parse_loose_slug('"fix-docker-networking"') == "fix-docker-networking"
    assert parse_loose_slug("'fix-docker-networking'") == "fix-docker-networking"
    assert parse_loose_slug("`fix-docker-networking`") == "fix-docker-networking"

    # Markdown blockquote
    assert parse_loose_slug("> fix-docker-networking") == "fix-docker-networking"


def test_parse_loose_slug_prefixes_and_debris() -> None:
    # Prefixes
    assert parse_loose_slug("Output: fix-docker-networking") == "fix-docker-networking"
    assert parse_loose_slug("The slug is: fix-docker-networking") == "fix-docker-networking"
    assert parse_loose_slug("Slug: fix-docker-networking") == "fix-docker-networking"
    assert parse_loose_slug("Here is the slug: fix-docker-networking") == "fix-docker-networking"

    # Multi-line conversational output; takes first non-empty line
    multiline = "\n\nOutput: `oauth-redirect-bug`\n\nHope this helps!"
    assert parse_loose_slug(multiline) == "oauth-redirect-bug"


def test_parse_loose_slug_collision_resolution() -> None:
    occupied = {"fix-docker-networking", "fix-docker-networking-2"}
    result = parse_loose_slug("fix-docker-networking", occupied_slugs=occupied)
    assert result == "fix-docker-networking-3"


def test_is_stepback_trigger() -> None:
    # True for 2^k - 1: 1, 3, 7, 15, 31, 63, 127
    triggers = [1, 3, 7, 15, 31, 63, 127, 255]
    for count in triggers:
        assert is_stepback_trigger(count) is True, f"Expected {count} to trigger"

    # False for others
    non_triggers = [0, -1, 2, 4, 5, 6, 8, 9, 10, 14, 16, 20, 30, 32]
    for count in non_triggers:
        assert is_stepback_trigger(count) is False, f"Expected {count} not to trigger"


def test_parallel_slug_model_thread_and_session() -> None:
    # 1. Thread
    t = Thread()
    assert t.name is None
    assert t.custom_name is None
    assert t.daemon_name is None

    # Daemon names thread
    t.daemon_name = "daemon-thread-slug"
    assert t.name == "daemon-thread-slug"

    # User overrides thread
    t.name = "user-custom-slug"
    assert t.custom_name == "user-custom-slug"
    assert t.daemon_name == "daemon-thread-slug"
    assert t.name == "user-custom-slug"

    # User clears name -> falls back to daemon name
    t.name = None
    assert t.custom_name is None
    assert t.name == "daemon-thread-slug"

    # 2. Session
    agent_id = uuid4()
    s = Session(agent_id=agent_id, config=AgentConfig(model_name="openai/gpt-oss-120b"))
    assert s.name is None

    s.daemon_name = "daemon-session-slug"
    assert s.name == "daemon-session-slug"

    s.name = "user-session-slug"
    assert s.custom_name == "user-session-slug"
    assert s.name == "user-session-slug"

    s.name = None
    assert s.custom_name is None
    assert s.name == "daemon-session-slug"


def test_format_thread_history() -> None:
    events = [
        {"type": "TEXT_MESSAGE_START", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "Which database should we choose?"},
        {"type": "TEXT_MESSAGE_END"},
        {"type": "TEXT_MESSAGE_START", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "I will prepare a questionnaire."},
        {"type": "TEXT_MESSAGE_END"},
        {
            "type": "ARTIFACT_CREATED",
            "artifact_id": "art-123",
            "kind": "questionnaires",
            "title": "Database Selection",
        },
        {
            "type": "TEXT_MESSAGE_START",
            "role": "user",
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "delta": (
                f"{SYNTHETIC_MESSAGE_INDICATOR} User clicked 'submit' on artifact 'art-123' "
                'with payload: {"db": "postgres"}'
            ),
        },
        {"type": "TEXT_MESSAGE_END"},
        {"type": "TEXT_MESSAGE_START", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "Great! PostgreSQL is selected."},
        {"type": "TEXT_MESSAGE_END"},
    ]

    transcript = format_thread_history(events)
    assert "User: Which database should we choose?" in transcript
    expected_art = (
        'Assistant: I will prepare a questionnaire. [Artifact: questionnaires "Database Selection"]'
    )
    assert expected_art in transcript
    expected_action = (
        "User: [Artifact Action: 'submit' on artifact 'art-123'] Payload: {\"db\": \"postgres\"}"
    )
    assert expected_action in transcript
    assert "Assistant: Great! PostgreSQL is selected." in transcript


@pytest.mark.asyncio
async def test_execute_thread_naming_single_thread_session() -> None:
    agent_id = uuid4()
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(agent_id=agent_id, config=cfg)
    thread = session.create_thread()
    thread.events = [
        {"type": "TEXT_MESSAGE_START", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "Fix the docker networking timeout"},
        {"type": "TEXT_MESSAGE_END"},
        {"type": "TEXT_MESSAGE_START", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "I am updating the docker compose config."},
        {"type": "TEXT_MESSAGE_END"},
    ]

    mock_runner = AsyncMock()
    mock_runner.session = session
    mock_runner._loaded_secret_versions = {}
    mock_runner._resolve_agent_entity = MagicMock(return_value=None)
    mock_runner.broadcaster = AsyncMock()

    with patch(
        "seamus.harness.daemons.naming.invoke_daemon",
        new=AsyncMock(return_value=("fix-docker-timeout", None)),
    ) as invoke:
        slug = await execute_thread_naming(mock_runner, thread)

    assert slug == "fix-docker-timeout"
    assert thread.daemon_name == "fix-docker-timeout"
    # Single-thread session mirrors thread slug
    assert session.daemon_name == "fix-docker-timeout"
    # Slug parsing moved out of the engine: the daemon must be asked for raw output.
    assert invoke.await_args is not None
    assert invoke.await_args.kwargs["raw"] is True
    mock_runner._emit_daemon_answer.assert_awaited_once()
    emit_kwargs = mock_runner._emit_daemon_answer.await_args.kwargs
    assert emit_kwargs["daemon_kind"] == "naming"
    assert emit_kwargs["text"] == "fix-docker-timeout"
    assert emit_kwargs["thread"] is thread
    assert emit_kwargs["scope"] == "thread"
    assert emit_kwargs["name"] == "fix-docker-timeout"
    assert emit_kwargs["model"] == "openai/gpt-4o-mini"
    assert "Instructions:" in emit_kwargs["prompt"]
    assert "Fix the docker networking timeout" in emit_kwargs["prompt"]
    # Only THREAD_NAMED reaches the wire: bubble events belong to _emit_daemon_answer.
    mock_runner.broadcaster.broadcast.assert_called_once()
    assert mock_runner.broadcaster.broadcast.await_args.args[0]["type"] == "THREAD_NAMED"


@pytest.mark.asyncio
async def test_execute_thread_naming_no_change_preserves_names_and_emits_audit_answer() -> None:
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(
        agent_id=uuid4(), config=cfg, custom_name="custom-session", daemon_name="old-session"
    )
    thread = session.create_thread(name="custom-thread")
    thread.daemon_name = "old-thread"

    mock_runner = AsyncMock()
    mock_runner.session = session
    mock_runner._loaded_secret_versions = {}
    mock_runner._resolve_agent_entity = MagicMock(return_value=None)
    mock_runner.broadcaster = AsyncMock()

    with (
        patch(
            "seamus.harness.daemons.naming.invoke_daemon",
            new=AsyncMock(return_value=("<no-change>", None)),
        ) as invoke,
        patch("seamus.harness.daemons.naming.parse_loose_slug") as parse_slug,
    ):
        result = await execute_thread_naming(mock_runner, thread)

    assert result is None
    assert thread.custom_name == "custom-thread"
    assert thread.daemon_name == "old-thread"
    assert session.custom_name == "custom-session"
    assert session.daemon_name == "old-session"
    assert invoke.await_args is not None
    payload = invoke.await_args.kwargs["input_payload"]
    assert "Current Thread Name (custom/user-set): custom-thread" in payload
    assert "Current Thread Name (daemon-generated): old-thread" in payload
    assert "Current Thread Name (effective): custom-thread" in payload
    assert invoke.await_args is not None
    instructions = invoke.await_args.kwargs["instructions"]
    assert "overarching core topic" in instructions
    assert "<no-change>" in instructions
    mock_runner._emit_daemon_answer.assert_awaited_once()
    emit_kwargs = mock_runner._emit_daemon_answer.await_args.kwargs
    assert emit_kwargs["text"] == "<no-change>"
    assert emit_kwargs.get("name") is None
    parse_slug.assert_not_called()
    mock_runner.broadcaster.broadcast.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_session_naming_no_change_includes_provenance_and_visible_threads() -> None:
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(agent_id=uuid4(), config=cfg, custom_name="custom-session")
    session.daemon_name = "old-session"
    first = session.create_thread(name="custom-first")
    first.daemon_name = "daemon-first"
    second = session.create_thread(reuse_empty=False)
    second.daemon_name = "daemon-second"

    mock_runner = AsyncMock()
    mock_runner.session = session
    mock_runner._loaded_secret_versions = {}
    mock_runner._resolve_agent_entity = MagicMock(return_value=None)
    mock_runner.broadcaster = AsyncMock()

    with (
        patch(
            "seamus.harness.daemons.naming.invoke_daemon",
            new=AsyncMock(return_value=("<no-change>", None)),
        ) as invoke,
        patch("seamus.harness.daemons.naming.parse_loose_slug") as parse_slug,
    ):
        result = await execute_session_naming(mock_runner)

    assert result is None
    assert session.custom_name == "custom-session"
    assert session.daemon_name == "old-session"
    assert invoke.await_args is not None
    payload = invoke.await_args.kwargs["input_payload"]
    assert "Current Session Name (custom/user-set): custom-session" in payload
    assert "Current Session Name (daemon-generated): old-session" in payload
    assert "Current Session Name (effective): custom-session" in payload
    for thread in (first, second):
        entry = next(line for line in payload.splitlines() if str(thread.id) in line)
        assert f"custom/user-set name: {thread.custom_name or '(none)'}" in entry
        assert f"daemon-generated name: {thread.daemon_name}" in entry
        assert f"effective name: {thread.name or '(none)'}" in entry
    assert invoke.await_args is not None
    instructions = invoke.await_args.kwargs["instructions"]
    assert "overarching" in instructions
    assert "<no-change>" in instructions
    mock_runner._emit_daemon_answer.assert_awaited_once()
    assert mock_runner._emit_daemon_answer.await_args.kwargs["text"] == "<no-change>"
    parse_slug.assert_not_called()
    mock_runner.broadcaster.broadcast.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_session_naming_multi_thread() -> None:
    agent_id = uuid4()
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(agent_id=agent_id, config=cfg)
    t1 = session.create_thread()
    t1.daemon_name = "docker-networking"
    t1.exchange_count = 6

    t2 = session.create_thread(reuse_empty=False, name="vault-secrets")
    t2.exchange_count = 1

    assert session.total_exchange_count == 7
    assert len(session.threads) == 2

    mock_runner = AsyncMock()
    mock_runner.session = session
    mock_runner._loaded_secret_versions = {}
    mock_runner._resolve_agent_entity = MagicMock(return_value=None)
    mock_runner.broadcaster = AsyncMock()

    with patch(
        "seamus.harness.daemons.naming.invoke_daemon",
        new=AsyncMock(return_value=("infrastructure-setup", None)),
    ) as invoke:
        slug = await execute_session_naming(mock_runner)

    assert slug == "infrastructure-setup"
    assert session.daemon_name == "infrastructure-setup"
    assert invoke.await_args is not None
    assert invoke.await_args.kwargs["raw"] is True
    mock_runner._emit_daemon_answer.assert_awaited_once()
    emit_kwargs = mock_runner._emit_daemon_answer.await_args.kwargs
    assert emit_kwargs["daemon_kind"] == "naming"
    assert emit_kwargs["text"] == "infrastructure-setup"
    assert emit_kwargs["thread"] is session.get_open_thread()
    assert emit_kwargs["scope"] == "session"
    assert emit_kwargs["name"] == "infrastructure-setup"
    assert emit_kwargs["model"] == "openai/gpt-4o-mini"
    assert "Instructions:" in emit_kwargs["prompt"]
    mock_runner.broadcaster.broadcast.assert_called_once()
    assert mock_runner.broadcaster.broadcast.await_args.args[0]["type"] == "SESSION_NAMED"


@pytest.mark.asyncio
async def test_invoke_daemon_api_key_override_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import AIMessage
    from pydantic import SecretStr

    from seamus.harness.daemons.engine import invoke_daemon

    captured_kwargs: dict[str, Any] = {}

    class DummyChat:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        async def ainvoke(self, messages: Any) -> Any:
            return AIMessage(
                content="test-slug-output", additional_kwargs={"reasoning_content": ""}
            )

    monkeypatch.setattr("seamus.providers.openrouter.ReasoningChatOpenAI", DummyChat)

    # 1. With fallback_credential_id
    cfg = InferenceConfig(credential=None)
    slug = await invoke_daemon(
        provider=cfg,
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
        fallback_credential_id="test-key",
    )
    assert slug == ("test-slug-output", "")
    assert captured_kwargs["api_key"] == SecretStr("test-key")

    class DummyChatWithoutReasoning(DummyChat):
        async def ainvoke(self, messages: Any) -> Any:
            return AIMessage(content="test-slug-output")

    monkeypatch.setattr(
        "seamus.providers.openrouter.ReasoningChatOpenAI", DummyChatWithoutReasoning
    )
    slug = await invoke_daemon(
        provider=cfg,
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
        fallback_credential_id="test-key",
    )
    assert slug == ("test-slug-output", None)

    # 2. Without credential, falls back to env var
    monkeypatch.setattr("seamus.providers.openrouter.ReasoningChatOpenAI", DummyChat)
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-openrouter-key")
    slug = await invoke_daemon(
        provider=cfg,
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
    )
    assert slug == ("test-slug-output", "")
    assert captured_kwargs["api_key"] == SecretStr("env-openrouter-key")


@pytest.mark.asyncio
async def test_invoke_daemon_preserves_nonempty_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import AIMessage

    from seamus.harness.daemons.engine import invoke_daemon

    class DummyChat:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def ainvoke(self, messages: Any) -> Any:
            return AIMessage(
                content="answer",
                additional_kwargs={"reasoning_content": "considered the request"},
            )

    monkeypatch.setattr("seamus.providers.openrouter.ReasoningChatOpenAI", DummyChat)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    answer, reasoning = await invoke_daemon(
        provider=InferenceConfig(),
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
        raw=True,
    )
    assert answer == "answer"
    assert reasoning == "considered the request"


def test_agent_coolname_slug_generation_and_fallback() -> None:
    from seamus.domain.entities import Agent

    cfg = AgentConfig()

    # 1. Without name, coolname slug is generated automatically
    a1 = Agent(config=cfg)
    assert a1.custom_name is None
    assert a1.generated_name is not None
    assert len(a1.generated_name) > 0
    assert a1.name == a1.generated_name

    # 2. With explicit user name, user name takes precedence
    a2 = Agent(config=cfg, name="my-custom-agent")
    assert a2.custom_name == "my-custom-agent"
    assert a2.generated_name is not None
    assert a2.name == "my-custom-agent"

    # 3. Clearing user name falls back to generated coolname slug
    a2.name = None
    assert a2.custom_name is None
    assert a2.name == a2.generated_name


def test_health_judge_config_validation() -> None:
    # 1. Default enabled with openai/gpt-oss-120b
    judge_cfg = HealthJudgeConfig()
    assert judge_cfg.enabled is True
    assert judge_cfg.provider is None
    assert judge_cfg.model == "openai/gpt-oss-120b"

    # 2. Enabled without model raises ValueError
    with pytest.raises(ValueError, match="health.judge.model must be specified"):
        HealthJudgeConfig(enabled=True, model=None)

    # 3. Enabled with explicit model succeeds
    valid_cfg = HealthJudgeConfig(enabled=True, model="openai/gpt-4o-mini")
    assert valid_cfg.enabled is True
    assert valid_cfg.model == "openai/gpt-4o-mini"
    assert valid_cfg.provider is None

    # 4. Disabled with details provided is valid
    disabled = HealthJudgeConfig(
        enabled=False,
        provider=InferenceConfig(base_url="http://localhost:11434/v1"),
        model="llama3.2:3b",
    )
    assert disabled.enabled is False
    assert disabled.model == "llama3.2:3b"

    # 5. AgentConfig health.judge container and copy_with_overrides
    base_agent = AgentConfig(model_name="openai/gpt-oss-120b")
    assert base_agent.health.judge.enabled is True
    assert base_agent.health.judge.model == "openai/gpt-oss-120b"

    overridden = base_agent.copy_with_overrides(
        AgentConfig(
            health=SessionHealthConfig(judge=HealthJudgeConfig(enabled=False, model="llama3.2:3b"))
        )
    )
    assert overridden.health.judge.enabled is False
    assert overridden.health.judge.model == "llama3.2:3b"
    assert base_agent.health.judge.enabled is True


def test_parse_health_judge_decision() -> None:
    # 1. Structured JSON actions
    assert (
        parse_health_judge_decision('{"action": "retry_clean_point"}').action
        == HealthJudgeAction.RETRY_CLEAN_POINT
    )
    assert (
        parse_health_judge_decision('{"action": "retry_with_reseed", "delay_seconds": 3}').action
        == HealthJudgeAction.RETRY_WITH_RESEED
    )
    assert (
        parse_health_judge_decision('{"action": "pause_consult"}').action
        == HealthJudgeAction.PAUSE_CONSULT
    )
    assert parse_health_judge_decision('{"action": "fail"}').action == HealthJudgeAction.FAIL

    # 2. Truthy / Retry classifications (backward-compatible loose text)
    for token in (
        "yes",
        "YES",
        "true",
        "True",
        "1",
        "retry",
        "RETRY",
        "y",
        "t",
        "'true'",
        "`yes`.",
        "  1 \n",
        "Yes, retry please.",
        "Output: true",
    ):
        assert (
            parse_health_judge_decision(token, entry_point="crash").action
            == HealthJudgeAction.RETRY_CLEAN_POINT
        )

    # 3. Falsy / Fail classifications
    falsy_tokens: tuple[str | None, ...] = (
        "no",
        "NO",
        "false",
        "False",
        "0",
        "n",
        "f",
        "no.",
        "unrecoverable",
        "stop, its dead Jim",
        "stop",
        "",
        None,
    )
    for opt_token in falsy_tokens:
        assert (
            parse_health_judge_decision(opt_token, entry_point="crash").action
            == HealthJudgeAction.FAIL
        )


def test_find_last_successful_bubble() -> None:
    thread = Thread()

    # 1. Empty thread
    assert find_last_successful_bubble(thread) is None

    # 2. Only user message before failure
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "RUN_ERROR", "message": "unhandled failure"},
    ]
    bubble = find_last_successful_bubble(thread)
    assert bubble == ("u1", "user_message")

    # 3. User message, reasoning block, fatal error
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "REASONING_START", "message_id": "r1"},
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "thinking"},
        {"type": "REASONING_END", "message_id": "r1"},
        {"type": "RUN_ERROR", "message": "unhandled failure"},
    ]
    bubble = find_last_successful_bubble(thread)
    assert bubble == ("r1", "bot_thinking")

    # 4. User message, completed tool call group without error, fatal error
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "TOOL_CALL_START", "tool_call_id": "call-1", "name": "ls"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-1",
            "content": "file.txt",
            "is_error": False,
        },
        {"type": "RUN_ERROR", "message": "unhandled failure"},
    ]
    bubble = find_last_successful_bubble(thread)
    assert bubble == ("call-1", "tool_call")

    # 5. Tool call group where tool execution had an error (is_error=True)
    # The failed tool is not successful, falls back to user message
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "TOOL_CALL_START", "tool_call_id": "call-1", "name": "bad_tool"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-1",
            "content": "error",
            "is_error": True,
        },
        {"type": "RUN_ERROR", "message": "unhandled failure"},
    ]
    bubble = find_last_successful_bubble(thread)
    assert bubble == ("u1", "user_message")

    # 6. Two tool groups: group 1 succeeded, group 2 failed/interrupted
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "TOOL_CALL_START", "tool_call_id": "call-1", "name": "ls"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-1",
            "content": "file.txt",
            "is_error": False,
        },
        {"type": "TOOL_CALL_START", "tool_call_id": "call-2", "name": "run"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-2",
            "content": "interrupted",
            "is_error": True,
        },
        {"type": "RUN_ERROR", "message": "unhandled failure"},
    ]
    bubble = find_last_successful_bubble(thread)
    assert bubble == ("call-1", "tool_call")


def test_format_health_judge_payload_deep_lineage() -> None:
    parent_id = uuid4()
    ancestor_id = uuid4()
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(),
        provenance=SessionBranchProvenance(
            parent_session_id=parent_id,
            parent_message_id="msg-parent-99",
            parent_session_name="parent-session",
        ),
        lineage=[
            SessionBranchProvenance(
                parent_session_id=ancestor_id,
                parent_message_id="msg-anc-1",
                parent_session_name="ancestor-session",
            ),
            SessionBranchProvenance(
                parent_session_id=parent_id,
                parent_message_id="msg-parent-99",
                parent_session_name="parent-session",
            ),
        ],
    )
    thread = session.create_thread()
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "Fetch metrics and deploy."},
        {"type": "TOOL_CALL_START", "tool_call_id": "t1", "name": "fetch_metrics"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "t1",
            "content": "timeout error",
            "is_error": True,
        },
        {"type": "RUN_ERROR", "message": "First error in span"},
        {"type": "RUN_ERROR", "message": "Second fatal error in span"},
    ]

    mock_runner = MagicMock()
    mock_runner.session = session
    mock_runner.health_supervisor = SessionHealthSupervisor(
        session_id=session.id,
        config=session.config.health,
    )

    long_tb = "\n".join(f"  File 'foo.py', line {i}, in test_fn" for i in range(20))
    err_event = {
        "error_type": "DeploymentTimeoutError",
        "message": "Gateway timeout during rollout",
        "traceback": long_tb,
    }

    payload = format_health_judge_payload(
        runner=mock_runner,
        thread=thread,
        entry_point="crash",
        exc=TimeoutError("Gateway timeout during rollout"),
        err_event=err_event,
        disposition=ErrorDisposition.AMBIGUOUS,
    )

    assert "Entry Point: crash" in payload
    assert f"Lineage depth: 2, Parent session: {parent_id}" in payload
    assert "Disposition: ambiguous" in payload
    assert "Error Type: DeploymentTimeoutError" in payload
    assert "Error Message: Gateway timeout during rollout" in payload
    assert "... [truncated] ..." in payload
    assert "Fetch metrics and deploy." in payload


@pytest.mark.asyncio
async def test_invoke_health_judge_retry_confirms_input_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(
            health=SessionHealthConfig(
                judge=HealthJudgeConfig(enabled=True, model="openai/gpt-oss-120b")
            )
        ),
    )
    thread = session.create_thread()
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello world"},
        {"type": "TOOL_CALL_START", "tool_call_id": "call-1", "name": "ls"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "call-1",
            "content": "file.txt",
            "is_error": False,
        },
        {"type": "RUN_ERROR", "message": "temporary network hiccup"},
    ]

    mock_runner = MagicMock()
    mock_runner.session = session
    mock_runner._llm = None
    mock_runner._loaded_secret_versions = {}
    mock_runner.health_supervisor = SessionHealthSupervisor(
        session_id=session.id,
        config=session.config.health,
    )

    captured_kwargs: dict[str, Any] = {}

    async def mock_invoke(*args: Any, **kwargs: Any) -> tuple[str, None]:
        captured_kwargs.update(kwargs)
        return "yes", None

    monkeypatch.setattr("seamus.harness.health_judge.invoke_daemon", mock_invoke)

    res = await invoke_health_judge(
        runner=mock_runner,
        thread=thread,
        entry_point="crash",
        exc=ConnectionResetError("temporary network hiccup"),
        err_event={"error_type": "ConnectionResetError", "message": "temporary network hiccup"},
        disposition=ErrorDisposition.AMBIGUOUS,
    )

    # 1. Verify input payload passed into daemon
    assert "input_payload" in captured_kwargs
    payload = captured_kwargs["input_payload"]
    assert "Attempt count: 1" in payload
    assert "Lineage depth: 0, Parent session: none" in payload
    assert "Error Type: ConnectionResetError" in payload
    assert "Error Message: temporary network hiccup" in payload
    assert "hello world" in payload

    # 2. Verify daemon instructions passed
    instructions = captured_kwargs.get("instructions", "")
    assert "judge" in instructions.lower() or "recovery" in instructions.lower()

    # 3. Verify parsed decision and budget increment
    assert res is not None
    assert res.action == HealthJudgeAction.RETRY_CLEAN_POINT
    assert mock_runner.health_supervisor.judge_interventions_this_session == 1


def test_find_last_successful_bubble_across_attempts_walks_dag_ancestors() -> None:
    """When head attempt failed before any bubble, lookup walks parent_attempt_id DAG."""
    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    session = Session(agent_id=uuid4(), config=cfg)
    att1 = session.head_attempt
    t1 = att1.get_open_thread()
    assert t1 is not None
    t1.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "step 1"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "ok"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]
    att1.status = AttemptStatus.FAILED
    t1.is_open = False

    # Branch attempt #2 has no successful bubbles (failed right away)
    att2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=att1.id,
        config=cfg,
    )
    t2 = att2.create_thread()
    t2.events = [{"type": "RUN_ERROR", "message": "immediate timeout"}]
    session.attempts[att2.id] = att2
    session.head_attempt_id = att2.id

    found = find_last_successful_bubble_across_attempts(session)
    assert found is not None
    att_id_str, target_id, item_type = found
    assert att_id_str == str(att1.id)
    assert target_id == "a1"
    assert item_type == "bot_message"


@pytest.mark.asyncio
async def test_invoke_health_judge_no_confirms_input_and_halts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(
            health=SessionHealthConfig(
                judge=HealthJudgeConfig(enabled=True, model="openai/gpt-oss-120b")
            )
        ),
    )
    thread = session.create_thread()
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "hello"},
        {"type": "RUN_ERROR", "message": "insufficient quota"},
    ]

    mock_runner = MagicMock()
    mock_runner.session = session
    mock_runner._llm = None
    mock_runner._loaded_secret_versions = {}
    mock_runner.health_supervisor = SessionHealthSupervisor(
        session_id=session.id,
        config=session.config.health,
    )

    captured_kwargs: dict[str, Any] = {}

    async def mock_invoke(*args: Any, **kwargs: Any) -> tuple[str, None]:
        captured_kwargs.update(kwargs)
        return "no", None

    monkeypatch.setattr("seamus.harness.health_judge.invoke_daemon", mock_invoke)

    res = await invoke_health_judge(
        runner=mock_runner,
        thread=thread,
        entry_point="crash",
        exc=RuntimeError("insufficient quota"),
        err_event={"error_type": "RuntimeError", "message": "insufficient quota"},
        disposition=ErrorDisposition.AMBIGUOUS,
    )

    # 1. Confirm input details
    payload = captured_kwargs["input_payload"]
    assert "Lineage depth: 0, Parent session: none" in payload
    assert "Error Type: RuntimeError" in payload
    assert "Error Message: insufficient quota" in payload

    # 2. Confirm output decision halts (FAIL)
    assert res is not None
    assert res.action == HealthJudgeAction.FAIL


@pytest.mark.asyncio
async def test_record_naming_message_triggers_on_message_stepback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_record_naming_message counts individual messages and triggers on 1, 3, 7, ..."""
    import asyncio

    from seamus.harness.runner import SessionAgentRunner

    agent_id = uuid4()
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(agent_id=agent_id, config=cfg)
    t1 = session.create_thread()

    triggered_at: list[int] = []
    session_triggered_at: list[int] = []

    async def fake_thread_naming(runner: Any, thread: Thread) -> str:
        triggered_at.append(thread.exchange_count)
        return "mock-slug"

    async def fake_session_naming(runner: Any) -> str:
        session_triggered_at.append(session.get_open_thread().exchange_count)
        return "mock-session-slug"

    monkeypatch.setattr("seamus.harness.daemons.naming.execute_thread_naming", fake_thread_naming)
    monkeypatch.setattr("seamus.harness.daemons.naming.execute_session_naming", fake_session_naming)

    fake_runner = MagicMock(spec=SessionAgentRunner)
    fake_runner.session = session

    # Simulate 7 alternating user/assistant messages:
    # 1 (user) -> trigger, 2 (assistant) -> no, 3 (user) -> trigger,
    # 4 (assistant) -> no, 5 (user) -> no, 6 (assistant) -> no, 7 (user) -> trigger.
    for _ in range(7):
        SessionAgentRunner._record_naming_message(fake_runner, t1)
        await asyncio.sleep(0)

    assert t1.exchange_count == 7
    assert triggered_at == [1, 3, 7]

    # A new execution thread starts both naming schedules from its own count,
    # even though the aggregate session count is no longer a stepback value.
    t1.append_event({"type": "TEXT_MESSAGE_CHUNK", "delta": "first thread"})
    t2 = session.create_thread(reuse_empty=False)
    assert session.total_exchange_count == 7
    for _ in range(7):
        SessionAgentRunner._record_naming_message(fake_runner, t2)
        await asyncio.sleep(0)

    assert t2.exchange_count == 7
    assert session.total_exchange_count == 14
    assert triggered_at == [1, 3, 7, 1, 3, 7]
    assert session_triggered_at == [1, 3, 7]


@pytest.mark.asyncio
async def test_execute_thread_naming_user_only_history() -> None:
    """Thread naming works immediately after the first user message (before assistant reply)."""
    agent_id = uuid4()
    cfg = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        model_name="openai/gpt-oss-120b",
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=True, model="openai/gpt-4o-mini")),
    )
    session = Session(agent_id=agent_id, config=cfg)
    thread = session.create_thread()
    thread.events = [
        {"type": "TEXT_MESSAGE_START", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "delta": "Fix the docker networking timeout"},
        {"type": "TEXT_MESSAGE_END"},
    ]

    mock_runner = AsyncMock()
    mock_runner.session = session
    mock_runner._loaded_secret_versions = {}
    mock_runner._resolve_agent_entity = MagicMock(return_value=None)
    mock_runner.broadcaster = AsyncMock()

    with patch(
        "seamus.harness.daemons.naming.invoke_daemon",
        new=AsyncMock(return_value=("fix-docker-timeout", None)),
    ) as mock_invoke:
        slug = await execute_thread_naming(mock_runner, thread)

    assert slug == "fix-docker-timeout"
    assert thread.daemon_name == "fix-docker-timeout"
    payload = mock_invoke.call_args.kwargs["input_payload"]
    assert "User: Fix the docker networking timeout" in payload


def test_find_last_successful_bubble_handles_multiple_errors_and_forked_threads() -> None:
    """Finds latest error/completed turn, forked parent prefix, and custom start_attempt."""
    thread = Thread()
    # 1. Earlier RUN_ERROR followed by later successful turn + failed tool step + second RUN_ERROR
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "step 1"},
        {"type": "RUN_ERROR", "message": "transient failure 1"},
        {"type": "USER_INPUT", "message_id": "u2", "content": "step 2"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a2", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a2", "delta": "recovered"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a2"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc-fail", "tool_call_name": "run"},
        {"type": "RUN_ERROR", "message": "fatal failure 2"},
    ]
    assert find_last_successful_bubble(thread) == ("a2", "bot_message")

    # 2. Earlier RUN_ERROR superseded by a later completed RUN_FINISHED
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "step 1"},
        {"type": "RUN_ERROR", "message": "transient failure 1"},
        {"type": "USER_INPUT", "message_id": "u2", "content": "step 2"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a2", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a2", "delta": "completed"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a2"},
        {"type": "RUN_FINISHED"},
    ]
    assert find_last_successful_bubble(thread) == ("a2", "bot_message")

    # 3. Forked thread with only [RUN_STARTED, RUN_ERROR] resolves parent prefix via session
    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    session = Session(agent_id=uuid4(), config=cfg)
    att1 = session.head_attempt
    t1 = att1.get_open_thread()
    assert t1 is not None
    t1.events = [
        {"type": "USER_INPUT", "message_id": "u-parent", "content": "parent msg"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a-parent", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a-parent", "delta": "parent ok"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a-parent"},
        {"type": "RUN_FINISHED"},
    ]
    t1.is_open = False

    child_thread = Thread(parent_thread_id=t1.id, parent_event_cutoff=len(t1.events))
    child_thread.events = [
        {"type": "RUN_STARTED"},
        {"type": "RUN_ERROR", "message": "immediate error in forked attempt"},
    ]
    att2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=att1.id,
        config=cfg,
    )
    att2.threads[child_thread.id] = child_thread
    session.attempts[att2.id] = att2

    # Without session=, delta-only thread has no successful bubble; with session=, finds a-parent
    assert find_last_successful_bubble(child_thread) is None
    assert find_last_successful_bubble(child_thread, session=session) == (
        "a-parent",
        "bot_message",
    )

    # 4. find_last_successful_bubble_across_attempts respects start_attempt != head_attempt
    att1.status = AttemptStatus.SUPERSEDED
    att2_empty = Attempt(
        session_id=session.id,
        index=3,
        parent_attempt_id=att1.id,
        config=cfg,
    )
    t_empty = att2_empty.create_thread()
    t_empty.events = [
        {"type": "USER_INPUT", "message_id": "u-older", "content": "older attempt"},
        {"type": "RUN_FINISHED"},
    ]
    session.attempts[att2_empty.id] = att2_empty

    att_head = Attempt(
        session_id=session.id,
        index=4,
        parent_attempt_id=att2_empty.id,
        config=cfg,
    )
    t_head = att_head.create_thread()
    t_head.events = [
        {"type": "USER_INPUT", "message_id": "u-head", "content": "head msg"},
        {"type": "RUN_FINISHED"},
    ]
    session.attempts[att_head.id] = att_head
    session.head_attempt_id = att_head.id

    found_from_older = find_last_successful_bubble_across_attempts(
        session, start_attempt=att2_empty
    )
    assert found_from_older == (str(att2_empty.id), "u-older", "user_message")


@pytest.mark.asyncio
async def test_invoke_health_judge_emits_answer_bubble(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(
            health=SessionHealthConfig(
                judge=HealthJudgeConfig(enabled=True, model="openai/gpt-oss-120b")
            )
        ),
    )
    thread = session.create_thread()
    thread.events = [{"type": "USER_INPUT", "message_id": "u1", "content": "hello"}]

    mock_runner = MagicMock()
    mock_runner.session = session
    mock_runner._llm = None
    mock_runner._loaded_secret_versions = {}
    mock_runner.health_supervisor = SessionHealthSupervisor(
        session_id=session.id,
        config=session.config.health,
    )
    mock_runner._emit_daemon_answer = AsyncMock()

    answer = (
        '{"action": "pause_consult", "reason": "needs info", '
        '"guidance_note": null, "delay_seconds": 0}'
    )
    monkeypatch.setattr(
        "seamus.harness.health_judge.invoke_daemon",
        AsyncMock(return_value=(answer, None)),
    )

    await invoke_health_judge(
        runner=mock_runner,
        thread=thread,
        entry_point="crash",
        exc=RuntimeError("boom"),
        err_event={"message": "boom"},
        disposition=ErrorDisposition.AMBIGUOUS,
    )

    mock_runner._emit_daemon_answer.assert_awaited_once()
    emit_kwargs = mock_runner._emit_daemon_answer.await_args.kwargs
    assert emit_kwargs["daemon_kind"] == "health_judge"
    assert emit_kwargs["text"] == answer
    assert emit_kwargs["thread"] is thread
    assert emit_kwargs["model"] == "openai/gpt-oss-120b"
    assert "Instructions:" in emit_kwargs["prompt"]
