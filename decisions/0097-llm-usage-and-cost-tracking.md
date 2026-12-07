# 0097: Per-Call LLM Usage & Cost Tracking and OpenRouter Provider Separation

## Context

Previously, Seamus had no visibility into LLM token consumption or monetary cost:

1. `InferenceFormat` only distinguished `openai`, `ollama`, and `steerable`, with the default `base_url` (`https://openrouter.ai/api/v1`) configured under `format="openai"`. OpenRouter traffic was therefore indistinguishable at runtime from generic OpenAI-compatible endpoints.
2. `ReasoningChatOpenAI` (`src/seamus/harness/runner.py`) did not set `stream_usage=True`, which `langchain-openai` leaves unset for custom `base_url` endpoints—so streamed turns received no usage metadata at all. Even on non-streaming calls, `langchain_openai._create_usage_metadata` strips OpenRouter's `cost` and `cost_details` fields.
3. One-shot background daemons (`naming`, `autocontinue`) ran through `invoke_daemon` without attribution or persistence.
4. No database table, repository aggregate, Inspector field, or Web UI surface existed for per-thread, per-session, per-agent, or per-model usage and cost reporting.

## Decision

1. **First-Class OpenRouter Provider (`InferenceFormat.OPENROUTER`)**:
   - Add `OPENROUTER = "openrouter"` to `InferenceFormat` and set it as the default format in `InferenceConfig` and `ConfigTemplateStore._load_from_environment`.
   - Add a `model_validator(mode="before")` (`_normalize_legacy_openrouter`) on `InferenceConfig` that deterministically rewrites legacy `format="openai"` configurations targeting `openrouter.ai` hosts to `format="openrouter"`. Because normalization runs deterministically during model validation, persisted configs self-heal without altering `AgentConfig.execution_fingerprint()`.
   - Gate all OpenRouter-specific request decoration (`user`, `extra_body.metadata`, `extra_body.trace`, and conditional `extra_body.session_id`), provider cost extraction, and pricing-catalog estimation strictly on `InferenceFormat.OPENROUTER`. Generic `openai` and `ollama` requests remain untouched and never claim OpenRouter provider costs.
   - Add `InferenceConfig.openrouter_session_tracking` (default `True`) so operators can opt out of sending `extra_body.session_id` (which acts as OpenRouter's sticky routing / prompt-cache affinity key) while still sending `user`, `metadata`, and `trace`. All upstream identifiers are UUIDs (`.hex`) only—never slugs or operator identities.

2. **Direct Usage Capture & Cost Provenance**:
   - Pass `stream_usage=True` on `ReasoningChatOpenAI` and capture raw `usage` dictionaries directly inside `_convert_chunk_to_generation_chunk` (streaming) and `_create_chat_result` (non-streaming), emitting normalized `RawUsage` objects to an attached `_usage_sink`. Dummy instances (such as the Inspector's tool-schema extraction model) carry no sink and record nothing.
   - Enforce explicit cost provenance (`cost_source ∈ {"provider", "estimated", "unavailable"}`): prefer provider-returned `cost` / `cost_details.upstream_inference_cost` (OpenRouter only); fall back to `PricingCatalog` (OpenRouter `GET /models` cached in-memory and in `system_state["openrouter_pricing_catalog"]` with configurable TTL `SEAMUS_OPENROUTER_PRICING_TTL_S`, default 86400s, `Decimal` math, `-1` sentinel treated as unavailable and `0` / `:free` treated as zero cost); otherwise record `cost_usd = None` with `cost_source = "unavailable"`.

3. **Append-Only SQL Ledger & Daemon Attribution**:
   - Add `llm_usage` table (`src/seamus/persistence/db/tables.py`) recording one append-only row per LLM call with `agent_id`, `session_id` (both `ON DELETE CASCADE`), `attempt_id`, `thread_id` (both `ON DELETE SET NULL`), `role` (`agent` | `daemon`), `daemon_kind` (`naming` | `autocontinue`), `model`, `provider_format`, token counts (including cached and reasoning tokens), `cost_usd` (`Numeric(18, 8)`), `cost_source`, `usage_source`, `provider_generation_id`, and `created_at`.
   - Record naming and autocontinue daemon calls under `role="daemon"` with session attribution (and active thread ID where applicable), flushing usage in a `finally` block so failed-parse or no-retry daemon calls remain accounted.
   - Aggregate totals via SQL (`GROUP BY` over `(role, cost_source)` and `(model, role, cost_source)`), enabling accurate active-vs-archived agent totals (`HarnessStore.hydrate_from_sql` loads only unarchived sessions, so archived session spend is queried directly from SQL).

4. **Broadcast-Only Live Deltas & Multi-Surface UI**:
   - Emit non-persisted `USAGE_UPDATED` delta events over SSE (`USAGE_UPDATED` added to `NON_PERSISTED_EVENT_TYPES` so it is never stored in `thread_events` or replayed).
   - Surface usage and cost in:
     - **Agent Inspector → Inference & Runtime**: thread, attempt, session, daemons subtotal, active agent, all-sessions agent (including archived), and by-model breakdown with ephemeral `Include daemons` and `Include estimates` toggles (both default on).
     - **Chat Top Bar**: compact thread / session cost chip positioned immediately left of the `Chat | Plan` mode selector.
     - **Navigation Tree Agent Node**: `<agent-slug> <active-cost> (<all-sessions-cost>)` when recorded cost exists.

## Consequences

- Operators gain real-time and historical visibility into token usage and USD spend across agents, sessions, attempts, threads, models, and background daemons.
- Existing `openai` configs pointing at OpenRouter migrate cleanly without triggering spurious `RECONFIGURE` attempts.
- Generic OpenAI-compatible and local Ollama endpoints never receive OpenRouter-specific payload fields (`extra_body.trace`, `extra_body.session_id`, `extra_body.metadata`).
- Non-OpenRouter cost estimators and `llm_usage` retention compaction/pruning are tracked as deferred follow-ups in [backlog.md](../knowledge/backlog.md).

