# LLM Usage & Cost Tracking — Reconnaissance Notes

Task (user): add cost tracking per thread, per session, per agent. Track and show daemon
(naming/autocontinue) costs separately. Show by-model breakdowns. Report:
`/workspace/token_cost_viability_report.md` (treat as an early sketch, not a spec — some of its
file/line references and assumptions are wrong).

## Current state of the code (verified)

### Inference construction
- `src/seamus/harness/runner.py:350` `ReasoningChatOpenAI(ChatOpenAI)` — preserves
  `reasoning_content` from `delta` and from non-streaming messages. Two overrides:
  `_convert_chunk_to_generation_chunk` and `_create_chat_result`.
- Constructed in:
  - `runner.py:954` (agent model, `InferenceFormat.STEERABLE` → `build_steerable_model`)
  - `runner.py:1363` (`_apply_resolved_config_to_llm`, post-checkpointer reconfiguration; mutates
    `openai_api_key`/`openai_api_base`/`model_name` + clients)
  - `harness/daemons/engine.py:158` (one-shot daemon prompt; fresh client per call)
  - `harness/inspector.py:480` (dummy model for tool schema extraction — must NOT record usage)
- `InferenceFormat` (`src/seamus/config/models.py:10`): `openai`, `ollama`, `steerable`.
  `InferenceConfig.base_url` defaults to `https://openrouter.ai/api/v1`. UI type union at
  `ui/src/api/types.ts:17`, select options at
  `ui/src/components/config/InferenceProviderFields.tsx:46`, presets at `config/presets.ts`.
- Daemons: `DaemonNamingConfig` (default model `openai/gpt-oss-20b`) and
  `DaemonAutocontinueConfig` (`openai/gpt-oss-120b`); each may override `provider: InferenceConfig`
  (so a daemon can be OpenAI while the agent is OpenRouter, or vice versa).

### Where usage data is available
- langchain-openai 1.7.3 / langchain-core 1.7.3 (verified from the installed wheel sources).
- Streaming: `ChatOpenAI(stream_usage=True)` sends `stream_options={"include_usage": true}` and the
  final chunk carries `usage_metadata` (`input_tokens`/`output_tokens`/`total_tokens` +
  `input_token_details.cache_read`, `.cache_creation`, `output_token_details.reasoning`).
  NOTE: `stream_usage` defaults to `True` only for the default OpenAI base URL; with a custom
  `base_url` it stays `None` → **must be passed explicitly**.
- Non-streaming: `_create_chat_result` puts the raw usage dict into
  `llm_output["token_usage"]`, and langchain-core merges `llm_output` into
  `generation.message.response_metadata` when there is a single generation. So
  `response_metadata["token_usage"]` contains OpenRouter's `cost`, `cost_details`,
  `prompt_tokens_details.cached_tokens`, etc.
