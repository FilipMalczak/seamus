I have verified all the landmarks. Here is the implementation plan.

---

# LLM Usage & Cost Tracking — Implementation Plan

## Context & Goal

Seamus cannot currently observe what inference costs. `ReasoningChatOpenAI` (`src/seamus/harness/runner.py:350`) silently drops the `usage` dict that OpenAI-compatible providers return, `stream_usage` is unset (so streamed turns return **no** usage at all under a custom `base_url`), and there is no table, aggregate, API field, or UI surface for tokens or money anywhere in the repo.

The task: capture every LLM call (agent turns and one-shot daemons), attribute it to agent → session → attempt → thread → model, persist it append-only, and surface cost/tokens as per-thread, per-session, per-agent totals with by-model breakdowns, with daemon (naming / autocontinue) spend tracked separately but included in session totals by default.

Authoritative requirements were recorded during Discuss in `/workspace/notes/cost-tracking/findings.md` ("User decisions", "Resolved open questions"). `/workspace/token_cost_viability_report.md` is an early sketch; its file/line references and its `model_pricing.yaml` assumption are wrong and must not be followed.

## Key Decisions & Constraints

1. **OpenRouter is a first-class provider.** Add `InferenceFormat.OPENROUTER`. Runtime-only behavior (correlation fields, cost capture, catalog pricing) is gated on this format. Generic `openai` format sends **nothing** OpenRouter-specific and never claims provider cost.
2. **Legacy auto-migration at model validation.** A pydantic `model_validator(mode="before")` on `InferenceConfig` rewrites `format="openai"` + OpenRouter host into `format="openrouter"`. This is the single choke point: `HarnessStore.hydrate_from_sql` (`store.py:353,389,413`), `Attempt` hydration, API payloads and Gitea-bound template configs all validate through it. No data migration script; persisted rows self-heal on next write. Because normalization is deterministic, `AgentConfig.execution_fingerprint()` is unchanged for existing attempts (no spurious execution epoch).
3. **Cost provenance is explicit**: `cost_source ∈ {provider, estimated, unavailable}`. Provider cost wins; then catalog estimation (OpenRouter only); else `unavailable`.
4. **Raw usage is captured by us, not by langchain.** `langchain_openai._create_usage_metadata` discards OpenRouter's `cost`/`cost_details`, and streaming loses `llm_output` entirely. Both capture points (`_create_chat_result`, `_convert_chunk_to_generation_chunk`) are already overridden in `ReasoningChatOpenAI`, so emission happens there. No callback handler, no monkeypatching.
5. **Append-only rows, no compaction.** One row per LLM call, unbounded growth accepted for now (Deferred backlog entry).
6. **Aggregation is SQL.** `hydrate_from_sql` loads only non-archived sessions (`load_all_active_entities`), so agent "total including archived" must be a SQL aggregate over `sessions`/`llm_usage`.
7. **Identifiers sent upstream are UUIDs only** (`.hex`): `user` = agent UUID, `session_id` = session UUID, `metadata` = agent/session/attempt/thread/role, `trace` = attempt/thread. No slugs, no operator identity, no attribution headers (`HTTP-Referer`/`X-Title`) — deliberately out of scope.
8. **`session_id` is opt-out via config** (`inference.openrouter_session_tracking`, default `True`) because it doubles as a sticky provider-routing key. When disabled, `trace`/`metadata`/`user` are still sent.
9. **Inspector inclusion toggles are ephemeral UI state** (daemons included + estimates included by default). Nothing persisted.
10. **Live updates are broadcast-only**: new `USAGE_UPDATED` event, added to `NON_PERSISTED_EVENT_TYPES`, never written to `thread_events`, never replayed.
11. Numbering: decision entry and branch are **0095** (0094 is occupied by three branches; 0093 is the highest decision file).
12. The inspector's dummy tool-schema model (`inspector.py:480`) must never record usage — it has no sink, which is the default.

## Proposed Changes

### 1. Configuration — `src/seamus/config/models.py`

- Add `OPENROUTER = "openrouter"` to `InferenceFormat` and make it the **default** (`format: InferenceFormat = InferenceFormat.OPENROUTER`), since the default `base_url` is already OpenRouter.
- Add `openrouter_session_tracking: bool = True` to `InferenceConfig`.
- Add `@model_validator(mode="before")` `_normalize_legacy_openrouter(cls, data)`: if the input is a mapping whose `format` is `"openai"` (or an `openai` enum) and its `base_url` host is `openrouter.ai`, set `format="openrouter"`. Keep `_reject_secret_refs` untouched.
- `requires_api_key()` needs no change (OPENROUTER falls through and requires a credential unless port `11434`), but **add a test** pinning it.

