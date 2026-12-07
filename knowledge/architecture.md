# Architecture

High-level architecture, components, responsibilities, dependencies, and boundaries.

## System Overview

Seamus is a deep agent harness engineered for full developer ownership, inspection, and customization. It provides the execution harness, tool mediation, memory/context structures, and agent lifecycle management over DeepAgent.

```
+---------------------------------------------------------------------------------+
|                                     Seamus                                      |
|                                                                                 |
|  +---------------------------------------------------------------------------+  |
|  |                             React Web UI                                  |  |
|  |         [Sidebar Navigation Tree]  <--->  [Real-Time Chat & Tool Cards]   |  |
|  |         [In-Browser JSON Config Editor Modal]                             |  |
|  +---------------------------------------------------------------------------+  |
|                                       | (HTTP REST & SSE Stream)                |
|                                       v                                         |
|  +---------------------------------------------------------------------------+  |
|  |                             FastAPI Server                                |  |
|  |                       (Prefix: /api/v-alpha/)                             |  |
|  |   +---------------------+   +---------------------+   +---------------+   |  |
|  |   |   Config Template   |   |   Agents & Sessions |   | Threads & SSE |   |  |
|  |   +---------------------+   +---------------------+   +---------------+   |  |
|  +---------------------------------------------------------------------------+  |
|                                       |                                         |
|                                       v                                         |
|  +---------------------------------------------------------------------------+  |
|  |                             Domain & Store                                |  |
|  |  Agent (UUID/Slug) -> Session (UUID/Slug) -> Attempt -> Thread (UUID/Slug)|  |
|  |  Baseline Config      Intent/Repo/PR       Epoch Cfg    Single Open Thread|  |
|  +---------------------------------------------------------------------------+  |
|                                       |                                         |
|                                       v                                         |
|  +---------------------------------------------------------------------------+  |
|  |                          Harness & Execution                              |  |
|  |    SessionAgentRunner  --->  DeepAgent (GitCheckpointSaver)               |  |
|  |    SeamusOpenSandboxBackend  --->  OpenSandbox Server (Containerized)     |  |
|  |    AG-UI Event Broadcaster (Pub-Sub & History Replay)                     |  |
|  +---------------------------------------------------------------------------+  |
+---------------------------------------------------------------------------------+
```

## Component Boundaries

