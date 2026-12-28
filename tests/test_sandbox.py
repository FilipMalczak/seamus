"""Unit tests for OpenSandbox integration, runtime API key management, and system prompt."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from langchain_opensandbox import OpenSandboxBackend
from opensandbox.exceptions import SandboxTimeoutException

from seamus.config.models import (
    AgentConfig,
    InferenceConfig,
    SkillsImplementation,
    ToolchainManifest,
)
from seamus.domain.entities import Agent
from seamus.domain.tool_events import ACTIVE_TOOL_EXECUTION, TOOL_OUTPUT_CHUNK_EVENT
from seamus.harness.runner import SessionAgentRunner
from seamus.harness.sandbox import (
    SANDBOX_PATH,
    SandboxSettings,
    SeamusOpenSandboxBackend,
    ToolchainReconcileError,
    build_sandbox_system_prompt,
    get_or_create_sandbox_api_key,
)


def _make_execution(
    *,
    stdout: str = "",
    stderr: str = "",
    exit_code: int | None = 0,
) -> SimpleNamespace:
    logs = SimpleNamespace(
        stdout=[SimpleNamespace(text=stdout)] if stdout else [],
        stderr=[SimpleNamespace(text=stderr)] if stderr else [],
    )
    return SimpleNamespace(logs=logs, exit_code=exit_code)


def test_execute_streams_output_without_changing_accumulated_response(
    tmp_path: Path,
) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx-stream"
    captured: list[tuple[str, str]] = []
    tool_token = ACTIVE_TOOL_EXECUTION.set(("raw-tool-id", {"callbacks": "config"}))
    try:

        def run(command: str, *, opts: Any, handlers: Any) -> Any:
            handlers.on_stdout(SimpleNamespace(text="hello"))
            handlers.on_stderr(SimpleNamespace(text="warning"))
            captured.extend((("stdout", "hello"), ("stderr", "warning")))
            assert dispatch.call_count == 2
            return _make_execution(stdout="hello", stderr="warning", exit_code=7)

        sandbox.commands.run.side_effect = run
        backend = SeamusOpenSandboxBackend(
            agent_id=uuid4(), session_id=uuid4(), data_dir=tmp_path / "data", sandbox=sandbox
        )
        with patch("seamus.harness.sandbox.dispatch_custom_event") as dispatch:
            response = backend.execute("echo hello")
        assert response.output == "hello\n<stderr>warning</stderr>"
        assert response.exit_code == 7
        assert captured == [("stdout", "hello"), ("stderr", "warning")]
        assert [call.args[0] for call in dispatch.call_args_list] == [TOOL_OUTPUT_CHUNK_EVENT] * 2
        assert dispatch.call_args_list[0].args[1] == {
            "tool_call_id": "raw-tool-id",
            "stream": "stdout",
            "text": "hello\n",
        }
        assert dispatch.call_args_list[1].args[1] == {
            "tool_call_id": "raw-tool-id",
            "stream": "stderr",
            "text": "warning\n",
        }
        assert dispatch.call_args_list[0].kwargs["config"] == {"callbacks": "config"}
        assert sandbox.commands.run.call_args.kwargs["handlers"].skip_accumulation is False
    finally:
        ACTIVE_TOOL_EXECUTION.reset(tool_token)


def test_execute_returns_output_received_before_timeout(tmp_path: Path) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx-timeout"
    tool_token = ACTIVE_TOOL_EXECUTION.set(("raw-tool-id", {"callbacks": "config"}))
    try:

        def run(command: str, *, opts: Any, handlers: Any) -> Any:
            handlers.on_stdout(SimpleNamespace(text="partial output"))
            handlers.on_stderr(SimpleNamespace(text="partial warning"))
            raise SandboxTimeoutException("command timed out")

        sandbox.commands.run.side_effect = run
        backend = SeamusOpenSandboxBackend(
            agent_id=uuid4(), session_id=uuid4(), data_dir=tmp_path / "data", sandbox=sandbox
        )
        with patch("seamus.harness.sandbox.dispatch_custom_event") as dispatch:
            response = backend.execute("sleep 10")

        assert response.output == "partial output\n<stderr>partial warning</stderr>"
        assert response.exit_code is None
        assert response.truncated is False
        assert [call.args[1]["stream"] for call in dispatch.call_args_list] == ["stdout", "stderr"]
    finally:
        ACTIVE_TOOL_EXECUTION.reset(tool_token)


def test_execute_timeout_without_output_returns_empty_result(tmp_path: Path) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx-timeout-empty"
    sandbox.commands.run.side_effect = SandboxTimeoutException("command timed out")
    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(), session_id=uuid4(), data_dir=tmp_path / "data", sandbox=sandbox
    )

    response = backend.execute("sleep 10")

    assert response.output == ""
    assert response.exit_code is None
    assert response.truncated is False


def test_execute_propagates_non_timeout_after_streaming_output(tmp_path: Path) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx-failure"

    def run(command: str, *, opts: Any, handlers: Any) -> Any:
        handlers.on_stdout(SimpleNamespace(text="partial output"))
        raise RuntimeError("command failed")

    sandbox.commands.run.side_effect = run
    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(), session_id=uuid4(), data_dir=tmp_path / "data", sandbox=sandbox
    )

    with pytest.raises(RuntimeError, match="command failed"):
        backend.execute("false")


def test_sandbox_settings_default_image(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENSANDBOX_IMAGE", raising=False)
    settings = SandboxSettings()
    assert settings.image == "seamus-sandbox:latest"


def test_get_or_create_sandbox_api_key_autogenerates_and_reuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENSANDBOX_SERVER_API_KEY", raising=False)
    key_file = tmp_path / "opensandbox" / "api_key"
    settings = SandboxSettings(api_key_file=key_file)

    assert not key_file.exists()
    key1 = get_or_create_sandbox_api_key(settings)
    assert len(key1) >= 32
    assert key_file.exists()
    assert key_file.read_text(encoding="utf-8").strip() == key1

    # Subsequent calls reuse the persisted runtime key
    key2 = get_or_create_sandbox_api_key(settings)
    assert key2 == key1


def test_get_or_create_sandbox_api_key_prefers_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSANDBOX_SERVER_API_KEY", "runtime-internal-secret-token")
    key_file = tmp_path / "opensandbox" / "api_key"
    settings = SandboxSettings(api_key_file=key_file)

    assert get_or_create_sandbox_api_key(settings) == "runtime-internal-secret-token"
    assert not key_file.exists()


def test_build_sandbox_system_prompt() -> None:
    prompt = build_sandbox_system_prompt("/workspace")
    assert "/workspace" in prompt
    assert "Git-tracked" in prompt
    assert "READ-WRITE" in prompt
    assert "transient" in prompt.lower()

    custom_prompt = build_sandbox_system_prompt("/custom/op/dir")
    assert "/custom/op/dir" in custom_prompt


def test_seamus_opensandbox_backend_volume_pvc_and_host(tmp_path: Path) -> None:
    agent_id = uuid4()
    session_id = uuid4()
    data_dir = tmp_path / str(agent_id) / str(session_id) / "data"

    # 1. Docker Compose mode with named volume + sub_path
    pvc_settings = SandboxSettings(
        workdir="/workspace",
        workspace_volume="seamus-workspaces",
        api_key_file=tmp_path / "key",
    )
    backend_pvc = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        settings=pvc_settings,
    )
    assert isinstance(backend_pvc, OpenSandboxBackend)
    vol_pvc = backend_pvc.build_workspace_volume()
    assert vol_pvc.mount_path == "/workspace"
    assert vol_pvc.read_only is False
    assert vol_pvc.pvc is not None
    assert vol_pvc.pvc.claim_name == "seamus-workspaces"
    assert vol_pvc.sub_path == f"{agent_id}/{session_id}/data"
    assert vol_pvc.host is None

    # 2. Local host mode with Host bind mount
    host_settings = SandboxSettings(
        workdir="/workspace",
        workspace_volume=None,
        api_key_file=tmp_path / "key",
    )
    backend_host = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        settings=host_settings,
    )
    vol_host = backend_host.build_workspace_volume()
    assert vol_host.mount_path == "/workspace"
    assert vol_host.read_only is False
    assert vol_host.host is not None
    assert vol_host.host.path == str(data_dir.resolve())
    assert vol_host.pvc is None


def test_seamus_opensandbox_backend_lazy_provisioning_and_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENSANDBOX_SERVER_API_KEY", raising=False)
    agent_id = uuid4()
    session_id = uuid4()
    data_dir = tmp_path / "data"
    settings = SandboxSettings(
        domain="opensandbox:8080",
        protocol="http",
        image="python:3.12-slim",
        timeout=180,
        sandbox_timeout=1800,
        workdir="/workspace",
        workspace_volume="seamus-workspaces",
        api_key_file=tmp_path / "api_key",
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        settings=settings,
    )
    assert backend._active_sandbox is None

    mock_sb = MagicMock()
    mock_sb.id = "sb-lazy-1"
    mock_sb.commands.run.return_value = _make_execution(stdout="sandbox-ok", exit_code=0)

    with patch("seamus.harness.sandbox.SandboxSync.create", return_value=mock_sb) as mock_create:
        res = backend.execute("echo sandbox-ok")
        assert res.output == "sandbox-ok"
        assert res.exit_code == 0
        assert backend.id == "sb-lazy-1"
        assert mock_create.call_count == 1

        call_args, call_kwargs = mock_create.call_args
        assert call_args[0] == "python:3.12-slim"
        assert call_kwargs["metadata"] == {
            "seamus.agent_id": str(agent_id),
            "seamus.session_id": str(session_id),
        }
        vol_names = [v.name for v in call_kwargs["volumes"]]
        assert "workspace" in vol_names
        assert "artifacts" in vol_names
        assert "skills-bundled" in vol_names
        ws_vol = next(v for v in call_kwargs["volumes"] if v.name == "workspace")
        assert ws_vol.mount_path == "/workspace"
        assert ws_vol.sub_path == f"{agent_id}/{session_id}/data"

    backend.close()
    mock_sb.close.assert_called_once()

    backend.destroy()
    mock_sb.destroy.assert_called_once()
    assert backend._active_sandbox is None


def test_session_agent_runner_builds_deep_agent_with_opensandbox_and_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("SEAMUS_WORKSPACE_DIR", str(tmp_path / "ws"))

    from seamus.persistence.config import get_persistence_settings

    get_persistence_settings.cache_clear()

    config = AgentConfig(
        inference=InferenceConfig(credential="test-key", base_url="https://openrouter.ai/api/v1"),
        model_name="openai/gpt-oss-120b",
        skills_implementation=SkillsImplementation.DEEPAGENTS,
    )
    agent = Agent(config=config, name="sandboxed-agent")
    session = agent.create_session(name="sandboxed-session")

    captured_kwargs: dict[str, Any] = {}

    def fake_create_deep_agent(**kwargs: Any) -> MagicMock:
        captured_kwargs.update(kwargs)
        return MagicMock()

    with patch("seamus.harness.runner.create_deep_agent", side_effect=fake_create_deep_agent):
        runner = SessionAgentRunner(session=session, agent_entity=agent)

    assert isinstance(runner._sandbox_backend, SeamusOpenSandboxBackend)
    assert captured_kwargs["backend"] is runner._sandbox_backend
    assert isinstance(captured_kwargs["system_prompt"], str)
    assert "/workspace" in captured_kwargs["system_prompt"]
    assert "transient" in captured_kwargs["system_prompt"].lower()
    assert "skills" in captured_kwargs
    assert ("/workspace/.skills", "Session (.skills)") in captured_kwargs["skills"]
    assert ("/workspace/skills", "Session") in captured_kwargs["skills"]


def test_session_agent_runner_uses_configured_sandbox_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("SEAMUS_WORKSPACE_DIR", str(tmp_path / "ws"))
    from seamus.persistence.config import get_persistence_settings

    get_persistence_settings.cache_clear()

    config = AgentConfig(
        inference=InferenceConfig(credential="test-key"),
        sandbox_image="custom-agent-sandbox:v2",
    )
    agent = Agent(config=config, name="sandboxed-agent")
    session = agent.create_session(name="sandboxed-session")

    with patch("seamus.harness.runner.create_deep_agent", return_value=MagicMock()):
        runner = SessionAgentRunner(session=session, agent_entity=agent)

    assert runner._sandbox_backend is not None
    assert runner._sandbox_backend.settings.image == "custom-agent-sandbox:v2"


def test_session_agent_runner_includes_resolved_system_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("SEAMUS_WORKSPACE_DIR", str(tmp_path / "ws"))
    from seamus.config.settings import SystemSettings, get_system_settings_store
    from seamus.persistence.config import get_persistence_settings

    get_persistence_settings.cache_clear()

    host_home = tmp_path / "host_home"
    existing_sys_skill_0 = host_home / "skills0"
    existing_sys_skill_0.mkdir(parents=True)
    existing_sys_skill_1 = host_home / "skills1"
    existing_sys_skill_1.mkdir(parents=True)
    monkeypatch.setenv("SEAMUS_HOST_HOME", str(host_home))

    store = get_system_settings_store()
    store.set_settings(
        SystemSettings(
            skill_directories=[
                "~/skills0",
                "~/skills1",
                "~/.nonexistent/skills",
            ]
        )
    )

    config = AgentConfig(
        inference=InferenceConfig(credential="test-key", base_url="https://openrouter.ai/api/v1"),
        model_name="openai/gpt-oss-120b",
        skills_implementation=SkillsImplementation.DEEPAGENTS,
    )
    agent = Agent(config=config, name="skills-agent")
    session = agent.create_session(name="skills-session")

    captured_kwargs: dict[str, Any] = {}

    def fake_create_deep_agent(**kwargs: Any) -> MagicMock:
        captured_kwargs.update(kwargs)
        return MagicMock()

    with patch("seamus.harness.runner.create_deep_agent", side_effect=fake_create_deep_agent):
        _runner = SessionAgentRunner(session=session, agent_entity=agent)

    skills = captured_kwargs.get("skills", [])
    # In-sandbox paths mounted without leaking host path
    assert ("/skills/system/0", "System #0") in skills
    assert ("/skills/system/1", "System #1") in skills
    assert not any("host_home" in str(s) for s in skills)
    assert not any("nonexistent" in str(s) for s in skills)

    # Precedence hierarchy:
    # Later sources override earlier sources ("last one wins"):
    # system[1] < system[0] < workspace/.skills < workspace/skills < bundled
    idx_sys_1 = skills.index(("/skills/system/1", "System #1"))
    idx_sys_0 = skills.index(("/skills/system/0", "System #0"))
    idx_ws_dot = skills.index(("/workspace/.skills", "Session (.skills)"))
    idx_ws = skills.index(("/workspace/skills", "Session"))
    idx_bundled = skills.index(("/skills/bundled", "Bundled"))

    assert idx_sys_1 < idx_sys_0 < idx_ws_dot < idx_ws < idx_bundled
    assert skills[-1] == ("/skills/bundled", "Bundled")


def test_sandbox_build_skill_volumes_read_only(tmp_path: Path) -> None:
    skill_dir_1 = tmp_path / "skill1"
    skill_dir_1.mkdir()
    skill_dir_2 = tmp_path / "skill2"
    skill_dir_2.mkdir()
    non_existent = tmp_path / "skill_missing"

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        skill_directories=[str(skill_dir_1), str(skill_dir_2), str(non_existent)],
    )

    volumes = backend.build_skill_volumes()
    assert len(volumes) == 2

    # Verify strictly read-only and in-sandbox mount path /skills/system/{idx}
    for vol in volumes:
        assert vol.read_only is True
        assert vol.host is not None

    assert volumes[0].name == "skill-0"
    assert volumes[0].mount_path == "/skills/system/0"
    assert volumes[0].host is not None
    assert volumes[0].host.path == str(skill_dir_1.resolve())

    assert volumes[1].name == "skill-1"
    assert volumes[1].mount_path == "/skills/system/1"
    assert volumes[1].host is not None
    assert volumes[1].host.path == str(skill_dir_2.resolve())


def test_sandbox_build_skill_volumes_tilde_expansion_and_missing_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home_user"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    # Existing dir under fake home
    existing_skill = fake_home / ".seamus" / "skills"
    existing_skill.mkdir(parents=True)

    # Missing dir under fake home
    missing_skill = fake_home / ".skills"
    assert not missing_skill.exists()

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        skill_directories=["~/.seamus/skills", "~/.skills"],
    )

    volumes = backend.build_skill_volumes()
    # Missing ~/.skills is cleanly skipped without error;
    # existing ~/.seamus/skills is mounted at /skills/system/0
    assert len(volumes) == 1
    assert volumes[0].name == "skill-0"
    assert volumes[0].mount_path == "/skills/system/0"
    assert volumes[0].host is not None
    assert volumes[0].host.path == str(existing_skill.resolve())
    assert volumes[0].read_only is True


def _make_not_found_exc(sandbox_id: str = "stale-sbx") -> Any:
    from opensandbox.exceptions.sandbox import SandboxApiException, SandboxError

    return SandboxApiException(
        message=f"Sandbox {sandbox_id} not found.",
        status_code=404,
        error=SandboxError(
            code="DOCKER::SANDBOX_NOT_FOUND",
            message=f"Sandbox {sandbox_id} not found.",
        ),
    )


def test_seamus_opensandbox_backend_recovers_on_sandbox_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_sandbox = MagicMock()
    stale_sandbox.id = "stale-sbx"
    stale_sandbox.commands.run.side_effect = _make_not_found_exc("stale-sbx")

    fresh_execution = MagicMock()
    fresh_execution.logs.stdout = [MagicMock(text="ok")]
    fresh_execution.logs.stderr = []
    fresh_execution.exit_code = 0

    fresh_sandbox = MagicMock()
    fresh_sandbox.id = "fresh-sbx"
    fresh_sandbox.commands.run.return_value = fresh_execution

    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create",
        MagicMock(return_value=fresh_sandbox),
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=stale_sandbox,
    )

    res = backend.execute("echo ok")
    assert res.output == "ok"
    assert res.exit_code == 0
    stale_sandbox.close.assert_called_once()
    fresh_sandbox.commands.run.assert_called_once()
    assert backend._active_sandbox is fresh_sandbox


def test_seamus_opensandbox_backend_does_not_retry_indefinitely_or_swallow_other_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opensandbox.exceptions.sandbox import SandboxApiException, SandboxError

    # 1. Second SANDBOX_NOT_FOUND propagates without infinite retry
    stale_sandbox = MagicMock()
    stale_sandbox.id = "stale-sbx"
    stale_sandbox.commands.run.side_effect = _make_not_found_exc("stale-sbx")

    also_missing = MagicMock()
    also_missing.id = "also-missing"
    also_missing.commands.run.side_effect = _make_not_found_exc("also-missing")

    create_mock = MagicMock(return_value=also_missing)
    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", create_mock)

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=stale_sandbox,
    )

    with pytest.raises(SandboxApiException):
        backend.execute("echo ok")
    create_mock.assert_called_once()

    # 2. Unrelated 500 error propagates immediately without recreating
    server_err_sandbox = MagicMock()
    server_err_sandbox.id = "err-sbx"
    server_err_sandbox.commands.run.side_effect = SandboxApiException(
        message="Internal server error",
        status_code=500,
        error=SandboxError(code="INTERNAL_ERROR", message="boom"),
    )
    create_mock.reset_mock()
    backend2 = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=server_err_sandbox,
    )

    with pytest.raises(SandboxApiException):
        backend2.execute("echo ok")
    create_mock.assert_not_called()


def test_seamus_opensandbox_backend_download_files_recovers_on_sandbox_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_sandbox = MagicMock()
    stale_sandbox.id = "stale-sbx"
    stale_sandbox.files.read_bytes.side_effect = _make_not_found_exc("stale-sbx")
    # _classify_read_error calls self.execute(); return OTHER so error contains SANDBOX_NOT_FOUND
    other_exec = MagicMock()
    other_exec.logs.stdout = [MagicMock(text="OTHER")]
    other_exec.logs.stderr = []
    other_exec.exit_code = 0
    stale_sandbox.commands.run.return_value = other_exec

    fresh_sandbox = MagicMock()
    fresh_sandbox.id = "fresh-sbx"
    fresh_sandbox.files.read_bytes.return_value = b"hello"

    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create",
        MagicMock(return_value=fresh_sandbox),
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=stale_sandbox,
    )

    responses = backend.download_files(["/workspace/test.txt"])
    assert len(responses) == 1
    assert responses[0].error is None
    assert responses[0].content == b"hello"
    assert backend._active_sandbox is fresh_sandbox


def test_seamus_opensandbox_backend_concurrent_recovery_creates_single_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parallel tool calls hitting SANDBOX_NOT_FOUND recover once without leaking containers."""
    import threading

    stale_sandbox = MagicMock()
    stale_sandbox.id = "stale-concurrent-sbx"
    stale_sandbox.commands.run.side_effect = _make_not_found_exc("stale-concurrent-sbx")

    fresh_sandbox = MagicMock()
    fresh_sandbox.id = "fresh-concurrent-sbx"
    ok_exec = MagicMock()
    ok_exec.logs.stdout = [MagicMock(text="ok")]
    ok_exec.logs.stderr = []
    ok_exec.exit_code = 0
    fresh_sandbox.commands.run.return_value = ok_exec

    create_calls = 0
    create_lock = threading.Lock()

    def slow_create(*args: Any, **kwargs: Any) -> MagicMock:
        nonlocal create_calls
        import time

        with create_lock:
            create_calls += 1
        time.sleep(0.05)
        return fresh_sandbox

    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", slow_create)

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=stale_sandbox,
    )

    barrier = threading.Barrier(4)
    results: list[Any] = []
    errors: list[Exception] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(backend.execute("echo ok"))
        except Exception as exc:  # pragma: no cover - test failure diagnostic
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert len(results) == 4
    assert all(r.exit_code == 0 for r in results)
    assert create_calls == 1
    assert backend._active_sandbox is fresh_sandbox


