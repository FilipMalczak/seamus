# Viability Report – Token‑Usage & Cost Tracking for Seamus

**Goal** – Add per‑thread (and thus per‑session) tracking of LLM token usage (input / output) and, where the provider publishes a price, the corresponding monetary cost. Surface these metrics in the UI, most naturally in the **“Inference & Runtime”** tab of the Agent Inspector.

---

## 1. Where the data can be obtained today

| Component | Current behaviour | Where to hook | Relevant code |
|-----------|------------------|--------------|----------------|
| **LLM client** (`ChatOpenAI` subclass) | `ReasoningChatOpenAI` in `src/seamus/harness/runner.py` simply forwards the request and returns a `ChatResult`. | Extend `ReasoningChatOpenAI` (or wrap it) to read the **`usage`** field that the OpenAI‑compatible API returns (e.g. `{"prompt_tokens": N, "completion_tokens": M, "total_tokens": T}`), and for OpenRouter also the **`cost`** sub‑field if present. | `src/seamus/harness/runner.py:902‑912` |
| **Event stream** (`ag_ui` events) | Tokens are streamed as `TextMessageContentEvent` objects; no usage metadata is emitted. | After each turn, emit a custom `TokenUsageEvent` (e.g. `EventType.CUSTOM` with payload `{input, output, total, cost}`) so the UI can consume it via the existing SSE channel. | `src/seamus/harness/runner.py` – the place where `TextMessageEndEvent` is sent (around line 3810). |
| **Persistence layer** | `Session`, `Attempt` entities store status, checkpoints, etc. No usage metrics. | Add a JSONB column (or simple `INTEGER` + `NUMERIC` column) to the `session` and/or `attempt` tables to accumulate token usage and cost. This can be updated atomically after each successful inference turn. | `src/seamus/persistence/client.py` & `src/seamus/persistence/checkpointer.py`. |
| **Inspector API** (`GET /api/v-alpha/agents/{agent}/sessions/{session}/inspect`) | Returns an `AgentInspectReport` (`src/seamus/harness/inspector.py`). | Enrich the Pydantic model with `token_usage` and `cost` fields, pull the accumulated values from the DB (or from the in‑memory runner state). | `src/seamus/harness/inspector.py` – `InferenceInspectInfo`, `AttemptInspectInfo`, `AgentInspectReport` definitions. |
| **UI** (`AgentInspector.tsx`) | `inference` tab shows model name, provider format, base URL, credential status, attempts. | Add new cards for **Token usage** and **Cost**; consume the extra fields from the JSON report. | `src/ui/src/components/AgentInspector.tsx` – lines 910‑960 (the inference panel). |

---

## 2. Data‑flow design

```
┌───────────────────────┐
│  LLM request (ChatOpenAI)│
└───────┬───────┬───────┘
        │       │
        ▼       ▼
   response   usage dict
   (ChatResult)   {"prompt_tokens":…, "completion_tokens":…, "total_tokens":…, "cost":…?}
        │
        ▼
┌───────────────────────┐
│  ReasoningChatOpenAI   │  <-- wrap to expose .usage & .cost
│  (extract usage)       │
└───────┬───────┬───────┘
        │       │
        ▼       ▼
   Update runner state   Emit TokenUsageEvent (SSE)
        │
        ▼
   Persist to DB (session/attempt)
        │
        ▼
   Inspector query → JSON report → UI
```

* **Extraction** – In `ReasoningChatOpenAI._convert_chunk_to_generation_chunk` we already pull a `reasoning_content` field. Add a similar step that pulls `usage` from the chunk’s `response_metadata` (available on the underlying `ChatOpenAI` call).
* **Aggregation** – The `SessionAgentRunner` holds a per‑thread `self._usage` dict that is incremented after each turn. When an attempt finishes, flush the totals into the DB.
* **Cost calculation** –
  * **OpenAI/OpenRouter** – The response includes a `price_per_token` (or a total `cost`) when the request is billed. If absent, fall back to a static price table (e.g. a YAML file in `knowledge/` mapping model identifiers → USD per‑1k tokens).
  * **Ollama/Local** – No cost data → leave cost field `null`.

---

## 3. Minimal implementation steps

| Step | Description | Files to touch (high‑level) |
|------|-------------|------------------------------|
| 1️⃣| **Add pricing config** – a tiny YAML/JSON (e.g. `knowledge/model_pricing.yaml`) with entries `{model_id: {price_per_1k: 0.015, currency: "USD"}}`. | `knowledge/model_pricing.yaml` (new) |
| 2️⃣| **Extend the LLM wrapper** – subclass `ReasoningChatOpenAI` (or create `MonitoredChatOpenAI`) that after `ainvoke` reads `response.response_metadata.get('usage')` and stores it on the `ChatResult` (or returns a tuple). | `src/seamus/harness/runner.py` (add method `extract_usage` and call it) |
| 3️⃣| **Runner aggregation** – add a `self._token_usage: dict` field to `SessionAgentRunner`; after each LLM turn, `self._token_usage["input"] += usage.prompt_tokens`, `...["output"] += usage.completion_tokens`, `...["cost"] += computed_cost`. | `src/seamus/harness/runner.py` |
| 4️⃣| **Persist per‑attempt totals** – create new column `token_usage JSONB` (or three integer columns) and `cost NUMERIC` in the `attempt` table (migration). Update `GitCheckpointSaver` / `SessionAgentRunner` to write these values on attempt finalisation. | `src/seamus/persistence/migrations/*` (SQL) and `src/seamus/persistence/client.py` |
| 5️⃣| **Emit a custom SSE event** – after the `TextMessageEndEvent` for a turn, also send a `TokenUsageEvent` with the latest cumulative totals (so UI can update live). | `src/seamus/harness/runner.py` (around line 3820) |
| 6️⃣| **Inspector model** – extend `InferenceInspectInfo` with `token_usage: TokenUsageInspectInfo` (fields `input`, `output`, `total`). Also add `cost: CostInspectInfo`. Update `AgentInspectReport` to include these. | `src/seamus/harness/inspector.py` (add Pydantic models) |
| 7️⃣| **API payload** – modify the inspector endpoint (`/api/v-alpha/agents/.../inspect`) to fill the new fields from the DB or from the runner’s live state. | `src/seamus/server/routes/agents.py` (handler for inspector) |
| 8️⃣| **UI changes** – add two new cards in the `inference` tab: **Token usage** (show input / output / total) and **Cost** (value + currency, “unknown” if not available). Use the same styling as existing cards. | `src/ui/src/components/AgentInspector.tsx` – insert after line 930 (inside the `inference-card` block) |
| 9️⃣| **Telemetry (optional)** – add a `logfire` span around each LLM call with tags `prompt_tokens`, `completion_tokens`, `cost`. | `src/seamus/harness/runner.py` – wrap LLM call in `with logfire.span("llm_call"):` |
|🔟| **Documentation** – record the new decision in `decisions/0080-token‑cost‑tracking.md` (append‑only) and note the pricing file in `knowledge/vocabulary.md`. | new files per existing conventions |