1. **Web User Interface (`ui`)**:
   - Location: `ui/`
   - Responsibility: React 19 single-page application built with Vite and TypeScript. Arranged with a draggable split resizer defaulting to a 1:2 proportion (`33.33%` sidebar / `66.67%` main panel) between the navigation sidebar tree (showing session `N att` badges, blue paused status badges, and external system integration footer) and the main panel, with boundary clamping, double-click 1:2 reset, and local storage preference persistence. Synchronizes the active agent, session, thread, and main panel tab with URL query parameters (`?agent=...&session=...&thread=...&tab=...`) supporting deep-linking and browser history navigation. Houses top-level workspace tabs (`[Chat] | [Inspector] | [Changes] | [Terminal]` plus dynamic tabbed artifacts such as `[Plan]` and `[Form]`), multiline wrapping breadcrumb top bar with mode switcher (`Chat` | `Plan`), blue **Pause** toggle button directly left of **Kill Session** (with `Pausing...`/`Paused` status pills, paused tool-call badges with `Pause` icon once drained, composer send enabled once drained to cancel pending tools and resume, and paused notice banner), and thread mode badge, compact header **Attempts** strip for switching between live head and read-only historical attempts (`?attempt_id=...`), sidebar thread items with left-aligned badges (`<icon><label><ID or name>`), conversational message pane with inline `ATTEMPT_TRANSITION` failure-to-retry markers (`[View #N]`), inline persisted `RUN_ERROR` diagnostic cards and `inferenceStopped` empty-turn separators, per-bubble **Retry from here** / **Branch before/after** actions, client-side Markdown rendering (GFM, code blocks with copy-to-clipboard, safe external links, and table overflow protection), expandable verbose error diagnostics panel, inline interactive A2UI subset artifact rendering (`A2UIArtifactRenderer`) for questionnaires with blocking conversation cadence and dedicated tabs for non-blocking artifacts (forms and plans with interactive Proceed and inline comment review actions), DeepAgent Inspector (displaying composite/scaffold system prompts, tool schemas, inference runtime parameters, active todos checklist, attempt summaries with failure reasons, and a steerable-model queue editor for scripted sessions), Changes diff tab separating workspace deliverables from formatted artifact diffs with diff/rendered toggles and locked closed states, automatic live diff and tree state polling during active runs, SSE streaming client, and a dual-mode (`Form` | `Raw JSON`) configuration editor (`ConfigModal` + `ui/src/components/config/`) organized into collapsible cards with a quick-navigation overview and read-only Inspector-linked cards. Employs a two-tier virtualized chat pipeline: loads the latest `api_batch_size` (default 50) messages on session/thread open; dynamically fetches older batches on upward scroll; supports right-aligned top-bar toggles `[...] | [R] | [T]` for reasoning and tool-call visibility (`include_reasoning`, `include_tool_calls`, `around_id` upfetching) — the ellipsis toggle (`ChatStreamToggles`, decisions 0094/0095) enables compact stream mode: both hidden-content categories are omitted from `/messages` fetches, remembered R/T state renders grayed but clickable (clicking one flips it and turns compact off), and one full-width compact stream separator (`CompactStreamSeparator`) with a colored pixel trace capped at 25 slots (3 gray omitted middle squares when truncated) and counts renders between any two consecutive visible text bubbles (user or assistant), summarizing exactly the hidden content in that gap (backend `hiddenBefore` gap maps for fetched-pruned regions, `computeCompactGaps` for live in-memory messages, `trailingHidden` for the open tail), never participating in bubble anchoring or sequence indexing; renders at most `ui_batch_size` (default 200) bubbles before and after the active viewport anchor (~400 bubbles in the DOM max); retains at most `memory_batch_size` (default 300) bubbles before and after the anchor in browser memory (~600 bubbles max) as JSON objects; and jumps directly to the latest batch on "Scroll to bottom" without fetching intermediate messages.
2. **Configuration (`seamus.config`)**:
   - Location: `src/seamus/config/`
   - Responsibility: `InferenceConfig` (supporting `openrouter` [default], `openai`, `ollama`, and `steerable` formats with legacy `openai` + `openrouter.ai` auto-migration, optional `openrouter_session_tracking`, and optional API keys for Ollama and steerable), `SteerableConfig` (empty-queue strategy, default response, wait timeout), `AgentConfig` (including `persona`, `sandbox_image`, `artifacts_implementation: ArtifactsImplementation` toggling `none` vs `seamus`, `skills_implementation`, `todo_implementation`, `web_search`, `disabled_tools`, `repositories`, `rules_patterns`, `daemons`, and `execution_fingerprint()` distinguishing execution-relevant config changes from cosmetic/daemon edits for D3-A auto-reconfigure), `SystemSettings` (`skill_directories`, `terminal_session_timeout_seconds`, `enable_delete`, `show_tree_costs`, `api_batch_size`, `ui_batch_size`, `memory_batch_size`, `recursion_limit`), and persistent stores (`ConfigTemplateStore`, `SystemSettingsStore`) backed by Gitea repository `system` with first-run defaults.
3. **Domain Entities (`seamus.domain`)**:
   - Location: `src/seamus/domain/`
   - Responsibility: Models for `Agent` (configured with `Persona`), `Session` (user intent, Gitea repo, Sync PR, `attempts`, `head_attempt_id`, delegating `config`/`active_plan_id`/`threads`), `Attempt` (execution epoch owning `index`, `config`, `active_plan_id`, `status: AttemptStatus`, `trigger: AttemptTrigger`, `AttemptProvenance`, `threads`, and deterministic legacy Attempt ID via `deterministic_legacy_attempt_id`), `Thread` (belonging to an `Attempt` via `attempt_id`, executing in specific operational `Mode` and `PlanPhase`), and `AgentStatus`. Dual-resolution logic (`resolve_agent`, `resolve_session`, `resolve_attempt`, `resolve_thread`) mapping UUIDs and slugs to entities. Enforces lifecycle boundaries where mode switches trigger thread closures and spawn new threads inside the head `Attempt`, with empty-thread reuse to prevent orphaned threads. Declarative mode descriptors in `seamus.domain.modes` (`CHAT_MODE`, `PLAN_MODE` with `discuss`, `make`, `execute` phases) and dynamic tool gating.