def _ok_execution(stdout: str = "") -> MagicMock:
    execution = MagicMock()
    execution.logs.stdout = [MagicMock(text=stdout)] if stdout else []
    execution.logs.stderr = []
    execution.exit_code = 0
    return execution


def _recording_sandbox(sandbox_id: str = "sbx") -> MagicMock:
    """Return a sandbox whose every command is recorded alongside a canned success."""
    sandbox = MagicMock()
    sandbox.id = sandbox_id
    sandbox.commands.run.side_effect = lambda *args, **kwargs: _ok_execution()
    return sandbox


def _commands(sandbox: MagicMock) -> list[str]:
    return [call.args[0] for call in sandbox.commands.run.call_args_list]


def _reconcile_commands(sandbox: MagicMock) -> list[str]:
    """Return only actual reconcile invocations, excluding the presence and describe probes."""
    return [
        c for c in _commands(sandbox) if c.startswith("/usr/local/bin/seamus-toolchains ensure ")
    ]


def test_sandbox_path_orders_manager_directories_after_git_shim() -> None:
    entries = SANDBOX_PATH.split(":")
    assert entries[0] == "/opt/seamus/bin"
    assert entries.index("/opt/pyenv/shims") == 1
    assert entries.index("/opt/pyenv/bin") == 2
    assert entries.index("/opt/nvm/current/bin") == 3
    assert entries.index("/opt/sdkman/candidates/java/current/bin") == 4