### 2. Template default — `src/seamus/config/template.py:113`

`_load_from_environment` currently forces `format=InferenceFormat.OPENAI` with the OpenRouter base URL. Change to `InferenceFormat.OPENROUTER` explicitly (the validator would do it anyway; do not rely on implicit mutation for the default template).

### 3. Usage domain module — new `src/seamus/harness/usage.py`

Self-contained, no runner imports (so `daemons/engine.py` can use it without a cycle):

- `class UsageRecord(BaseModel)`: `role: Literal["agent","daemon"]`, `daemon_kind: Literal["naming","autocontinue"] | None`, `model`, `provider_format`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `reasoning_tokens`, `cost_usd: Decimal | None`, `cost_source: Literal["provider","estimated","unavailable"]`, `usage_source: Literal["stream","response"]`, `provider_generation_id: str | None`, `agent_id/session_id/attempt_id/thread_id: UUID | None`, `created_at: datetime`.
- `def normalize_raw_usage(raw: Mapping[str, Any], *, provider_format: InferenceFormat, model: str, usage_source: str, generation_id: str | None) -> RawUsage` — reads `prompt_tokens`/`completion_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens_details.reasoning_tokens`, and OpenRouter's `cost` + `cost_details` (`upstream_inference_cost` when present). Tolerates `completion_tokens_details` being absent (plain OpenAI).
- `class UsageBuffer`: `add(record)`, `drain() -> list[UsageRecord]`, `totals() -> UsageTotals` (Decimal accumulators) — asyncio-single-loop, no lock needed.
- `class PricingCatalog`: `async def ensure_loaded(self) -> None` and `def estimate(self, model: str, input_tokens, output_tokens, cached_input_tokens) -> Decimal | None`.
  - `GET {base_url}/models` via `httpx.AsyncClient` (already a direct import elsewhere; no new dependency).
  - Skips sentinel prices `-1` and treats `0` as a valid free price; uses `pricing.prompt`/`completion`/`input_cache_read` (USD per token, strings) and `Decimal` math; strips `:free`/`:batch` variants and leading `~` aliases when matching.
  - TTL (default 86400 s, env `SEAMUS_OPENROUTER_PRICING_TTL_S`), memoized in-process and persisted to `system_state["openrouter_pricing_catalog"]` (`{"fetched_at": iso, "models": {...}}`) via `SqlPersistenceRepository.get_system_value`/`set_system_value` so a restart does not refetch. All failures are logged and degrade to "no estimate"; they never raise into a turn.
  - Module-level `get_pricing_catalog()` singleton + `reset_pricing_catalog()` test hook.

### 4. Usage capture in the model — `src/seamus/harness/runner.py`

- `ReasoningChatOpenAI`:
  - New fields `stream_usage: bool | None = True` (must be explicit — it defaults to `None` for custom base URLs) and `default_headers: Mapping[str,str] | None` (unused for now, but keep pydantic from rejecting the kwarg we may pass).
  - New `PrivateAttr`s: `_usage_sink: Callable[[RawUsage], None] | None = None` and `_openrouter_request_context: OpenRouterRequestContext | None = None`.
  - Extend `_convert_chunk_to_generation_chunk` to also read `usage` from the same `chunk`/`chunk["chunk"]` mapping it already inspects for deltas; if present and non-empty, call the sink with `usage_source="stream"` and `generation_id=chunk.get("id")`.
  - Extend `_create_chat_result` to read `response_dict["usage"]` (it already computes `response_dict`) and emit with `usage_source="response"` and `generation_id=response_dict.get("id")`.
  - New `_get_request_payload` override: when `_openrouter_request_context` is set, merge `user`, `metadata` and `trace` into the payload, plus `session_id` only when `session_tracking` is on. Must be a no-op for `openai`/`ollama` formats.
- `_build_deep_agent` (~line 946): after construction, attach `llm._usage_sink = self._on_raw_usage`, `llm._openrouter_request_context = self._openrouter_request_context()` (built from `session.config.inference` + agent/session/attempt/thread ids), and pass `stream_usage=True` and a `default_headers` passthrough.
- `_apply_resolved_config_to_llm` (~1330): rebuild the request context after reconfiguration so hot-rewritten base URL/model keep correct decoration; re-attach the sink to the mutated instance.
- `SessionAgentRunner` state: `self._usage_buffer = UsageBuffer()`, `self._usage_totals = UsageTotals()`; a `_current_usage_context` (agent/session/attempt/thread) refreshed at the top of `_run_loop` and whenever the thread changes mid-run.
- `_on_raw_usage(raw)` (sync, called from model hooks): normalize → estimate via pricing catalog only for OPENROUTER and only when provider cost is absent → stamp context → `self._usage_buffer.add(record)` → update totals → `self.broadcaster.broadcast_sync({"type": "USAGE_UPDATED", ...})` with thread and session cumulative strings.
- `_flush_unpersisted_events_to_sql` (~3195): **before** the `if first_seq >= end_seq: return` early exit, drain the buffer and write rows in the same transaction via a new `repo.append_llm_usage_batch`. `_flush_run_final_state` (~3716) already calls this first, so turn-end durability is covered for free. Drain failures are logged, never raised.