4. **Harness & Runner (`seamus.harness`)**:
   - Location: `src/seamus/harness/`
   - Responsibility: In-memory store repository with SQL/Gitea hydration, in-session `Attempt` forking (`HarnessStore.fork_attempt()` / `fork_attempt_async()` for `RETRY`, `RECONFIGURE`, and `RECOVERY`, with monotonic G1 workspace rewind and tip ref pinning, D3-A auto-reconfigure & `FAILED` revival in `update_session()`), granular bidirectional session branching (`HarnessStore.branch_session()` and `_locate_branch_target()`, supporting before/after slicing across Attempts while stripping synthetic `ATTEMPT_TRANSITION` events and preserving exact inference history per [inference_history.md](./inference_history.md), `REQ-063`, `INV-078`), `SessionAgentRunner` wrapping `create_deep_agent` with native LMXML skills integration (`SeamusSkillsMiddleware` with explicit `load_skill` / `unload_skill` tools defaulting to `skills_implementation: seamus`, or legacy `SkillsMiddleware`), task planning integration (`SeamusTodoMiddleware` with discrete `create_todo_item`, `edit_todo_item`, `delete_todo_item` tools defaulting to `todo_implementation: seamus`, or legacy `TodoListMiddleware`), web search and extraction integration (`seamus.harness.web_search` with discrete `web_search` and `fetch_web_page` tools guarded by `web_search: WebSearchImplementation`, defaulting to `duckduckgo`), structured LMXML system prompt engineering (`seamus.harness.prompt`) adapting to active Persona, Mode, and Plan phase with per-inference `DynamicSystemPromptMiddleware`, dynamic graph reloading (`reload_config`) via `RunnerRegistry`, `SeamusOpenSandboxBackend` integrating `langchain-sandbox-opensandbox` (`OpenSandboxBackend`) with a containerized local `opensandbox-server`, mounting `/workspace` and mounted external repositories (`/projects/<name>`) read-write across all modes and phases with unconstrained notes/plan organization in `/workspace`, reconciling the container's SDKMAN/pyenv/nvm state to `AgentConfig.toolchains` before the first turn and after each recreate (feeding the bounded `<toolchain_catalog>` prompt section), system skill directories (read-only at `/skills/system/{idx}`), `ReasoningChatOpenAI` (capturing raw streaming/non-streaming usage and attaching UUID-only OpenRouter request correlation fields), `seamus.harness.usage` (usage normalization, `UsageBuffer`, and `PricingCatalog` backed by `system_state`), `SeamusLangGraphAgent` configured with `DEFAULT_RECURSION_LIMIT` (default 5000, overridable via `SEAMUS_RECURSION_LIMIT` and `SystemSettings.recursion_limit`), agent inspector service (`seamus.harness.inspector`) for semi-live runtime, usage/cost, and attempt/branch state extraction (including active `todos` and deduplicated workspace file listings), tabbed non-blocking A2UI plan artifacts (`seamus.harness.artifacts.PlanBuilder`) with proceed transition, and event broadcasting/replay queues (F3 head-attempt unified stream + `?attempt_id=` read-only lookup, plus non-persisted `USAGE_UPDATED` live cost deltas). Enforces an implementation-agnostic multi-tiered skill precedence hierarchy: immutable bundled platform skills (`/skills/bundled`) > visible session skills (`/workspace/skills`) > background session skills (`/workspace/.skills`) > auxiliary project skills (`/projects/<repo>/skills` then `.skills`) > system-wide defaults in descending index priority (`system[0]` > `system[1]` ... > `system[last]`). DeepAgents sources are ordered from lowest to highest priority to uphold this hierarchy via "last one wins" collision resolution, while native Seamus skills resolve via earliest match.