def test_reconcile_runs_once_per_sandbox_with_declared_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = _recording_sandbox()
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )
    manifest = ToolchainManifest(java="25.0.5.1+2-tem")

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=manifest,
    )
    backend.execute("echo first")
    backend.execute("echo second")

    reconcile = _reconcile_commands(sandbox)
    assert reconcile == [
        "/usr/local/bin/seamus-toolchains ensure "
        "--java 25.0.5.1+2-tem --python 3.13.13 --node 22.23.5"
    ]


def test_toolchains_none_skips_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = _recording_sandbox()
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
    )
    backend.execute("echo ok")

    assert not _reconcile_commands(sandbox)
    assert backend.toolchain_catalog is not None
    assert backend.toolchain_catalog.source == "declarative"


def test_create_env_carries_path_and_python_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_mock = MagicMock(return_value=_recording_sandbox())
    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", create_mock)
    manifest = ToolchainManifest(python="3.14.4")

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=manifest,
    )
    backend.execute("echo ok")

    env = create_mock.call_args.kwargs["env"]
    assert env["PATH"] == SANDBOX_PATH
    assert env["PYENV_VERSION"] == "3.14.4"


def test_reconcile_failure_raises_and_leaves_session_unreconciled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx"
    presence = _ok_execution()
    failure = MagicMock()
    failure.logs.stdout = [MagicMock(text="seamus-toolchains: boom")]
    failure.logs.stderr = []
    failure.exit_code = 1

    def run(command: str, **kwargs: Any) -> MagicMock:
        return failure if command.startswith("/usr/local/bin/seamus-toolchains ") else presence

    sandbox.commands.run.side_effect = run
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    with pytest.raises(ToolchainReconcileError) as excinfo:
        backend.execute("echo ok")

    assert excinfo.value.exit_code == 1
    assert "boom" in excinfo.value.output
    assert backend._toolchains_reconciled is False