All steps are *incremental* and can be staged behind feature flags (`SEAMUS_ENABLE_TOKEN_COST` env var) until the UI is ready.

---

## 4. Cost‑calculation details

| Provider | Availability of cost data | Fallback strategy |
|----------|---------------------------|-------------------|
| **OpenAI** | `response.usage.total_tokens` + `response['cost']` (when billing is enabled). | Use static price table (`model_pricing.yaml`). |
| **OpenRouter** | The response payload often includes `"cost"` (USD) alongside `usage`. | Same as OpenAI – use provider‑supplied cost if present; otherwise static price. |
| **Ollama / Local** | No monetary cost. | Show “N/A”. |
| **Anthropic / Gemini** (if added later) | May expose `usage` and `input_cost`/`output_cost`. | Extend wrapper to read those fields. |

The static price table can be populated from public pricing (e.g. OpenAI $0.015 / 1 k input tokens for `gpt‑4‑turbo`, $0.03 / 1 k output). The calculation is:

```
cost = (input_tokens * price_input_per_token) + (output_tokens * price_output_per_token)
```

If the provider already returns a total cost, simply add that to the cumulative session cost.

---

## 5. UI mock‑up (textual)

```
┌─────────────────────────────────────────────┐
│ Language Model                               │
│  Model Identifier: gpt‑4‑turbo              │
│  Provider Format: steerable                 │
│  Base URL: https://openrouter.ai/api/v1     │
│  Credential: ok (openrouter)                │
└─────────────────────────────────────────────┘

┌─────────────────────┐   ┌─────────────────────┐
│ Token usage         │   │ Cost (USD)          │
│  Input:   12 384   │   │  Total: $0.42       │
│  Output:   4 876   │   │  (estimated)        │
│  Total:   17 260   │   └─────────────────────┘
└─────────────────────┘
```

The **Token usage** card will be refreshed after each turn via the SSE `TokenUsageEvent`. The **Cost** card will display the accumulated cost; if the provider supplies a precise cost, it will be shown as *actual*; otherwise it will be marked “(estimated)”.

---

## 6. Risks / Open Questions

| Issue | Impact | Mitigation |
|-------|--------|------------|
| **Privacy** – Usage metadata is not sensitive, but we must avoid logging the *content* of prompts. | Minimal; `logfire` already scrubs secret values. | Ensure the new spans only record token counts / cost, no prompt text. |
| **Provider‑specific fields** – Not all APIs expose cost; some may rename usage keys. | May result in missing data. | Implement a small provider‑adapter layer (`src/seamus/harness/provider_adapter.py`) that normalises `usage` & `cost`. |
| **Database migration** – Adding columns to `attempt` may require a downtime migration. | Could block deployments. | Use a JSONB column (`usage_data`) that can be added without locking, then later split if needed. |
| **Concurrent updates** – Multiple threads of the same session could race on usage accumulation. | Over‑ or under‑counting. | Serialize updates per session (the runner already processes turns sequentially per thread). |
| **Currency handling** – Different providers may bill in different currencies. | UI confusion. | Store `currency` per entry; convert to USD via a simple lookup table (optional future work). |

---

## 7. Decision & Knowledge artifacts (for later commit)

* **Decision** – `./decisions/0080-token-cost-tracking.md` (append‑only) – *Summarise the design, optional feature flag, and reference the pricing file.*
* **Knowledge** – `./knowledge/model_pricing.md` (or YAML) – *Document source of pricing data, update cadence, and link to provider docs.*
* **Backlog** – Add a **TODO** entry in `knowledge/backlog.md` under **TODO**:
```
- [ ] Implement token‑usage & cost tracking (see decision 0080). 
```

---

## 8. Summary

* The LLM client already receives usage information; we only need a thin wrapper to expose it.
* Adding a custom SSE event and persisting the data allows the existing inspector infrastructure to surface the metrics without invasive UI changes.
* Cost can be derived from provider‑supplied values or from a static pricing table for models lacking such metadata.
* The impact on performance is negligible (a few integer additions).
* The feature can be gated behind an environment flag and introduced in a dedicated feature branch (e.g. `0080-token-cost-tracking`).

**Conclusion:** Adding token‑usage and cost tracking is low‑risk, aligns with the current architecture, and provides valuable visibility for both operators and end‑users. The outlined incremental steps can be implemented and reviewed independently, making it a solid candidate for the next development sprint.