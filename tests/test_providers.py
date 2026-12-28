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
    Modality,
    ModelBuildOptions,
    ModelInfo,
    ModelModalities,
    ModelPricing,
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
    assert or_provider.requires_model_identifier() is True

    ol_provider = get_provider(
        InferenceConfig(provider=InferenceFormat.OLLAMA, base_url="http://localhost:11434/v1")
    )
    assert isinstance(ol_provider, OllamaProvider)
    assert ol_provider.kind == InferenceFormat.OLLAMA
    assert ol_provider.requires_api_key() is False
    assert ol_provider.requires_model_identifier() is True

    st_provider = get_provider(InferenceConfig(provider=InferenceFormat.STEERABLE))
    assert isinstance(st_provider, SteerableProvider)
    assert st_provider.kind == InferenceFormat.STEERABLE
    assert st_provider.requires_api_key() is False
    assert st_provider.requires_model_identifier() is False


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
                        "architecture": {
                            "input_modalities": ["text", "image"],
                            "output_modalities": ["text"],
                        },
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
        assert models == [
            ModelInfo(
                name="anthropic/claude-sonnet-4",
                pricing=ModelPricing(
                    prompt_per_token=Decimal("0.00000300"),
                    completion_per_token=Decimal("0.00001500"),
                    average_per_token=Decimal("0.00000900"),
                ),
                modalities=ModelModalities(
                    input=[Modality.TEXT, Modality.IMAGE],
                    output=[Modality.TEXT],
                    tool_result=[Modality.TEXT],
                ),
            ),
            ModelInfo(
                name="openrouter/unpriced-model",
                pricing=None,
                modalities=ModelModalities(),
            ),
        ]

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
        if str(request.url) == "https://ollama.com/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "gemma4:e4b"},
                        {"name": "gpt-oss:20b", "capabilities": ["vision", "tools"]},
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OllamaProvider(
            InferenceConfig(provider=InferenceFormat.OLLAMA, base_url="http://localhost:11434/v1"),
            http_client=client,
        )
        models = await provider.list_models()
        assert models == [ModelInfo(name="llama3.2:3b"), ModelInfo(name="gemma4:e4b")]

        all_models = await provider.list_models(include_remote=True)
        assert all_models == [
            ModelInfo(name="llama3.2:3b"),
            ModelInfo(name="gemma4:e4b"),
            ModelInfo(
                name="gpt-oss:20b",
                pricing=None,
                modalities=ModelModalities(
                    input=[Modality.TEXT, Modality.IMAGE],
                    output=[Modality.TEXT],
                    tool_result=[Modality.TEXT],
                ),
            ),
        ]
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
    assert len(models) == 1
    assert models[0].name == "steerable"
    assert models[0].pricing is None
    assert models[0].modalities == ModelModalities(
        input=list(Modality),
        output=[Modality.TEXT],
        tool_result=list(Modality),
    )
    assert provider.estimate_price("steerable", input_tokens=100, output_tokens=50) is None
    assert provider.get_model_link("steerable") is None
    assert (
        OpenRouterProvider(InferenceConfig(provider=InferenceFormat.OPENROUTER)).get_model_link(
            "tencent/hy4.1-flash"
        )
        == "https://openrouter.ai/tencent/hy4.1-flash"
    )
    assert (
        OpenRouterProvider(InferenceConfig(provider=InferenceFormat.OPENROUTER)).get_model_link(
            "~tencent/hy4.1-flash:free"
        )
        == "https://openrouter.ai/tencent/hy4.1-flash"
    )
    assert (
        OllamaProvider(InferenceConfig(provider=InferenceFormat.OLLAMA)).get_model_link(
            "glm-5.3-flash"
        )
        == "https://ollama.com/library/glm-5.3-flash"
    )
    assert (
        OllamaProvider(InferenceConfig(provider=InferenceFormat.OLLAMA)).get_model_link(
            "gemma4:e4b"
        )
        == "https://ollama.com/library/gemma4"
    )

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


