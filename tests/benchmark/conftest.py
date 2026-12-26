"""Shared fixtures and timing report writer for the Seamus benchmark suite."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from seamus.config.models import (
    AgentConfig,
    DaemonNamingConfig,
    DaemonsConfig,
    InferenceConfig,
    InferenceProvider,
    OperationalMode,
    SteerableConfig,
    SteerableEmptyQueueStrategy,
)
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.harness.runner import (
    SessionAgentRunner,
    get_runner_registry,
    reset_runner_registry,
)
from seamus.harness.steerable import (
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    get_steerable_registry,
    reset_steerable_registry,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.config import get_persistence_settings
from seamus.persistence.workspace import reset_workspace_manager
from seamus.server.app import create_app
from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings


def _detect_persistence_mode() -> str:
    """Return 'in-memory' or 'docker' matching the active test persistence mode."""
    if os.environ.get("SEAMUS_TEST_IN_MEMORY", "").lower() in ("true", "1", "yes"):
        return "in-memory"
    return "docker"


def _git_output(*args: str) -> str:
    """Return stripped stdout from a git command, or 'unknown' on failure."""
    try:
        res = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip() or "unknown"
    except (subprocess.SubprocessError, OSError):
        pass
    return "unknown"


def _get_load_avg() -> dict[str, float] | None:
    """Return 1m/5m/15m system load averages, or None if unavailable."""
    try:
        load_1m, load_5m, load_15m = os.getloadavg()
        return {
            "1m": round(load_1m, 2),
            "5m": round(load_5m, 2),
            "15m": round(load_15m, 2),
        }
    except (OSError, AttributeError):
        return None


class BenchmarkCollector:
    """Collects per-scenario elapsed durations (ms) and writes a timestamped JSON report."""

    def __init__(self, persistence_mode: str, output_dir: Path) -> None:
        self.persistence_mode = persistence_mode
        self.output_dir = output_dir
        self.hostname = socket.gethostname()
        self.load_avg_before = _get_load_avg()
        self.scenarios: dict[str, list[float]] = {}

    def record(self, scenario: str, duration_ms: float) -> None:
        """Append a single duration sample in milliseconds for a scenario."""
        self.scenarios.setdefault(scenario, []).append(round(duration_ms, 3))

    @contextmanager
    def measure(self, scenario: str) -> Iterator[None]:
        """Context manager that times the enclosed block and records its duration_ms."""
        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.record(scenario, elapsed_ms)

    def write_report(self) -> Path | None:
        """Write collected timings to a timestamped JSON file if any samples exist."""
        if not self.scenarios:
            return None

        self.output_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        ts_slug = now.strftime("%Y%m%dT%H%M%SZ")
        git_sha = _git_output("rev-parse", "--short", "HEAD")
        git_branch = _git_output("rev-parse", "--abbrev-ref", "HEAD")

        payload = {
            "timestamp_utc": now.isoformat(),
            "hostname": self.hostname,
            "load_avg_before": self.load_avg_before,
            "load_avg_after": _get_load_avg(),
            "git_commit": git_sha,
            "git_branch": git_branch,
            "persistence_mode": self.persistence_mode,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "scenarios": self.scenarios,
        }

        filename = f"bench-{ts_slug}-{self.persistence_mode}-{git_sha}.json"
        report_path = self.output_dir / filename
        report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return report_path


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Repeat each benchmark test N times based on SEAMUS_BENCHMARK_REPEAT."""
    if "bench_iteration" in metafunc.fixturenames:
        raw = os.environ.get("SEAMUS_BENCHMARK_REPEAT", "1")
        try:
            repeat = max(1, int(raw))
        except ValueError:
            repeat = 1
        metafunc.parametrize("bench_iteration", range(repeat), ids=lambda i: f"iter-{i + 1}")


@pytest.fixture(scope="session")
def benchmark_collector() -> Iterator[BenchmarkCollector]:
    """Session-scoped collector that writes the benchmark JSON report at session end."""
    out_dir = Path(os.environ.get("SEAMUS_BENCHMARK_OUTPUT_DIR", ".benchmarks"))
    collector = BenchmarkCollector(
        persistence_mode=_detect_persistence_mode(),
        output_dir=out_dir,
    )
    yield collector
    report_path = collector.write_report()
    if report_path is not None:
        print(f"\n[benchmark] Timing report written to: {report_path}")