- Streaming: `llm_output` is `None` (langchain-core `_combine_llm_outputs` docstring: "Happens in
  streaming"), and `_create_usage_metadata` **drops** `cost`/`cost_details`. So OpenRouter's cost
  is currently invisible unless we stash the raw `usage` dict ourselves.
- OpenRouter streaming/non-streaming always returns `usage.cost` (USD) — no extra request needed
  (docs: `/docs/cookbook/administration/usage-accounting`).
- OpenRouter also returns `id` (generation id) in the response, and there is
  `GET /api/v1/generation?id=...` plus a `trace` object / `metadata` object / `session_id` /
  `x-session-id` header for grouping.

### Persistence
- SQLAlchemy Core schema: `src/seamus/persistence/db/tables.py`; additive idempotent migrations in
  `src/seamus/persistence/db/engine.py::_apply_additive_migrations` (inspects columns, `ALTER TABLE
  ADD COLUMN`, dialect-aware `uuid`/`json` DDL). No Alembic.
- Repository: `src/seamus/persistence/db/repository.py::SqlPersistenceRepository` (dialect-aware
  upserts, batched event appends, `db.transaction()`).
- Existing tables: agents, sessions, attempts, threads, thread_events, lg_*, diff_cache,
  git_outbox, git_sync_state, system_state, thread_external_checkpoints.
- `threads` has `exchange_count`; `sessions` has `total_exchange_count`. No usage/cost columns
  anywhere today.
- Index invariant: `ix_threads_single_open_per_session` (INV-005).

### Runner turn loop
- `SessionAgentRunner._run_loop` (`runner.py:3298`) iterates `request_agent.run(input_data)`, appends
  persisted events, flushes to SQL at structural boundaries (~0.5 s / 8 KiB / tool results) and in
  `_flush_run_final_state` (`runner.py:3716`).
- `_flush_run_final_state` already upserts attempt + session rows in a single transaction — natural
  place to also drain buffered usage rows.
- Broadcast-only (non-persisted) dict events already exist for UI live updates: `SESSION_PAUSED`,
  `STATUS_CHANGED`, `THREAD_NAMED`, `SESSION_NAMED`. Persisted-event filtering lives in
  `src/seamus/persistence/events.py` (`NON_PERSISTED_EVENT_TYPES`,
  `STRUCTURAL_FLUSH_TYPES`).
- `_record_naming_message` (runner.py:3262) is where naming daemons are dispatched; autocontinue is
  dispatched from `_run_loop`'s `finally` (`execute_autocontinue`) and deferred variants.

### Inspector / API / UI
- `AgentInspectReport` (`src/seamus/harness/inspector.py:274`) → route
  `GET /agent/{agent}/session/{session}/inspect` (`src/seamus/server/routes/sessions.py:631`).
- `InferenceInspectInfo` has only model/format/base_url/credential.
- UI: `ui/src/components/AgentInspector.tsx`, Inference tab at lines 916–1030 (cards:
  Language Model, Git & Storage Boundaries, Execution Attempts). Types in `ui/src/api/types.ts`
  (`InferenceInspectInfo:643`, `AgentInspectReport:751`). Client `getAgentInspection`
  (`ui/src/api/client.ts:635`).
- Live stream handling: `ui/src/hooks/useThreadStream.ts` switch on event `type`; unknown types are
  ignored, so a new `USAGE_UPDATED` broadcast event is safe to add.
- Sidebar: `ui/src/components/Sidebar.tsx` (thread/session rows, `session-attempts-badge`,
  `thread-attempts-badge`); Header: `ui/src/components/Header.tsx` (model/base-url meta).

### OpenRouter capabilities relevant to requests (from docs, fetched)
- `session_id` (body, ≤256 chars): grouping + **sticky provider routing** for prompt-cache hits.
  Body value beats the `x-session-id` header.
- `metadata` object: ≤16 pairs, key ≤64 chars, value ≤512 chars.
- `trace` object: known keys `trace_id`, `trace_name`, `span_name`, `generation_name`,
  `parent_span_id`; other keys forwarded to configured broadcast destinations.
- `user`: stable end-user identifier for abuse isolation / user tracking (an org can register
  identifiers via the Management API).
- Headers: `HTTP-Referer`, `X-OpenRouter-Title`/`X-Title`, `X-OpenRouter-Categories`.
- `GET /api/v1/models` → `data[].pricing = {prompt, completion, input_cache_read,
  input_cache_write, web_search, ...}` in **USD per token** (strings). Sentinels: `-1` for dynamic
  routers (`openrouter/auto`, `jev-router`), `0` for `:free`. Variants `:free`/`:batch`, rolling
  aliases `~author/model`.
- `GET /api/v1/models/{author}/{slug}/endpoints` → per-provider endpoints with
  quantization/context/pricing.
- No API key needed for the catalog (Authorization optional).

## Verified OpenRouter payload example (live call, no key)
`pricing`: `{"prompt": "0.000003", "completion": "0.000015", "web_search": "0.01",
"input_cache_read": "0.0000003", "input_cache_write": "0.00000375", ...}` for
`anthropic/claude-sonnet-4.6`.

## Constraints / repo rules that shape the plan
- `AGENTS.md`: feature branch `NNNN-slug` from `master`, number from decisions/branches. Decisions
  occupy 0001–0093 (0093 latest), branches occupy up to 0094 → next free is **0095**.
- Decision entry (append-only), knowledge updates (`requirements.md`, `invariants.md`,
  `architecture.md`, `abstractions.md`, `vocabulary.md`, `persistence.md`, `backlog.md`),
  `FEATURES.md` update, document-relative links only.
- Existing backlog item to reconcile: `knowledge/backlog.md` TODO
  "OpenRouter Session Telemetry, Generation ID Tracking, and Per-Turn Cost Accounting"
  (partially delivered by this task; generation-ID polling is a plausible deferral).
- Python 3.12 + `uv`, Ruff + mypy + pytest, `./test.sh --backend|--e2e|--ui|--static`.

## Draft design sketch (to be finalized after user answers)

1. **Provider separation**: add `InferenceFormat.OPENROUTER = "openrouter"` (backend enum, UI union
   + select + preset default), transport still `ChatOpenAI`. Runtime-only behavior gated on this
   format: session/thread/agent correlation fields, OpenRouter app-attribution headers, catalog-based
   pricing. `openai` format sends **no** OpenRouter-specific fields/headers.
2. **Usage capture**: `stream_usage=True`; stash raw `usage` (incl. `cost`) from streaming chunks in
   `response_metadata["raw_usage"]`; a langchain callback handler (`on_llm_end`) emits a normalized
   `LlmUsageRecord` into an in-memory buffer attached to the owning recorder.
3. **Persistence**: new append-only `llm_usage` table (one row per LLM call) with agent/session/
   attempt/thread ids, `role` (`agent`|`daemon`), `daemon_kind`, `model`, `provider_format`, token
   fields incl. cached/reasoning, `cost_usd`, `cost_source` (`provider`|`estimated`|`unavailable`),
   `usage_source` (`stream`|`response`), `provider_generation_id`, `created_at`. Aggregates via SQL
   `GROUP BY` (thread / attempt / session / agent × model × role).
4. **Pricing**: `PricingCatalog` fetched from the OpenRouter `/models` catalog with TTL + in-memory
   cache (persisted to `system_state` to survive restarts), Decimal math, sentinel handling
   (`-1`/`0`), cached-read/write pricing when token details are present.
5. **Daemons**: record with `role="daemon"`, `daemon_kind in {naming, autocontinue}`,
   session id (+ thread id where known); no per-thread pollution of agent totals.
6. **Inspection**: extend `AgentInspectReport` with a `usage` section (agent/session/thread totals,
   daemon totals, by-model rows, cost source mix); optional dedicated usage endpoint.
7. **Live UI**: broadcast-only `USAGE_UPDATED` event after each recorded call; inspector shows cards
   in the Inference tab; optional sidebar/header totals.
8. **Docs/tests**: decision 0095, knowledge updates, unit tests for extraction/estimation/SQL
   aggregates/inspector, e2e for OpenRouter payload decoration vs plain OpenAI.

---

# User decisions (authoritative — answered)

1. **Provider separation**: OpenRouter becomes a first-class provider in config and at runtime,
   distinct from generic `openai`-format transport. Existing sessions/agents whose configured base
   URL points at OpenRouter must be **auto-migrated** to the new provider on load. OpenRouter-only
   request decoration and cost capture must **never** be applied to generic OpenAI/OpenAI-compatible
   requests; separate entries in the config UI.
2. **Cost provenance**: `cost_source ∈ {provider, estimated, unavailable}`. Prefer provider-returned
   cost/details whenever present. Estimation ships for OpenRouter now (catalog pricing). A
   **Deferred** backlog entry must cover estimators for OpenAI and other providers.
3. **Retention**: per-call usage rows retained with **unbounded growth** for now. A **Deferred**
   backlog entry must cover compaction and/or pruning once volume hurts.
4. **Daemon cost**: included in session totals by default, with a cheap option to exclude from the
   session total. A **TODO** backlog entry covers finer granularity and agent/daemon inclusion
   controls.
5. **Identifiers sent upstream**: UUIDs only (slugs change). `user` = agent UUID (not operator id).
6. **UI surfaces**:
   - Inspector → Inference tab: thread/session/agent totals, by-model breakdown, daemon costs,
     configurable inclusion.
   - Chat top bar, immediately left of the Chat|Plan mode toggle: best-effort thread/session cost.
   - Navigation tree agent node: `<agent-slug> <cost> (<total cost>)` where `cost` = sum over
     **unarchived** sessions and `total cost` = sum over **all** sessions including archived.
     Hard-deleted sessions are simply not accounted.
7. Architectural/project decisions land in `./decisions/`, durable knowledge in `./knowledge/`,
   backlog updates in `./knowledge/backlog.md`, user-facing capability docs in `FEATURES.md`.

---

# Corrections to the viability report (verified against installed wheels and code)

- `stream_usage` is **not** auto-enabled for custom `base_url` → streamed turns currently yield
  **no usage at all**. Must pass `stream_usage=True` explicitly on `ReasoningChatOpenAI`.
- `langchain_openai._create_usage_metadata` **drops** OpenRouter's `cost` / `cost_details` /
  `is_byok` when building `UsageMetadata`. Non-streaming still exposes the raw dict via
  `response_metadata["token_usage"]` (single generation); streaming does not (`llm_output` is
  `None`; merged `usage_metadata` loses cost). → capture the raw usage dict ourselves.
- Usage arrives on the **final streaming chunk with `len(choices) == 0`**; `langchain_core` merges
  via `add_usage`. `_create_chat_result` and `_convert_chunk_to_generation_chunk` are the natural
  capture hooks and are already overridden in `ReasoningChatOpenAI` (`runner.py:350`).
- There is **no** `openrouter` format today (`InferenceFormat = {openai, ollama, steerable}`): the
  default `base_url` is `https://openrouter.ai/api/v1` with `format=openai`, so OpenRouter traffic
  is indistinguishable from any OpenAI-compatible endpoint at runtime.
- There is **no** usage/cost column or table anywhere; no Alembic — additive DDL lives in
  `persistence/db/engine.py::_apply_additive_migrations`.
- Plain OpenAI chat completions do **not** return per-call USD cost; provider cost is
  OpenRouter-only. `knowledge/model_pricing.yaml` is unnecessary — OpenRouter's public catalog
  (`GET /api/v1/models`) supplies USD-per-token pricing.
- `inspector.py:480` builds a **dummy model** for tool-schema extraction — must never record usage.

---

# Additional verified facts

- `harness/store.py::hydrate_from_sql` hydrates **only non-archived** agents/sessions
  (`load_all_active_entities` filters `archived=false`). Archived sessions exist only in SQL, so
  agent "total cost including archived" **must** be a SQL aggregate over `sessions` rows.
- Runner turn loop: `_run_loop` (`runner.py:3298`) runs `request_agent.run(input_data)`; buffers
  events; `_flush_run_final_state` (`runner.py:3716`) upserts attempt+session in one transaction —
  natural place to also drain buffered usage rows.
- Broadcast-only (non-persisted) dict events already exist (`SESSION_PAUSED`, `STATUS_CHANGED`,
  `THREAD_NAMED`, `SESSION_NAMED`); filtering lives in `persistence/events.py`
  (`NON_PERSISTED_EVENT_TYPES`). `ui/src/hooks/useThreadStream.ts` ignores unknown event types.
- `daemons/engine.py:75` `invoke_daemon` builds its own `ReasoningChatOpenAI` and awaits
  `ainvoke`; `:112` defaults base URL to OpenRouter. Callers: `naming.py:75`, `naming.py:180`,
  `autocontinue.py:378`.
- `_apply_resolved_config_to_llm` (`runner.py:1327`) hot-rewrites `model_name`, `openai_api_base`,
  api key in place — OpenRouter decoration must follow reconfiguration.
- UI landmarks: `ChatArea.tsx:748` `chat-top-bar`, `:783` `.mode-selector-group` (Chat|Plan);
  `Sidebar.tsx:340` agent node, `:551` session attempts badge, `:771` thread attempts badge;
  `AgentInspector.tsx:916` inference panel; `api/types.ts:17` provider union, `:643`
  `InferenceInspectInfo`, `:751` `AgentInspectReport`; `api/client.ts:634` `getAgentInspection`.

---

# Resolved open questions (user answered)

1. **OpenRouter session tracking: default ON** (option a) with an `inference.openrouter_session_tracking`
   config toggle. When disabled, send `trace`/`metadata` only — no `session_id` (and no `x-session-id`
   header), because `session_id` doubles as a sticky provider-routing key and therefore influences
   provider selection / prompt-cache affinity.
2. **Inspector inclusion toggles: ephemeral** per-view UI state only. Nothing persisted, no config
   churn. Defaults: daemons included, estimates included.
3. **Live cost updates: option a** — non-persisted `USAGE_UPDATED` broadcast event carrying thread and
   session deltas; initial values come from the API. Add to `NON_PERSISTED_EVENT_TYPES` so it is
   neither stored in `thread_events` nor replayed.

# Naming / numbering

- Decision entry + feature branch: **0095** (`0094` is occupied by three distinct branches:
  `ci-benchmark-isolation-junit-reports`, `compact-stream-mode`, `user-bubble-alignment-fix`).
  The user is running parallel sessions and the number may need to be reassigned later; use 0095
  for now and rename the branch + decision file only if asked.
- Agent-node "total cost including archived" **must** be a SQL aggregate over `sessions` rows, since
  `hydrate_from_sql` only loads non-archived sessions.