5. **Persistence & Git Workspace (`seamus.persistence`)**:
   - Location: `src/seamus/persistence/`
   - Responsibility: Authoritative Git-vs-SQL storage split ([0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md), [0087-session-attempt-layer.md](../decisions/0087-session-attempt-layer.md), [0088-storage-split-and-event-dedup.md](../decisions/0088-storage-split-and-event-dedup.md)). The operational SQL tier (`seamus.persistence.db`, PostgreSQL 16 via async SQLAlchemy + `psycopg` v3, or `aiosqlite` locally/in-memory) is the sole authoritative store for all harness state across 15 tables: `agents` (with `credentials_snapshot_json`), `sessions` (with `head_attempt_id`), `attempts`, `threads` (`attempt_id` FK, `parent_thread_id`/`parent_event_cutoff` zero-copy slicing, `base_commit_sha`, `pending_wait_json`, enforcing `INV-005` via partial unique index), filtered/coalesced append-only `thread_events` (carrying `git_commit_sha` & `checkpoint_id` anchors via `seamus.persistence.events`), `thread_external_checkpoints`, incremental LangGraph checkpoints (`AsyncSqlCheckpointSaver` over `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs` deduplicated by SHA-256 into `lg_blob_data` with an 8-thread LRU cache), `git_sync_state`, `git_outbox` WAL (`unpushed_bundle`, `PUSH_REF` tip pinning, async archives/hard deletes with orphan-free SQL cleanup), `diff_cache`, `system_state`, and append-only `llm_usage` (per-call token and USD cost ledger supporting SQL-level active vs. archived agent totals). `GitOutboxWorker` drains deferred deliverable pushes, ref pins, archives, and hard deletes asynchronously; `GitReconciler` uses `git ls-remote` to avoid redundant pulls; `run_schema_v3_compaction_migration()` (`BACKFILL_SCHEMA_VERSION = 3`) compacts legacy events/blobs on upgrade so `_app_lifespan` hydrates active open threads eagerly and closed threads lazily via `HarnessStore` (`64`-thread LRU). The Git/Gitea tier (`GiteaClient`, `GitWorkspaceManager`, `GitCheckpointSaver`, `seamus.persistence.git_lock`) retains **only** workspace deliverables (`data/` mounted at `/workspace`, `artifacts/`, `notes/`), mounted external project repositories, outgoing attempt tip refs (`refs/seamus/attempts/{attempt_id}/tip`), monotonic tree-restore commits (`rewind:`) on `main`, and the `system` repository (`settings.json`, `config-template.json`, `credentials.json`). Pure chat turns produce zero Git commits or pushes; `ensure_sync_pr_branch_commit()` handles empty-diff Sync PRs cleanly.
6. **Server & REST API (`seamus.server`)**:
   - Location: `src/seamus/server/`
   - Responsibility: FastAPI application factory mounted at `/api/v-alpha/` (with `_app_lifespan` initializing SQL schema and idempotent `ALTER TABLE` upgrades, starting `GitOutboxWorker`, and performing SQL-first or Gitea+backfill hydration), Pydantic request/response schemas, and modular routes for config templates (`/config-template`), system settings (`/settings`), system integration metadata (`/system/info`), OpenBao vault (`/vault/token`, `/vault/secrets`, `/vault/secrets/{path}`), agents (`/tree`, `/agents`, `/agent`, `/agent/{agent}/archive`, `DELETE /agent/{agent}`), sessions (`/session`, `/pause`, `/kill`, `/archive`, `DELETE /session/{session}`, `/mode`, `/branch`, `/attempts`, `/attempts/retry`, `/attempts/{attempt_id}`, `/input`, `/inspect`, `PATCH /inspector/tools`, `/steerable` + `POST`/`PUT` `/responses` + `PATCH` `/strategy`, `/diff`, `/terminal/stream`, `/terminal/info`, `/terminal/complete`, `/messages?attempt_id=...`, `/stream?attempt_id=...`), artifacts (`/artifact`, `/artifact/{kind}/{name}`, `/artifact/{family}/{uuid}/click`, `/artifact/{uuid}/click`, `/artifact/{kind}/{name}/submit`), and threads (`/thread` 307 redirect, `/thread/{thread}` SSE, `/messages`, `/status`, `/accept`). Optionally serves built `ui/dist` bundle in production.