@pytest.fixture(autouse=True)
def reset_benchmark_globals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate singletons and workspace directory per benchmark iteration."""
    ws_dir = tmp_path / "bench_workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    if _detect_persistence_mode() == "in-memory":
        monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    else:
        monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "true")
    monkeypatch.setenv("SEAMUS_WORKSPACE_DIR", str(ws_dir))

    get_persistence_settings.cache_clear()
    reset_config_template_store(None)
    reset_system_settings_store(None)
    reset_harness_store(None)
    reset_runner_registry()
    reset_steerable_registry()
    reset_workspace_manager(None)
    yield
    reset_config_template_store(None)
    reset_system_settings_store(None)
    reset_harness_store(None)
    reset_runner_registry()
    reset_steerable_registry()
    reset_workspace_manager(None)
    get_persistence_settings.cache_clear()


@pytest.fixture
def steerable_template() -> AgentConfig:
    """Return a steerable config template with naming daemon disabled."""
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceProvider.STEERABLE,
            base_url="https://openrouter.ai/api/v1",
            steerable=SteerableConfig(
                empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                wait_timeout=10.0,
            ),
        ),
        model_name="steerable-model",
        mode=OperationalMode.PLAN,
        daemons=DaemonsConfig(naming=DaemonNamingConfig(enabled=False)),
    )


@pytest.fixture
def bench_store(steerable_template: AgentConfig) -> HarnessStore:
    """Install a HarnessStore configured with the steerable template."""
    reset_config_template_store(ConfigTemplateStore(initial_template=steerable_template))
    reset_system_settings_store(SystemSettingsStore(initial_settings=SystemSettings()))
    store = HarnessStore()
    reset_harness_store(store)
    return store


@pytest.fixture
def stub_sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[StubSandboxBackend]]:
    """Replace OpenSandbox with the in-process stub."""
    created: list[StubSandboxBackend] = []
    original = StubSandboxBackend

    def factory(**kwargs: Any) -> StubSandboxBackend:
        kwargs.setdefault("settings", StubSandboxSettings())
        backend = original(**kwargs)
        created.append(backend)
        return backend

    import seamus.harness.runner as runner_module

    monkeypatch.setattr(runner_module, "SeamusOpenSandboxBackend", factory)
    yield created


@pytest_asyncio.fixture
async def bench_client(
    bench_store: HarnessStore, stub_sandbox: list[StubSandboxBackend]
) -> AsyncIterator[httpx.AsyncClient]:
    """Provide an async HTTP client bound to the Seamus ASGI app."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
def queue_turn() -> Any:
    """Push a scripted steerable response for a session's agent model."""

    def _queue(
        session_id: str,
        *,
        text: str | None = None,
        reasoning: str | None = None,
        tool_calls: list[SteerableToolCall] | None = None,
    ) -> None:
        instance = get_steerable_registry().get_or_create(agent_instance_id(session_id), "agent")
        instance.push(
            SteerableResponse(
                text=text,
                reasoning=reasoning,
                tool_calls=list(tool_calls or []),
            )
        )

    return _queue


@pytest.fixture
def make_bench_session(bench_store: HarnessStore, steerable_template: AgentConfig) -> Any:
    """Create an agent and session directly in the store for setup outside timed windows."""

    def _make(
        name: str = "bench-agent", *, mode: OperationalMode = OperationalMode.PLAN
    ) -> dict[str, Any]:
        cfg = steerable_template.model_copy(update={"mode": mode})
        agent = bench_store.create_agent(config=cfg, name=name)
        session = bench_store.create_session(agent_identifier=str(agent.id))
        thread = session.get_open_thread()
        return {
            "agent": agent,
            "session": session,
            "thread": thread,
            "agent_id": str(agent.id),
            "session_id": str(session.id),
            "thread_id": str(thread.id) if thread else None,
        }

    return _make


@pytest.fixture
def run_turn(bench_store: HarnessStore) -> Any:
    """Post user input and await runner completion for a single turn."""

    async def _run(
        client: httpx.AsyncClient,
        agent_id: str,
        session_id: str,
        message: str,
        *,
        timeout: float = 30.0,
    ) -> SessionAgentRunner:
        res = await client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
            json={"message": message},
        )
        assert res.status_code == 202, res.text
        agent = bench_store.resolve_agent(agent_id)
        session = next(s for s in agent.sessions.values() if str(s.id) == session_id)
        runner = get_runner_registry().get_runner(session, agent=agent)
        task = runner._active_task
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        return runner

    return _run
