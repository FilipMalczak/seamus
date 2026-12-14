"""Tests for serve-first startup recovery and the API readiness gate."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Generator

import httpx
import pytest
from fastapi.testclient import TestClient

from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.server.app import _startup_recovery, create_app
from seamus.startup import (
    begin_startup,
    is_ready,
    mark_ready,
    reset_startup_state,
    wait_until_ready,
)

SchemaHook = Callable[[], Awaitable[None]]


class _FakeDbManager:
    def __init__(self, order: list[str], schema_hook: SchemaHook | None = None) -> None:
        self.order = order
        self.schema_hook = schema_hook

    async def init_schema(self) -> None:
        if self.schema_hook is not None:
            await self.schema_hook()
        self.order.append("schema")


class _FakeOutboxWorker:
    def __init__(self, order: list[str]) -> None:
        self.order = order

    async def start(self) -> None:
        self.order.append("outbox")

    async def stop(self) -> None:
        return None


@pytest.fixture(autouse=True)
def reset_startup_and_store(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Isolate readiness state, background-task slots, and the store singleton between tests."""
    monkeypatch.setattr("seamus.server.app._pricing_task", None)
    monkeypatch.setattr("seamus.server.app._background_recovery_task", None)
    reset_startup_state()
    reset_harness_store(HarnessStore())
    yield
    reset_startup_state()
    reset_harness_store(HarnessStore())


def _patch_sql_first_startup(
    monkeypatch: pytest.MonkeyPatch,
    order: list[str],
    schema_hook: SchemaHook | None = None,
) -> None:
    """Route startup recovery through the SQL-first branch without touching real services."""

    async def _fake_get_system_value(
        self: SqlPersistenceRepository, key: str
    ) -> dict[str, object] | None:
        return {"completed": True, "schema_version": 3}

    async def _fake_hydrate(self: HarnessStore) -> bool:
        order.append("hydrate")
        return True

    async def _fake_resume(self: HarnessStore) -> int:
        order.append("resume")
        return 0

    async def _fake_warmup() -> None:
        return None

    monkeypatch.setattr(
        "seamus.persistence.db.engine.get_db_manager",
        lambda: _FakeDbManager(order, schema_hook),
    )
    monkeypatch.setattr(
        "seamus.persistence.outbox.get_outbox_worker", lambda: _FakeOutboxWorker(order)
    )
    monkeypatch.setattr(SqlPersistenceRepository, "get_system_value", _fake_get_system_value)
    monkeypatch.setattr(HarnessStore, "hydrate_from_sql", _fake_hydrate)
    monkeypatch.setattr(HarnessStore, "resume_interrupted_sessions", _fake_resume)
    monkeypatch.setattr("seamus.server.app._warmup_pricing_catalog", _fake_warmup)


def test_health_served_while_startup_recovery_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()

    async def _blocking_schema() -> None:
        started.set()
        await asyncio.to_thread(release.wait, 10.0)

    order: list[str] = []
    _patch_sql_first_startup(monkeypatch, order, schema_hook=_blocking_schema)

    with TestClient(create_app()) as client:
        assert started.wait(5.0), "startup recovery never reached schema initialization"
        health = client.get("/health")
        assert health.status_code == 200
        assert not is_ready()

        release.set()
        tree = client.get("/api/v-alpha/tree")
        assert tree.status_code == 200
        assert tree.json() == []
        assert is_ready()


async def test_api_route_waits_for_readiness() -> None:
    begin_startup()
    transport = httpx.ASGITransport(app=create_app())

    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        health = await client.get("/health")
        assert health.status_code == 200

        tree_task = asyncio.create_task(client.get("/api/v-alpha/tree"))
        await asyncio.sleep(0.05)
        assert not tree_task.done()

        mark_ready()
        tree = await asyncio.wait_for(tree_task, 5.0)
        assert tree.status_code == 200


async def test_outbox_starts_before_hydration(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    _patch_sql_first_startup(monkeypatch, order)

    await _startup_recovery()

    assert order == ["schema", "outbox", "hydrate", "resume"]
    assert is_ready()


async def test_startup_failure_still_marks_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _exploding_schema() -> None:
        raise RuntimeError("schema init failed")

    order: list[str] = []
    _patch_sql_first_startup(monkeypatch, order, schema_hook=_exploding_schema)

    await _startup_recovery()

    assert is_ready()


async def test_readiness_timeout_is_fail_open() -> None:
    begin_startup()
    assert not is_ready()

    await wait_until_ready(0.01)

    assert not is_ready()


def test_default_ready_without_lifespan() -> None:
    client = TestClient(create_app())

    res = client.get("/api/v-alpha/tree")

    assert res.status_code == 200
    assert res.json() == []


def test_readiness_gate_adds_no_query_parameters() -> None:
    app = create_app()

    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            params = {param["name"] for param in operation.get("parameters", [])}
            assert "timeout_s" not in params, f"{method.upper()} {path} exposes the gate timeout"