7. **Telemetry & Observability (`seamus.telemetry`)**:
   - Location: `src/seamus/telemetry.py`
   - Responsibility: Logfire initialization, evaluation of `LOGFIRE_SEND_TO_LOGFIRE`, custom domain scrubbing (preserving `session`), FastAPI request instrumentation with `/health` exclusions, and OpenTelemetry environment setup for LangChain/LangGraph tracing.
8. **Decisions (`decisions`)**:
   - Location: `decisions/`
   - Responsibility: Append-only architectural and project direction decision records.
9. **Knowledge (`knowledge`)**:
   - Location: `knowledge/`
   - Responsibility: Durable conceptual, architectural, and requirement specifications.
10. **Test Infrastructure & Isolation (`tests`)**:
   - Location: `tests/`
   - Responsibility: Test suites verifying unit, component, and persistence logic. `tests/conftest.py` orchestrates an ephemeral, SQLite-backed Gitea container fixture with dynamic port allocation and temporary workspace root, isolating the test suite from live development environments and enabling collision-free parallel execution.
11. **Artifact Subsystem & Bundled Skills (`seamus.harness.artifacts`, `seamus.skills.bundled`)**:
   - Location: `src/seamus/harness/artifacts.py`, `src/seamus/domain/artifacts.py`, `src/seamus/skills/bundled/`
   - Responsibility: Persistence, validation, and auto-synthesis of A2UI subset renderable artifacts under `<session_workspace>/artifacts/<family>/<uuid>/` (`manifest.json`, `body.json`, `state.json`, `closed.marker`, `interactions/<button_id>.json`). Houses atomic builders (`make_artifact`, `make_questionnaire`, `make_form`, `make_plan`), pre-render surface validation (`validate_a2ui_surface`), static structure warning checks (`check_a2ui_surface_warnings`), loose component tree normalization and auto-repair with mutation logging (`normalize_a2ui_components`, `auto_declare_manifest_buttons`), and agent tools (`wait_for_click`). Governed by capability toggle `artifacts_implementation` (`none` | `seamus`, defaulting to `seamus` per `REQ-050` and `INV-061`): when set to `none`, all artifact tools and bundled skills (`artifacts`, `a2ui_components`) are stripped from runtime execution, `/skills/bundled` is omitted from container mounts, and all artifact instructions are sanitized from prompts. In `seamus` mode, manages `/skills/bundled` mounted read-only into OpenSandbox containers at highest priority, backed by shared workspace volume storage in containerized setups.
12. **Secrets Vault Subsystem (`seamus.vault`, `openbao`)**:
   - Location: `src/seamus/vault/`, `src/seamus/server/routes/vault.py`, `openbao/`
   - Responsibility: OpenBao KV v2 secrets vault client (`VaultClient`), symbolic `${secret(...)}` parser (`parse_secret_reference`, `find_secret_references`), in-memory configuration interpolation (`resolve_secrets_with_versions`), session branch and checkpoint version explosion (`explode_secret_references`, `strip_secret_versions`, `get_secret_versions_for_references_sync`), and REST endpoints (`/api/v-alpha/vault/secrets`, `/api/v-alpha/vault/token`). Orchestrates per-inference secret version watching in `SessionAgentRunner` and persistent config explosion in `GitWorkspaceManager` and `GitCheckpointSaver`.
13. **External Git Repositories Subsystem (`seamus.persistence.external_repo`)**:
   - Location: `src/seamus/persistence/external_repo.py`, `src/seamus/domain/repositories.py`
   - Responsibility: Orchestrates the mounting, Gitea mirroring, session forking, dual-index snapshotting, and restoration of user-configured external Git repositories (`ExternalRepositoryConfig`). Derives deterministic project IDs (`proj-{sha256(canonical_url)[:8]}`) and 8-character session hashes, enforces a multi-tier repository hierarchy (system-wide read-only downstream pull mirror in the `mirrors` org synced every 10m, and session-specific writable fork in `agent-{agent_id.hex}` cloned to `/projects/{mount_name}`), isolates credentials via OpenBao without sandbox exposure, executes out-of-tree dual-index checkpoints preserving agent-facing `.git/index` and `HEAD`, pushes checkpoint refs directly to the session fork on Gitea, and restores exact historical working copy states upon session branching and crash recovery.


