# Requirements

Requirements, rationale, provenance, and stable IDs.

## Requirements Catalog

### REQ-001: Modern Python 3.12 Runtime & UV Package Management
- **Description**: The project must use Python 3.12 and `uv` for dependency and virtual environment management.
- **Rationale**: Ensures deterministic lockfiles, fast resolution, consistent environments across development, and modern language features.
- **Provenance**: [AGENTS.md](../AGENTS.md), [0001-project-initialization.md](../decisions/0001-project-initialization.md).
- **Linked Invariants**: [INV-001](./invariants.md#inv-001-uv-and-python-312-consistency), [INV-002](./invariants.md#inv-002-zero-tooling-check-failures).

### REQ-002: Rigorous Code Quality & Static Verification
- **Description**: All codebase modifications must be verified with `ruff` (linting and formatting), `mypy` (strict static typing), and `pytest`.
- **Rationale**: Prevents regression, guarantees type safety on public and internal boundaries, and enforces high code cleanliness.
- **Provenance**: [AGENTS.md](../AGENTS.md), [0001-project-initialization.md](../decisions/0001-project-initialization.md).
- **Linked Invariants**: [INV-002](./invariants.md#inv-002-zero-tooling-check-failures).

### REQ-003: Traceable Architectural & Durable Knowledge Documentation
- **Description**: Architectural decisions must be documented in `./decisions/` and durable implementation knowledge in `./knowledge/`, kept continuously synchronized with implementation changes.
- **Rationale**: Preserves long-term project memory, prevents architectural drift, and supports autonomous agent collaboration.
- **Provenance**: [AGENTS.md](../AGENTS.md), [0001-project-initialization.md](../decisions/0001-project-initialization.md).
- **Linked Invariants**: [INV-003](./invariants.md#inv-003-knowledge-synchronization).

### REQ-004: Config Template Singleton & Derivation
- **Description**: The harness must provide a singleton service-wide config template that may be partially complete. Creating an agent derives a copied config merged with agent overrides. Creating a session derives an isolated copy of the agent's config. Complete configuration is required to initialize a session's agent.
- **Rationale**: Decouples global defaults from individual agent and conversation instances while preventing configuration mutations across active sessions.
- **Provenance**: [0002-harness-server-mvp.md](../decisions/0002-harness-server-mvp.md).
- **Linked Invariants**: [INV-004](./invariants.md#inv-004-config-completeness-invariant).

### REQ-005: Hierarchical REST API with Dual Identifier Resolution
- **Description**: The server must expose a structured REST API under `/api/v-alpha/` for agents, sessions, and threads. Entities must support identification by UUID or slug name in all path parameters.
- **Rationale**: Enables human-readable URLs for clients while retaining globally unique machine-readable keys.
- **Provenance**: [0002-harness-server-mvp.md](../decisions/0002-harness-server-mvp.md).
- **Linked Invariants**: [INV-006](./invariants.md#inv-006-slug-format-and-scope-uniqueness).

### REQ-006: Thread Redirection, Event Streaming & Status Tracking
- **Description**: `GET .../thread` without a thread ID must issue an HTTP 307 redirect to the current open thread. `GET .../thread/<T>` must stream past AG-UI events (including user input messages and agent execution events) from history followed by live events over SSE. Execution status must be retrievable via `.../thread/<T>/status`.
- **Rationale**: Allows clients to easily bind to the active conversation context, recover full history on reload or thread switching, and display real-time execution state.
- **Provenance**: [0002-harness-server-mvp.md](../decisions/0002-harness-server-mvp.md), [0003-react-web-ui.md](../decisions/0003-react-web-ui.md).
- **Linked Invariants**: [INV-005](./invariants.md#inv-005-single-open-thread-invariant), [INV-012](./invariants.md#inv-012-user-message-event-recording--replay-invariant).

### REQ-007: Safe Non-Destructive API Surface
- **Description**: The API restricts HTTP DELETE methods strictly to top-level Agent and Session hard deletion when explicitly enabled by system settings. Threads, messages, checkpoints, artifacts, and queues prohibit DELETE. Resource updates must use HTTP POST with the full replacement object to support explicit clearing of values.
- **Rationale**: Eliminates catastrophic accidental data deletion at the API boundary while providing controlled, intentional project lifecycle cleanup.
- **Provenance**: [0002-harness-server-mvp.md](../decisions/0002-harness-server-mvp.md), [0069-archive-and-delete-lifecycle.md](../decisions/0069-archive-and-delete-lifecycle.md).
- **Linked Invariants**: [INV-007](./invariants.md#inv-007-scoped-resource-deletion-invariant).

### REQ-008: Web UI with Navigation Tree, Real-Time Streaming & JSON Config Editor
- **Description**: The harness must provide a web user interface featuring:
  1. A hierarchical tree sidebar organizing Agents, Sessions, and Threads with operational status badges.
  2. A conversational workspace connecting to the SSE stream to display past messages, live streaming tokens, and tool calls.
  3. An in-browser modal for editing raw JSON configuration templates with format validation.
- **Rationale**: Provides developers and users with immediate visual control, conversational interaction, and simple configuration editing without requiring backend API tools.
- **Provenance**: [0003-react-web-ui.md](../decisions/0003-react-web-ui.md).
- **Linked Invariants**: [INV-008](./invariants.md#inv-008-ui-client-side-busy-guard).

### REQ-009: Default Session and Open Thread Automatic Creation, Zero-Prompt UX & Auto-Focus
- **Description**: Creating an entity (Agent, Session, Thread) must never prompt for a name during creation. Creating an agent immediately instantiates a default session (`name = None`), which instantiates an initial open thread (`name = None`). Creating an entity auto-selects down to the active open thread and automatically focuses the message composer input field. Entity names can be renamed later via explicit edit actions; non-empty names are displayed in the tree and breadcrumbs, falling back to full UUIDs when unset or empty.
- **Rationale**: Minimizes "time-to-typing-message" by eliminating modal prompt friction during creation while retaining optional renaming and unambiguous UUID identity.
- **Provenance**: [0003-react-web-ui.md](../decisions/0003-react-web-ui.md).
- **Linked Invariants**: [INV-009](./invariants.md#inv-009-default-session-and-open-thread-creation), [INV-010](./invariants.md#inv-010-entity-display-name-fallback).

### REQ-010: Containerized Launch Automation, Safe Service Restart & Clean Reset
- **Description**: The repository must provide multi-container orchestration (`docker-compose.yml`) and an automated launch script (`run.sh`). Running `./run.sh` must ensure services are running and open the UI in the default browser. Running `./run.sh --restart` (`-r`) must rebuild application container images (`backend`, `frontend`) and recreate running application containers to apply latest code updates while strictly preserving infrastructure services (`postgres`, `gitea`) and persistent data volumes (avoiding data deletion). Running `./run.sh --clean` (`-c`) must tear down all containers, purge persistent volumes (`postgres-data`, `gitea-data`, `backend-workspaces`) and data storages, and restart all services cleanly.
- **Rationale**: Streamlines local execution and development iteration while ensuring service updates never inadvertently wipe stored data unless explicitly requested via `--clean`.
- **Provenance**: [0003-react-web-ui.md](../decisions/0003-react-web-ui.md), [0008-git-persistence.md](../decisions/0008-git-persistence.md).
- **Linked Invariants**: [INV-007](./invariants.md#inv-007-no-resource-deletion-invariant).

### REQ-011: Inline Tree Node Renaming and Session Node Status Visibility
- **Description**: The navigation tree must support inline name editing for agents, sessions, and threads without browser modal prompts. Initiating an edit must convert the label into an editable text field and change the edit button into a tick-box-only `<Check />` accept button. In addition, Session nodes must display a small status icon reflecting the operational state (`AWAITING_USER`, `AWAITING_LLM`, `EXECUTING_TOOL`, `ERROR`) of the session's active open thread.
- **Rationale**: Eliminates modal interruptions, provides seamless in-place editing, and surfaces session-level execution status directly in the navigation tree.
- **Provenance**: [0004-inline-tree-editing-session-status.md](../decisions/0004-inline-tree-editing-session-status.md).
- **Linked Invariants**: [INV-010](./invariants.md#inv-010-entity-display-name-fallback), [INV-013](./invariants.md#inv-013-inline-tree-editing-and-session-status-invariant).

### REQ-012: Logfire Tracing with Agent, Session, and Thread Hierarchical Spans
- **Description**: The harness must integrate Pydantic Logfire for observability. Agent execution runs must generate a three-level hierarchical trace (`agent` wraps `session`, which wraps `thread`), enclosing LangGraph agent execution, model invocations, and tool runs. Store entity creation/update operations and FastAPI REST endpoints must also emit structured spans with standardized attributes. Telemetry initialization must automatically load environment variables from `.env` and provide a comprehensive `.env.template`.
- **Rationale**: Provides clear visibility into deep multi-turn agent execution, latency bottlenecks, and error states while preserving Seamus domain terminology.
- **Provenance**: [0005-logfire-integration.md](../decisions/0005-logfire-integration.md).
- **Linked Invariants**: [INV-014](./invariants.md#inv-014-hierarchical-agent-session-thread-execution-spans).

### REQ-013: External System Navigation Links & Telemetry Visibility Guard
- **Description**: The Web UI navigation panel must provide external system shortcut links pinned to the bottom of the left sidebar. The Logfire dashboard icon must link to `https://logfire-eu.pydantic.dev/filip-malczak/${LOGFIRE_SERVICE_NAME=seamus}`. The Logfire icon must only be rendered when telemetry export is active, accounting for `LOGFIRE_SEND_TO_LOGFIRE` toggles and token presence. Furthermore, health check probes to `/health` must be excluded from FastAPI tracing.
- **Rationale**: Gives users direct access to companion observability systems without manual URL management while preventing visual clutter when telemetry is disabled and avoiding probe trace spam.
- **Provenance**: [0006-external-system-links.md](../decisions/0006-external-system-links.md).
- **Linked Invariants**: [INV-015](./invariants.md#inv-015-external-system-link-visibility--telemetry-guard).

### REQ-014: AG-UI Reasoning Exposure & Multi-Turn Trace Message Alignment
- **Description**: The harness must extract reasoning content (`reasoning`, `reasoning_content`, `reasoning_details`) from OpenAI-compatible and OpenRouter model responses so `ag_ui_langgraph` emits AG-UI 1.0 `REASONING_*` events over SSE, persists them for thread replay, and surfaces a collapsible thought process block in the Web UI. Furthermore, `LangGraph` chain spans in Logfire must receive full checkpoint history in their input state so multi-turn traces display the conversation without duplicate leading user messages.
- **Rationale**: Surfaces model chain-of-thought for inspection in both the live UI and telemetry while preventing misleading duplicate user messages on multi-turn `LangGraph` spans.
- **Provenance**: [0007-agui-reasoning-and-trace-messages.md](../decisions/0007-agui-reasoning-and-trace-messages.md).
- **Linked Invariants**: [INV-016](./invariants.md#inv-016-ag-ui-reasoning-stream--multi-turn-span-message-alignment).

### REQ-015: Gitea-Backed Versioned Agent Persistence & Workspace Isolation
- **Description**: The harness must integrate Gitea (backed by PostgreSQL) as the golden source of truth for agent, session, and workspace persistence without requiring direct SQL dependencies in the Seamus backend. Each agent maps to a dedicated Gitea organization (`agent-{agent_id.hex}`) hosting a baseline Git repository (`agent`) with a `main` branch storing base configuration (`agent/config/config.json`) and empty data baseline. Each session creates a dedicated Git repository (`session-{session_id}`) forked from `agent` (or from parent session repos during branching), executing on the `main` branch, storing session configuration and threads metadata in `agent/config/config.json`, and thread state (AG-UI event history, LangGraph checkpoints/writes/blobs, and human-readable messages) under `agent/state/threads/{thread_id}/`. Changes to `data/` and `agent/state/` must be committed on every LangGraph checkpoint (`checkpoint:` commits), thread event updates committed on turn completion (`state:` commits), and configuration directory changes committed on updates (`config:` commits). On server restart, `HarnessStore` must hydrate agents, sessions, and thread events directly by querying Gitea organizations matching `agent-*` (ignoring prefixed/archived orgs) and their contained repositories, and `GitCheckpointSaver` must restore checkpoints from disk so conversation memory and HITL state resume seamlessly.
- **Rationale**: Guarantees all agent modifications, conversation events, and execution graph states are Git-versioned, isolates agent tools from configuration and Git internals, and ensures persistent state without external SQL database requirements in the harness backend.
- **Provenance**: [0008-git-persistence.md](../decisions/0008-git-persistence.md), [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md).
- **Linked Invariants**: [INV-017](./invariants.md#inv-017-git-tracked-agent-workspace--config-boundary), [INV-018](./invariants.md#inv-018-atomic-checkpoint-data-persistence).

### REQ-016: UI Markdown Rendering
- **Description**: All conversation messages (both user and assistant) must be assumed to be Markdown and rendered in the browser using a unified Markdown rendering pipeline. The renderer must support GitHub Flavored Markdown (tables, task lists, strikethrough, autolinks), ensure external links open in a new tab safely (`target="_blank"` with `rel="noopener noreferrer"`), provide copy-to-clipboard functionality on fenced code blocks with language badges, protect chat bubble layouts from table overflows via horizontal scrolling, and adapt typography contrasts cleanly between user and assistant message bubble themes.
- **Rationale**: Agents and human developers exchange formatted text, code snippets, lists, and tables. Rendering messages as Markdown provides a clear, rich, developer-friendly interface while preventing code block and layout breakage.
- **Provenance**: [0009-ui-markdown-renderer.md](../decisions/0009-ui-markdown-renderer.md).
- **Linked Invariants**: [INV-019](./invariants.md#inv-019-client-side-markdown-rendering--content-safety).

### REQ-017: Containerized OpenSandbox Execution & Operational Directory Mount
- **Description**: Agent file operations and shell execution must run inside an isolated OpenSandbox container via `langchain-sandbox-opensandbox` (`SeamusOpenSandboxBackend`) connected to a locally hosted `opensandbox-server` running in its own Docker Compose container (with `/var/run/docker.sock` mounted). Authentication with `opensandbox-server` must use a runtime-autogenerated API key never exposed to users. Containers run using a dedicated first-party developer image (`seamus-sandbox:latest` based on Ubuntu 24.04 with Python 3, Astral `uv`, Node.js, npm, Git, and build essentials) with declarative metadata at `/etc/seamus-sandbox.json`, customizable per agent/session via `sandbox_image` in `AgentConfig` or globally via `OPENSANDBOX_IMAGE`. Only the session's Git-tracked `<workspace>/data/` directory must be mounted into the sandbox container at `/workspace`, and the agent's system prompt must explicitly instruct the agent that `/workspace` is its persistent Git-tracked operational directory while all other sandbox paths are transient.
- **Rationale**: Isolates untrusted code and command execution from the backend service while preserving seamless Git-backed checkpoint persistence for files in `/workspace`, providing a complete out-of-the-box developer runtime, and protecting `agent/config/`, `agent/state/`, and `.git/`.
- **Provenance**: [0010-opensandbox-filesystem-sandboxing.md](../decisions/0010-opensandbox-filesystem-sandboxing.md), [0043-dedicated-developer-sandbox-image.md](../decisions/0043-dedicated-developer-sandbox-image.md).
- **Linked Invariants**: [INV-017](./invariants.md#inv-017-git-tracked-agent-workspace--config-boundary), [INV-020](./invariants.md#inv-020-runtime-managed-opensandbox-authentication).

### REQ-018: DeepAgent Inspection Console & Branch State Provenance
- **Description**: The harness must provide an agent inspection endpoint (`/api/v-alpha/agent/{agent}/session/{session}/inspect`) and UI tab (`[Inspector]`) surfacing the agent state as of its latest inference run. The inspector report must decompose system prompts (composite, sandbox scaffolding, and custom additions), list registered tools with their input JSON argument schemas and execution backends, display model and inference parameters with credentials redacted, surface Gitea branch and commit SHA provenance, and list message trajectory turns and workspace files.
- **Rationale**: Developers require immediate visibility into how a DeepAgent is configured and acting on a specific Git branch to verify instructions and tool schemas without digging through raw Git JSON blobs.
- **Provenance**: [0011-agent-inspector.md](../decisions/0011-agent-inspector.md).
- **Linked Invariants**: [INV-021](./invariants.md#inv-021-agent-inspection-and-credential-redaction).

### REQ-019: Gitea Sync PRs and Thread Acceptance Lifecycle
- **Description**: The UI must not provide explicit manual controls to open or spawn threads. When a session starts, the harness must open an automated Sync PR in Gitea from `session/{session_id}` to `main`. The thread acceptance action button is hosted in the dedicated "Changes" view alongside the visual diff of the Sync PR. Accepting a thread closes the active thread, approves and merges the session's active Sync PR into `main`, spawns a new open thread on the same session branch, and opens a new Sync PR to `main`.
- **Rationale**: Replaces ad-hoc manual thread opening with a rigorous human-in-the-loop acceptance workflow that automatically merges validated thread outputs into the base repository branch while keeping subsequent work in clean isolated Sync PR cycles.
- **Provenance**: [0012-sync-prs-and-thread-accept.md](../decisions/0012-sync-prs-and-thread-accept.md), [0015-session-changes-diff-tab.md](../decisions/0015-session-changes-diff-tab.md).
- **Linked Invariants**: [INV-022](./invariants.md#inv-022-thread-acceptance-and-sync-pr-lifecycle), [INV-024](./invariants.md#inv-024-session-changes-diff-and-acceptance-placement).

### REQ-020: Tool Call Lifecycle Visibility & Accurate UI Stream Rendering
- **Description**: The Web UI must track and render the full lifecycle of agent tool calls across distinct states (`Pending`, `WIP`, `Done`, and `Failed`), displaying the actual tool name, parsed arguments, and execution result. Tool results transmitted in `TOOL_CALL_RESULT.content` and `MESSAGES_SNAPSHOT` must be accurately extracted and rendered without being lost or remaining stuck in the `Running` state.
- **Rationale**: Eliminates developer blind spots during tool execution by providing unambiguous visual progression and output inspection for sandbox operations.
- **Provenance**: [0013-tool-call-lifecycle-ui.md](../decisions/0013-tool-call-lifecycle-ui.md).
- **Linked Invariants**: [INV-023](./invariants.md#inv-023-tool-call-lifecycle-and-state-representation).

### REQ-021: Sync PR Diff Inspection and Changes Tab
- **Description**: The harness must provide an endpoint `GET /api/v-alpha/agent/{agent}/session/{session}/diff` returning the active Sync PR metadata and raw unified diff. The Web UI main panel must provide a "Changes" tab next to "Inspector" rendering the diff with `@pierre/diffs`, offering a unified/split toggle and hosting the relocated thread "Accept" button.
- **Rationale**: Empowers users to inspect cumulative workspace changes in the Sync PR prior to merging them into `main`.
- **Provenance**: [0015-session-changes-diff-tab.md](../decisions/0015-session-changes-diff-tab.md).
- **Linked Invariants**: [INV-022](./invariants.md#inv-022-thread-acceptance-and-sync-pr-lifecycle), [INV-024](./invariants.md#inv-024-session-changes-diff-and-acceptance-placement).

### REQ-022: Restrict Sync PRs and Thread Acceptance to data/ Deliverables
- **Description**: Reviewable Sync PR diffs must exclusively contain file modifications under `data/`, filtering out `agent/config/**` and `agent/state/**`. Thread acceptance merging must execute a data-scoped Git merge into `main` that preserves the base agent configuration and clean state on `main` without pollution or collision from session configuration or thread checkpoints, recording the PR merge in Gitea via `manually-merged`.
- **Rationale**: The repository's base branch (`main`) must solely represent verified, clean agent deliverables across sessions, preventing session configuration leaks and concurrent merge conflicts.
- **Provenance**: [0016-sync-pr-data-scope.md](../decisions/0016-sync-pr-data-scope.md).
- **Linked Invariants**: [INV-025](./invariants.md#inv-025-scope-sync-prs-and-thread-acceptance-merges-to-data-deliverables).

### REQ-023: Dynamic LMXML Structured System Prompt Architecture
- **Description**: The harness must format all agent system prompts in deterministic, structured XML using `lmxml`, assembling identity, sandbox workspace boundaries (`/workspace` persistence vs. transient paths), coding discipline, tool usage rules, communication style, and user custom instructions. System prompt generation must evaluate dynamically per inference turn via `DynamicSystemPromptMiddleware` to incorporate live turn context without requiring graph re-compilation.
- **Rationale**: Structured XML prompting dramatically increases model adherence to operating boundaries, tool discipline, and minimal change policies across all model families, while per-inference evaluation enables runtime context adaptation.
- **Provenance**: [0018-dynamic-system-prompt-architecture.md](../decisions/0018-dynamic-system-prompt-architecture.md).
- **Linked Invariants**: [INV-027](./invariants.md#inv-027-LMXML-dynamic-system-prompt-assembly).

### REQ-024: Agent Personas and Baseline Archetypes
- **Description**: The harness must support an extensible architecture for agent personas, with immediate near-term focus on the `Coder` persona to support self-hosting / dogfooding development, while supporting custom persona registration in the long term. Personas establish baseline `<identity>`, domain background, and tool catalog (exact rules for persona switching/inheritance across sessions remain TBD).
- **Rationale**: Prepares Seamus for multi-domain autonomous workflows while prioritizing autonomous coding for Seamus self-development.
- **Provenance**: [0019-threads-modes-personas-architecture.md](../decisions/0019-threads-modes-personas-architecture.md), [threads_modes_personas.md](./threads_modes_personas.md).

### REQ-025: Operational Modes and Thread Transition Triggers
- **Description**: The harness must support an open, extensible set of operational execution modes (such as `plan`, `chat`, `act`, `analyse`, and a planned classifier-based `routing` mode) that dictate interaction posture, prompt framing, and workspace mutability. Operational mode is a first-class property of `AgentConfig` (`AgentConfig.mode`), defaulting to `plan` (discuss phase), inherited from configuration templates to agents and down to sessions, and configurable on the session level. Switching operational modes within a session must deterministically update `session.config.mode`, persist the configuration to Git, and close the active thread to open a fresh thread (reusing an empty open thread in place). Modes also define internal thread-opening triggers (e.g. transitioning across `discuss` -> `make` -> `execute` phases in `plan` mode).
- **Rationale**: Cleanly isolates exploratory planning and conversational scratchpads from execution trajectories and Git Sync PR diffs, while allowing purpose-built agents and sessions to configure their operational posture upfront.
- **Provenance**: [0019-threads-modes-personas-architecture.md](../decisions/0019-threads-modes-personas-architecture.md), [0030-operational-modes-and-plan-mode.md](../decisions/0030-operational-modes-and-plan-mode.md), [0032-operational-mode-in-agent-config-and-defaults.md](../decisions/0032-operational-mode-in-agent-config-and-defaults.md), [threads_modes_personas.md](./threads_modes_personas.md).
- **Linked Invariants**: [INV-028](./invariants.md#inv-028-mode-transition-thread-spawning-boundary).

### REQ-026: Exact Turn-Level Session Branching and Lineage Provenance
- **Description**: Users must be able to branch off any completed assistant message in a session ($S_1$) to create a new parallel session ($S_2$) under the same parent agent. $S_2$ must inherit the conversation history up to the end of that specific turn, create Git branch `session/{new_id}` originating from that exact turn's commit, and open a new Gitea Sync PR to `main`. $S_2$ must record its origin in `provenance` and surface a one-click navigation link to $S_1$ in the UI, while $S_1$ remains unaffected. The system must track cumulative branch lineage across recursive branching cascades ($S_1 \to S_2 \to S_3$), rendering inline provenance separators at each historical branch point. Branching is also permitted from `KILLED` and `FAILED` sessions to provide a clean manual retry protocol. Furthermore:
  - **Tool-Execution Branching & Inference Retry**: Users can branch immediately after completed tool calls in an assistant turn (`retry_inference=True`), which slices event history right after the tool results (`TOOL_CALL_RESULT`), copies checkpoint state, and triggers background turn inference in the child session.
  - **User Message Branching**: Clicking branch on a user message branches from the latest prior assistant bubble and immediately dispatches the user message prompt into the newly spawned session (or creates a fresh session if no prior assistant bubble exists).
- **Rationale**: Enables unconstrained experimentation and native manual retry from known good states without modifying earlier session trajectories.
- **Provenance**: [0022-branching-out-and-session-lifecycle.md](../decisions/0022-branching-out-and-session-lifecycle.md).
- **Linked Invariants**: [INV-030](./invariants.md#inv-030-session-branching-turn-isolation--provenance-tracking).

### REQ-027: Terminal Session Lifecycle States and Teardown Guard
- **Description**: Sessions must be governed by an explicit `SessionStatus` lifecycle state (`ACTIVE`, `KILLED`, `FAILED`). Transitioning to `KILLED` (manual user action) or `FAILED` (unhandled execution exception or timeout) must permanently lock the session against further message inputs or thread creation, tear down running background tasks and OpenSandbox container backends, and close any active Gitea Sync PR. Terminal sessions remain readable and branchable for retry. Killing a session during active tool execution must append interrupted `TOOL_CALL_RESULT` events (`is_error=True`) and a `RUN_ERROR` event to ensure tool calls do not remain in WIP state, set thread status to `ERROR`, and ensure the composer send button returns to disabled non-spinner status. The kill action must not be available for sessions that are already errored.
- **Rationale**: Prevents corruption from continuation on broken state and ensures immediate container and PR resource reclamation.
- **Provenance**: [0022-branching-out-and-session-lifecycle.md](../decisions/0022-branching-out-and-session-lifecycle.md).
- **Linked Invariants**: [INV-029](./invariants.md#inv-029-session-terminal-immutability--resource-teardown).

### REQ-028: Automated Continuous Integration via GitHub Actions
- **Description**: The repository must maintain an automated continuous integration pipeline in `.github/workflows/ci.yml` running on every commit (push and pull request). The workflow must enforce Python code formatting (`ruff format --check`), linting (`ruff check`), strict type checking (`mypy`), frontend TypeScript compilation and Vite bundling (`npm run build` in `ui/`), and dual parallel pytest execution on Linux (`ubuntu-latest`): one Docker-enabled runner exercising Gitea container persistence, and one fast in-memory runner (`SEAMUS_TEST_IN_MEMORY=true`) verifying unit isolation. Cross-platform support for macOS and Windows runners is tracked as technical debt.
- **Rationale**: Eliminates manual verification friction, prevents regressions, and guarantees that formatting, typing, testing, and UI compilation invariants are verified continuously on push and pull requests.
- **Provenance**: [0023-github-actions-ci-pipeline.md](../decisions/0023-github-actions-ci-pipeline.md).
- **Linked Invariants**: [INV-002](./invariants.md#inv-002-zero-tooling-check-failures).

### REQ-029: Task Planning, Progress Tracking, and TodoList Middleware Integration
- **Description**: The harness must integrate `TodoListMiddleware` into DeepAgent instantiation across all model providers. Agents must be equipped with the `write_todos` tool to decompose complex tasks into explicit steps and track progress in `PlanningState` (`pending`, `in_progress`, `completed`). Task planning guidelines (`WRITE_TODOS_SYSTEM_PROMPT`) must be appended cleanly to the dynamic LMXML system prompt generated by `DynamicSystemPromptMiddleware`. The active todo task list and tool schema must be exposed via the Agent Inspector backend and rendered in a dedicated UI tab.
- **Rationale**: Equips autonomous agents with structured task decomposition and real-time state tracking, prevents context wandering on multi-step workflows, and provides operators with full visibility into the agent's internal progress.
- **Provenance**: [0025-todo-list-middleware.md](../decisions/0025-todo-list-middleware.md).
- **Linked Invariants**: [INV-033](./invariants.md#inv-033-configurable-todo-planning-and-system-prompt-composition).

### REQ-032: UI URL State Synchronization, Live Refresh, and Verbose Error Diagnostics
- **Description**: The Web UI must default to a 1:2 sidebar-to-chat split ratio (`0.3333`), provide both structured Form and Raw JSON editing modes in `ConfigModal`, synchronize the active agent, session, thread, and main panel tab with URL query parameters (`?agent=...&session=...&thread=...&tab=...`), automatically refresh the Changes diff view and sidebar entity tree during and after active execution turns, and present unhandled execution errors in an expandable diagnostic panel backed by `error_type` and `traceback` fields in `RUN_ERROR` events.
- **Rationale**: Eliminates manual refresh and raw JSON configuration friction, enables shareable deep links and browser history navigation, and provides immediate in-UI failure diagnostics.
- **Provenance**: [0028-ui-ux-ergonomics-and-url-state.md](../decisions/0028-ui-ux-ergonomics-and-url-state.md).
- **Linked Invariants**: [INV-039](./invariants.md#inv-039-verbose-run_error-event-persistence--ui-state-synchronization).

### REQ-033: Mature A2UI Subset Artifact Model, Opinionated Persistence, and Atomic Generation
- **Description**: The harness must support interactive artifacts using an A2UI v0.9 declarative UI subset (`body.json`) persisted under `<session_dir>/artifacts/<family>/<uuid>/`, mounted read-only into OpenSandbox as `/artifacts/`, and committed to Git on session branches. Artifact instances must contain `manifest.json` (typed `ArtifactManifest` configuring exposition, blocking cadence, commentability, and button whitelist), `body.json` (A2UI basic component sequence), `state.json` (tracking `dataModel` and `clicksLeft`), `closed.marker` (presence indicates closed status), and `/interactions/<button_id>.json` (evaluated context written on button clicks). Custom artifact generation via `make_artifact` must validate the proposed component hierarchy and manifest against A2UI surface rendering rules prior to persistence; invalid surfaces must be rejected with errors and explicitly not stored. Component trees are loosely parsed and normalized prior to validation (auto-assigning missing IDs, mapping type aliases such as `"type"` or `"component_type"`, inferring component types from properties, synthesizing child `Text` for buttons, adapting `Card` containers, auto-declaring manifest buttons, and auto-synthesizing an enclosing root `Column` container if `id="root"` is missing); when mutations occur, an educational mutation log is returned to the agent in the `make_artifact` response. Component trees omitting an explicit `id="root"` or containing disconnected top-level components also return static structure warnings. Inquiry and UI generation tools must be atomic (`make_artifact`, `make_questionnaire`, `make_form`, `make_plan`). The harness must support Human-In-The-Loop suspension via `wait_for_click` and deliver button clicks arriving after assistant messages via `<SYNTHETIC MESSAGE INDICATOR>` notifications. Closed artifacts in the Changes tab rendered mode must be locked and non-editable. Platform skills must be bundled at `src/seamus/skills/bundled/` and mounted read-only at `/skills/bundled` with highest precedence.
- **Rationale**: Enables agents to collect structured human feedback, design choices, or plan approvals via rich declarative UI components while maintaining strict sandbox isolation, Git provenance, and preventing minor syntax deviations or missing root definitions from causing costly LLM retries or blank panels.
- **Provenance**: [0029-SUPERSEDED-a2ui-questionnaire-artifacts.md](../decisions/0029-SUPERSEDED-a2ui-questionnaire-artifacts.md), [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md), [0034-mature-a2ui-artifacts-model.md](../decisions/0034-mature-a2ui-artifacts-model.md), [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md), [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md), [0039-loose-artifact-normalization-and-mutation-log.md](../decisions/0039-loose-artifact-normalization-and-mutation-log.md), [artifacts.md](./artifacts.md).
- **Linked Invariants**: [INV-040](./invariants.md#inv-040-artifact-hierarchy-read-only-sandboxing-and-atomic-interaction-lifecycle).

### REQ-034: Operational Modes, Multi-Phase Plan Lifecycle, Tabbed Plan Artifacts, and Recursion Limit
- **Description**: The harness must formalize operational execution modes with `chat` and `plan` (with phases `discuss`, `make`, `execute`), dynamic tool provisioning (`make_questionnaire`, `make_form`, `make_plan`, `wait_for_click`, `discard`), non-blocking tabbed plan artifacts rendered as A2UI components alongside Changes with canonical `plan.md` Markdown persistence and inline commenting, flexible workspace sandboxing (read-write `/workspace` in `discuss` allowing unconstrained notes/specs layout; read-only `/workspace` during `make`), empty thread reuse upon mode switches or thread creation, left-aligned mode/phase thread badges (`<icon><label><ID/name>`), and elevated LangGraph recursion limit (`DEFAULT_RECURSION_LIMIT = 250`, overridable via `SEAMUS_RECURSION_LIMIT`) to support long autonomous thinking and tool sequences.
- **Rationale**: Protects production workspaces from unreviewed changes during plan formulation, structures complex goals into phased planning with interactive A2UI plan surfaces, avoids orphaned empty threads, and prevents premature recursion errors on lengthy agent reasoning.
- **Provenance**: [0019-threads-modes-personas-architecture.md](../decisions/0019-threads-modes-personas-architecture.md), [0030-operational-modes-and-plan-mode.md](../decisions/0030-operational-modes-and-plan-mode.md), [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md), [0033-decouple-plans-and-submissions-from-a2ui.md](../decisions/0033-decouple-plans-and-submissions-from-a2ui.md), [0034-mature-a2ui-artifacts-model.md](../decisions/0034-mature-a2ui-artifacts-model.md), [threads_modes_personas.md](./threads_modes_personas.md), [artifacts.md](./artifacts.md).
- **Linked Invariants**: [INV-005](./invariants.md#inv-005-single-open-thread-invariant), [INV-028](./invariants.md#inv-028-mode-transition-thread-spawning-boundary), [INV-041](./invariants.md#inv-041-operational-mode-mount-policy-non-blocking-tabbed-plans-and-recursion-limit).

### REQ-035: OpenBao Secrets Vault Integration, Per-Inference Version Watching, and Checkpoint Explosion
- **Description**: The system must integrate OpenBao (KV v2 at `secret/`) in Docker Compose with an auxiliary initialization/unsealing service (`openbao-init`), support symbolic string secret references (`${secret('/path')}` and `${secret(path='/path', field='value')}` with `field` defaulting to `'value'` and `version` disallowed in user configs) across `AgentConfig`, `InferenceConfig`, and `ConfigTemplate`, evaluate secrets exclusively in memory, watch for newer secret versions per inference (`refresh_secrets` / `refresh_secrets_sync`) and auto-reload when `current_version > loaded_version`, explode secret expressions to `${secret(path='/...', field='...', version=N)}` in `agent/config/config.json` on checkpoint commits while keeping live in-memory session configs unversioned, expose a link to OpenBao's token login page in the navigation sidebar footer, and provide a `Secrets` tab in System Settings for listing/adding secrets and revealing the OpenBao login token.
- **Rationale**: Prevents cleartext credentials from ever being committed to Git while enabling zero-downtime secret rotation across active sessions and recording exact secret version provenance at every checkpoint for future time-travel reproducibility.
- **Provenance**: [0041-openbao-secrets-vault-integration.md](../decisions/0041-openbao-secrets-vault-integration.md).
- **Linked Invariants**: [INV-042](./invariants.md#inv-042-in-memory-secret-evaluation-per-inference-version-watching-and-checkpoint-explosion).

### REQ-036: Mount External Git Repositories into Agent Sandboxes with Multi-Tier Mirroring and Dual-Index Persistence
- **Description**: The system must allow users to configure an arbitrary number of external Git repositories in `AgentConfig`, `SessionConfig`, and `ConfigTemplate` using `ExternalRepositoryConfig` (defining `id`, `url`, `branch`, and optional OpenBao secret reference `credentials_ref`). Repositories follow a multi-tier Gitea topology: a system-wide read-only downstream pull mirror in the `mirrors` organization (`mirrors/project-{project_name}-{url_hash_8}` with automatic sync every 10m), and a dedicated writable session-specific repository in the agent's organization (`agent-{agent_id.hex}/project-{project_name}-{url_hash_8}-{session_hash_8}`) forked from the mirror (or parent session mount fork during session branching). Derived hashes strictly follow an 8-character convention (`sha256(canonical_url)[:8]`, `session_id.hex[:8]`). Repositories are cloned from the session-specific fork into OpenSandbox containers under `/projects/{mount_name}` (with mount names derived from URL trailing components, disambiguating collisions by appending `_0`, `_1`, ... to all colliding names). Agents inside `/projects/{mount_name}` retain standard, full Git capabilities (`git status`, `git diff`, `git add`, `git commit`, `git branch`) on the configured branch (`repo_config.branch`). Seamus automated filesystem checkpointing must persist snapshots directly to the session-specific fork in Gitea under `refs/seamus/checkpoints/{session_id}/{checkpoint_id}` and visible branches `refs/heads/seamus/checkpoints/...` and `refs/heads/seamus/semantic/...` using a dual-index architecture (alternate out-of-tree index for working-tree snapshots, capturing `staged_tree` via `git write-tree` against `.git/index`) without polluting upstream mirrors or semantic project Git history. Project snapshots are pushed to Gitea before the agent repository checkpoint is committed, recording snapshot SHAs in `agent/state/external_checkpoints.json`. Session branching restores exact historical state (semantic `HEAD`, staged index, and working tree). Unmounting and remounting a repository discards uncommitted changes, starting clean from the project repository's configured branch (`repo_config.branch`, e.g. `master` or `main`).
- **Rationale**: Enables agents to work directly on existing, multi-repository codebases with fully functional Git workflows while guaranteeing strict sandbox isolation, multi-tier mirror/fork decoupling, non-intrusive checkpointing, credential security via OpenBao, and exact time-travel reproducibility.
- **Provenance**: [0042-mount-external-git-repositories.md](../decisions/0042-mount-external-git-repositories.md), [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md).
- **Linked Invariants**: [INV-043](./invariants.md#inv-043-external-git-repository-sandbox-isolation-dual-index-persistence-and-credential-safety), [INV-044](./invariants.md#inv-044-multi-repository-checkpoint-ordering-atomic-manifest-commit-and-exact-historical-restoration), [INV-045](./invariants.md#inv-045-ephemeral-working-tree-semantics-across-repository-unmountremount).

### REQ-037: Real-Time Interactive Web Terminal & Shell Emulator for Agent Sandbox
- **Description**: The system must provide an interactive, real-time browser-based terminal emulator inside the Seamus Web UI alongside Chat, Inspector, and Changes. The terminal connects to the session's active OpenSandbox container, streaming stdout and stderr chunks in real time via Server-Sent Events (`POST /agent/{agent_id}/session/{session_id}/terminal/stream`). It supports client-side command interruption (`AbortController`), command history navigation (`↑`/`↓`), quick action shortcuts (`ls -la`, `git status`, `pwd`, etc.), buffer clearing (`Ctrl+L`), and tracks dynamic working directory transitions across `cd` commands (`__SEAMUS_CWD__=$(pwd)` sentinel) while preserving command exit codes.
- **Rationale**: Eliminates the need for developers to find container IDs on the Docker host (`docker exec -it sandbox-... bash`) to inspect running processes, check installed tools, examine mounted volumes, test commands, or diagnose environment state. Real-time streaming guarantees immediate visibility into verbose builds, tests, and scripts without waiting for command termination.
- **Provenance**: [0044-interactive-web-terminal.md](../decisions/0044-interactive-web-terminal.md), `src/seamus/harness/runner.py`, `ui/src/components/TerminalView.tsx`.
- **Linked Invariants**: [INV-046](./invariants.md#inv-046-real-time-sandbox-terminal-streaming-and-working-directory-continuity).


### REQ-038: Ollama Local Model Provider Support & Active Model Execution Management
- **Description**: The system must provide first-class support for Ollama as a local model inference provider (`InferenceFormat.OLLAMA` or local endpoint port `11434`), allowing agents to execute without mandatory API keys. When targeting an Ollama instance, the harness must perform an HTTP healthcheck to verify that the Ollama daemon is running (supporting both host-managed daemons and the containerized `ollama` service in `docker-compose.yml` with candidate URL fallback probing), actively verify/load the target model into memory via `POST /api/generate`, and automatically pull missing models (`POST /api/pull`) when missing before initiating agent execution, failing fast with informative diagnostics if Ollama is unreachable.
- **Rationale**: Enables private, offline, and zero-cost local LLM development workflows while actively managing model loading so agents do not fail due to uninitialized or missing local models.
- **Provenance**: [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md), `src/seamus/config/models.py`, `src/seamus/harness/runner.py`, `docker-compose.yml`, `ui/src/components/ConfigModal.tsx`.
- **Linked Invariants**: [INV-048](./invariants.md#inv-048-ollama-healthcheck-and-active-model-execution-management).

### REQ-039: Non-Agentic Daemons & Geometric Stepback Thread/Session Naming
- **Description**: The system must support non-agentic daemons (one-shot LLM invocations using plain `Instructions: ... Input: ... Output:` prefill prompts) configured per-agent under `agent_config.daemons.naming` (with `enabled`, optional `provider` inheriting the agent's main inference configuration, and explicit mandatory `model` when enabled; `enabled: false` with pre-configured details is valid). The harness must count full completed user/assistant exchanges (from user input to assistant text completion or blocking artifact moment, rounding down to exclude in-progress turns) and trigger naming on a geometric stepback schedule ($N \in \{2^k - 1 \mid k \ge 1\} = \{1, 3, 7, 15, \dots\}$). Thread naming runs per-thread, while session naming runs for multi-thread sessions based on aggregate session exchanges across all threads (with single-thread sessions mirroring the thread slug, sans conflicts). Entity slugs are stored using a parallel slug model (`custom_name` prioritized over `daemon_name`, falling back automatically when custom names are cleared). LLM outputs are defensively cleaned via preemptive loose parsing (`parse_loose_slug`) to unwrap markdown code fences, quotes, blockquotes, and label prefixes.
- **Rationale**: Provides automatic, human-readable slug generation using fast, cheap models without the performance and latency overhead of full agent loops, while guaranteeing that manual user customizations are strictly preserved.
- **Provenance**: [0046-daemons-naming.md](../decisions/0046-daemons-naming.md), `src/seamus/harness/daemons/`.
- **Linked Invariants**: [INV-049](./invariants.md#inv-049-non-agentic-daemon-execution-geometric-stepback-and-parallel-slug-priority).

### REQ-040: Deterministic Agent Slug Generation via Coolname
- **Description**: When an agent is created, a URL-safe slug must be generated deterministically using `coolname` (e.g. `sticky-grinning-skua-of-camouflage`). The agent entity adopts the parallel slug model where `custom_name` takes precedence over `generated_name`, and clearing `custom_name` automatically falls back to `generated_name`. Slug uniqueness is strictly enforced across registered agents upon creation and updates.
- **Rationale**: Ensures every agent has a readable, friendly, URL-safe identifier out-of-the-box without requiring manual naming, while preserving full user customization and seamless fallback.
- **Provenance**: [0046-daemons-naming.md](../decisions/0046-daemons-naming.md), `src/seamus/domain/entities.py`, `src/seamus/harness/store.py`.
- **Linked Invariants**: [INV-050](./invariants.md#inv-050-deterministic-agent-slug-generation-and-parallel-fallback).

### REQ-041: Configuration Model and UI Symmetry Across Scopes
- **Description**: Configuration definitions and UI modal editing interfaces must maintain an identical shape across `ConfigTemplate`, `AgentConfig`, and `SessionConfig`. All three scopes must provide access to `rules_patterns`, `repositories`, `inference`, `mode`, `system_prompt`, `todo_implementation`, `skills_implementation`, `thread_message_overlap`, `sandbox_image`, and `daemons`. Config templates are permitted to remain partially complete (e.g. omitting API keys or base URLs), but must conform to the unified configuration schema.
- **Rationale**: Eliminates cognitive friction and schema divergence between service-wide templates, agent defaults, and active session overrides.
- **Provenance**: [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md), `src/seamus/config/models.py`, `ui/src/components/ConfigModal.tsx`.
- **Linked Invariants**: [INV-051](./invariants.md#inv-051-configuration-model-and-ui-symmetry-across-scopes).

### REQ-042: Dynamic Workspace and Project Context Discovery and LMXML Prompt Injection
- **Description**: The agent harness must dynamically evaluate configurable glob patterns (`rules_patterns`, defaulting to `["AGENTS.md", ".seamus/rules/**"]`) prior to model turns across `/workspace` and mounted external repositories (`/projects/{mount_name}` in the order configured in `session.config.repositories`). Regular files matching the patterns must be read as UTF-8 (skipping `.git/`, binary files, and files > 1 MB) and injected into the dynamic system prompt as `<discovered_context>`, sorted alphabetically per wildcard pattern with earliest matches preserved on duplicates. If no context files match, the section is completely omitted.
- **Rationale**: Keeps agents synchronized with repository-level rules and guidelines dynamically and deterministically without confusing static project rules with mutable agent memory.
- **Provenance**: [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md), `src/seamus/harness/prompt.py`, `src/seamus/harness/runner.py`.
- **Linked Invariants**: [INV-052](./invariants.md#inv-052-dynamic-workspace-and-project-context-discovery-and-LMXML-injection).

### REQ-043: Native LMXML Skills System with Explicit Load/Unload Tools
- **Description**: The harness must support a native skills engine based on dynamic LMXML prompt structures (`<skills><available_skills>...</available_skills><active_skills>...</active_skills><guidelines>...</guidelines></skills>`) and explicit agent tools (`load_skill`, `unload_skill`). Skill discovery and layer precedence ([INV-035](./invariants.md#inv-035-skills-precedence-hierarchy)) must be strictly implementation-agnostic across `seamus`, `deepagents`, and the Inspector. Frontmatter must be parsed resiliently without failing on unquoted colons, braces, or multiline descriptions. Active skills must be scoped to the conversation thread (`thread.active_skills`), ensuring persistence within a thread while resetting cleanly on mode and thread transitions. Declared `allowed_tools` must be dynamically gated until the corresponding skill is loaded.
- **Rationale**: Replaces DeepAgents' rigid system prompt string appending, implicit tool snooping, and strict PyYAML frontmatter parsing with explicit agent context window management and structured LMXML.
- **Provenance**: [0048-native-lmxml-skills-system.md](../decisions/0048-native-lmxml-skills-system.md), `src/seamus/harness/skills.py`, `src/seamus/harness/prompt.py`.
- **Linked Invariants**: [INV-035](./invariants.md#inv-035-skills-precedence-hierarchy), [INV-053](./invariants.md#inv-053-pure-tag-structure-for-LMXML-skills-serialization), [INV-054](./invariants.md#inv-054-thread-scoped-active-skills-lifecycle).

### REQ-044: Web Search Capability & Enum Configuration Guard
- **Description**: The agent harness must provide a discrete web search and page content extraction toolset (`web_search`, `fetch_web_page`) powered by DuckDuckGo (`ddgs`), operating without external API keys or credentials. The capability must be guarded by an enum configuration property (`web_search: "none" | "duckduckgo"` on `AgentConfig`), defaulting to `"duckduckgo"`. When set to `"none"`, web search tools must be excluded from agent tool binding, omitted from LLM request tool schemas, and hidden from the Inspector. When set to `"duckduckgo"`, both tools are available and surfaced under backend `"web"`.
- **Rationale**: Empowers agents with real-time web documentation and article extraction capabilities with zero setup friction while providing full operational control to disable web queries per template, agent, or session.
- **Provenance**: [0050-web-search-tool.md](../decisions/0050-web-search-tool.md), `src/seamus/harness/web_search.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/inspector.py`.
- **Linked Invariants**: [INV-055](./invariants.md#inv-055-web-search-capability-guard-and-dynamic-tool-suppression).

### REQ-045: Chat Bubble Timestamps and Autonomous Sequence Indexing
- **Description**: All conversation message bubbles rendered in the Web UI must display per-bubble timestamps formatted with seconds precision (`HH:MM:SS`), accompanied by full date/time tooltips on hover. When consecutive turns or bubbles by the same role form a streak exceeding `BUBBLE_SEQUENCE_THRESHOLD` (default 5, configurable), each bubble in that streak must display a 1-based sequence index badge (`#1`, `#2`, ..., `#N`) at its top-left corner (or in the message header if text content is absent, such as for pure tool calls). Thread transitions and synthetic events act as strict streak boundaries.
- **Rationale**: Provides clear visibility into how long an agent has been operating autonomously across multi-turn execution streaks and how much time elapsed per step.
- **Provenance**: [0051-chat-bubble-timestamps-and-sequence-indexing.md](../decisions/0051-chat-bubble-timestamps-and-sequence-indexing.md), `ui/src/components/MessageItem.tsx`, `ui/src/components/ChatArea.tsx`, `ui/src/utils/sequence.ts`.
- **Linked Invariants**: [INV-056](./invariants.md#inv-056-chat-bubble-timestamps-and-autonomous-sequence-indexing).

### REQ-046: Adaptive UI (A2UI) v1.0 Specification Upgrade & Strict UAX #31 Identifier Validation
- **Description**: The A2UI artifact subsystem and frontend renderer must conform to the official A2UI v1.0 specification. Outbound event envelopes must declare version `"1.0"`. All component IDs in declarative surfaces (`body.json`) must strictly adhere to Unicode Standard Annex #31 (UAX #31) identifier syntax (`c_id.isidentifier()`). Normalization routines must automatically convert non-identifier characters (such as hyphens) into underscores, deduplicate ID collisions, and remap all structural and action references. Server-side validation must reject invalid component IDs with explicit failure diagnostics. Text components must restrict variants to `"caption"` and `"body"`, with heading variants (`h1`-`h5`) automatically transformed into markdown headings (`#`, `##`, etc.). Built-in builders and interactive button actions must use snake_case identifiers (`submit_btn`, `review_btn`, `proceed_btn`).
- **Rationale**: Eliminates runtime Zod client-side exceptions caused by hyphenated component IDs or legacy text variants, aligning Seamus with the canonical A2UI v1.0 standard and documentation.
- **Provenance**: [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md), `src/seamus/harness/artifacts.py`, `ui/src/components/A2UIArtifactRenderer.tsx`.
- **Linked Invariants**: [INV-057](./invariants.md#inv-057-a2ui-v10-uax-31-component-identifier-and-envelope-invariant).

### REQ-047: Configurable Model Reasoning Effort Tiers
- **Description**: Inference configurations (`InferenceConfig`) must expose a configurable `reasoning_effort` property accepting values `"default"`, `"none"`, `"minimal"`, `"low"`, `"medium"`, `"high"`, and `"xhigh"`, defaulting to `"default"`. When set to `"default"`, the parameter must be omitted from LLM provider request payloads, allowing the backend model provider to apply its native default. When set to any other tier, the tier string must be forwarded to supported reasoning model providers (`ReasoningChatOpenAI`). In the Web UI configuration editor (`ConfigModal.tsx`), the reasoning effort selector must be positioned immediately adjacent to the model identifier.
- **Rationale**: Gives operators explicit control over reasoning latency and depth on frontier reasoning models (such as OpenAI o1/o3-mini) while permitting seamless fallback to provider defaults.
- **Provenance**: [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md), `src/seamus/config/models.py`, `src/seamus/harness/runner.py`, `ui/src/components/ConfigModal.tsx`.
- **Linked Invariants**: [INV-058](./invariants.md#inv-058-model-reasoning-effort-parameter-forwarding-invariant).

### REQ-048: Semantic Tool Categorization, Color Labeling & Filtering in Agent Inspector
- **Description**: All tools registered in the harness must be categorized and annotated with semantic labels defined in a centralized JSON resource (`src/seamus/harness/resources/tool_labeling.json`). Each label definition must declare a title and distinct hex color. The Agent Inspector API response (`AgentInspectReport`) must include structured `ToolLabelInfo` lists on each tool, and the Web UI Inspector must display colored badges for each label and support interactive category filtering.
- **Rationale**: Eliminates cognitive clutter in the Agent Inspector by grouping disparate tools (sandbox commands, artifacts, planning, web queries, skills) into visually distinguishable domains.
- **Provenance**: [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md), `src/seamus/harness/resources/tool_labeling.json`, `src/seamus/harness/inspector.py`, `ui/src/components/AgentInspector.tsx`.
- **Linked Invariants**: [INV-059](./invariants.md#inv-059-dynamic-tool-labeling-json-resource-alignment).

### REQ-049: Cross-Phase Retained Skills Continuity Across Thread Rollovers
- **Description**: The thread creation and phase transition mechanisms (`Session.create_thread`, `runner.transition_to_phase`, and `make_plan`) must support an explicit `retained_skills: list[str]` parameter. When specified, designated active skills from the preceding thread are carried over to the new thread's `active_skills`, while all non-designated skills are cleanly unloaded. When omitted or `None`, new threads default to empty active skills to prevent unbounded token accumulation.
- **Rationale**: Allows essential cross-phase skills (such as `artifacts` or specialized domain skills) to persist uninterrupted across Plan Mode transitions (`discuss` -> `make` -> `execute`) without leaking temporary exploratory skills.
- **Provenance**: [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md), `src/seamus/domain/entities.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/store.py`, `src/seamus/server/schemas.py`.
- **Linked Invariants**: [INV-060](./invariants.md#inv-060-explicit-thread-skill-retention-and-token-leakage-guard).

### REQ-050: Configurable Artifacts Implementation Toggle & Gating Guard
- **Description**: The harness must support an extensible enum setting `artifacts_implementation` (`none` | `seamus`) on `AgentConfig` across template, agent, and session scopes in both JSON APIs and the React UI. Setting `artifacts_implementation="seamus"` enables full status-quo interactive artifact support (relying on the Plan tab's **Proceed** button to transition from `plan/make` to `plan/execute`). Setting `artifacts_implementation="none"` must completely revoke model access to artifact-related tools (`make_artifact`, `make_questionnaire`, `make_form`, `make_plan`, `update_plan`, `edit_plan`, `wait_for_click`), expose `start_executing` exclusively in `plan/make` to transition to `plan/execute` after user approval in chat, suppress discovery of bundled skills (`artifacts`, `a2ui_components`), and sanitize system prompts of all artifact instructions and `/artifacts` mount paths.
- **Rationale**: Minimizes context window consumption, eliminates UI hallucination, and declutters prompt instructions for models or tasks that do not need interactive A2UI artifacts or questionnaires.
- **Provenance**: [0055-artifacts-implementation-toggle.md](../decisions/0055-artifacts-implementation-toggle.md), [0064-start-executing-tool-for-no-artifacts.md](../decisions/0064-start-executing-tool-for-no-artifacts.md), `src/seamus/config/models.py`, `src/seamus/domain/modes.py`, `src/seamus/harness/prompt.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/skills.py`, `ui/src/components/ConfigModal.tsx`.
- **Linked Invariants**: [INV-061](./invariants.md#inv-061-artifacts-implementation-capability-gating-and-prompt-sanitization).

### REQ-051: Steerable (Scripted) Model Provider & Inspector Queue Editor
- **Description**: The harness must support a distinct `steerable` inference format that replaces the live LLM with a queue of scripted assistant responses, each carrying optional assistant text, optional reasoning content, and any number of tool calls. The provider must require no API key and no network access, must expose a configurable empty-queue strategy (`wait` | `error` | `repeat`, defaulting to `wait`), and must be usable from automated tests. Scoped to a session, the agent model and each daemon model must be independently steerable and independently addressable. The Agent Inspector must expose a dedicated section listing every steerable instance of the session, and must allow the operator to view, append, replace, remove, and clear queued responses, to change the empty-queue strategy at runtime, to compose a response carrying several tool calls, and to export a queue to a file and import it back, choosing per import whether the upload replaces the queue or extends it.
- **Rationale**: Makes manual verification of UI features (interactive A2UI questionnaires, diff viewers, tool-call lifecycles, error states) deterministic, reproducible, and free of inference cost, and lets a human drive a live session turn by turn.
- **Provenance**: [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md), `src/seamus/config/models.py`, `src/seamus/harness/steerable.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/daemons/engine.py`, `src/seamus/harness/inspector.py`, `src/seamus/server/routes/sessions.py`, `ui/src/components/SteerableInspector.tsx`, `ui/src/utils/steerable.ts`, `tests/test_steerable.py`, `ui/tests/steerable.test.mjs`.
- **Linked Invariants**: [INV-062](./invariants.md#inv-062-steerable-provider-isolation-and-credential-freedom).

### REQ-052: Deterministic End-to-End Test Coverage of Features, Requirements, and Invariants
- **Description**: The repository must maintain an end-to-end test suite that drives the real harness stack (config store, harness store, workspace manager, DeepAgent runner, artifact resolver, and FastAPI routes) over the public HTTP API, substituting only the live LLM (with the `steerable` scripted provider) and the OpenSandbox container (with an in-process host-filesystem stub). The suite must be deterministic, require no API key and no network access, and run in seconds so it can execute on every push. Coverage must be organised around the behaviours a user observes — conversation streaming, plan and artifact lifecycles, session termination, granular branching, mode switching, thread acceptance, Sync PR lifecycle, inspector reporting, and telemetry span hierarchy — rather than around line coverage. The frontend must maintain a Node-native component test suite that loads real production components from `ui/src` and asserts on rendered output. Where a specified behaviour is not yet implemented, the suite must document the gap with a non-strict `xfail` test referencing the backlog entry that tracks it, rather than omitting the test or weakening an existing one.
- **Rationale**: The behaviours that matter most to a user are emergent across module boundaries; per-module unit tests cannot observe them. A deterministic, free, fast end-to-end suite converts the feature/requirement/invariant catalogue into an executable specification and prevents regressions in the seams between modules. Documenting known gaps as `xfail` tests keeps the intended behaviour visible without blocking the pipeline on unimplemented work.
- **Provenance**: [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md), [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md), `tests/e2e/`, `ui/tests/`, `.github/workflows/ci.yml`.
- **Linked Invariants**: [INV-063](./invariants.md#inv-063-deterministic-end-to-end-test-harness-isolation), [INV-002](./invariants.md#inv-002-zero-tooling-check-failures).
- **Coverage Map**: [test_coverage.md](./test_coverage.md) maps every requirement and invariant to the tests that confirm it, and records the undertested surface.


### REQ-053: Autonomous Autocontinue Daemon & Branching Recovery
- **Description**: The harness must support an autonomous autocontinue daemon configured under `daemons.autocontinue` (defaulting to `openai/gpt-oss-120b`). When a session fails due to an unhandled execution exception or fatal error in `SessionAgentRunner._run_loop`, the daemon must evaluate recent short conversation messages, detailed failure attributes (error type, message, traceback snippet), and recent retry/error frequency across the session's lineage and execution spans. The daemon must return a boolean outcome (`yes` / `true` vs `no` / `false`). If the failure is deemed transient, the daemon must return `true`, automatically locating the last fully successful bubble (user message, reasoning span, or completed error-free tool call set) and branching a child session (`position="after"`) which immediately resumes execution in the background. If the failure is unrecoverable (credits depleted, quota exhausted, network down, 401 unauthorized) or if recurring retries across spans and lineage indicate a persistent failure spiral, the daemon must reply `no`, leaving the session in its `FAILED` state without further retries or branching.
- **Rationale**: Eliminates manual intervention for transient model/tool hiccups while protecting against runaway retries and infinite branching loops when underlying infrastructure, quotas, or code failures persist.
- **Provenance**: [0070-autocontinue-daemon.md](../decisions/0070-autocontinue-daemon.md), `src/seamus/config/models.py`, `src/seamus/harness/daemons/autocontinue.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/steerable.py`, `ui/src/components/ConfigModal.tsx`, `tests/test_daemons.py`, `tests/e2e/test_autocontinue_daemon.py`.
- **Linked Invariants**: [INV-065](./invariants.md#inv-065-autocontinue-failure-evaluation-and-bubble-branching).

### REQ-054: Paginated Chat Scroll, Bubble Virtualization & Memory Limits
- **Description**: The harness API and frontend UI must support paginated chat message loading, bidirectional DOM bubble windowing, and memory-limited caching. Opening a session or thread fetches only the latest `api_batch_size` (default 50) messages, presenting them scrolled to the bottom. Upward scroll requests older batches of messages on demand using cursor pagination. The frontend renders at most `ui_batch_size` (default 200) bubbles before and after the active scroll anchor (~400 bubbles max in DOM) and retains at most `memory_batch_size` (default 300) bubbles before and after the anchor in browser memory (~600 bubbles max) as JSON objects, pruning out-of-range historical bubbles. "Scroll to bottom" jumps directly to the latest batch without fetching intermediate history. Batch sizes are configurable in `SystemSettings` and validated such that `api_batch_size <= ui_batch_size <= memory_batch_size`.
- **Rationale**: Prevents UI freezes, memory exhaustion, and unnecessary network traffic when opening and inspecting long-horizon agentic conversations with hundreds or thousands of messages.
- **Provenance**: [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md), `src/seamus/config/settings.py`, `src/seamus/harness/messages.py`, `src/seamus/server/routes/sessions.py`, `src/seamus/server/routes/threads.py`, `ui/src/hooks/useThreadStream.ts`, `ui/src/components/ChatArea.tsx`, `ui/src/components/SettingsModal.tsx`, `tests/test_settings.py`, `tests/test_message_aggregation.py`, `tests/test_session_messages_api.py`, `tests/e2e/test_pagination_and_virtualization.py`, `ui/tests/paginationVirtualization.test.mjs`.
- **Linked Invariants**: [INV-066](./invariants.md#inv-066-batch-size-ordering-and-chat-bubble-virtualization).

### REQ-055: Zero-Data-Loss Atomic Persistence & Multi-Container Restart Continuity
- **Description**: The harness and all companion services (`postgres`, `gitea`, `openbao`, `opensandbox`, `ollama`, `backend`, `frontend`, and individual sandbox containers) must preserve agent deliverables, conversation histories, LangGraph checkpoints, external repository snapshots, and secrets across arbitrary single-container or full-stack restarts, prolonged downtime, and out-of-order piece-by-piece wakeups:
  1. All JSON and text metadata writes on workspace volumes (`checkpoints.json`, `events.json`, `messages.json`, `config.json`, `external_checkpoints.json`, `todos.json`, `retained_skills.json`, `pending_wait.json`, and artifact files) must be crash-atomic (`write -> flush -> fsync -> os.replace`).
  2. `events.json` must be flushed incrementally alongside checkpoint commits and structural event boundaries, and missing or truncated `events.json` streams must be automatically reconstructed from `checkpoints.json` (decoding LangGraph `_DeltaSnapshot` channels) during hydration.
  3. Server hydration must reconcile stale Gitea `repository.is_empty = true` database flags, fall back across local workspace clones, Gitea REST `/raw/`, and Git Smart HTTP, never synthesize duplicate phantom default sessions when `session-*` repositories already exist, sync unpushed local commits once Gitea becomes reachable, and automatically resume interrupted mid-turn `ACTIVE` sessions on startup.
  4. Container restarts must self-heal: OpenBao must auto-unseal on every container restart without external intervention, Nginx must dynamically re-resolve `backend` DNS IPs, and `SeamusOpenSandboxBackend` must transparently recreate dead or pruned sandbox containers (`404/409/410` and `502/503/504` dead-`execd` errors).
- **Rationale**: Long-horizon autonomous sessions represent hours of reasoning, deliverables, and user review; no component crash, billing pause, or host reboot may corrupt files, hide sessions, spawn duplicate repositories, or strand execution.
- **Provenance**: [0073-restartability-and-container-resilience.md](../decisions/0073-restartability-and-container-resilience.md), `src/seamus/persistence/atomic.py`, `src/seamus/persistence/checkpointer.py`, `src/seamus/persistence/workspace.py`, `src/seamus/persistence/client.py`, `src/seamus/persistence/external_repo.py`, `src/seamus/harness/store.py`, `src/seamus/harness/runner.py`, `src/seamus/harness/sandbox.py`, `src/seamus/server/app.py`, `openbao/entrypoint.sh`, `ui/nginx.conf`, `docker-compose.yml`, `tests/test_restartability.py`, `tests/e2e/test_restartability_e2e.py`, `tests/restart/run_restart_suite.sh`, `tests/restart/driver.py`.
- **Linked Invariants**: [INV-067](./invariants.md#inv-067-crash-safe-atomic-state-persistence-and-checkpoint-event-self-healing), [INV-068](./invariants.md#inv-068-multi-container-restart-continuity-self-unsealing-and-no-phantom-session-invariant).

### REQ-056: Modular Configuration UI Grouping, Overview Navigation, and Read-Only Inspector Links
- **Description**: The frontend configuration editor (`ConfigModal`) must organize `AgentConfig` fields into collapsible cards (`Model & Inference`, `Harness & Behavior`, `Environment & Context`, `Background Daemons`) with a top-level quick-navigation overview strip (live card summaries, jump-to-card expansion/scrolling, and Expand/Collapse all controls). By default, `Model & Inference` and `Harness & Behavior` start expanded while secondary and read-only cards start collapsed; expanded/collapsed card state is persisted in browser `localStorage` per-agent (shared across the agent and its sessions) and separately for the global Config Template. `AgentConfig` fields controlled elsewhere in the UI (`disabled_tools`, `inference.steerable`) must appear as dedicated read-only cards with deep-link buttons to the owning `AgentInspector` subtab (`tools`, `steerable`) when an active session is selected, while `SystemSettings` remain excluded from `ConfigModal`.
- **Rationale**: Keeps the configuration editor scannable and extensible as options grow, eliminates duplicated provider forms, and clarifies ownership boundaries without altering backend `AgentConfig` schemas ([REQ-041](./requirements.md#req-041-configuration-model-and-ui-symmetry-across-scopes)).
- **Provenance**: [0076-ui-config-modularization.md](../decisions/0076-ui-config-modularization.md), `ui/src/components/ConfigModal.tsx`, `ui/src/components/config/`, `ui/src/components/AgentInspector.tsx`, `ui/src/App.tsx`, `ui/tests/configModal.test.mjs`.
- **Linked Invariants**: [INV-051](./invariants.md#inv-051-configuration-model-and-ui-symmetry-across-scopes), [INV-069](./invariants.md#inv-069-single-draft-synchronization-and-ownership-separation-in-configmodal).

## Cross-References
- [backlog.md](./backlog.md)
- [invariants.md](./invariants.md)
- [test_coverage.md](./test_coverage.md)
- [threads_modes_personas.md](./threads_modes_personas.md)
- [artifacts.md](./artifacts.md)
- [0001-project-initialization.md](../decisions/0001-project-initialization.md)
- [0002-harness-server-mvp.md](../decisions/0002-harness-server-mvp.md)
- [0003-react-web-ui.md](../decisions/0003-react-web-ui.md)
- [0004-inline-tree-editing-session-status.md](../decisions/0004-inline-tree-editing-session-status.md)
- [0005-logfire-integration.md](../decisions/0005-logfire-integration.md)
- [0006-external-system-links.md](../decisions/0006-external-system-links.md)
- [0007-agui-reasoning-and-trace-messages.md](../decisions/0007-agui-reasoning-and-trace-messages.md)
- [0008-git-persistence.md](../decisions/0008-git-persistence.md)
- [0009-ui-markdown-renderer.md](../decisions/0009-ui-markdown-renderer.md)
- [0010-opensandbox-filesystem-sandboxing.md](../decisions/0010-opensandbox-filesystem-sandboxing.md)
- [0011-agent-inspector.md](../decisions/0011-agent-inspector.md)
- [0012-sync-prs-and-thread-accept.md](../decisions/0012-sync-prs-and-thread-accept.md)
- [0013-tool-call-lifecycle-ui.md](../decisions/0013-tool-call-lifecycle-ui.md)
- [0014-SUPERSEDED-ui-layout-proportions-breadcrumbs.md](../decisions/0014-SUPERSEDED-ui-layout-proportions-breadcrumbs.md)
- [0015-session-changes-diff-tab.md](../decisions/0015-session-changes-diff-tab.md)
- [0016-sync-pr-data-scope.md](../decisions/0016-sync-pr-data-scope.md)
- [0018-dynamic-system-prompt-architecture.md](../decisions/0018-dynamic-system-prompt-architecture.md)
- [0019-threads-modes-personas-architecture.md](../decisions/0019-threads-modes-personas-architecture.md)
- [0022-branching-out-and-session-lifecycle.md](../decisions/0022-branching-out-and-session-lifecycle.md)
- [0023-github-actions-ci-pipeline.md](../decisions/0023-github-actions-ci-pipeline.md)
- [0024-anthropic-skills-and-system-settings.md](../decisions/0024-anthropic-skills-and-system-settings.md)
- [0025-todo-list-middleware.md](../decisions/0025-todo-list-middleware.md)
- [0027-skills-config-project-rules-and-inspector.md](../decisions/0027-skills-config-project-rules-and-inspector.md)
- [0028-ui-ux-ergonomics-and-url-state.md](../decisions/0028-ui-ux-ergonomics-and-url-state.md)
- [0030-operational-modes-and-plan-mode.md](../decisions/0030-operational-modes-and-plan-mode.md)
- [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md)
- [0034-mature-a2ui-artifacts-model.md](../decisions/0034-mature-a2ui-artifacts-model.md)
- [0032-operational-mode-in-agent-config-and-defaults.md](../decisions/0032-operational-mode-in-agent-config-and-defaults.md)
- [0035-harness-low-hanging-fruits.md](../decisions/0035-harness-low-hanging-fruits.md)
- [0036-mount-bundled-skills-via-shared-volume.md](../decisions/0036-mount-bundled-skills-via-shared-volume.md)
- [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md)
- [0041-openbao-secrets-vault-integration.md](../decisions/0041-openbao-secrets-vault-integration.md)
- [0042-mount-external-git-repositories.md](../decisions/0042-mount-external-git-repositories.md)
- [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md)
- [0046-daemons-naming.md](../decisions/0046-daemons-naming.md)
- [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md)
- [0048-native-lmxml-skills-system.md](../decisions/0048-native-lmxml-skills-system.md)
- [0049-native-lmxml-todo-planning.md](../decisions/0049-native-lmxml-todo-planning.md)
- [0050-web-search-tool.md](../decisions/0050-web-search-tool.md)
- [0051-chat-bubble-timestamps-and-sequence-indexing.md](../decisions/0051-chat-bubble-timestamps-and-sequence-indexing.md)
- [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md)
- [0055-artifacts-implementation-toggle.md](../decisions/0055-artifacts-implementation-toggle.md)
- [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md)
- [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md)
- [0070-autocontinue-daemon.md](../decisions/0070-autocontinue-daemon.md)
- [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md)
- [0072-steerable-model-error-fixtures.md](../decisions/0072-steerable-model-error-fixtures.md)
- [0073-restartability-and-container-resilience.md](../decisions/0073-restartability-and-container-resilience.md)
- [persistence.md](./persistence.md)
