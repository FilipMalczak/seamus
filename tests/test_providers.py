"""Unit tests for the seamus.providers inference provider abstraction."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from seamus.config.models import InferenceConfig, InferenceFormat, ReasoningEffort
from seamus.harness.steerable import (
    SteerableChatModel,
    get_steerable_registry,
    reset_steerable_registry,
)
from seamus.harness.usage import (
    OpenRouterRequestContext,
    PricingCatalog,
    RawUsage,
    resolve_usage_cost,
)
from seamus.providers import (
    ModelBuildOptions,
    OllamaProvider,
    OpenRouterProvider,
    ReasoningChatOpenAI,
    SteerableProvider,
    get_provider,
)


def test_get_provider_resolves_supported_providers() -> None:
    or_provider = get_provider(InferenceConfig(provider=InferenceFormat.OPENROUTER))
    assert isinstance(or_provider, OpenRouterProvider)
    assert or_provider.kind == InferenceFormat.OPENROUTER
    assert or_provider.requires_api_key() is True

    ol_provider = get_provider(
        InferenceConfig(provider=InferenceFormat.OLLAMA, base_url="http://localhost:11434/v1")
    )
    assert isinstance(ol_provider, OllamaProvider)
    assert ol_provider.kind == InferenceFormat.OLLAMA
    assert ol_provider.requires_api_key() is False

    st_provider = get_provider(InferenceConfig(provider=InferenceFormat.STEERABLE))
    assert isinstance(st_provider, SteerableProvider)
    assert st_provider.kind == InferenceFormat.STEERABLE
    assert st_provider.requires_api_key() is False


def test_inference_config_legacy_format_alias_and_migration() -> None:
    # Legacy format key maps to provider
    cfg = InferenceConfig.model_validate(
        {"format": "ollama", "base_url": "http://localhost:11434/v1"}
    )
    assert cfg.provider == InferenceFormat.OLLAMA
    assert cfg.format == InferenceFormat.OLLAMA

    # Legacy openai + openrouter.ai auto-migrates to openrouter
    migrated = InferenceConfig.model_validate(
        {"format": "openai", "base_url": "https://openrouter.ai/api/v1", "credential": "or"}
    )
    assert migrated.provider == InferenceFormat.OPENROUTER

    # Non-openrouter openai is rejected
    with pytest.raises(ValueError, match="not currently supported"):
        InferenceConfig.model_validate(
            {"provider": "openai", "base_url": "https://api.openai.com/v1"}
        )


@pytest.mark.asyncio
async def test_openrouter_provider_list_models_and_estimate_price() -> None:
    async def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://openrouter.ai/api/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "anthropic/claude-sonnet-4",
                        "pricing": {
                            "prompt": "0.000003",
                            "completion": "0.000015",
                            "input_cache_read": "0.0000003",
                        },
                    },
                    {
                        "id": "openrouter/unpriced-model",
                    },
                ]
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        catalog = PricingCatalog(http_client=client)
        provider = OpenRouterProvider(
            InferenceConfig(provider=InferenceFormat.OPENROUTER, credential="or"),
            pricing_catalog=catalog,
        )
        models = await provider.list_models()
        assert models == ["anthropic/claude-sonnet-4", "openrouter/unpriced-model"]

        # 500 uncached + 500 cached + 100 output
        price = provider.estimate_price(
            "anthropic/claude-sonnet-4",
            input_tokens=1000,
            output_tokens=100,
            cached_input_tokens=500,
        )
        assert price == Decimal("0.00315000")
        assert (
            provider.estimate_price("openrouter/unpriced-model", input_tokens=100, output_tokens=50)
            is None
        )


def test_openrouter_provider_get_model_and_resolve_usage_cost() -> None:
    catalog = PricingCatalog()
    catalog._hydrate_from_payload(
        {
            "openai/gpt-4o-mini": {"prompt": "0.000001", "completion": "0.000002"},
        },
        datetime.now(UTC),
    )
    provider = OpenRouterProvider(
        InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="or",
            reasoning_effort=ReasoningEffort.HIGH,
        ),
        pricing_catalog=catalog,
    )
    ctx = OpenRouterRequestContext(agent_id=uuid4(), session_id=uuid4(), role="agent")
    emitted: list[RawUsage] = []
    llm = provider.get_model(
        "openai/gpt-4o-mini",
        options=ModelBuildOptions(
            api_key="sk-or-test",
            usage_sink=emitted.append,
            openrouter_context=ctx,
            seed_value=42,
            seed_enabled=True,
        ),
    )
    assert isinstance(llm, ReasoningChatOpenAI)
    assert llm._provider_format == InferenceFormat.OPENROUTER
    assert llm._openrouter_request_context == ctx
    assert llm._seed_value == 42
    assert llm._seed_enabled is True
    assert isinstance(llm.openai_api_key, SecretStr)
    assert llm.openai_api_key.get_secret_value() == "sk-or-test"

    raw_missing_cost = RawUsage(
        model="openai/gpt-4o-mini",
        provider_format=InferenceFormat.OPENROUTER,
        input_tokens=1000,
        output_tokens=500,
        usage_source="stream",
    )
    cost, source = resolve_usage_cost(raw_missing_cost, provider=provider)
    assert cost == Decimal("0.00200000")
    assert source == "estimated"


@pytest.mark.asyncio
async def test_ollama_provider_list_models_and_get_model(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "http://localhost:11434/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "llama3.2:3b"}, {"name": "gemma4:e4b"}]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(
            InferenceConfig(provider=InferenceFormat.OLLAMA, base_url="http://localhost:11434/v1"),
            http_client=client,
        )
        models = await provider.list_models()
        assert models == ["llama3.2:3b", "gemma4:e4b"]
        assert provider.estimate_price("llama3.2:3b", input_tokens=100, output_tokens=50) is None

    class FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(
        "seamus.providers.ollama.urllib.request.urlopen",
        lambda req, timeout=30: FakeResp({"done": True}),
    )
    llm = provider.get_model("llama3.2:3b")
    assert isinstance(llm, ReasoningChatOpenAI)
    assert llm._provider_format == InferenceFormat.OLLAMA
    assert llm.openai_api_base == "http://localhost:11434/v1"
    assert isinstance(llm.openai_api_key, SecretStr)
    assert llm.openai_api_key.get_secret_value() == "ollama"


@pytest.mark.asyncio
async def test_steerable_provider_list_models_and_get_model() -> None:
    reset_steerable_registry()
    provider = SteerableProvider(InferenceConfig(provider=InferenceFormat.STEERABLE))
    models = await provider.list_models()
    assert models == ["steerable"]
    assert provider.estimate_price("steerable", input_tokens=100, output_tokens=50) is None

    emitted: list[RawUsage] = []
    llm = provider.get_model(
        "steerable",
        options=ModelBuildOptions(
            steerable_instance_id="session:test:agent",
            steerable_role="agent",
            usage_sink=emitted.append,
        ),
    )
    assert isinstance(llm, SteerableChatModel)
    assert llm._usage_sink is not None
    assert get_steerable_registry().get("session:test:agent") is not None
    reset_steerable_registry()
