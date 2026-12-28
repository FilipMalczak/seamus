"""Unit tests for LLM usage normalization, OpenRouter decoration, pricing, and daemon flush."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessageChunk
from pydantic import SecretStr

from seamus.config.models import (
    AgentConfig,
    DaemonNamingConfig,
    DaemonsConfig,
    HealthJudgeConfig,
    InferenceConfig,
    InferenceFormat,
    SessionHealthConfig,
)
from seamus.domain.entities import Agent, Session
from seamus.harness.daemons.naming import execute_session_naming, execute_thread_naming
from seamus.harness.health_judge import invoke_health_judge
from seamus.harness.runner import ReasoningChatOpenAI, SessionAgentRunner, reset_runner_registry
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.harness.usage import (
    PRICING_STATE_KEY,
    OpenRouterRequestContext,
    PricingCatalog,
    RawUsage,
    UsageBuffer,
    UsageRecord,
    normalize_raw_usage,
    reset_pricing_catalog,
    resolve_usage_cost,
)
from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.db.repository import SqlPersistenceRepository


def test_normalize_raw_usage_openrouter_vs_openai() -> None:
    raw = {
        "prompt_tokens": 1200,
        "completion_tokens": 300,
        "prompt_tokens_details": {"cached_tokens": 400},
        "completion_tokens_details": {"reasoning_tokens": 75},
        "cost": 0.0042,
        "cost_details": {"upstream_inference_cost": 0.0041},
    }
    or_usage = normalize_raw_usage(
        raw,
        provider_format=InferenceFormat.OPENROUTER,
        model="anthropic/claude-sonnet-4",
        usage_source="stream",
        generation_id="gen-123",
    )
    assert or_usage.input_tokens == 1200
    assert or_usage.output_tokens == 300
    assert or_usage.cached_input_tokens == 400
    assert or_usage.reasoning_tokens == 75
    assert or_usage.provider_cost_usd == Decimal("0.00420000")
    assert or_usage.usage_source == "stream"
    assert or_usage.provider_generation_id == "gen-123"

    # Non-OpenRouter providers must NEVER claim provider cost even if a cost field is present.
    oai_usage = normalize_raw_usage(
        raw,
        provider_format=InferenceFormat.OLLAMA,
        model="llama3.2:3b",
        usage_source="response",
        generation_id="chatcmpl-1",
    )
    assert oai_usage.provider_cost_usd is None

    # Fallback to cost_details.upstream_inference_cost when top-level cost is omitted.
    or_details_only = normalize_raw_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "cost_details": {"upstream_inference_cost": "0.0005"},
        },
        provider_format=InferenceFormat.OPENROUTER,
        model="openai/gpt-4o-mini",
        usage_source="response",
    )
    assert or_details_only.provider_cost_usd == Decimal("0.00050000")


def test_resolve_usage_cost_precedence_and_sentinels() -> None:
    catalog = PricingCatalog()
    catalog._hydrate_from_payload(
        {
            "anthropic/claude-sonnet-4": {
                "prompt": "0.000003",
                "completion": "0.000015",
                "input_cache_read": "0.0000003",
            },
            "openrouter/auto": {"prompt": "-1", "completion": "-1"},
            "meta-llama/llama-3.3-70b-instruct:free": {"prompt": "0", "completion": "0"},
        },
        datetime.now(UTC),
    )

    # 1. Provider cost wins over catalog estimate.
    raw_provider = RawUsage(
        model="anthropic/claude-sonnet-4",
        provider_format=InferenceFormat.OPENROUTER,
        input_tokens=1000,
        output_tokens=200,
        provider_cost_usd=Decimal("0.01000000"),
        usage_source="response",
    )
    cost, src = resolve_usage_cost(raw_provider, catalog=catalog)
    assert cost == Decimal("0.01000000")
    assert src == "provider"

    # 2. Estimated with cached-read discount when provider cost is absent.
    raw_est = RawUsage(
        model="anthropic/claude-sonnet-4",
        provider_format=InferenceFormat.OPENROUTER,
        input_tokens=1000,
        output_tokens=200,
        cached_input_tokens=600,
        provider_cost_usd=None,
        usage_source="stream",
    )
    # 400 * 0.000003 + 600 * 0.0000003 + 200 * 0.000015 = 0.0012 + 0.00018 + 0.003 = 0.00438
    cost, src = resolve_usage_cost(raw_est, catalog=catalog)
    assert cost == Decimal("0.00438000")
    assert src == "estimated"

    # 3. Variant/alias normalization (~author/model:batch).
    alias_est = catalog.estimate(
        "~anthropic/claude-sonnet-4:batch",
        input_tokens=100,
        output_tokens=0,
    )
    assert alias_est == Decimal("0.00030000")

    # 4. :free resolves to 0.00000000 with estimated source.
    raw_free = RawUsage(
        model="meta-llama/llama-3.3-70b-instruct:free",
        provider_format=InferenceFormat.OPENROUTER,
        input_tokens=500,
        output_tokens=100,
        usage_source="stream",
    )
    cost, src = resolve_usage_cost(raw_free, catalog=catalog)
    assert cost == Decimal("0.00000000")
    assert src == "estimated"

    # 5. -1 dynamic router sentinel -> unavailable.
    raw_router = RawUsage(
        model="openrouter/auto",
        provider_format=InferenceFormat.OPENROUTER,
        input_tokens=500,
        output_tokens=100,
        usage_source="response",
    )
    cost, src = resolve_usage_cost(raw_router, catalog=catalog)
    assert cost is None
    assert src == "unavailable"

    # 6. Non-OpenRouter never uses OpenRouter catalog estimation.
    raw_ollama = RawUsage(
        model="anthropic/claude-sonnet-4",
        provider_format=InferenceFormat.OLLAMA,
        input_tokens=1000,
        output_tokens=200,
        usage_source="response",
    )
    cost, src = resolve_usage_cost(raw_ollama, catalog=catalog)
    assert cost is None
    assert src == "unavailable"


@pytest.fixture
async def usage_db_repo(tmp_path: Path) -> AsyncIterator[SqlPersistenceRepository]:
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path}/cat.db"))
    await db.init_schema()
    try:
        yield SqlPersistenceRepository(db)
    finally:
        await db.close()


async def test_pricing_catalog_fetch_persistence_ttl_and_failure(
    usage_db_repo: SqlPersistenceRepository,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path.endswith("/models")
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "openai/gpt-4o-mini",
                        "pricing": {"prompt": "0.00000015", "completion": "0.0000006"},
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        catalog = PricingCatalog(ttl_seconds=3600.0, http_client=client)
        await catalog.ensure_loaded(base_url="https://openrouter.ai/api/v1", repo=usage_db_repo)
        assert calls == 1
        assert catalog.estimate("openai/gpt-4o-mini", input_tokens=1000, output_tokens=1000) == (
            Decimal("0.00075000")
        )

        # Second call within TTL hits in-memory cache (no HTTP call).
        await catalog.ensure_loaded(base_url="https://openrouter.ai/api/v1", repo=usage_db_repo)
        assert calls == 1

    # New instance loads from system_state without making an HTTP request.
    failing_transport = httpx.MockTransport(
        lambda _req: (_ for _ in ()).throw(httpx.ConnectError("offline"))
    )
    async with httpx.AsyncClient(transport=failing_transport) as bad_client:
        catalog2 = PricingCatalog(ttl_seconds=3600.0, http_client=bad_client)
        await catalog2.ensure_loaded(base_url="https://openrouter.ai/api/v1", repo=usage_db_repo)
        assert calls == 1
        assert catalog2.estimate("openai/gpt-4o-mini", input_tokens=1000, output_tokens=0) == (
            Decimal("0.00015000")
        )

        # Expire SQL cache and verify HTTP failure degrades cleanly without raising.
        stale_ts = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        async with usage_db_repo.db.transaction() as conn:
            await usage_db_repo.set_system_value(
                conn,
                PRICING_STATE_KEY,
                {"fetched_at": stale_ts, "models": {"x": {"prompt": "1", "completion": "1"}}},
            )
        catalog3 = PricingCatalog(ttl_seconds=60.0, http_client=bad_client)
        await catalog3.ensure_loaded(base_url="https://openrouter.ai/api/v1", repo=usage_db_repo)
        assert catalog3.estimate("openai/gpt-4o-mini", input_tokens=100, output_tokens=100) is None


def test_reasoning_chat_openai_request_payload_openrouter_vs_openai() -> None:
    agent_id = uuid4()
    session_id = uuid4()
    attempt_id = uuid4()
    thread_id = uuid4()

    # 1. OpenRouter with session tracking ON
    llm_or = ReasoningChatOpenAI(
        model="openai/gpt-4o-mini",
        api_key=SecretStr("sk-or"),
        base_url="https://openrouter.ai/api/v1",
        stream_usage=True,
    )
    llm_or._provider_format = InferenceFormat.OPENROUTER
    llm_or._openrouter_request_context = OpenRouterRequestContext(
        agent_id=agent_id,
        session_id=session_id,
        attempt_id=attempt_id,
        thread_id=thread_id,
        role="agent",
        session_tracking=True,
    )
    payload_or = llm_or._get_request_payload("hello")
    assert payload_or["user"] == agent_id.hex
    assert payload_or["extra_body"]["session_id"] == session_id.hex
    assert payload_or["extra_body"]["metadata"]["agent_id"] == agent_id.hex
    assert payload_or["extra_body"]["metadata"]["session_id"] == session_id.hex
    assert payload_or["extra_body"]["metadata"]["thread_id"] == thread_id.hex
    assert payload_or["extra_body"]["trace"]["trace_id"] == session_id.hex
    # Never leaks slugs
    assert "-" not in json.dumps(payload_or["extra_body"])

    # 2. OpenRouter with session tracking OFF -> omits session_id, keeps trace/metadata/user
    llm_or._openrouter_request_context = OpenRouterRequestContext(
        agent_id=agent_id,
        session_id=session_id,
        attempt_id=attempt_id,
        thread_id=thread_id,
        role="agent",
        session_tracking=False,
    )
    payload_no_track = llm_or._get_request_payload("hello")
    assert payload_no_track["user"] == agent_id.hex
    assert "session_id" not in payload_no_track["extra_body"]
    assert payload_no_track["extra_body"]["trace"]["trace_id"] == session_id.hex
    assert payload_no_track["extra_body"]["metadata"]["session_id"] == session_id.hex

    # 3. Non-OpenRouter -> completely untouched (even if context was accidentally set)
    llm_oai = ReasoningChatOpenAI(
        model="llama3.2:3b",
        api_key=SecretStr("ollama"),
        base_url="http://localhost:11434/v1",
        stream_usage=True,
    )
    llm_oai._provider_format = InferenceFormat.OLLAMA
    llm_oai._openrouter_request_context = llm_or._openrouter_request_context
    payload_oai = llm_oai._get_request_payload("hello")
    assert "user" not in payload_oai
    assert "extra_body" not in payload_oai


def test_reasoning_chat_openai_stream_and_response_usage_capture() -> None:
    emitted: list[RawUsage] = []
    llm = ReasoningChatOpenAI(
        model="anthropic/claude-sonnet-4",
        api_key=SecretStr("sk-test"),
        base_url="https://openrouter.ai/api/v1",
        stream_usage=True,
    )
    llm._provider_format = InferenceFormat.OPENROUTER
    llm._usage_sink = emitted.append

    # Usage-bearing final streaming chunk with choices=[] emits exactly once.
    gen_chunk = llm._convert_chunk_to_generation_chunk(
        {
            "id": "gen-stream-1",
            "choices": [],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "cost": 0.0012},
        },
        AIMessageChunk,
        None,
    )
    assert gen_chunk is not None
    assert len(emitted) == 1
    assert emitted[0].usage_source == "stream"
    assert emitted[0].provider_cost_usd == Decimal("0.00120000")
    assert emitted[0].provider_generation_id == "gen-stream-1"

    # Empty/null usage chunk emits nothing.
    llm._convert_chunk_to_generation_chunk(
        {"id": "gen-stream-2", "choices": [{"delta": {"content": "hi"}}]},
        AIMessageChunk,
        None,
    )
    assert len(emitted) == 1

    # Non-streaming response emits once.
    llm._create_chat_result(
        {
            "id": "gen-resp-1",
            "choices": [{"message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 10, "cost": 0.0009},
        }
    )
    assert len(emitted) == 2
    assert emitted[1].usage_source == "response"
    assert emitted[1].provider_generation_id == "gen-resp-1"

    # Dummy model without sink emits nothing and never fails.
    dummy = ReasoningChatOpenAI(
        model="dummy",
        api_key=SecretStr("dummy"),
        base_url="https://dummy.local/v1",
    )
    dummy._create_chat_result(
        {
            "id": "gen-dummy",
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 1.0},
        }
    )


def test_usage_buffer_drain_and_requeue() -> None:
    buf = UsageBuffer()
    r1 = UsageRecord(
        agent_id=uuid4(),
        session_id=uuid4(),
        role="agent",
        model="m1",
        provider_format="openrouter",
        cost_source="unavailable",
        usage_source="stream",
    )
    r2 = r1.model_copy(update={"model": "m2"})
    buf.add(r1)
    buf.add(r2)
    assert len(buf) == 2
    drained = buf.drain()
    assert [r.model for r in drained] == ["m1", "m2"]
    assert len(buf) == 0
    buf.requeue(drained)
    assert [r.model for r in buf.drain()] == ["m1", "m2"]


async def test_daemons_flush_usage_even_on_null_or_no_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from seamus.persistence.config import get_persistence_settings
    from seamus.persistence.workspace import reset_workspace_manager

    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("SEAMUS_WORKSPACE_DIR", str(tmp_path))
    get_persistence_settings.cache_clear()
    reset_workspace_manager(None)
    reset_harness_store(HarnessStore())
    reset_runner_registry()
    reset_pricing_catalog()

    cfg = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.STEERABLE,
            base_url="https://openrouter.ai/api/v1",
        ),
        model_name="steerable",
        daemons=DaemonsConfig(
            naming=DaemonNamingConfig(
                enabled=True,
                model="openai/gpt-oss-20b",
                provider=InferenceConfig(
                    provider=InferenceFormat.OPENROUTER,
                    base_url="https://openrouter.ai/api/v1",
                    credential="cred",
                ),
            ),
        ),
        health=SessionHealthConfig(
            judge=HealthJudgeConfig(
                enabled=True,
                model="openai/gpt-oss-120b",
                provider=InferenceConfig(
                    provider=InferenceFormat.OPENROUTER,
                    base_url="https://openrouter.ai/api/v1",
                    credential="cred",
                ),
            ),
        ),
    )
    agent = Agent(config=cfg, generated_name="brave-lynx")
    session = Session(agent_id=agent.id, config=cfg)
    thread = session.get_open_thread()
    runner = SessionAgentRunner(session=session, agent_entity=agent)
    runner.flush_usage = AsyncMock()  # type: ignore[method-assign]

    async def fake_invoke_null(*_args: Any, **kwargs: Any) -> tuple[str | None, None]:
        sink = kwargs.get("usage_sink")
        assert sink is not None
        assert kwargs.get("openrouter_context") is not None
        sink(
            RawUsage(
                model="openai/gpt-oss-20b",
                provider_format=InferenceFormat.OPENROUTER,
                input_tokens=40,
                output_tokens=5,
                provider_cost_usd=Decimal("0.00010000"),
                usage_source="response",
            )
        )
        return None, None  # Failed-parse / no-retry output

    with (
        patch("seamus.harness.daemons.naming.invoke_daemon", side_effect=fake_invoke_null),
        patch("seamus.harness.health_judge.invoke_daemon", side_effect=fake_invoke_null),
    ):
        assert await execute_thread_naming(runner, thread) is None
        assert await execute_session_naming(runner) is None
        judge_dec = await invoke_health_judge(
            runner, thread, entry_point="crash", exc=RuntimeError("boom"), err_event={}
        )
        assert judge_dec is not None

    assert runner.flush_usage.await_count == 3
    drained = runner._usage_buffer.drain()
    assert len(drained) == 3
    assert [r.daemon_kind for r in drained] == ["naming", "naming", "health_judge"]
    assert drained[0].thread_id == thread.id
    assert drained[1].thread_id is None
    assert drained[2].thread_id == thread.id
