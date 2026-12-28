"""Dedicated OpenRouter inference provider implementation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import httpx
from pydantic import SecretStr

from seamus.config.models import InferenceConfig, InferenceFormat, ReasoningEffort
from seamus.harness.usage import QUANT_8DP, PricingCatalog, _to_decimal_cost, get_pricing_catalog
from seamus.providers.base import (
    InferenceProvider,
    Modality,
    ModelBuildOptions,
    ModelInfo,
    ModelModalities,
    ModelPricing,
)
from seamus.providers.chat_model import ReasoningChatOpenAI

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def _parse_modalities(raw_values: Sequence[str] | None) -> list[Modality]:
    """Convert raw provider modality strings into deduplicated ``Modality`` values."""
    parsed: list[Modality] = []
    if raw_values:
        for raw in raw_values:
            try:
                mod = Modality(raw.strip().lower())
            except ValueError:
                continue
            if mod not in parsed:
                parsed.append(mod)
    return parsed or [Modality.TEXT]


def _build_model_pricing(entry: Mapping[str, str] | None) -> ModelPricing | None:
    """Build advisory averaged pricing metadata from a raw OpenRouter pricing entry."""
    if entry is None:
        return None
    prompt_rate = _to_decimal_cost(entry.get("prompt"))
    completion_rate = _to_decimal_cost(entry.get("completion"))
    if prompt_rate is None and completion_rate is None:
        return None
    avg: Decimal | None
    if prompt_rate is not None and completion_rate is not None:
        avg = ((prompt_rate + completion_rate) / Decimal("2")).quantize(QUANT_8DP)
    else:
        avg = prompt_rate if prompt_rate is not None else completion_rate
    return ModelPricing(
        prompt_per_token=prompt_rate,
        completion_per_token=completion_rate,
        average_per_token=avg,
    )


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

    def requires_model_identifier(self) -> bool:
        """OpenRouter requires an explicit model identifier."""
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
        models: list[ModelInfo] = []
        for name in self._catalog.list_models():
            pricing = _build_model_pricing(self._catalog.get_model_pricing_entry(name))
            mod_entry = self._catalog.get_model_modalities_entry(name) or {}
            modalities = ModelModalities(
                input=_parse_modalities(mod_entry.get("input")),
                output=_parse_modalities(mod_entry.get("output")),
                tool_result=[Modality.TEXT],
            )
            models.append(ModelInfo(name=name, pricing=pricing, modalities=modalities))
        return models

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

    def get_model_link(self, model_name: str) -> str | None:
        """Return the OpenRouter model page URL for ``model_name``."""
        cleaned = model_name.strip().lstrip("~")
        if not cleaned:
            return None
        canonical = cleaned.split(":", 1)[0]
        if not canonical:
            return None
        return f"https://openrouter.ai/{canonical}"