14. **Interactive Sandbox Terminal Subsystem (`TerminalView`, `runner.stream_terminal_command`)**:
    - Location: `src/seamus/harness/runner.py`, `src/seamus/server/routes/sessions.py`, `ui/src/components/TerminalView.tsx`
    - Responsibility: Provides a real-time shell emulator and process inspector embedded in the Web UI. Dispatches shell commands over Server-Sent Events (`POST /agent/{agent_id}/session/{session_id}/terminal/stream`) via OpenSandbox synchronous execution handlers (`ExecutionHandlersSync`) without intermediate line or execution buffering. Preserves dynamic working directory state across `cd` commands via sentinel evaluation and handles client-side command interruption via `AbortController`.
15. **Daemons Subsystem (`seamus.harness.daemons`)**:
    - Location: `src/seamus/harness/daemons/`, `src/seamus/domain/entities.py`, `src/seamus/harness/store.py`
    - Responsibility: Non-agentic, one-shot prompt runner using plain `Instructions: ... Input: ... Output:` prefill prompts. Provides:
      - **Automated Naming**: `DaemonNamingConfig` under `agent_config.daemons.naming`, individual user/assistant message counting, doubling stepback scheduling ($2^k - 1$), and preemptive loose output parsing (`parse_loose_slug`) to defensively clean outputs from small or local models. Manages parallel slug storage across agents (`custom_name` and `generated_name` via `coolname`), threads, and sessions (`custom_name` prioritized over `daemon_name`) with automatic fallback.
      - **Autocontinue & Attempt Recovery**: `DaemonAutocontinueConfig` under `agent_config.daemons.autocontinue` (default model `openai/gpt-oss-120b`). When a session fails (`_run_loop` consults the daemon *before* final `FAILED` teardown), evaluates short recent exchanges, failure attributes (error type, message, traceback), and per-session attempt history (`_format_autocontinue_payload`). If evaluated as transient (`True`), forks a new `RECOVERY` `Attempt` via `HarnessStore.fork_attempt_async(..., defer_resume=True)` from the last fully successful bubble across attempts (`find_last_successful_bubble_across_attempts`), preserving the live sandbox and Sync PR and resuming via `_pending_attempt_resume`. If evaluated as unrecoverable or a persistent retry loop (`False`), marks the attempt and session `FAILED`, cleans up sandbox resources, and closes the Sync PR.
16. **Local Model Provider & Ollama Lifecycle Management (`seamus.harness.runner._ensure_ollama_model`, `docker-compose.yml`)**:
    - Location: `src/seamus/harness/runner.py`, `docker-compose.yml`, `ui/src/components/config/InferenceProviderFields.tsx`, `ui/src/components/config/ModelInferenceSection.tsx`
    - Responsibility: Manages local model inference execution against Ollama (`InferenceFormat.OLLAMA`). Supports containerized Ollama running in CPU mode as well as host-managed daemons. Executes automated candidate endpoint probing (`base_url`, `http://ollama:11434`, `http://host.docker.internal:11434`), performs HTTP healthchecks, actively pre-loads target models into memory (`POST /api/generate`), and automatically pulls missing models (`POST /api/pull`) before inference starts, relaxing API key requirements for local offline agent workflows.