def test_providers_models_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from seamus.providers.ollama import OllamaProvider
    from seamus.server.app import create_app

    app = create_app()
    client = TestClient(app)
    info_steerable = client.get("/api/v-alpha/providers/steerable")
    assert info_steerable.status_code == 200
    assert info_steerable.json() == {
        "provider": "steerable",
        "requires_api_key": False,
        "requires_model_identifier": False,
    }
    info_openrouter = client.get("/api/v-alpha/providers/openrouter")
    assert info_openrouter.status_code == 200
    assert info_openrouter.json() == {
        "provider": "openrouter",
        "requires_api_key": True,
        "requires_model_identifier": True,
    }

    res = client.get("/api/v-alpha/providers/steerable/models")
    assert res.status_code == 200
    assert res.json() == [
        {
            "name": "steerable",
            "pricing": None,
            "modalities": {
                "input": ["text", "image", "audio", "video", "file"],
                "output": ["text"],
                "tool_result": ["text", "image", "audio", "video", "file"],
            },
        }
    ]

    seen_flags: list[bool] = []

    async def _fake_list_models(
        self: OllamaProvider, *, include_remote: bool = False
    ) -> list[ModelInfo]:
        seen_flags.append(include_remote)
        if include_remote:
            return [ModelInfo(name="llama3.2:3b"), ModelInfo(name="gpt-oss:20b")]
        return [ModelInfo(name="llama3.2:3b")]

    monkeypatch.setattr(OllamaProvider, "list_models", _fake_list_models)
    res_local = client.get("/api/v-alpha/providers/ollama/models")
    assert res_local.status_code == 200
    assert res_local.json() == [
        {
            "name": "llama3.2:3b",
            "pricing": None,
            "modalities": {"input": ["text"], "output": ["text"], "tool_result": ["text"]},
        }
    ]

    res_all = client.get("/api/v-alpha/providers/ollama/models?include_remote=true")
    assert res_all.status_code == 200
    assert res_all.json() == [
        {
            "name": "llama3.2:3b",
            "pricing": None,
            "modalities": {"input": ["text"], "output": ["text"], "tool_result": ["text"]},
        },
        {
            "name": "gpt-oss:20b",
            "pricing": None,
            "modalities": {"input": ["text"], "output": ["text"], "tool_result": ["text"]},
        },
    ]
    assert seen_flags == [False, True]


def test_openrouter_anthropic_prompt_caching_injects_cache_control() -> None:
    """OpenRouter + Anthropic models get ephemeral cache_control on system and prefix."""
    from pydantic import SecretStr

    from seamus.providers.chat_model import ReasoningChatOpenAI

    llm = ReasoningChatOpenAI(
        model="anthropic/claude-haiku-5.5",
        api_key=SecretStr("test-key"),
        base_url="https://openrouter.ai/api/v1",
    )
    llm._provider_format = InferenceFormat.OPENROUTER

    payload = llm._get_request_payload(
        [
            {"role": "system", "content": "You are a helpful agent."},
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": "First answer"},
            {"role": "user", "content": "Second question"},
        ]
    )
    msgs = payload["messages"]
    assert msgs[0]["content"] == [
        {
            "type": "text",
            "text": "You are a helpful agent.",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert msgs[2]["content"] == [
        {
            "type": "text",
            "text": "First answer",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert msgs[3]["content"] == "Second question"


def test_openrouter_non_anthropic_skips_cache_control() -> None:
    """Non-Anthropic models on OpenRouter do not receive Anthropic cache_control blocks."""
    from pydantic import SecretStr

    from seamus.providers.chat_model import ReasoningChatOpenAI

    llm = ReasoningChatOpenAI(
        model="openai/gpt-oss-120b",
        api_key=SecretStr("test-key"),
        base_url="https://openrouter.ai/api/v1",
    )
    llm._provider_format = InferenceFormat.OPENROUTER

    payload = llm._get_request_payload(
        [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Hello"},
        ]
    )
    assert payload["messages"][0]["content"] == "System prompt"