### 5. Daemons — `src/seamus/harness/daemons/engine.py`

- `invoke_daemon(..., usage_sink: Callable[[RawUsage], None] | None = None, daemon_kind: str | None = None, ...)`: attach the sink and `stream_usage=True` to the freshly built `ReasoningChatOpenAI` (line ~158). Steerable path passes `usage_sink=None` (scripted calls cost nothing).
- `naming.py:75,180` and `autocontinue.py:378` pass `usage_sink=runner._on_raw_usage` and `daemon_kind="naming"|"autocontinue"`, then `await runner.flush_usage()` immediately after the call so daemon cost is durable and attributable before the naming persistence block runs.

### 6. Persistence schema — `src/seamus/persistence/db/tables.py`

New `llm_usage_table` (`llm_usage`):

| column | type |
|---|---|
| `id` | `BigIntPK` autoincrement |
| `agent_id` | `Uuid` FK `agents.id` `ON DELETE CASCADE`, index |
| `session_id` | `Uuid` FK `sessions.id` `ON DELETE CASCADE`, index |
| `attempt_id` | `Uuid` FK `attempts.id` `ON DELETE SET NULL`, nullable |
| `thread_id` | `Uuid` FK `threads.id` `ON DELETE SET NULL`, nullable |
| `role`, `daemon_kind`, `model`, `provider_format` | `Text` (`daemon_kind` nullable) |
| `input_tokens`, `output_tokens`, `cached_input_tokens`, `reasoning_tokens` | `Integer` NOT NULL default 0 |
| `cost_usd` | `Numeric(18, 8)` nullable (add `Numeric` import) |
| `cost_source`, `usage_source`, `provider_generation_id` | `Text` (`generation_id` nullable) |
| `created_at` | `DateTime(timezone=True)` |

Indexes: `ix_llm_usage_session_role (session_id, role)`, `ix_llm_usage_agent_created (agent_id, created_at)`. No `_apply_additive_migrations` entry is needed: `init_schema` runs `metadata.create_all` on every startup, so a brand-new table materializes on existing SQLite and PostgreSQL databases alike.

### 7. Repository — `src/seamus/persistence/db/repository.py`

- `async def append_llm_usage_batch(self, conn, *, rows: Sequence[LlmUsageRow]) -> None` — chunked multi-row `insert` inside the caller's transaction (mirrors `append_thread_events_batch`).
- `async def get_usage_report(self, agent_id, session_id, thread_id) -> UsageReportData` — one query per scope with `GROUP BY`:
  - `thread`, `attempt`, `session`, `agent` totals, each split by `role` and `cost_source`;
  - `by_model` rows `(model, role, input, output, cached, reasoning, cost, call_count)`;
  - session totals computed twice: including and excluding `role='daemon'` (so the UI toggle is free).
  - Numeric sums come back as `float` on SQLite → convert with `Decimal(str(v))` and quantize to 8 dp.
- `async def get_agent_cost_totals(self) -> dict[UUID, tuple[Decimal, Decimal]]` — per agent `(active_sessions_cost, all_sessions_cost)`; "active" is `sessions.archived = false`. Used by `/tree`.
- `async def get_session_costs(self, session_ids: Sequence[UUID]) -> dict[UUID, Decimal]` — for the tree's per-session cost.
- `purge_session_sql` / `purge_agent_sql` need **no edits**: FK cascades remove usage rows. Hard-deleted sessions are simply not accounted, per requirement.

### 8. Inspector — `src/seamus/harness/inspector.py` + route

