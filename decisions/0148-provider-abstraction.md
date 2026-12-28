# Inference Provider Abstraction

## Context

Previously, inference backends were dispatched using a generic `(format, base_url)` pair (`InferenceFormat` and URL substring checks such as `"11434" in base_url` or OpenRouter host matching) scattered across `SessionAgentRunner`, `daemons/engine.py`, `InferenceConfig`, and `usage.py`. This coupled provider-specific concerns (credential requirements, model healthchecks/pulling, pricing catalogs, request correlation metadata, and LangChain model construction) to generic URL heuristics and a legacy `openai` format.

## Decision

Extract a first-class `InferenceProvider` abstraction in `seamus.providers` (`src/seamus/providers/`) with dedicated implementations for the three currently supported providers:

1. **Provider Contract (`InferenceProvider`)**: Defines a common interface for:
   - `list_models()` — listing available model names/keys from the provider.
   - `get_model(...)` — constructing/providing a LangChain `BaseChatModel` (`ReasoningChatOpenAI` or `SteerableChatModel`) configured for the provider.
   - `estimate_price(...)` — estimating monetary USD cost from token counts when provider-reported usage cost is missing from the inference response.
   - `requires_api_key()` — declaring whether the provider requires an API credential.
   - `ensure_ready()` / `warmup()` — optional provider-specific preparation (e.g., loading the OpenRouter pricing catalog).
   (Documenting supported model modalities is intentionally out of scope for this change and will extend the provider abstraction later.)

2. **Supported Implementations**:
   - `OpenRouterProvider` (`openrouter`): Dedicated OpenRouter implementation replacing the legacy `format=openai, base_url=openrouter.ai` setup, backed by `PricingCatalog` for `/models` listing and price estimation, UUID-only `OpenRouterRequestContext` tracking, and `ReasoningChatOpenAI`.
   - `OllamaProvider` (`ollama`): Local Ollama implementation handling `/api/tags` model listing, `/api/generate` + `/api/pull` readiness checks with Docker host resolution, and `/v1` `ReasoningChatOpenAI` construction without requiring an API key.
   - `SteerableProvider` (`steerable`): Scripted local testing implementation backed by `SteerableModelRegistry` and `SteerableChatModel`.

3. **Configuration Migration (`InferenceConfig`)**:
   - Rename `InferenceConfig.format` to `InferenceConfig.provider` (accepting `format` as a legacy input alias).
   - Remove `openai` from `InferenceFormat` (the supported enum values are `openrouter`, `ollama`, and `steerable`). Legacy configs with `format="openai"` targeting `openrouter.ai` auto-migrate to `provider="openrouter"`.
   - Dedicated `OpenAI`, `Anthropic`, and `Gemini` providers are recorded as deferred backlog items.

## Consequences

- Provider-specific logic (Ollama healthchecks, OpenRouter pricing/tracking, Steerable registry wiring) is encapsulated in `seamus.providers` instead of URL heuristics in `runner.py` and `daemons/engine.py`.
- Adding future providers (`openai`, `anthropic`, `gemini`) only requires implementing `InferenceProvider` and registering it in the provider factory.
- UI configuration forms and presets no longer expose the generic `openai` format.

## Related

- [0045-ollama-local-model-provider.md](./0045-ollama-local-model-provider.md)
- [0056-steerable-model-provider.md](./0056-steerable-model-provider.md)
- [0097-llm-usage-and-cost-tracking.md](./0097-llm-usage-and-cost-tracking.md)
- [abstractions.md](../knowledge/abstractions.md)
- [backlog.md](../knowledge/backlog.md)