def test_reconcile_skipped_when_image_lacks_reconciler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx"
    missing = MagicMock()
    missing.logs.stdout = []
    missing.logs.stderr = []
    missing.exit_code = 1
    ok = _ok_execution("ok")
    sandbox.commands.run.side_effect = lambda command, **kwargs: (
        missing if "seamus-toolchains" in command else ok
    )
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    result = backend.execute("echo ok")

    assert result.output == "ok"
    assert backend._toolchains_reconciled is True
    assert not [c for c in _commands(sandbox) if "ensure" in c and "seamus-toolchains" in c]


def test_recreated_sandbox_is_reconciled_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_sandbox = MagicMock()
    stale_sandbox.id = "stale-sbx"
    stale_sandbox.commands.run.side_effect = _make_not_found_exc("stale-sbx")

    fresh_sandbox = _recording_sandbox("fresh-sbx")
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create",
        MagicMock(return_value=fresh_sandbox),
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        sandbox=stale_sandbox,
        toolchains=ToolchainManifest(),
    )
    backend._toolchains_reconciled = True
    backend.execute("echo ok")

    reconcile = [c for c in _commands(fresh_sandbox) if "ensure" in c and "seamus-toolchains" in c]
    assert len(reconcile) == 1


def test_destroy_forces_reconciliation_on_the_next_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _recording_sandbox("first-sbx")
    second = _recording_sandbox("second-sbx")
    create_mock = MagicMock(side_effect=[first, second])
    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", create_mock)

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    backend.execute("echo first")
    assert backend._toolchains_reconciled is True

    backend.destroy()
    assert backend._toolchains_reconciled is False
    assert backend.toolchain_catalog is not None
    assert backend.toolchain_catalog.source == "declarative"

    backend.execute("echo second")
    assert len(_reconcile_commands(second)) == 1