17. **Steerable Model Provider Subsystem (`seamus.harness.steerable`)**:
    - Location: `src/seamus/harness/steerable.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/daemons/engine.py`, `src/seamus/harness/inspector.py`, `src/seamus/server/routes/sessions.py`, `ui/src/components/SteerableInspector.tsx`, `ui/src/utils/steerable.ts`
    - Responsibility: Provides the `steerable` inference format, a distinct provider that replaces the live LLM with a queue of scripted assistant turns (text, reasoning, tool calls, and simulated error fixtures) for deterministic, cost-free local testing and manual verification. Requires no credentials and no network access. Owns a process-wide registry (`SteerableModelRegistry`) of session-scoped instances, so the session's agent model and each daemon model are steered independently and addressed separately (`session:{id}:agent`, `session:{id}:daemon:{daemon}`). Supports three empty-queue strategies: `wait` (the default — block until a response is queued from the Inspector, turning the Inspector into a live remote control), `error` (fail the turn loudly), and `repeat` (return a fixed default response). Supports scripted failures via `SteerableError` and dynamic typing (`create_steerable_exception`) across presets (network timeout, quota exhaustion / out of cash, rate limit, auth failure, internal server error) and custom errors, including mid-stream reasoning emission before raising. The Inspector exposes each instance as a separate card with a queue editor (append, replace, remove, clear), 1-click error fixture buttons, a runtime strategy selector, a dual-mode composer for responses and simulated errors, and queue import/export to and from JSON files, with a per-instance toggle choosing whether an import replaces the queue or extends it; the steerable API deliberately exposes no `DELETE` method.
18. **End-to-End Test Harness (`tests/e2e`, `ui/tests`)**:
    - Location: `tests/e2e/`, `ui/tests/`
    - Responsibility: Deterministic end-to-end verification of user-observable behaviour across module boundaries. `tests/e2e/` drives the real harness stack (config store, harness store, workspace manager, DeepAgent runner, artifact resolver, FastAPI routes) over the public HTTP API, substituting only the live inference provider (with the `steerable` scripted provider) and the OpenSandbox container (with the in-process host-filesystem stub in `tests/e2e/stub_sandbox.py`). `tests/e2e/conftest.py` provides the session-scoped fixtures (`client`, `make_session`, `queue_agent_turn`, `resolve_session`) that arm a scripted model queue and drain the runner's active turn. `ui/tests/` runs under Node's native test runner, loading real production components from `ui/src` via esbuild and rendering them to static markup, so frontend assertions cannot drift from the implementation. Specified-but-unimplemented behaviour is recorded as non-strict `xfail` tests whose reasons name the tracking backlog entry.
19. **Container-Lifecycle & Restartability Suite (`tests/restart`, `./test.sh --restart`)**:
    - Location: `tests/restart/run_restart_suite.sh`, `tests/restart/driver.py`, `tests/restart/docker-compose.restart.yml`
    - Responsibility: Shell-orchestrated full-stack Docker Compose chaos test leg spinning up isolated `postgres`, `gitea`, self-unsealing `openbao` (`openbao/entrypoint.sh`), `opensandbox`, `backend`, and `frontend` (dynamic Nginx DNS `127.0.0.11`) on ephemeral ports and volumes, verifying zero data loss across `SIGKILL` restarts, mid-turn recovery (`resume_interrupted_sessions`), OpenBao auto-unsealing, Gitea `is_empty=true` corruption healing, live sandbox pruning, and staggered out-of-order full-stack wakeups.

