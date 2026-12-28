"""Dedicated Steerable (scripted) inference provider implementation."""

from __future__ import annotations

from decimal import Decimal

from seamus.config.models import InferenceFormat
from seamus.harness.steerable import (
    DEFAULT_STEERABLE_MODEL_NAME,
    SteerableChatModel,
    build_steerable_model,
    daemon_instance_id,
)
from seamus.providers.base import (
    InferenceProvider,
    Modality,
    ModelBuildOptions,
    ModelInfo,
    ModelModalities,
)

STEERABLE_MODALITIES = ModelModalities(
    input=list(Modality),
    output=[Modality.TEXT],
    tool_result=list(Modality),
)


class SteerableProvider(InferenceProvider):
    """Inference provider backed by scripted ``SteerableChatModel`` queues."""

    @property
    def kind(self) -> InferenceFormat:
        """Return ``InferenceFormat.STEERABLE``."""
        return InferenceFormat.STEERABLE

    def requires_api_key(self) -> bool:
        """Steerable models do not require an API key."""
        return False

    def requires_model_identifier(self) -> bool:
        """Steerable models do not require a model identifier."""
        return False

    async def list_models(self) -> list[ModelInfo]:
        """Return the canonical steerable model descriptor."""
        return [
            ModelInfo(
                name=DEFAULT_STEERABLE_MODEL_NAME,
                pricing=None,
                modalities=STEERABLE_MODALITIES.model_copy(deep=True),
            )
        ]

    def get_model(
        self,
        model_name: str,
        *,
        options: ModelBuildOptions | None = None,
    ) -> SteerableChatModel:
        """Construct and register a ``SteerableChatModel`` for the target instance."""
        opts = options or ModelBuildOptions()
        instance_id = opts.steerable_instance_id or daemon_instance_id("default")
        llm = build_steerable_model(
            instance_id=instance_id,
            role=opts.steerable_role,
            config=self._config.steerable,
            model_name=model_name or DEFAULT_STEERABLE_MODEL_NAME,
        )
        if opts.usage_sink is not None:
            llm._usage_sink = opts.usage_sink
        return llm

    def estimate_price(
        self,
        model_name: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal | None:
        """Steerable scripted responses have no monetary price estimate."""
        return None

    def get_model_link(self, model_name: str) -> str | None:
        """Steerable models have no external provider page."""
        return None