def test_probed_catalog_replaces_declarative_after_describe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = (
        '{"managers": {"pyenv": "2.6.30"}, "tools": '
        '[{"name": "python3", "manager": "pyenv", "version": "Python 3.13.13", '
        '"usage": "usage: python3", "missing": false}]}'
    )
    sandbox = MagicMock()
    sandbox.id = "sbx"

    def run(command: str, **kwargs: Any) -> MagicMock:
        return _ok_execution(payload if "describe" in command else "")

    sandbox.commands.run.side_effect = run
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    backend.execute("echo ok")

    catalog = backend.toolchain_catalog
    assert catalog is not None
    assert catalog.source == "probed"
    assert catalog.managers == {"pyenv": "2.6.30"}
    assert catalog.tools[0].version == "Python 3.13.13"


def test_malformed_describe_keeps_declarative_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = MagicMock()
    sandbox.id = "sbx"

    def run(command: str, **kwargs: Any) -> MagicMock:
        return _ok_execution("not json at all" if "describe" in command else "")

    sandbox.commands.run.side_effect = run
    monkeypatch.setattr(
        "seamus.harness.sandbox.SandboxSync.create", MagicMock(return_value=sandbox)
    )

    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    backend.execute("echo ok")

    catalog = backend.toolchain_catalog
    assert catalog is not None
    assert catalog.source == "declarative"


def test_custom_image_exposes_no_declarative_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSANDBOX_IMAGE", "seamus-sandbox:latest")
    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        settings=SandboxSettings(image="python:3.12-slim", api_key_file=tmp_path / "key"),
        toolchains=ToolchainManifest(),
    )
    assert backend.toolchain_catalog is None


def test_custom_global_image_exposes_no_declarative_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSANDBOX_IMAGE", "acme/custom-sandbox:1")
    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    assert backend.toolchain_catalog is None


def test_globally_overridden_image_exposes_no_declarative_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSANDBOX_IMAGE", "corp/agent-base:9")
    backend = SeamusOpenSandboxBackend(
        agent_id=uuid4(),
        session_id=uuid4(),
        data_dir=tmp_path / "data",
        toolchains=ToolchainManifest(),
    )
    assert backend.toolchain_catalog is None