- New models: `UsageBreakdownInfo` (`model`, `role`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `reasoning_tokens`, `cost_usd: float | None`, `cost_source`, `call_count`) and `UsageInspectInfo` (`thread`, `attempt`, `session`, `session_excluding_daemons`, `agent`, `agent_including_archived`, `daemons` subtotal, `by_model: list[UsageBreakdownInfo]`, `currency="USD"`). Each total carries tokens + `cost_usd` + `cost_source_mix`.
- `AgentInspectReport` gains `usage: UsageInspectInfo | None = None`.
- `build_agent_inspect_report(...)` stays synchronous but accepts `usage: UsageInspectInfo | None = None` and passes it through. The route fills the gap.
- `src/seamus/server/routes/sessions.py:634`: after resolving agent/session/thread, `await SqlPersistenceRepository().get_usage_report(...)` → build `UsageInspectInfo` → pass into `build_agent_inspect_report`. Wrap in try/except so a usage failure degrades the report to `usage=None` instead of 500-ing the whole inspector.

### 9. Server schemas & routes

- `src/seamus/server/schemas.py`: `TreeSessionResponse.cost_usd: float | None`, `AgentTreeResponse.cost_usd: float | None` and `total_cost_usd: float | None`.
- `src/seamus/server/routes/agents.py:57 get_agents_tree`: two extra aggregate calls (`get_agent_cost_totals`, `get_session_costs`) and inject the values. Keep the endpoint O(3 queries + 2 aggregates).
- `src/seamus/persistence/events.py`: add `"USAGE_UPDATED"` to `NON_PERSISTED_EVENT_TYPES` (so it is neither stored nor replayed, and `compact_event_list` drops it if a legacy row appears).

### 10. UI

