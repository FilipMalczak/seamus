# Session Health & Recovery — Steerable Showcase Queues

Ready-to-import `steerable` provider response queues demonstrating Session Health triggers and recovery ladder actions deterministically without incurring LLM API costs.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open the **Inspector → Steerable** sub-tab (or click the **Health** pill in the chat bar to switch between **Observe only** [default] and **Active**).
3. Click **Import Queue (JSON)** on the `session:...:agent` card and pick any `.json` file from this directory.
4. Send any prompt in chat (for example, `"Run demo"`) and observe the inline **Trigger → Fix** health cards in the chat stream and the **Inspector → Health** tab.
   - Toggle visibility of inline health cards anytime using the **`[HeartPulse]`** button next to `[...] | [R] | [T]`.
   - Switch between **Observe only**, **Active**, and **Off** using the top-bar **Health** pill or **Config → Session Health & Recovery**.

## Included Scenarios

| File | Detector(s) Triggered | Observe Mode | Active Mode |
| :--- | :--- | :--- | :--- |
| `01-identical-tool-call-loop.json` | **F2** `identical_tool_call` | Logs trigger (`Observed`) | Injects **R2** `EvidenceNote` supervisory directive (`ls` loop) into the conversation, then resolves (`Succeeded`) once the call switches to `glob` |
| `02-same-mistake-and-identical-output.json` | **F3** `same_mistake_signature` + **F2** `identical_output` | Logs repeated failing command trigger | Injects **R2** `EvidenceNote` supervisory directive with normalized error excerpt |
| `03-escalation-ladder-to-reseed-and-pause.json` | **F2** `identical_tool_call` / `tool_error_cluster` | Logs repeated triggers (`Observed`) | Walks full ladder: **R2** `EvidenceNote` → **R6** `ToolkitSwap` (temp-bans `read_file`) → **R4-B + R5** `CleanPointRetry` + Reseed (`k=1`, Attempt #2 with carryover directive) → **R7** `PauseConsult` (after budget cap) |
| `04-empty-turn-autocontinue.json` | **F4** `continue_needed` | Shows `inferenceStopped` + `Observed` health card | Dispatches supervisory **Auto-Continue** directive (`1/2`) after the `ls` step and finishes with the scripted reply |
| `05-transient-rate-limit-backoff.json` | **F1** `transient_provider_error` (429) | Emits `Observed` then lets `RUN_ERROR` escalate | Runs **R0** `BackoffHold` (exponential + jitter) and recovers in-turn without burning an Attempt |
| `06-workspace-stagnation.json` | **F3** `workspace_stagnation` | Logs 8 no-diff `execute` turns (`Observed`) | Injects **R2** `EvidenceNote` supervisory directive pointing out unchanged workspace (`chat` or `plan/execute` mode; suppressed in `plan/discuss` & `plan/make`) |
| `07-ambiguous-crash-llm-judge.json` | **F1** `ambiguous_execution_error` | Emits `Observed` only | Invokes Tier-N **LLM Health Judge** fallback |
| `08-supervisory-health-directives.json` | **F2** `identical_tool_call` → **R6** `ToolkitSwap` → **F4** `continue_needed` | Emits `Observed` health cards only (zero supervisory directives injected; no supervisory prompt section in `chat` mode) | Showcases the full `<SUPERVISORY MESSAGE INDICATOR>` pipeline in one run: **R2** `Repeated Tool Call` directive → **R6** `Temporary Tool Restriction: ls` directive → recovery via `glob` (ban lifted) → **F4** supervisory `Continue` directive, all rendered as distinct **Supervisor** cards in chat and delivered with `<SUPERVISORY MESSAGE INDICATOR>` in model messages |

## Limitations of Static FIFO Steerable Queues

The existing `steerable` provider pops scripted turns sequentially without branching on system-prompt content or sampling `seed`. As a result, a few health behaviors cannot be demonstrated dynamically by a single static queue alone:
- **Stochastic seed diversity (`R5` `seed` decorrelation)**: `ReasoningChatOpenAI` sends the derived `seed` to OpenRouter/OpenAI endpoints, whereas `steerable` is intentionally deterministic and ignores `seed` (verified at the request-payload layer in unit tests).
- **Conditional self-correction after `EvidenceNote`**: a live LLM reads the injected `<SUPERVISORY MESSAGE INDICATOR>` directive and changes course; in static queues `01`, `02`, and `08` the varied recovery turn is pre-scripted in the queue, while `03` intentionally refuses to vary so you can watch the escalation ladder reach `ToolkitSwap`, `CleanPointRetry + Reseed`, and `PauseConsult`.
- **Provider `seed` unsupported 400 fallback**: requires an HTTP 400 response specifically rejecting `seed` (covered by unit tests).
