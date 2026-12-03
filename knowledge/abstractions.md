# Abstractions

Interfaces, protocols, abstract base classes, implementations, package boundaries, and extension points.

## Package Boundaries

### `seamus` (`src/seamus`)
- The main package entry point.
- Exports public version `__version__`.
- All modules must be typed and covered by PEP 561 marker `py.typed`.

### `ui` (`ui`)
- React 19 single-page application.
- `api/client`: Typed async HTTP and SSE streaming client for `/api/v-alpha/`.
- `components/Sidebar`: Hierarchical tree component displaying agents, sessions, and threads.
- `components/ChatArea`: Conversational UI consuming live and replayed AG-UI events.
- `components/ConfigModal`: Interactive in-browser JSON editor for config templates and entity configs.

### `seamus.config` (`src/seamus/config`)
- Configuration abstractions and stores.
- `InferenceFormat`: Supported inference protocol shapes (`openai`, `ollama`, `steerable`).
- `ReasoningEffort`: Supported model reasoning effort tiers (`default`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`).
- `InferenceConfig`: Provider settings (format, base URL, optional API key, `reasoning_effort: ReasoningEffort` defaulting to `default`, and `steerable: SteerableConfig`; the API key is optional for Ollama and steerable). Exposes `requires_api_key()` as the single place deciding whether credentials are mandatory.
- `SteerableConfig` / `SteerableEmptyQueueStrategy`: Configuration of the steerable provider (`empty_queue_strategy` of `wait` | `error` | `repeat`, defaulting to `wait`, plus `default_response` and `wait_timeout`).
- `TodoImplementation`: Supported planning/todo list implementations (`none`, `deepagents`, `seamus`).
- `SkillsImplementation`: Supported skills discovery and disclosure middleware implementations (`none`, `deepagents`, `seamus`).
- `WebSearchImplementation`: Supported web search tool implementations (`none`, `duckduckgo`).
- `ArtifactsImplementation`: Supported interactive artifact implementations (`none`, `seamus`).
- `OperationalMode`: Supported operational execution modes (`chat`, `plan`).
- `ExternalRepositoryConfig`: External Git repository mount configuration (`id` 8-hex string, `url`, `branch`, optional `credentials` referencing an OpenBao secret).
- `AgentConfig`: Agent and session configuration model (inference settings, model name defaulting to `openai/gpt-oss-120b`, operational `mode` defaulting to `plan`, `persona` defaulting to `"coder"`, optional `system_prompt`, `todo_implementation` defaulting to `seamus`, `skills_implementation` defaulting to `seamus`, `web_search` defaulting to `duckduckgo`, `artifacts_implementation` defaulting to `seamus`, `thread_message_overlap` defaulting to `5`, `disabled_tools: list[str]` defaulting to `[]`, `repositories: list[ExternalRepositoryConfig]` defaulting to `[]`, optional `sandbox_image`, `rules_patterns: list[str]` defaulting to `["AGENTS.md", ".seamus/rules/**"]`, and `daemons: DaemonsConfig` configuring naming via `openai/gpt-oss-20b` and autocontinue via `openai/gpt-oss-120b`). Provides `is_complete()`, `validate_complete()`, and `copy_with_overrides()` for inheritance.
- `SystemSettings`: System-wide configuration model (`skill_directories: list[str]`, `terminal_session_timeout_seconds: int = 300`, `enable_delete: bool = False`, `api_batch_size: int = 50`, `ui_batch_size: int = 200`, `memory_batch_size: int = 300`, `recursion_limit: int = 5000`) not scoped to any agent or session.
- `ConfigTemplateStore`: Persistent container for the service-wide singleton `AgentConfig` template, backed by Gitea repository `system` with first-run defaults.
- `SystemSettingsStore`: Persistent container for service-wide `SystemSettings`, backed by Gitea repository `system` with first-run defaults.

### `seamus.domain` (`src/seamus/domain`)
- Core business entities independent of web or storage frameworks.
- `AgentStatus`: Enumeration of thread states (`AWAITING_USER`, `AWAITING_LLM`, `EXECUTING_TOOL`, `ERROR`).
- `SessionStatus`: Enumeration of session lifecycle states (`ACTIVE`, `KILLED`, `FAILED`).
- `SessionBranchProvenance`: Data model recording branching lineage (`parent_session_id`, `parent_message_id`, `parent_session_name`, `branched_at`, `branch_position: Literal["before", "after"]`, `item_type: str | None`, `commit_sha: str | None`).
- `TodoStatus`: Task planning status enumeration (`pending`, `wip`, `done`, `abandoned`).
- `TodoItem`: Hierarchical task planning entity (`id: str` 4-hex string, `content: str`, `status: str`, `parent_id: str | None`, `position: int` 1-based sibling order, `created_at: datetime`).
- `Thread`: Models conversation thread state, parallel slugs (`custom_name`, `daemon_name`), `exchange_count`, open/closed flag, creation and touched timestamps, active `mode`, optional `phase`, computed `mode_label`, empty check `is_empty`, loaded `active_skills: list[str]`, hierarchical task checklist `todos: list[TodoItem]`, and past AG-UI event records.
- `Session`: Models an ongoing conversation with an agent, holding an isolated `AgentConfig`, parallel slugs (`custom_name`, `daemon_name`), `total_exchange_count`, lifecycle `status`, `active_plan_id`, `secret_versions: dict[str, int]`, optional `provenance` (immediate parent), cumulative `lineage` (multi-level branch provenance chain), and child threads with `create_thread(reuse_empty=True, retained_skills=...)` supporting empty-thread reuse and selective skill stashing. Active runners are stored externally in `RunnerRegistry`. Checks `is_active` as `status == SessionStatus.ACTIVE`.
- `Agent`: Models an agent entity holding a complete `AgentConfig`, parallel slugs (`custom_name`, deterministic `generated_name` via `coolname`), and child sessions.
- `Resolution`: Identifier resolution functions mapping UUID or slug strings to entities within their scope.
- `Operational Modes` (`seamus.domain.modes`): Declarative descriptors (`ModeDescriptor`, `PhaseDescriptor`, `MountPolicy`) defining operational modes (`CHAT_MODE`, `PLAN_MODE` with `discuss`, `make`, `execute` phases), tool gating, and hardware container mount policies.

### `seamus.harness` (`src/seamus/harness`)
- Execution engine, sandbox integration, and state storage.
- `ReasoningChatOpenAI`: `ChatOpenAI` subclass extracting OpenAI-compatible and OpenRouter reasoning fields (`reasoning`, `reasoning_content`, `reasoning_details`) into `additional_kwargs["reasoning_content"]` and passing configured `reasoning_effort` for non-default tiers.
- `SteerableChatModel` (`seamus.harness.steerable`): `BaseChatModel` subclass replaying scripted responses (`SteerableResponse`) containing optional text, reasoning, tool calls, and simulated failures (`SteerableError`). Implements `_generate`, `_agenerate`, `_stream`, and `_astream`, emitting discrete chunks for reasoning (via `additional_kwargs["reasoning_content"]`), text, and tool calls; when an error is scripted, emits pre-failure reasoning/text chunks before raising via `create_steerable_exception`. Exposes `instance` (the backing `SteerableInstance`) and `bind_tools` (records known tool names).
- `SteerableResponse` / `SteerableToolCall` / `SteerableError` / `STEERABLE_ERROR_PRESETS` / `SteerableSimulatedError` / `create_steerable_exception`: Scripted assistant turn payloads and dynamic failure fixtures (timeout 408, quota/out-of-cash 429, rate limit 429, auth 401, internal server error 500).
- `SteerableInstance`: Runtime state of one steerable model — the response queue, the empty-queue strategy, the default response, the wait timeout, and the known tool names. Queue mutation is guarded by a `threading.Condition`; the `wait` strategy blocks the model call until a response is pushed.
- `SteerableModelRegistry`: Process-wide singleton mapping session-scoped instance ids (`session:{id}:agent`, `session:{id}:daemon:{daemon}`) to `SteerableInstance`s. Owns the queues so the Inspector can read and edit them while the model consumes from them. Each `SteerableInstance` records its invocation history (`invocations: list[list[BaseMessage]]`, `record_invocation`, `last_invocation`, `clear_invocations`), allowing tests and tooling to inspect the exact prompt input passed to the model or daemon.
- `SteerableInspectInfo`: Inspector projection of a steerable instance (instance id, role, strategy, default response, wait timeout, pending count, known tools, queued responses).
- `SeamusLangGraphAgent`: `LangGraphAgent` subclass preserving full checkpoint message history in `langgraph_default_merge_state` and configuring LangGraph's `recursion_limit` (defaulting to 250 via `DEFAULT_RECURSION_LIMIT`).
- `SandboxSettings`: Runtime configuration for connecting to `opensandbox-server` and configuring sandbox container image, timeouts, operational directory (`/workspace`), and shared workspace volume.
- `get_or_create_sandbox_api_key`: Autogenerates and retrieves the internal runtime-managed API key for `opensandbox-server` authentication without exposing secrets to users.
- `build_scaffold_prompt` / `build_sandbox_system_prompt`: Generates structured XML system prompt instructions (serialized via `lmxml`) informing the agent of its identity, `/workspace` operational persistence boundaries (scratchpad for notes/plans vs `/projects/<name>/` for canonical codebases), engineering discipline, tool rules, and communication style.
- `build_effective_system_prompt`: Assembles the complete LMXML system prompt combining the base scaffold, dynamic turn context, operational mode/phase sections (`OperationalModeSection`, `PlanDocumentSpec`, `ActivePlanPromptContext`), discovered repository context (`<discovered_context>`), and user-configured custom instructions.
- `DiscoveredContextItem` / `discover_context_files`: Discovers and reads rule and context files across `/workspace` and mounted external repositories (`/projects/{mount_name}`), matching glob patterns in `rules_patterns` (sorting wildcards alphabetically, skipping `.git`, binary files, and files > 1 MB).
- `DynamicSystemPromptMiddleware`: LangChain/DeepAgents middleware intercepting model requests to dynamically update `system_message`, filter tools by active mode/phase, and inject synthetic auto-wake prompts on phase transitions.
- `TodoListMiddleware` / `SeamusTodoListMiddleware`: Middleware providing the `write_todos` tool, tracking task states (`pending`, `in_progress`, `completed`) in `PlanningState`, appending task management guidance to the dynamic system prompt, and providing resilient schema normalization (`ResilientWriteTodosInput`) for common LLM key/state variations. Instantiated conditionally when `session.config.todo_implementation == TodoImplementation.DEEPAGENTS`.
- `SeamusTodoMiddleware`: Native task planning middleware (`seamus.harness.todos`) registering discrete atomic tools (`create_todo_item`, `edit_todo_item`, `delete_todo_item`) using stable 4-hex IDs, 1-based dynamic advisory paths, subtree reparenting/reordering, and deterministic depth-first auto-state propagation. Instantiated conditionally when `session.config.todo_implementation == TodoImplementation.SEAMUS`.
- `SeamusOpenSandboxBackend`: `OpenSandboxBackend` (`langchain_opensandbox`) subclass providing lazy per-session `SandboxSync` container provisioning, mounting `<session_workspace>/data` at `/workspace` (read-write during `chat`, `plan/discuss`, and `plan/execute`; read-only during `plan/make`), mounting external Git repositories read-write at `/projects/{mount_name}`, supporting notes volumes (`/workspace/notes`), artifacts volumes (`/artifacts`), bundled platform skills (`/skills/bundled` backed by shared workspace volume PVC when `workspace_volume` is set or host fallback), and mounting configured system-wide skill directories as strictly read-only (`readOnly=True`) volumes at in-sandbox paths `/skills/system/{idx}`. Supports dynamic volume recycling via `reconfigure_mounts(...)`.
- `SessionAgentRunner`: Encapsulates DeepAgent graph instantiation (with `SeamusOpenSandboxBackend`, `DynamicSystemPromptMiddleware`, conditional `TodoListMiddleware`, conditional Anthropic skills integration via `SkillsMiddleware` or native `SeamusSkillsMiddleware` controlled by `skills_implementation`, and `GitCheckpointSaver`), input handling, event lifecycle mapping (including `REASONING_*` events), phase transitions (`transition_to_phase` with `retained_skills` support), plan/form tool handlers, and dynamic graph recompilation via `reload_config(session)`.
- `DiscoveredSkill` / `discover_session_skills`: Implementation-agnostic discovery and precedence pipeline (`seamus.harness.skills`) extracting available skills across `bundled`, `session`, `project`, and `system` layers (INV-035) with resilient frontmatter parsing and loaded state tracking.
- `SeamusSkillsMiddleware`: Native middleware (`seamus.harness.skills`) registering explicit `load_skill` and `unload_skill` tools and dynamically gating declared `allowed_tools` until activation.
- `web_search` & `fetch_web_page`: Discrete tools (`seamus.harness.web_search`) providing free, zero-credential DuckDuckGo web querying and markdown extraction, executing asynchronously via worker threads.
- `ToolLabelInfo` & `get_tool_labeling`: Tool categorization service (`seamus.harness.inspector`) loading semantic labels and hex color definitions from `tool_labeling.json`.
- `RunnerRegistry`: Maintains active `SessionAgentRunner` instances keyed by session ID with `reload_session_runner(session)` for instant configuration synchronization upon session updates.
- `AgentInspectReport`: Data model capturing identity, Gitea branch provenance, model & inference settings, decomposed system prompts (composite and scaffold including active `TodoListMiddleware` and `SkillsMiddleware` prompt sections, plus custom instructions), tool argument schemas with semantic labels (`tools: list[ToolInspectInfo]`), active todos (`todos: list[TodoInspectItem]`), discovered skills (`skills: list[SkillInspectInfo]` with `host_path` for system-mounted skills), mounted external Git repositories (`mounted_repositories: list[MountedRepoInspectInfo]`), execution status, and trajectory history.
- `build_agent_inspect_report`: Harness inspection service extracting semi-live agent state from active `SessionAgentRunner` instances or persisted Gitea branch state.
- `EventBroadcaster`: Fan-out pub-sub queue mechanism for multiplexing real-time AG-UI SSE events to multiple active thread consumers.
- `aggregate_events_to_chat_messages` (`seamus.harness.messages`): Pure aggregation pipeline converting raw AG-UI events from one or more threads into sequential, typed `ChatMessageResponse` models with `MessagePartSchema`, `ToolCallRecordSchema`, and `ThreadTransitionInfoSchema`. Normalizes both enum and string `EventType` variants.
- `extract_bubbles_from_messages` (`seamus.harness.messages`): Extracts atomic visual bubbles (user message, non-empty reasoning span, non-empty text part, tool call card, artifact, or thread transition) from aggregated chat messages for pagination and DOM virtualization, with optional `include_reasoning` and `include_tool_calls` filtering.
- `paginate_chat_messages` (`seamus.harness.messages`): Pure pagination algorithm slicing chat messages across bubble boundaries supporting `tail` (latest $N$ bubbles), `before` cursor (older bubbles), `after` cursor (newer bubbles), `around_id` cursor (centered window), and visibility filtering (`include_reasoning`, `include_tool_calls`) while resolving cursors against the full unfiltered sequence.
- `HarnessStore`: In-memory repository managing agents, sessions, and threads with scope-bound slug uniqueness, hydrated via `hydrate_from_sql()` (SQL-first) or `hydrate_from_gitea()` + `backfill_store_to_sql()`. Implements lifecycle governance including async outbox-backed archival (`archive_agent_async`, `archive_session_async`) and hard deletion (`delete_agent_async`, `delete_session_async`), as well as granular bidirectional session branching (`branch_session`, `_find_branch_slice_point`, `_BranchSliceResult`) to fork sessions before/after user prompts, synthetic events, bot messages, reasoning tokens, and tool calls.

### `seamus.harness.daemons` (`src/seamus/harness/daemons`)
- Non-agentic background daemon utilities, naming services, and autonomous continuation management.
- `DaemonNamingConfig`, `DaemonAutocontinueConfig`, & `DaemonsConfig`: Configuration models under `AgentConfig` configuring daemon services (`enabled`, `provider` inheriting agent inference by default, explicit `model` defaulting to `openai/gpt-oss-20b` for naming and `openai/gpt-oss-120b` for autocontinue). A daemon provider may itself use the `steerable` format, giving the daemon its own independently scripted queue.
- `parse_loose_slug`: Preemptive loose parser unwrapping markdown code blocks, quotes, blockquotes, and label prefixes, sanitizing into valid slugs and resolving collisions against occupied slugs via numeric suffixes (`-2`, `-3`).
- `format_thread_history`: Formats thread message trajectories, created artifacts (`[Artifact: <kind> "<title>"]`), and user actions (`[Artifact Action: ...]`) into clean prompt transcripts.
- `invoke_daemon`: One-shot prompt runner using plain `Instructions: ... Input: ... Output:` prefill against OpenAI-compatible and Ollama endpoints without tools or multi-turn state. Supports `raw=True` to retrieve unparsed text outputs.
- `is_stepback_trigger`: Evaluates the doubling stepback condition $N = 2^k - 1$ ($1, 3, 7, 15, \dots$).
- `execute_thread_naming` & `execute_session_naming`: Asynchronous background daemons generating and assigning thread and session slugs.
- `parse_autocontinue_response`: Robust boolean parser normalizing model output (accepting truthy strings `yes`, `true`, `True`, `1`, `retry`, `y`, `t` and falsy strings `no`, `false`, `False`, `0`, `stop`, empty/None) to determine whether execution should retry.
- `find_last_successful_bubble`: Analyzes recorded thread events to identify the last fully successful slice boundary (completed error-free tool call set, completed reasoning span, bot message, or user message) for retry branching.
- `execute_autocontinue`: Asynchronous failure recovery daemon invoked on unhandled exceptions and error events. Packages failure context and latest span history (lineage depth, parent session, thread errors, failed tool results, error traceback), queries the model (or steerable instance), and on `True` executes retry branching via `store.branch_session(..., position="after", item_type=...)` resuming in the background, or on `False` leaves the session in `SessionStatus.FAILED` without retrying.

### `seamus.server` (`src/seamus/server`)
- Web framework and protocol mapping.
- `create_app`: Factory assembling FastAPI app, CORS middleware, and APIRouters under `/api/v-alpha/`. Optionally mounts built `ui/dist` directory for standalone web serving.
- Routes: Modular endpoint packages for config templates (`routes/config.py`), system settings (`routes/settings.py`), agents (`routes/agents.py`), sessions (`routes/sessions.py`), threads (`routes/threads.py`), artifacts (`routes/artifacts.py`), OpenBao vault (`routes/vault.py`), and system metadata (`routes/system.py`).
- Schemas: Pydantic request and response models enforcing API contracts (including `SystemInfoResponse`, `SystemLogfireInfo`, `SteerableResponseRequest`, and `SteerableStrategyRequest`) and masking secrets where appropriate.

### `seamus.telemetry` (`src/seamus/telemetry.py`)
- Logfire configuration and OpenTelemetry environment management.
- `setup_telemetry`: Initializes Logfire respecting `LOGFIRE_SEND_TO_LOGFIRE`, custom scrubbing preserving `session` identifiers, and sets LangChain/LangGraph OTel export environment variables (`LANGSMITH_OTEL_ENABLED=true`, etc.).
- `is_logfire_enabled`: Evaluates whether telemetry export to Logfire is actively enabled.
- `get_logfire_service_name`: Retrieves the active or configured service name for trace identification.
- `instrument_fastapi`: Hooks Logfire request tracing into FastAPI applications with configurable route exclusion (`excluded_urls`, filtering `/health`).

### Persistence Subsystem (`src/seamus/persistence/`)
- `DatabaseSettings` & `get_database_settings` (`seamus.persistence.config`): Configuration for the operational SQL tier (`database_url`, `pool_size`, `max_overflow`, `outbox_poll_interval_ms`, `reconcile_interval_s`, `max_bundle_wal_bytes`).
- `DatabaseManager` & `get_db_manager` / `reset_db_manager` (`seamus.persistence.db.engine`): Async SQLAlchemy 2.0 engine manager supporting PostgreSQL 16 (pooled) and SQLite (`NullPool` + WAL), exposing `init_schema()`, `transaction()`, `connection()`, and `close()`.
- `SqlPersistenceRepository` (`seamus.persistence.db.repository` & `tables.py`): Async repository over the 11 SQL tables (`agents`, `sessions`, `threads` with `ix_threads_single_open_per_session`, `thread_events`, `lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`, `git_sync_state`, `git_outbox`, `diff_cache`, `system_state`).
- `AsyncSqlCheckpointSaver` (`seamus.persistence.sql_checkpointer`): LangGraph `BaseCheckpointSaver` backed by a `MemorySaver` hot cache performing O(1) incremental writes to `lg_checkpoints`, `lg_checkpoint_writes`, and `lg_checkpoint_blobs`.
- `GitOutboxWorker`, `OutboxOpType`, `GitReconciler`, `create_delta_bundle`, `apply_bundle_if_needed` (`seamus.persistence.outbox`): Transactional outbox WAL worker (draining deferred Git pushes, config/state snapshots, archives, and hard deletes with startup stale-job recovery and `PUSH_BRANCH` coalescing) and `git ls-remote` reconciler.
- `backfill_store_to_sql` / `persist_entities_to_sql` (`seamus.persistence.backfill`): Crash-safe startup backfill indexing Gitea/local entities into SQL gated on `system_state["sql_backfill_status"]`.
- `atomic_write_text`, `atomic_write_json`, & `sweep_temp_files` (`seamus.persistence.atomic`): Crash-safe atomic file persistence helpers writing to sibling `.seamus-tmp.{pid}.{tid}.{uuid}` files, flushing, calling `os.fsync()`, and swapping directory entries via `os.replace()` so readers never observe truncated or half-written JSON and memory-mapped readers never hit `SIGBUS`.
- `GiteaClient`: REST API client wrapping `httpx` (with exponential-backoff retries on transient HTTP and `502/503/504` errors and full pagination) to manage Gitea organizations (`get_or_create_org`, `get_org`, `list_orgs`, `list_org_repos`, `rename_org`, `delete_org`), repository mirroring (`migrate_repo_as_mirror`), repository forking (`fork_repo`), repository archiving (`archive_repo`), stale `repository.is_empty` web-route reconciliation (`touch_repo_home`), owner-scoped repositories and branches, repository merge capabilities (`allow_manual_merge`, `autodetect_manual_merge`), raw file access, and cross-fork Pull Request lifecycle (`create_pull_request`, `get_pull_request`, `get_pull_request_diff`, `list_pull_requests`, `approve_pull_request`, `merge_pull_request`).
- `GitWorkspaceManager`: Local Git repository orchestrator handling agent Gitea organizations (`agent-{agent_id.hex}`), baseline repository initialization on `main` (`agent`), session repository creation and cloning on `main` (`session-{session_id}` forked from `agent` or parent session), Git Smart HTTP fallback cloning (`ensure_local_repo_clone`), best-effort offline push + startup lag synchronization (`sync_unpushed_local_commits`), nested `.git` pathspec exclusion during staging (`_collect_nested_git_exclusions`), fast local deliverable commits (`commit_local_data_changes`), local diff computation (`get_local_sync_diff`), whole-directory configuration commits (`config:` prefix on `agent/config/**`), thread state updates (`state:` prefix on `agent/state/**`), checkpoint commits (`checkpoint:` prefix staging `data/` and `agent/state/**`), dedicated `system` Git repository orchestration (persisting `settings.json` and `config-template.json`), and data-scoped cross-fork Sync PR lifecycle management (`open_sync_pr`, `get_active_sync_pr`, `get_sync_pr_diff`, `merge_sync_pr` targeting `agent:main`). Managed as a global singleton via `get_workspace_manager()` and resettable via `reset_workspace_manager()`.
- `GitCheckpointSaver`: Subclass of `MemorySaver` embedding `AsyncSqlCheckpointSaver`. On the async hot path (`aput`, `aput_writes`), writes incrementally to SQL and performs fast local deliverable commits (`commit_local_data_changes`) without blocking on Gitea pushes; synchronous `put` / `put_writes` flush `checkpoints.json`/`events.json` and commit under per-repo lock serialization (`get_repo_lock`). Also decodes LangGraph `_DeltaSnapshot` channels (`resolve_checkpoint_messages`), reconstructs missing event streams from checkpoints (`reconstruct_agui_events_from_messages`, `get_head_checkpoint_error`, `sanitize_dangling_stream_events`), rewinds checkpoint trees cleanly on session branching (`rewind_thread_to_events`), snapshots mounted external Git repositories before agent repository commits, and supports `copy_thread(source_thread_id, target_thread_id)` during branching.
- `ExternalRepositoryManager`: Subsystem managing the multi-tier lifecycle of external Git repositories mounted into OpenSandbox containers. Computes deterministic project IDs (`proj-{sha256(canonical_url)[:8]}`) and 8-character session hashes, ensures downstream pull mirrors in the system-wide `mirrors` organization (`project-{name}-{hash}`), forks writable session-specific repositories into the agent's organization (`agent-{hex}/project-{name}-{hash}-{session_hash}`), clones them into `<session_workspace>/projects/{mount_name}`, performs dual-index checkpoints using out-of-tree Git indexes (`.seamus_indexes/{attachment_id}.idx`), and pushes checkpoint refs directly to the session fork on Gitea. Managed as a global singleton via `get_external_repo_manager()`.
- `Git Lock & Concurrency Management` (`seamus.persistence.git_lock`): Resilient advisory lock detection, Linux `/proc` active process inspection (`is_git_process_running_in_repo`), stale lock purging (`clean_stale_locks`), startup workspace sweeping (`sweep_workspace_stale_locks`), and per-repository thread re-entrant mutex serialization (`get_repo_lock`) protecting mutating Git operations and self-healing from abrupt host/container restarts.
- `MountedRepositoryCheckpointRecord`: Pydantic model recording checkpoint metadata for a mounted repository (`attachment_id`, `project_id`, `mount_name`, `url`, `branch`, `semantic_head`, `semantic_branch`, `staged_tree`, `snapshot_tree`, `checkpoint_sha`, `gitea_repo_name`, and `gitea_repo_url`).
- `PersistenceSettings`: Runtime configuration specifying Gitea URL, credentials, and local workspace directory.

### Web UI Presentation Subsystem (`ui/src/`)
- `MarkdownRenderer`: Reusable Markdown rendering component wrapping `react-markdown` with `remark-gfm`. Provides custom renderers for fenced code blocks (with language label bar and copy-to-clipboard action), tables (with horizontal overflow wrapper), and anchor links (`target="_blank"` with `rel="noopener noreferrer"`). Supports `variant="user" | "assistant"` for bubble contrast.
- `MessageItem`: Renders individual conversational message bubbles with per-bubble seconds-precision timestamps, top-left sequence indices (`#1`, `#2`, ...) for streaks exceeding `BUBBLE_SEQUENCE_THRESHOLD`, reasoning/thought process expandable drawers, tool call traces, embeds `MarkdownRenderer` for message text, and provides `BubbleBranchActions` with center-facing "Branch Before" and "Branch After" action buttons on all message, reasoning, and tool call items.
- `ToolCallItem`: Renders collapsible tool call execution cards with visual lifecycle status badges (`Pending`, `WIP`, `Done`, `Failed`), formatted input arguments (parsed JSON or raw string), and execution result outputs.
- `useThreadStream`: Custom React hook orchestrating SSE stream consumption, real-time message accumulation, structured error diagnostic capture (`StreamErrorDetails` with `message`, `errorType`, `traceback`), and AG-UI event reduction (`TOOL_CALL_START`, `TOOL_CALL_ARGS`, `TOOL_CALL_END`, `TOOL_CALL_RESULT`, `REASONING_*`, `TEXT_MESSAGE_*`, `MESSAGES_SNAPSHOT`) into structured `ChatMessage` and `ToolCallRecord` models.
- `Sidebar`: Navigation sidebar managing hierarchical tree nodes (Agents, Sessions, Threads) with inline renaming, operational status pills, and external system links footer without manual thread creation triggers.
- `ChatArea`: Conversation viewport orchestrating SSE stream binding, message listing with consecutive turn streak calculation and sequence indexing (`computeBubbleSequenceIndices`), auto-scroll, thread status banners, expandable diagnostic error panel (`chat-error-panel` with error type badge, copy action, and stack trace viewer), and a content-aware composer textarea with auto-focus and an expand/collapse toggle.
- `useAutoGrowTextarea` & `ui/src/utils/composer.ts`: Composer sizing contract. The pure module owns all geometry (`parseCssPixels`, `measureComposerMetrics`, `planComposerHeight`, and the `COMPOSER_COLLAPSED_ROWS` / `COMPOSER_EXPANDED_ROWS` / `COMPOSER_MAX_VIEWPORT_FRACTION` constants), turning measurements into a border-box height bounded by the active row floor/ceiling and by half the window height. The hook collapses the field to `height: auto`, measures it, applies the planned px height in a layout effect keyed on draft value and expanded state, re-plans on `window.resize` and on width changes reported by a `ResizeObserver` (the sidebar split is draggable), and leaves the inline height empty when metrics are unavailable so `rows` governs. See [INV-072](./invariants.md#inv-072-composer-height-plan-bounds-and-graceful-degradation).
- `AgentInspector`: Tabbed agent inspection console surfacing decomposed system prompts (composite, scaffold, custom) with Markdown rendering and copy action, tool inventory with expandable JSON parameter schemas, semantic label badges, category filtering, and per-tool enable/disable checkboxes (`PATCH .../inspector/tools`), inference runtime parameters, message trajectory, active task list (`todos`), and workspace file listing.
- `ChangesViewer`: Tabbed session changes view rendering the active Sync PR unified diff using `@pierre/diffs` with unified/split mode toggle, hierarchical Tree and flat List file navigation sidebar with status badges and diff stats, per-file collapsible diff cards, external Gitea PR link, manual and automatic live turn-transition/polling refresh, and the relocated "Accept" button.
- `GitDetailsView` & `PushToGitPopover`: Tabbed `GIT details` view (`tab=git-details`) backed by `GET .../git-details` showing mounted repository remotes (original upstream, Gitea session fork, Gitea mirror), Gitea deep links, sandbox and Gitea branch lists with ahead/behind divergence badges, Sandbox ↔ Gitea push/pull controls (`POST .../gitea/push`, `POST .../gitea/pull`), and Gitea → Upstream push (`POST .../push`).
- `ConfigModal` & `ui/src/components/config/`: Modular modal editor for config templates, agents, and sessions supporting both a collapsible-card Form view with quick-navigation overview (`ConfigCard`, `ModelInferenceSection`, `InferenceProviderFields`, `HarnessBehaviorSection`, `EnvironmentContextSection`, `DaemonsSection`, read-only Inspector-linked `DisabledToolsCard` and `SteerableConfigCard`, `presets.ts`, `validation.ts`) and a synchronized Raw JSON editor with syntax validation and formatting.
- `SettingsModal`: Modal editor for system settings featuring `General` (managing `skill_directories` via path list and raw JSON with a prominent warning against system-level skills, plus `enable_delete`, `terminal_session_timeout_seconds`, and pagination batch sizes) and `Secrets` (revealing the OpenBao login token, listing secrets with copyable `${secret(...)}` pills, unmasking secret references, and creating/updating secrets in OpenBao).
- `Header`: Top navigation bar displaying the active Config Template summary, AG-UI status indicator, and triggers for Config Template and System Settings modals.
- `SteerableInspector` & `ui/src/utils/steerable.ts`: Dedicated Agent Inspector subtab and pure helpers (`parseToolCallDraft`, `buildToolCallDrafts`, `serializeSteerableQueue`, `parseSteerableQueueFile`, `STEERABLE_ERROR_PRESETS`, `planSteerableUpload`) driving live steerable queue editing, 1-click error fixtures, strategy switching, and JSON import/export.
- `ArtifactRenderer` & `A2UIArtifactRenderer`: Front-end dispatch wrapper and A2UI v1.0 basic component renderer (`body.json`) for embedded chat bubbles and dedicated panel tabs, handling evaluated button clicks, comment review pushes, UAX #31 identifier normalization, heading variant markdown conversion, and disabled state for closed/read-only artifacts.
- `TerminalView`: Front-end interactive shell emulator and process inspector embedded in the session view alongside Chat, Inspector, and Changes. Consumes real-time SSE execution events (`ReadableStream`), manages scrollable monospaced output buffer, provides command history navigation (`↑`/`↓`), `Tab` autocomplete (`POST .../terminal/complete`) with inline completion indicator, quick action shortcuts, live process interruption via `AbortController`, configurable idle session timeout notices, and displays dynamic working directory state.
- `useAgentsTree` & `useInteractionNotifications`: Custom React hooks managing agent/session/thread tree hydration, URL query synchronization (`?agent=...&session=...&thread=...&tab=...`), and browser/UI notifications for blocking artifact interactions.


### Secrets Vault Subsystem (`seamus.vault`)
- `SecretReference`: Immutable dataclass (`path`, `field="value"`, `version=None`, `raw_expression=""`) providing `normalized_path`, `to_exploded_expression(resolved_version)`, and `to_unversioned_expression()`.
- `ResolvedSecretField`: Immutable dataclass (`value: str`, `version: int`) representing a resolved string field and its OpenBao version.
- `VaultSettings`: Pydantic settings model (`base_url`, `external_url`, `token`, `token_file`, `mount="secret"`, `login_url`) loaded from environment or `/var/run/seamus-openbao/root_token`.
- `VaultClient`: Async and sync client for OpenBao KV v2 (`get_secret_with_version`, `get_secret_field_with_version`, `get_secret_metadata`, `set_secret`, `list_secrets`, plus `*_sync` counterparts).
- `parse_secret_reference` / `find_secret_references`: Parser for `${secret('/path')}` and `${secret(path='/path', field='value')}` with `allow_version: bool` enforcement.
- `resolve_secrets_with_versions` / `resolve_secrets_with_versions_sync`: Deep in-memory secret interpolation returning `(resolved_model, version_map)` without mutating the source Pydantic model.
- `explode_secret_references` / `strip_secret_versions`: Helpers rewriting secret expressions with explicit `path=`, `field=`, and `version=` for session config and checkpoint commits (`GitWorkspaceManager`, `GitCheckpointSaver`) and stripping `version=` upon hydration from Gitea (`HarnessStore`, `ConfigTemplateStore`).
- `get_secret_versions_for_references_sync`: Helper resolving current versions for referenced secrets from memory or vault queries without leaking secret values.

### Artifacts Subsystem (`seamus.domain.artifacts`, `seamus.harness.artifacts`)
- `ManifestButton`: Pydantic model (`id: str`, `clicks: int | Literal["*"]`, `unblocking: bool`, `closing: bool`, optional legacy `mode`).
- `ArtifactManifest`: Pydantic model (`name: str`, `exposition: Literal["embedded", "tabbed"]`, `blocking: bool`, `commentable: bool`, `buttons: list[ManifestButton]`).
- `ArtifactState`: Pydantic model (`last_event: dict[str, Any] | None`, `clicksLeft: dict[str, int | Literal["*"]]`).
- `ClickResult`: Pydantic model (`artifact_id: str`, `button_id: str`, `event: str = ""`, `timestamp: str | float`, `context: dict[str, Any] = {}`, `raw_context: dict[str, Any] = {}`, `data: dict[str, Any] = {}`, `comments: list[dict[str, Any]] = []`).
- `ArtifactInfo`: Pydantic model describing an artifact instance (`family`, `uuid`, `manifest`, `is_closed`, `body`, `state`).
- `make_artifact`: Core atomic tool creating `/artifacts/<family>/<uuid>/` with `manifest.json` and `body.json`, validating the A2UI surface before persisting and auto-synthesizing root containers when omitted.
- `validate_a2ui_surface`: Surface validator checking component structure, basic catalog types, UAX #31 identifier syntax (`c_id.isidentifier()`), child references, tree topology (no cycles, single parent), component properties, and manifest button declarations before artifact creation.
- `check_a2ui_surface_warnings`: Static inspector checking for missing explicit `root` component IDs, disconnected top-level root widgets, and unreachable/orphaned components, generating actionable diagnostic warnings for the agent.
- `normalize_a2ui_components`: Normalizer loosely parsing component trees (converting non-identifier characters into underscores and remapping references, auto-assigning missing IDs, mapping type aliases like `"type"` and `"component_type"`, inferring component types from properties, rewriting heading variants `h1`-`h5` into markdown headings under `variant="body"`, dropping dynamic context pointers `{path: ...}` from button action contexts, synthesizing child `Text` for buttons, adapting `Card` containers with title/body/children into Columns, auto-declaring manifest buttons, and auto-synthesizing root `Column` container when `id="root"` is missing) with mutation logging.
- `auto_declare_manifest_buttons`: Helper ensuring any `Button` declared in components is represented in `manifest.buttons` to prevent validation friction.
- `dispatch_button_click`: Dispatches artifact button clicks, appends raw structured event to `/interactions/<button_id>.jsonl` as JSONL, updates `state.last_event` in pretty-printed `state.json`, and generates/updates `answers.md` for question-centric artifacts.
- `make_questionnaire`: Specialized atomic questionnaire builder tool.
- `make_form`: Specialized atomic tabbed non-blocking form builder tool.
- `make_plan`: Specialized atomic plan builder tool creating `manifest.json`, `body.json`, and canonical `plan.md` with inline commenting support.
- `wait_for_click`: Agent wait tool realizing explicit Human-In-The-Loop suspension until a button click arrives.
- `plan`: Agent tool transitioning session from Discuss phase to Make phase in a fresh thread.
- `discard`: Agent tool available across all Plan phases resetting session to Discuss and clearing active plans.

### Test Subsystem (`tests/e2e`, `ui/tests`)
- `StubSandboxBackend` (`tests/e2e/stub_sandbox.py`): In-process stand-in for `SeamusOpenSandboxBackend` that maps the in-sandbox `/workspace` path onto the session's host `data/` directory and executes shell commands with `subprocess` on the host. Implements the filesystem and execution surface the runner depends on (`ls`, `read`, `write`, `edit`, `delete`, `glob`, `grep`, `execute`, `upload_files`, `download_files`, `destroy`, `close`, `reconfigure_mounts`, `get_skill_sources`), so the harness stack runs unmodified without a live OpenSandbox container. Enforces the read-only workspace policy by refusing writes and command execution while the workspace is mounted read-only.
- `e2e_client` fixture (`tests/e2e/conftest.py`): A `TestClient` bound to the real FastAPI application, with the stub sandbox installed and the steerable registry reset between tests.
- `make_session` fixture (`tests/e2e/conftest.py`): Creates an agent and session over the public HTTP API with a `steerable` inference configuration, returning the resolved identifiers.
- `queue_agent_turn` fixture (`tests/e2e/conftest.py`): Pushes a scripted assistant turn (text, reasoning, and/or tool calls) onto the session's agent steerable queue.
- `resolve_session` fixture (`tests/e2e/conftest.py`): Resolves the session's active runner and drains its in-flight turn, so a test can assert on the completed event history deterministically.
- `loadModule` helper (`ui/tests/helpers/loadModule.mjs`): Bundles a real production module from `ui/src` with esbuild and evaluates it in an isolated context, so frontend tests exercise shipped code rather than a copy.
- `domShim` helper (`ui/tests/helpers/domShim.mjs`): Minimal DOM/React shim providing `renderToStaticMarkup`-style output for component assertions without a browser.

## Design Principles
- **Explicit over Implicit**: Prefer concrete, simple classes and protocols rather than speculative abstraction layers.
- **Separation of Concerns**: Keep framework/harness mechanics separate from application and agent domain code.
- **Type Annotations**: Public functions, methods, and classes must carry explicit type annotations.

## Cross-References
- [0001-project-initialization.md](../decisions/0001-project-initialization.md)
- [0002-SUPERSEDED-harness-server-mvp.md](../decisions/0002-SUPERSEDED-harness-server-mvp.md)
- [0003-SUPERSEDED-react-web-ui.md](../decisions/0003-SUPERSEDED-react-web-ui.md)
- [0004-inline-tree-editing-session-status.md](../decisions/0004-inline-tree-editing-session-status.md)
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
- [0024-SUPERSEDED-anthropic-skills-and-system-settings.md](../decisions/0024-SUPERSEDED-anthropic-skills-and-system-settings.md)
- [0025-SUPERSEDED-todo-list-middleware.md](../decisions/0025-SUPERSEDED-todo-list-middleware.md)
- [0026-SUPERSEDED-in-sandbox-skill-mount-paths.md](../decisions/0026-SUPERSEDED-in-sandbox-skill-mount-paths.md)
- [0027-skills-config-project-rules-and-inspector.md](../decisions/0027-skills-config-project-rules-and-inspector.md)
- [0028-SUPERSEDED-ui-ux-ergonomics-and-url-state.md](../decisions/0028-SUPERSEDED-ui-ux-ergonomics-and-url-state.md)
- [0030-operational-modes-and-plan-mode.md](../decisions/0030-operational-modes-and-plan-mode.md)
- [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md)
- [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md)
- [0036-mount-bundled-skills-via-shared-volume.md](../decisions/0036-mount-bundled-skills-via-shared-volume.md)
- [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md)
- [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md)
- [0039-loose-artifact-normalization-and-mutation-log.md](../decisions/0039-loose-artifact-normalization-and-mutation-log.md)
- [0040-session-level-ui-view-and-unified-thread-feed.md](../decisions/0040-session-level-ui-view-and-unified-thread-feed.md)
- [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md)
- [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md)
- [0044-interactive-web-terminal.md](../decisions/0044-interactive-web-terminal.md)
- [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md)
- [0046-daemons-naming.md](../decisions/0046-daemons-naming.md)
- [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md)
- [0048-native-lmxml-skills-system.md](../decisions/0048-native-lmxml-skills-system.md)
- [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md)
- [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md)
- [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md)
- [0074-persistence-performance-and-wal.md](../decisions/0074-persistence-performance-and-wal.md)
- [0076-ui-config-modularization.md](../decisions/0076-ui-config-modularization.md)
- [0078-credentials-layer.md](../decisions/0078-credentials-layer.md)
- [0082-composer-auto-grow-textarea.md](../decisions/0082-composer-auto-grow-textarea.md)
- [artifacts.md](./artifacts.md)
- [architecture.md](./architecture.md)
- [persistence.md](./persistence.md)
- [backlog.md](./backlog.md)
- [conventions.md](./conventions.md)