## Cross-References
- [0001-project-initialization.md](../decisions/0001-project-initialization.md)
- [0002-SUPERSEDED-harness-server-mvp.md](../decisions/0002-SUPERSEDED-harness-server-mvp.md)
- [0003-SUPERSEDED-react-web-ui.md](../decisions/0003-SUPERSEDED-react-web-ui.md)
- [0004-inline-tree-editing-session-status.md](../decisions/0004-inline-tree-editing-session-status.md)
- [0036-mount-bundled-skills-via-shared-volume.md](../decisions/0036-mount-bundled-skills-via-shared-volume.md)
- [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md)
- [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md)
- [0005-logfire-integration.md](../decisions/0005-logfire-integration.md)
- [0006-external-system-links.md](../decisions/0006-external-system-links.md)
- [0007-agui-reasoning-and-trace-messages.md](../decisions/0007-agui-reasoning-and-trace-messages.md)
- [0008-SUPERSEDED-git-persistence.md](../decisions/0008-SUPERSEDED-git-persistence.md)
- [0009-ui-markdown-renderer.md](../decisions/0009-ui-markdown-renderer.md)
- [0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md](../decisions/0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md)
- [0011-SUPERSEDED-agent-inspector.md](../decisions/0011-SUPERSEDED-agent-inspector.md)
- [0012-SUPERSEDED-sync-prs-and-thread-accept.md](../decisions/0012-SUPERSEDED-sync-prs-and-thread-accept.md)
- [0013-tool-call-lifecycle-ui.md](../decisions/0013-tool-call-lifecycle-ui.md)
- [0014-SUPERSEDED-ui-layout-proportions-breadcrumbs.md](../decisions/0014-SUPERSEDED-ui-layout-proportions-breadcrumbs.md)
- [0015-SUPERSEDED-session-changes-diff-tab.md](../decisions/0015-SUPERSEDED-session-changes-diff-tab.md)
- [0016-SUPERSEDED-sync-pr-data-scope.md](../decisions/0016-SUPERSEDED-sync-pr-data-scope.md)
- [0017-dedicated-test-gitea.md](../decisions/0017-dedicated-test-gitea.md)
- [0018-dynamic-system-prompt-architecture.md](../decisions/0018-dynamic-system-prompt-architecture.md)
- [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md)
- [0023-github-actions-ci-pipeline.md](../decisions/0023-github-actions-ci-pipeline.md)
- [0024-SUPERSEDED-anthropic-skills-and-system-settings.md](../decisions/0024-SUPERSEDED-anthropic-skills-and-system-settings.md)
- [0025-SUPERSEDED-todo-list-middleware.md](../decisions/0025-SUPERSEDED-todo-list-middleware.md)
- [0026-SUPERSEDED-in-sandbox-skill-mount-paths.md](../decisions/0026-SUPERSEDED-in-sandbox-skill-mount-paths.md)
- [0027-skills-config-project-rules-and-inspector.md](../decisions/0027-skills-config-project-rules-and-inspector.md)
- [0028-SUPERSEDED-ui-ux-ergonomics-and-url-state.md](../decisions/0028-SUPERSEDED-ui-ux-ergonomics-and-url-state.md)
- [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md)
- [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md)
- [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md)
- [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md)
- [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md)
- [0039-loose-artifact-normalization-and-mutation-log.md](../decisions/0039-loose-artifact-normalization-and-mutation-log.md)
- [0040-SUPERSEDED-session-level-ui-view-and-unified-thread-feed.md](../decisions/0040-SUPERSEDED-session-level-ui-view-and-unified-thread-feed.md)
- [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md)
- [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md)
- [0044-interactive-web-terminal.md](../decisions/0044-interactive-web-terminal.md)
- [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md)
- [0046-daemons-naming.md](../decisions/0046-daemons-naming.md)
- [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md)
- [0048-native-lmxml-skills-system.md](../decisions/0048-native-lmxml-skills-system.md)
- [0055-artifacts-implementation-toggle.md](../decisions/0055-artifacts-implementation-toggle.md)
- [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md)
- [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md)
- [0067-stale-git-lock-recovery.md](../decisions/0067-stale-git-lock-recovery.md)
- [0070-SUPERSEDED-autocontinue-daemon.md](../decisions/0070-SUPERSEDED-autocontinue-daemon.md)
- [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md)
- [0072-steerable-model-error-fixtures.md](../decisions/0072-steerable-model-error-fixtures.md)
- [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md)
- [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md)
- [0084-unified-static-checks.md](../decisions/0084-unified-static-checks.md)
- [0087-session-attempt-layer.md](../decisions/0087-session-attempt-layer.md)
- [0088-storage-split-and-event-dedup.md](../decisions/0088-storage-split-and-event-dedup.md)
- [0089-SUPERSEDED-session-pause-toggle.md](../decisions/0089-SUPERSEDED-session-pause-toggle.md)
- [0090-paused-tool-ui-and-user-interruption.md](../decisions/0090-paused-tool-ui-and-user-interruption.md)
- [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md)
- [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md)
- [artifacts.md](./artifacts.md)
- [inference_history.md](./inference_history.md)
- [threads_modes_personas.md](./threads_modes_personas.md)
- [abstractions.md](./abstractions.md)
- [persistence.md](./persistence.md)
- [backlog.md](./backlog.md)
- [vocabulary.md](./vocabulary.md)