- `ui/src/api/types.ts`: `format: "openai" | "openrouter" | "ollama" | "steerable"`; `openrouter_session_tracking?: boolean`; `UsageInspectInfo`/`UsageBreakdownInfo` mirroring the backend; `cost_usd`/`total_cost_usd` on `AgentSummary` and `SessionDetail`; `AgentInspectReport.usage?`.
- `ui/src/components/config/InferenceProviderFields.tsx`: add `<option value="openrouter">openrouter (OpenRouter)</option>`; when `format === "openrouter"` render an optional `Session Tracking` checkbox driven by a new `sessionTracking` / `onChangeSessionTracking` prop pair (ignored by callers that don't pass them, so daemon forms are unaffected).
- `ui/src/components/config/ModelInferenceSection.tsx`: wire that toggle to `d.inference.openrouter_session_tracking`.
- `ui/src/components/AgentInspector.tsx` (inference tab, after the "Language Model" card): a `Usage & Cost` card showing thread / session / session-excluding-daemons / agent / agent-including-archived totals, a by-model table, a daemon subtotal row, and two ephemeral toggles (`Include daemons`, `Include estimates`) held in local `useState` that re-derive the displayed numbers from the already-fetched payload.
- `ui/src/components/ChatArea.tsx`: new props `threadCostUsd?: number | null`, `sessionCostUsd?: number | null`, `onUsageUpdate?: (event: any) => void`; render a compact `$x.xxxx` chip in `.chat-top-actions` immediately before `.mode-selector-group` (line ~783). `App.tsx` supplies the values from `activeSession.cost_usd` and the selected thread's cost, and passes `onUsageUpdate` through to `useThreadStream`.
- `ui/src/components/Sidebar.tsx` (~line 340 agent node): `<agent-label> <cost> (<total cost>)` using `agent.cost_usd`/`agent.total_cost_usd`, with a tooltip explaining unarchived-vs-all.
- `ui/src/hooks/useThreadStream.ts`: `case "USAGE_UPDATED"` in the event switch (~line 680, next to `THREAD_NAMED`) forwarding to a new `onUsageUpdate` callback in the `visibility` options object; unknown-event tolerance already exists, so this is additive.
- New `ui/src/utils/formatCost.ts`: `formatCost(value: number | null | undefined): string` → `—` for null/undefined, `< $0.0001` for tiny non-zero, `$0.0123` otherwise (4 significant decimals). Pure function, node-testable.

### 11. Documentation

- New `decisions/0095-llm-usage-and-cost-tracking.md` (Context / Decision / Consequences, matching 0093's shape) recording: OpenRouter as a first-class provider with legacy normalization, provider-cost-first provenance, append-only rows, daemon attribution, broadcast-only live updates, ephemeral inspector toggles.
- `knowledge/persistence.md`: add the `llm_usage` table row to the schema list.
- `knowledge/requirements.md`: `REQ-064` (usage & cost accounting, provenance, daemon separation, surfaces).
- `knowledge/invariants.md`: `INV-079` — OpenRouter-only decoration/cost capture never applies to `openai`/`ollama` requests; usage rows are append-only and never mutated; `USAGE_UPDATED` is never persisted.
- `knowledge/architecture.md`, `knowledge/abstractions.md` (`harness/usage.py` contracts, `ReasoningChatOpenAI` capture points, `PricingCatalog` extension point), `knowledge/vocabulary.md` (`cost_source`, `usage_source`, "daemon spend", "active vs total agent cost").
- `knowledge/backlog.md`: narrow the existing TODO "OpenRouter Session Telemetry, Generation ID Tracking, and Per-Turn Cost Accounting" to the still-outstanding generation-ID polling / `GET /generation` reconciliation; add **Deferred** entries for non-OpenRouter cost estimators and for `llm_usage` compaction/pruning; add a **TODO** entry for finer agent/daemon inclusion controls.
- `FEATURES.md`: new numbered section for usage & cost tracking + note the `openrouter` format in the inference schema block.

## Verification Plan

Automated:

```
cd /projects/seamus
uv run ruff format && uv run ruff check && uv run mypy
uv run pytest tests/test_usage.py tests/test_config.py tests/test_daemons.py \
              tests/test_inspector.py tests/test_server.py tests/test_sql_persistence.py -q
uv run pytest --junitxml=/tmp/backend.xml            # full backend suite
uv run pytest tests/e2e --e2e -q                     # e2e (in-memory)
cd ui && npm test
```
or equivalently `./test.sh --static --backend --e2e --ui --in-memory`.

New/changed tests:

1. `tests/test_usage.py` (new):
   - `normalize_raw_usage` for stream and response payloads, with and without `prompt_tokens_details`, with `cost_details`.
   - provider-cost-wins vs estimate vs unavailable precedence; `:free` → `estimated` with `0`; `-1` sentinel → `unavailable`.
   - `PricingCatalog` with an injected fake HTTP client: TTL expiry, `system_state` persistence round-trip, fetch failure → `None` (no raise).
   - `ReasoningChatOpenAI._get_request_payload` contains `user`/`metadata`/`trace`/`session_id` only for `openrouter`; contains none of them for `openai`; omits `session_id` when `openrouter_session_tracking=False`.
   - `ReasoningChatOpenAI` emits exactly one record from a usage-bearing final stream chunk and one from `_create_chat_result`, and emits nothing when no usage is present (protects the `inspector.py:480` dummy model).
2. `tests/test_config.py`: update `test_inference_config_defaults` and the `_load_from_environment` assertion to `InferenceFormat.OPENROUTER`; add legacy-normalization cases (`format="openai"` + OpenRouter URL → OpenRouter; `format="openai"` + `api.openai.com` untouched); assert `requires_api_key()` for OPENROUTER; assert the fingerprint of a legacy config equals the fingerprint of its normalized form.
3. `tests/test_sql_persistence.py` (or new `tests/test_usage_persistence.py`): batch append + all aggregate scopes; archived-session exclusion from `active`/`all` agent totals; cascade on `purge_session_sql` and `purge_agent_sql`; SQLite `Numeric` → `Decimal` conversion.
4. `tests/test_inspector.py`: report includes `usage` with both session totals (daemons included/excluded) and by-model rows; usage DB failure degrades to `usage=None` without failing the endpoint.
5. `tests/test_server.py`: `/tree` returns `cost_usd`/`total_cost_usd`; inspect endpoint exposes `usage`.
6. `tests/e2e/test_usage_tracking.py`: steerable session runs to completion, `USAGE_UPDATED` is broadcast to the SSE stream but never appears in replayed/persisted `thread_events`, and the inspector reports a zero/empty usage section gracefully.
7. `ui/tests/usage.test.mjs` (new): `formatCost` behavior; inspector usage card renders totals/by-model rows and re-derives on toggle; sidebar agent node renders `slug $x ( $y )`; chat top bar renders the cost chip left of the mode selector; `useThreadStream` forwards `USAGE_UPDATED`.

Manual sanity (Execute, optional): one real OpenRouter turn to confirm `cost_source="provider"` and that `session_id` appears in the upstream payload only with tracking enabled.

Branch: `0095-llm-usage-cost-tracking`, created from `master`, no commits until you approve them.

---

Two things worth your explicit confirmation before I start:

1. **Default `InferenceFormat` changes from `OPENAI` to `OPENROUTER`** (with automatic normalization of legacy configs). This flips two existing assertions in `tests/test_config.py` that encode the old default. I consider that a necessary consequence rather than a test weakening, but say the word if you'd rather keep `OPENAI` as the declared default and rely solely on the normalizer.
2. **Naming daemon attribution**: daemons are attributed to the session (and to the thread where known), but a naming call may fire for a thread that is about to be replaced. I will stamp the thread that is active at emission time; records with no resolvable thread get `thread_id = NULL` and still roll up to session.