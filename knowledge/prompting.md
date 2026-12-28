# Prompting Philosophy, Tool Shapes, and Remediation Log

This document records Seamus's prompting principles, tool-shape ergonomics, and lessons learned from observed agent sessions. See also [architecture.md](./architecture.md), [conventions.md](./conventions.md), and [modes_and_personas_breakdown.md](./modes_and_personas_breakdown.md).

## Core Philosophy

1. **Project-agnostic harness prompts.** Seamus is a general-purpose agent harness that mounts arbitrary repositories. Harness prompts (`src/seamus/harness/prompt.py`, `plan_supervision.py`, `budget.py`, `chat_supervision.py`) must never hardcode conventions specific to any single mounted repository (e.g., Seamus's own `NNNN` decision/branch numbering or `uv` layout). Repository-specific rules belong in the mounted repo's `AGENTS.md` or `.seamus/rules/**`.
2. **Surface concrete context over vague warnings.** When the harness injects state (such as budget usage), give the model enough context to reason proportionally—for example, showing both current usage and all configured thresholds (`80% used (configured thresholds: 50%, 80%, 95%)`) rather than a generic warning that can trigger premature stops.
3. **Clear stop-vs-continue boundaries.** Smaller/faster models yield prematurely when confronted with expected intermediate states (such as `ImportError`s in un-migrated tests mid-refactor) or authoritative-sounding supervisory overrides. Prompts should explicitly distinguish normal intermediate failures from genuine blockers.
4. **Fix tool shapes instead of fighting model instincts.** When prompts tell models to batch independent calls, tools must not punish natural batching (e.g., multiple edits to the same file). Prefer ergonomic tool schemas (such as multi-hunk `edit_file`) and explicit schema constraints (e.g., literal-only `grep`) over repeated prompt admonitions.
5. **Resolve cross-layer seams before `execute`.** `PlanPhase.MAKE` must verify concrete entry-point/adapter symbols and external payload contracts so `PlanPhase.EXECUTE` does not turn into a second exploration phase at full context cost.

## Known Past Issues & Remediations

### 1. Supervisor-vs-Repo-Rule Conflict, Parallel `edit_file` Collisions, and Premature Stop
- **Observed in:** `haiku` (`anthropic/claude-haiku-5.5`) session `inference-provider-abstraction-refactor`, `execute` thread.
- **Symptoms:**
  - The plan referenced an outdated branch number that had become occupied in the repository; the agent correctly verified git state and chose the next free number, but `PlanExecuteSupervisor` (`openai/gpt-oss-120b`) repeatedly flagged it as `drifting` and ordered the agent back to the occupied number.
  - The agent batched multiple `edit_file` calls to the same file in one turn and hit `deepagents`'s `"Error: parallel file mutations to the same path are not allowed."` guard, wasting turns and leaving trailing tool-error events.
  - Passing `|` regex alternation to literal-only `grep` failed; `uv run python -c ...` build output obscured inline probe results; hitting an expected `ImportError` in un-migrated tests caused the agent to stop after 1/6 todos.
  - `cached_input_tokens` was `0` across all 18 calls (~790k uncached input tokens).
- **Remediations:**
  - Updated `PLAN_EXECUTE_SUPERVISOR_INSTRUCTIONS` in `src/seamus/harness/plan_supervision.py` to respect verified repository/rule adaptations proven by tool output rather than overriding them with stale plan text.
  - Added `MultiHunkEditMiddleware` (`src/seamus/harness/edit_file_middleware.py`) so `edit_file` accepts multi-hunk `edits` on a single file in one call and `grep` explicitly advertises literal-only matching.
  - Updated `PlanPhase.EXECUTE` in `src/seamus/harness/prompt.py` to treat expected mid-refactor compile/import/type failures in un-migrated files as normal intermediate states and to use quiet/no-sync flags for inline probes.
  - Added OpenRouter Anthropic ephemeral `cache_control` injection in `ReasoningChatOpenAI._get_request_payload` (`src/seamus/providers/chat_model.py`).

### 2. `execute` Exploration Stall, Budget-Advisory Abort, and Uncached Cost Burn
- **Observed in:** `haiku` (`anthropic/claude-haiku-5.5`) session `multimodal-file-attachment-ui`, `execute` thread (54 calls, 4.36M uncached input tokens, `$1.16`, zero production file edits).
- **Symptoms:**
  - Unresolved cross-layer adapter paths and external API payload shapes leaked from `make` into `execute`, causing 30+ turns of exploration/web-fetching with zero file mutations.
  - `PlanExecuteSupervisor` rubber-stamped `"on_track"` despite zero file edits across dozens of turns.
  - Without prompt caching, exploration burned 71%–83% of the session cost budget; the budget advisory's blanket `"report partial progress rather than starting new scope"` wording caused the agent to refuse to write any code even after explicit user instruction to proceed.
  - The agent guessed `.venv/lib/python3.13` instead of checking the active Python version.
- **Remediations:**
  - Updated `PlanPhase.MAKE` (`src/seamus/harness/prompt.py`) to require verified entry-point/adapter symbols and external payload contracts for cross-layer plans before finalizing, and added a runtime hint to check `toolchain_catalog` / `python --version` before referencing versioned site-packages paths.
  - Updated `PLAN_EXECUTE_SUPERVISOR_INSTRUCTIONS` (`src/seamus/harness/plan_supervision.py`) to detect `execute` exploration stalls (multiple turns with zero production file mutations and no external blocker).
  - Updated `BudgetTracker._describe_rule` and `_compose_advisory` (`src/seamus/harness/budget.py`) to include all configured thresholds (e.g. `80% used (configured thresholds: 50%, 80%, 95%)`) and frame runway proportionally rather than advising an immediate abort on early thresholds.
