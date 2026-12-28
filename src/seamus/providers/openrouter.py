"""Dedicated OpenRouter inference provider implementation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
from pydantic import SecretStr

from seamus.config.models import InferenceConfig, InferenceFormat, ReasoningEffort
from seamus.harness.usage import PricingCatalog, get_pricing_catalog
from seamus.providers.base import InferenceProvider, ModelBuildOptions, ModelInfo
from seamus.providers.chat_model import ReasoningChatOpenAI

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterProvider(InferenceProvider):
    """Inference provider for OpenRouter (``https://openrouter.ai/api/v1``)."""

    def __init__(
        self,
        config: InferenceConfig,
        *,
        pricing_catalog: PricingCatalog | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(config)
        if pricing_catalog is not None:
            self._catalog = pricing_catalog
        elif http_client is not None:
            self._catalog = PricingCatalog(http_client=http_client)
        else:
            self._catalog = get_pricing_catalog()

    @property
    def kind(self) -> InferenceFormat:
        """Return ``InferenceFormat.OPENROUTER``."""
        return InferenceFormat.OPENROUTER

    def requires_api_key(self) -> bool:
        """OpenRouter requires an API token credential."""
        return True

    def effective_base_url(self) -> str:
        """Return the configured OpenRouter base URL, falling back to the public default."""
        raw = (self._config.base_url or "").strip()
        return raw or DEFAULT_OPENROUTER_BASE_URL

    async def ensure_ready(self) -> None:
        """Warm the OpenRouter ``/models`` pricing and model catalog."""
        await self._catalog.ensure_loaded(base_url=self.effective_base_url())

    async def list_models(self) -> list[ModelInfo]:
        """Return available OpenRouter models from the ``/models`` catalog."""
        await self._catalog.ensure_loaded(base_url=self.effective_base_url())
        return [ModelInfo(name=name) for name in self._catalog.list_models()]

    def get_model(
        self,
        model_name: str,
        *,
        options: ModelBuildOptions | None = None,
    ) -> ReasoningChatOpenAI:
        """Construct a ``ReasoningChatOpenAI`` configured for OpenRouter."""
        opts = options or ModelBuildOptions()
        reasoning_effort = opts.reasoning_effort
        if reasoning_effort is None and self._config.reasoning_effort != ReasoningEffort.DEFAULT:
            reasoning_effort = self._config.reasoning_effort.value

        kwargs: dict[str, Any] = {
            "model": model_name,
            "api_key": SecretStr(opts.api_key),
            "base_url": self.effective_base_url(),
            "stream_usage": opts.stream_usage,
            "max_retries": opts.max_retries,
        }
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort
        if opts.temperature is not None:
            kwargs["temperature"] = opts.temperature

        llm = ReasoningChatOpenAI(**kwargs)
        llm._provider_format = InferenceFormat.OPENROUTER
        llm._usage_sink = opts.usage_sink
        llm._openrouter_request_context = opts.openrouter_context
        llm._seed_value = opts.seed_value
        llm._seed_enabled = opts.seed_enabled
        return llm

    def estimate_price(
        self,
        model_name: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal | None:
        """Estimate USD cost using the cached OpenRouter ``/models`` pricing catalog."""
        return self._catalog.estimate(
            model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
        )
