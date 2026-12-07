"""Unit tests for daemons, naming daemons, loose slug parser, and exchange counting."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from seamus.config.models import (
    AgentConfig,
    DaemonAutocontinueConfig,
    DaemonNamingConfig,
    DaemonsConfig,
    InferenceConfig,
)
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import (
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    Session,
    SessionBranchProvenance,
    Thread,
)
from seamus.harness.daemons.autocontinue import (
    _format_autocontinue_payload,
    execute_autocontinue,
    find_last_successful_bubble,
    find_last_successful_bubble_across_attempts,
    parse_autocontinue_response,
)
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.daemons.naming import (
    execute_session_naming,
    execute_thread_naming,
    is_stepback_trigger,
)
from seamus.harness.daemons.parser import parse_loose_slug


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
        new=AsyncMock(return_value="fix-docker-timeout"),
    ):
        slug = await execute_thread_naming(mock_runner, thread)

    assert slug == "fix-docker-timeout"
    assert thread.daemon_name == "fix-docker-timeout"
    # Single-thread session mirrors thread slug
    assert session.daemon_name == "fix-docker-timeout"
    mock_runner.broadcaster.broadcast.assert_called_once()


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
        new=AsyncMock(return_value="infrastructure-setup"),
    ):
        slug = await execute_session_naming(mock_runner)

    assert slug == "infrastructure-setup"
    assert session.daemon_name == "infrastructure-setup"
    mock_runner.broadcaster.broadcast.assert_called_once()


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
            return AIMessage(content="test-slug-output")

    monkeypatch.setattr("seamus.harness.runner.ReasoningChatOpenAI", DummyChat)

    # 1. With fallback_credential_id
    cfg = InferenceConfig(credential=None)
    slug = await invoke_daemon(
        provider=cfg,
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
        fallback_credential_id="test-key",
    )
    assert slug == "test-slug-output"
    assert captured_kwargs["api_key"] == SecretStr("test-key")

    # 2. Without credential, falls back to env var
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-openrouter-key")
    slug = await invoke_daemon(
        provider=cfg,
        model="openai/gpt-4o-mini",
        instructions="Instructions",
        input_payload="Input",
    )
    assert slug == "test-slug-output"
    assert captured_kwargs["api_key"] == SecretStr("env-openrouter-key")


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


def test_autocontinue_config_validation() -> None:
    # 1. Default enabled with openai/gpt-oss-120b
    ac_cfg = DaemonAutocontinueConfig()
    assert ac_cfg.enabled is True
    assert ac_cfg.provider is None
    assert ac_cfg.model == "openai/gpt-oss-120b"

    # 2. Enabled without model raises ValueError
    with pytest.raises(ValueError, match="daemons.autocontinue.model must be specified"):
        DaemonAutocontinueConfig(enabled=True, model=None)

    # 3. Enabled with explicit model succeeds
    valid_cfg = DaemonAutocontinueConfig(enabled=True, model="openai/gpt-4o-mini")
    assert valid_cfg.enabled is True
    assert valid_cfg.model == "openai/gpt-4o-mini"
    assert valid_cfg.provider is None

    # 4. Disabled with details provided is valid
    disabled = DaemonAutocontinueConfig(
        enabled=False,
        provider=InferenceConfig(base_url="http://localhost:11434/v1"),
        model="llama3.2:3b",
    )
    assert disabled.enabled is False
    assert disabled.model == "llama3.2:3b"

    # 5. AgentConfig daemons container and copy_with_overrides
    base_agent = AgentConfig(model_name="openai/gpt-oss-120b")
    assert base_agent.daemons.autocontinue.enabled is True
    assert base_agent.daemons.autocontinue.model == "openai/gpt-oss-120b"

    overridden = base_agent.copy_with_overrides(
        AgentConfig(
            daemons=DaemonsConfig(
                autocontinue=DaemonAutocontinueConfig(enabled=False, model="llama3.2:3b")
            )
        )
    )
    assert overridden.daemons.autocontinue.enabled is False
    assert overridden.daemons.autocontinue.model == "llama3.2:3b"
    assert base_agent.daemons.autocontinue.enabled is True


def test_parse_autocontinue_response() -> None:
    # 1. Truthy / Retry classifications
    assert parse_autocontinue_response("yes") is True
    assert parse_autocontinue_response("YES") is True
    assert parse_autocontinue_response("true") is True
    assert parse_autocontinue_response("True") is True
    assert parse_autocontinue_response("1") is True
    assert parse_autocontinue_response("retry") is True
    assert parse_autocontinue_response("RETRY") is True
    assert parse_autocontinue_response("y") is True
    assert parse_autocontinue_response("t") is True
    assert parse_autocontinue_response("'true'") is True
    assert parse_autocontinue_response("`yes`.") is True
    assert parse_autocontinue_response("  1 \n") is True
    assert parse_autocontinue_response("Yes, retry please.") is True
    assert parse_autocontinue_response("Output: true") is True

    # 2. Falsy / No classifications
    assert parse_autocontinue_response("no") is False
    assert parse_autocontinue_response("NO") is False
    assert parse_autocontinue_response("false") is False
    assert parse_autocontinue_response("False") is False
    assert parse_autocontinue_response("0") is False
    assert parse_autocontinue_response("n") is False
    assert parse_autocontinue_response("f") is False
    assert parse_autocontinue_response("no.") is False
    assert parse_autocontinue_response("unrecoverable") is False
    assert parse_autocontinue_response("stop, its dead Jim") is False
    assert parse_autocontinue_response("stop") is False
    assert parse_autocontinue_response("") is False
    assert parse_autocontinue_response(None) is False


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


def test_format_autocontinue_payload_deep_lineage() -> None:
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

    long_tb = "\n".join(f"  File 'foo.py', line {i}, in test_fn" for i in range(20))
    err_event = {
        "error_type": "DeploymentTimeoutError",
        "message": "Gateway timeout during rollout",
        "traceback": long_tb,
    }

    payload = _format_autocontinue_payload(
        runner=mock_runner,
        thread=thread,
        exc=TimeoutError("Gateway timeout during rollout"),
        err_event=err_event,
    )

    assert "Session lineage depth: 2" in payload
    assert f"Prior parent session: {parent_id}" in payload
    assert "Total errors in current thread: 2" in payload
    assert "Failed tool executions in span: 1" in payload
    assert "Error Type: DeploymentTimeoutError" in payload
    assert "Error Message: Gateway timeout during rollout" in payload
    assert "... [truncated] ..." in payload
    assert "Fetch metrics and deploy." in payload


@pytest.mark.asyncio
async def test_execute_autocontinue_retry_confirms_input_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(
            daemons=DaemonsConfig(
                autocontinue=DaemonAutocontinueConfig(enabled=True, model="openai/gpt-oss-120b")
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

    captured_kwargs: dict[str, Any] = {}

    async def mock_invoke(*args: Any, **kwargs: Any) -> str:
        captured_kwargs.update(kwargs)
        return "yes"

    monkeypatch.setattr("seamus.harness.daemons.autocontinue.invoke_daemon", mock_invoke)

    mock_store = MagicMock()
    forked_attempt = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=session.head_attempt_id,
        trigger=AttemptTrigger.RECOVERY,
        config=session.config,
    )
    mock_store.fork_attempt_async = AsyncMock(return_value=forked_attempt)
    monkeypatch.setattr("seamus.harness.store.get_harness_store", lambda: mock_store)

    res = await execute_autocontinue(
        runner=mock_runner,
        thread=thread,
        exc=ConnectionResetError("temporary network hiccup"),
        err_event={"error_type": "ConnectionResetError", "message": "temporary network hiccup"},
    )

    # 1. Verify input payload passed into daemon
    assert "input_payload" in captured_kwargs
    payload = captured_kwargs["input_payload"]
    assert "Attempt count in session: 1" in payload
    assert "Session lineage depth: 0" in payload
    assert "Prior parent session: none" in payload
    assert "Total errors in current thread: 1" in payload
    assert "Failed tool executions in span: 0" in payload
    assert "Error Type: ConnectionResetError" in payload
    assert "Error Message: temporary network hiccup" in payload
    assert "hello world" in payload

    # 2. Verify daemon instructions passed
    instructions = captured_kwargs.get("instructions", "")
    assert "supervisor" in instructions or "retry" in instructions

    # 3. Verify output in-session attempt fork
    assert res is forked_attempt
    mock_store.fork_attempt_async.assert_awaited_once_with(
        agent_identifier=str(session.agent_id),
        session_identifier=str(session.id),
        trigger=AttemptTrigger.RECOVERY,
        trigger_reason="temporary network hiccup",
        target_id="call-1",
        position="after",
        item_type="tool_call",
        parent_attempt_id=str(session.head_attempt_id),
        allow_active_runner=True,
        defer_resume=True,
    )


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
async def test_execute_autocontinue_no_confirms_input_and_halts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(
            daemons=DaemonsConfig(
                autocontinue=DaemonAutocontinueConfig(enabled=True, model="openai/gpt-oss-120b")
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

    captured_kwargs: dict[str, Any] = {}

    async def mock_invoke(*args: Any, **kwargs: Any) -> str:
        captured_kwargs.update(kwargs)
        return "no"

    monkeypatch.setattr("seamus.harness.daemons.autocontinue.invoke_daemon", mock_invoke)

    res = await execute_autocontinue(
        runner=mock_runner,
        thread=thread,
        exc=RuntimeError("insufficient quota"),
        err_event={"error_type": "RuntimeError", "message": "insufficient quota"},
    )

    # 1. Confirm input details
    payload = captured_kwargs["input_payload"]
    assert "Session lineage depth: 0" in payload
    assert "Total errors in current thread: 1" in payload
    assert "Error Type: RuntimeError" in payload
    assert "Error Message: insufficient quota" in payload

    # 2. Confirm output is None (no branching, halts)
    assert res is None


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

    async def fake_thread_naming(runner: Any, thread: Thread) -> str:
        triggered_at.append(thread.exchange_count)
        return "mock-slug"

    monkeypatch.setattr("seamus.harness.daemons.naming.execute_thread_naming", fake_thread_naming)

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
        new=AsyncMock(return_value="fix-docker-timeout"),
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
