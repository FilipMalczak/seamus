"""Routes for inference provider capabilities and model discovery."""

from fastapi import APIRouter

from seamus.config.models import InferenceConfig, InferenceFormat
from seamus.providers import ModelInfo, OllamaProvider, ProviderInfo, get_provider

router = APIRouter(prefix="/providers", tags=["providers"])


@router.get("/{provider}", response_model=ProviderInfo)
async def get_provider_info(provider: InferenceFormat) -> ProviderInfo:
    """Return capability metadata for the given inference provider."""
    impl = get_provider(InferenceConfig(provider=provider))
    return ProviderInfo(
        provider=provider,
        requires_api_key=impl.requires_api_key(),
        requires_model_identifier=impl.requires_model_identifier(),
    )


@router.get("/{provider}/models", response_model=list[ModelInfo])
async def list_provider_models(
    provider: InferenceFormat,
    include_remote: bool = False,
) -> list[ModelInfo]:
    """List available models for the given inference provider."""
    impl = get_provider(InferenceConfig(provider=provider))
    if isinstance(impl, OllamaProvider):
        return await impl.list_models(include_remote=include_remote)
    return await impl.list_models()
