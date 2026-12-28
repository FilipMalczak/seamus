"""Inference provider abstraction and built-in provider implementations."""

from __future__ import annotations

from seamus.config.models import InferenceConfig, InferenceFormat
from seamus.harness.usage import PricingCatalog
from seamus.providers.base import (
    InferenceProvider,
    Modality,
    ModelBuildOptions,
    ModelInfo,
    ModelModalities,
    ModelPricing,
    ProviderInfo,
)
from seamus.providers.chat_model import (
    ReasoningChatOpenAI,
    _extract_reasoning_text,
    _normalize_wire_messages,
)
from seamus.providers.ollama import OllamaProvider, ensure_ollama_model
from seamus.providers.openrouter import OpenRouterProvider
from seamus.providers.steerable import SteerableProvider


def get_provider(
    config: InferenceConfig,
    *,
    pricing_catalog: PricingCatalog | None = None,
) -> InferenceProvider:
    """Resolve an ``InferenceProvider`` implementation for ``config``."""
    if config.provider == InferenceFormat.OPENROUTER:
        return OpenRouterProvider(config, pricing_catalog=pricing_catalog)
    if config.provider == InferenceFormat.OLLAMA:
        return OllamaProvider(config)
    if config.provider == InferenceFormat.STEERABLE:
        return SteerableProvider(config)
    raise ValueError(f"Unsupported inference provider: {config.provider}")


__all__ = [
    "InferenceProvider",
    "Modality",
    "ModelBuildOptions",
    "ModelInfo",
    "ModelModalities",
    "ModelPricing",
    "OllamaProvider",
    "OpenRouterProvider",
    "ProviderInfo",
    "ReasoningChatOpenAI",
    "SteerableProvider",
    "_extract_reasoning_text",
    "_normalize_wire_messages",
    "ensure_ollama_model",
    "get_provider",
]
