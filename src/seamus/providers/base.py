"""Base contract and options for inference providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from seamus.config.models import InferenceConfig, InferenceFormat

if TYPE_CHECKING:
    from seamus.harness.usage import OpenRouterRequestContext, RawUsage


class Modality(StrEnum):
    """Supported content modalities for model inputs, outputs, and tool responses."""

    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    FILE = "file"


class ModelModalities(BaseModel):
    """Authoritative 3-dimension modality capabilities for a model.

    - ``input``: modalities the model can ingest in user-sent messages.
    - ``output``: modalities the model can return in assistant responses.
    - ``tool_result``: modalities the model can ingest in tool response messages.
    """

    input: list[Modality] = Field(default_factory=lambda: [Modality.TEXT])
    output: list[Modality] = Field(default_factory=lambda: [Modality.TEXT])
    tool_result: list[Modality] = Field(default_factory=lambda: [Modality.TEXT])


class ModelPricing(BaseModel):
    """Advisory, averaged per-token USD pricing metadata for a model."""

    prompt_per_token: Decimal | None = None
    completion_per_token: Decimal | None = None
    average_per_token: Decimal | None = None


class ModelInfo(BaseModel):
    """Descriptor of a model exposed by an inference provider."""

    name: str
    pricing: ModelPricing | None = None
    modalities: ModelModalities = Field(default_factory=ModelModalities)


class ProviderInfo(BaseModel):
    """Capability descriptor for an inference provider."""

    provider: InferenceFormat
    requires_api_key: bool
    requires_model_identifier: bool


@dataclass(frozen=True)
class ModelBuildOptions:
    """Per-call options passed to ``InferenceProvider.get_model``."""

    api_key: str = ""
    reasoning_effort: str | None = None
    temperature: float | None = None
    max_retries: int = 2
    stream_usage: bool = True
    usage_sink: Callable[[RawUsage], None] | None = None
    openrouter_context: OpenRouterRequestContext | None = None
    steerable_instance_id: str | None = None
    steerable_role: str = "agent"
    seed_value: int | None = None
    seed_enabled: bool = False


class InferenceProvider(ABC):
    """Abstract interface for an inference backend provider.

    Encapsulates model discovery (``list_models``), LangChain chat model
    instantiation (``get_model``), and fallback price estimation
    (``estimate_price``).
    """

    def __init__(self, config: InferenceConfig) -> None:
        self._config = config

    @property
    def config(self) -> InferenceConfig:
        """Return the ``InferenceConfig`` backing this provider."""
        return self._config

    @property
    @abstractmethod
    def kind(self) -> InferenceFormat:
        """Return the canonical ``InferenceFormat`` identifier for this provider."""

    @abstractmethod
    def requires_api_key(self) -> bool:
        """Return True if this provider requires an API token credential."""

    @abstractmethod
    def requires_model_identifier(self) -> bool:
        """Return True if callers must supply a model identifier."""

    async def ensure_ready(self) -> None:
        """Perform any optional async preparation (e.g. warming pricing catalogs)."""
        return None

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """Return the list of available models for this provider."""

    @abstractmethod
    def get_model(
        self,
        model_name: str,
        *,
        options: ModelBuildOptions | None = None,
    ) -> BaseChatModel:
        """Construct and return a configured LangChain ``BaseChatModel``."""

    @abstractmethod
    def estimate_price(
        self,
        model_name: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal | None:
        """Estimate monetary USD cost for a call when provider usage cost is absent."""

    @abstractmethod
    def get_model_link(self, model_name: str) -> str | None:
        """Return an external URL for ``model_name`` on the provider, or None."""
