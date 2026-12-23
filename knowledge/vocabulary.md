# Vocabulary

Canonical terms, definitions, and conceptual distinctions used throughout Seamus.

## Core Concepts

### Agent
An autonomous or semi-autonomous software entity that perceives its environment, reasons, takes actions, and uses tools to accomplish user objectives. In the Seamus harness, an Agent holds a complete configuration and manages one or more Sessions.

### Harness
The execution environment, runtime boundaries, lifecycle control, state persistence, and tool dispatch infrastructure that surrounds and manages agents. Seamus is specifically a deep agent harness designed for full ownership and customization.

### Task
A discrete unit of work requested by a user or assigned to an agent, governed by a lifecycle, branch, and acceptance criteria.

### Run
An execution instance of an agent or harness session executing a task, consisting of prompts, tool calls, results, and state transitions.

### Config Template
A singleton, service-wide configuration baseline specifying inference details (provider format, base URL, API key) and default model. A template may be partially complete (e.g. missing an API key).

### Persona
An extensible archetype configuring an agent's baseline identity, domain specialization, expertise, demeanor, and available tool palette (with immediate near-term focus on `Coder`, and long-term support for custom personas). Switching and inheritance rules across sessions remain TBD.

### Session (Conversation)
A distinct user-intent interaction context with an agent (`name`, dedicated Gitea repository `session-{id}`, cross-fork Sync PR, mounted external repository forks, OpenSandbox mount key, sidebar node). A session owns an ordered history of execution epochs (`attempts`) and points to an active `head_attempt_id`; legacy single-epoch sessions synthesize deterministic Attempt #1 (`uuid5(SEAMUS_LEGACY_ATTEMPT_NS, str(session.id))`).

### Attempt (Execution Epoch)
An ordered, parent-linked execution epoch inside a `Session` separating *what the user is trying to do* (`Session`) from *how the runtime executes it right now* (`Attempt`: config snapshot, `active_plan_id`, `AttemptStatus`, `AttemptTrigger` in `{initial, retry, reconfigure, recovery}`, and `AttemptProvenance` parent DAG pointer/slice/`commit_sha`). Governed by the Discrimination Rule: *"A change of intent creates a Session. A change of execution epoch creates an Attempt. A change of operational mode/phase or Sync PR acceptance creates a Thread."* Displayed in the unified feed via inline `ATTEMPT_TRANSITION` fork markers (`[View #N]`) and a compact header **Attempts** strip for read-only historical inspection (`?attempt_id=`).

### Session Status Group
A presentation-only navigation-tree bucket used by optional session grouping: `IDLE`, `WORKING`, `FINISHED`, or `ERROR`. It combines lifecycle and effective thread status for scanning and is not a persisted session status; lifecycle `KILLED`/`FAILED` maps to `FINISHED`, and paused state does not change the bucket ([REQ-077](./requirements.md#req-077-opt-in-session-status-grouping-in-the-navigation-tree), [0117-session-status-grouping.md](../decisions/0117-session-status-grouping.md)).

### Session Status
The lifecycle posture of a session entity:
- `ACTIVE`: Normal operational state; accepts user turns and runs tools.
- `KILLED`: Permanently terminated via manual user action; rejects new inputs and tears down container/PR resources.
- `FAILED`: Terminated via unrecoverable runner exception or timeout; tears down container/PR resources and rejects normal turns, unless explicitly revived via a `RETRY` or execution-relevant `RECONFIGURE` `Attempt` fork.

### Session Branching & Provenance
The mechanism and lineage metadata tracking the creation of a child **intent** `Session` from a historical bubble in a parent session (`POST .../branch`). Unlike an in-session `Attempt` fork (`POST .../attempts/retry` or `RECONFIGURE`/`RECOVERY`), session branching creates a new Gitea fork repository `session-{child_id}`, a new Sync PR, and a new sidebar node while recording `parent_session_id`, `parent_attempt_id`, `parent_message_id`, and `branched_at` (and stripping synthetic `ATTEMPT_TRANSITION` events from copied checkpoints).

### Operational Mode
The active execution posture and behavioral style governing an agent during a thread turn within an open, extensible set of modes:
- `chat`: Direct conversational dialogue and immediate code editing posture; `/workspace` is mounted read-write. Exposes `make_artifact`, `make_questionnaire`, `wait_for_click`, and `enter_plan_mode()` (escalation into Plan/Discuss in a new thread).
- `plan`: Multi-phase planning mode comprising three distinct execution phases, each operating in an isolated thread boundary (all phases mount `/workspace` and `/projects/*` read-write; non-mutation in `discuss`/`make` is enforced by phase prompts):
  - `discuss`: Workspace exploration and requirements gathering. The agent records self-sufficient notes in `/workspace` without restriction. Exposes `make_artifact`, `make_questionnaire`, `make_form`, `plan()`, `wait_for_click`, and `resume_discussing()`. Calling `plan()` transitions to Make. The agent is strictly constrained from editing project code or writing the plan during Discuss.
  - `make`: Synthesizes Discuss notes from `/workspace` into the session Plan artifact (`exposition="tabbed"`, `blocking=false`) when `artifacts_implementation="seamus"` (exposing `make_plan`, `update_plan`, `edit_plan`, `wait_for_click`, `resume_discussing()`, and transitioning via user **Proceed**), or writes `/workspace/plan.md` and presents the plan in chat when `artifacts_implementation="none"` (exposing `start_executing` and `resume_discussing()`).
  - `execute`: Implements and verifies the approved plan (`/artifacts/plans/<id>/plan.md` or `/workspace/plan.md`). Exposes `resume_discussing()`.
- `act` (planned): Direct task execution; follows commands and performs edits immediately without upfront planning cycles.
- `analyse` (planned): Read-only workspace investigation; inspects code, runs queries, and answers questions without mutating persistent files.
- `routing` (planned): Uses a classifier model or tool-wrapped LLM to triage user input and dispatch to an appropriate operational mode.

### Thread
A sub-conversation segment inside an `Attempt` (`attempt_id` FK) representing a discrete operational mode and phase boundary. Within an active `Attempt`, at most one open thread exists; earlier threads are closed (`INV-005`). A thread records AG-UI streaming events, tracks execution status, and executes within a specific operational mode (`chat` or `plan` phase). Switching operational modes or accepting a Sync PR closes the active thread and spawns a fresh thread inside the head `Attempt`.

### Focus Mode (vs. Developer Mode)
Two complementary UI presentation postures over the same underlying session execution:
- **Focus Mode**: The everyday working surface for users developing multiple features across multiple repositories at once without technical noise. Standard text messages (and, in the future, media) are first-class citizens; user-facing concepts such as operational modes, personas, and artifacts remain visible. Reasoning and tool calls *may* be recognized at specific design sites as part of working with the agent (but are not required to be shown), whereas harness-mediated internals (supervisor or budgeting messages, session threads, etc.) are hidden—for example, thread-switch separators show only the target mode/phase badge without exposing thread names or links.
- **Developer Mode** (non-focused / standard mode): The full-fidelity diagnostic surface for inspecting *exactly* what happened in an agent run, including threads, raw tool/reasoning streams, daemon/supervisor bubbles, and inspector/git details. Users who want a higher-level view inside Developer Mode can enable compact stream mode or toggle off specific bubble categories. See [architecture.md](./architecture.md) and [INV-096](./invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection).

### Map Panel
The right-docked navigation panel (`ConversationMap`) shown in Focus Mode session view to the right of the chat viewport and left of the Details Panel. Displays **Map Entries** with click/drag viewport navigation and show/hide toggling (`[>] | MAP` when expanded and wide enough; `[<]` above the entry count, separator, and icon-only entry column when collapsed), plus click-and-drag left-border resizing persisted in `localStorage`.

### Map Entry
An individual item in the **Map Panel** (`ConversationMapItem`) pointing into the session transcript and lighting up when overlapping the chat viewport:
- **Message Bubble** entry (`<User />` / `<Bot />`) with a text preview when expanded.
- **Thread Switch Separator** entry (`<MessageCircleText />`) showing only the target operational mode (and phase if available), without the thread name.
- Comment (`<MessageSquare />`) or future anchor (`<Bookmark />`) entry.

### Details Panel
The right-docked contextual panel (`focus-side-panel`) shown in Focus Mode to the right of the chat viewport / Map Panel (currently "Under construction"). Supports show/hide toggling (`[[>]] | DETAILS` when expanded and wide enough, `[[<]]` when collapsed) and click-and-drag left-border resizing persisted in `localStorage`.

### Bubble
The atomic rendered unit in the chat transcript (`MessageItem` or specialized inline card), ordered by sequence index:
- **Message Bubble**: A user input or assistant response text bubble (and, in the future, media), treated as a first-class citizen in both Focus Mode and Developer Mode.
- **Reasoning Bubble**: An assistant thinking/reasoning block (`bot_thinking`), visible in Developer Mode when reasoning display is enabled and summarized by **Compacted Section Separators** when compacted.
- **Tool [Call] Bubble**: A tool invocation and its lifecycle/output (`ToolCallItem`: `Pending`, `WIP`, `Done`, `Failed`), visible in Developer Mode when tool-call display is enabled and summarized by **Compacted Section Separators** when compacted.

### Thread Switch Separator
The horizontal inline separator (`thread-transition-separator`) rendered in the chat transcript when execution transitions to a new thread (due to an operational mode/phase switch or Sync PR acceptance). Its detail level depends on the active UI mode: in **Developer Mode** it shows the target thread name/link alongside the mode/phase badge; in **Focus Mode** it omits the thread name and link, showing only the target mode/phase badge.

### Compacted Section Separator
The full-width inline separator (`CompactStreamSeparator`) representing one or more consecutive hidden **reasoning bubbles** and **tool [call] bubbles** in compact mode of **Developer Mode**, displaying a bounded colored pixel trace and per-category hidden counts.

### Slug (Name)
A human-readable, URL-safe identifier formatted as lowercase words separated by hyphens (e.g. `foo-bar-baz`, regex: `^[a-z0-9]+(?:-[a-z0-9]+)*$`). Slugs can be assigned to agents, sessions, and threads as alternative identifiers to UUIDs (`resolve_agent`, `resolve_session`, `resolve_attempt` by UUID or 1-based index, `resolve_thread`).

### Daemon
A lightweight, non-agentic, one-shot LLM utility executing a plain `Instructions: ... Input: ... Output:` prefill prompt without tools, conversational history, or multi-turn agentic loops. Configured per-agent under `agent_config.daemons`.

### Naming Daemon
A specialized daemon service generating concise, descriptive slugs:
- **Thread Naming Daemon**: Synthesizes a thread slug from user and assistant exchanges (including created artifacts and actions) while avoiding occupied slugs in the session.
- **Session Naming Daemon**: Synthesizes an overarching session slug from the constituent thread slugs while avoiding occupied session slugs under the agent.

### Daemon Answer Bubble
The chat bubble that surfaces a background daemon's raw model answer (naming, prompt prep, chat
supervisor, plan-execute supervisor, health judge). It is transported as a `system`-role AG-UI text
message carrying `metadata.daemon` (`{kind, label, scope, name?, model?}`) and normalized into
`ChatMessageResponse.daemon` (`DaemonMessageInfoSchema`); it is rendered by `DaemonMessageBlock` as a
collapsed emerald card labelled by `DAEMON_LABELS`. One daemon message is exactly one bubble
(kind `"daemon"`), it acts as a compact-gap and sequence-streak boundary, and it is never branchable,
never a `find_last_successful_bubble` anchor, and never `format_thread_history` input. The
`showDaemons` stream toggle (`seamus.chat.showDaemons`, default on) is presentation-only, and
`include_daemons` (default true; off in the `pr` and `minimal` presets) controls transcript export. See
[0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md).


### Autocontinue Daemon
A specialized supervisory background daemon evaluating unhandled runner failures *before* final `FAILED` session teardown (`SessionAgentRunner._run_loop`):
- Analyzes recent conversation messages, specific failure details (error type, message, traceback), and per-session attempt/retry error history.
- Decides whether to retry execution as a boolean outcome (`yes` / `true` for transient or recoverable failures; `no` / `false` for unrecoverable/permanent errors, exhausted quotas, or repeated failure spirals).
- On `true`: automatically forks a new `RECOVERY` `Attempt` inside the **existing** `Session` (`fork_attempt_async(trigger=AttemptTrigger.RECOVERY)`) from the last fully successful bubble across attempts (`find_last_successful_bubble_across_attempts`), keeping the live sandbox container and Sync PR intact and resuming via `_pending_attempt_resume`.
- On `false`: lets `_run_loop` proceed with `FAILED` teardown (sandbox cleanup and Sync PR close).

### Full Exchange
A completed conversational interaction spanning from the start of a user input (or unblocking artifact action) to either the end of an assistant text response (`TextMessageEndEvent`) or the moment an artifact blocks the conversation (`manifest.blocking = True`). Rounds down so in-progress turns are excluded.

### Geometric Stepback Schedule
An execution schedule where triggers fire at message counts $N \in \{2^k - 1 \mid k \ge 1\} = \{1, 3, 7, 15, 31, \dots\}$, doubling the step interval between consecutive daemon runs.

### Parallel Slug Model
The architecture storing both user-defined slugs (`custom_name`) and system-generated slugs (`daemon_name` for threads/sessions via LLM daemons, and `generated_name` for agents via deterministic `coolname` generation) in parallel on `Agent`, `Thread`, and `Session` entities. The effective `name` prioritizes `custom_name`, while generated slugs provide instant fallback if the user clears their custom slug.

### Agent Status
The operational state of a thread's agent:
- `AWAITING_USER`: Idle, awaiting user input.
- `AWAITING_LLM`: Waiting for model inference or streaming tokens.
- `EXECUTING_TOOL`: Executing an external tool or sub-routine.
- `ERROR`: Terminated due to an unhandled failure.

### Navigation Tree
The frontend hierarchical sidebar component displaying Agents, their child Sessions (with `N att` attempt-count badges when `attempt_count > 1`), and constituent Threads of the head `Attempt` with lifecycle and operational status indicators. Its agent/session expand/collapse shape persists in browser `localStorage` ([0107-composer-drafts-and-tree-expansion-persistence.md](../decisions/0107-composer-drafts-and-tree-expansion-persistence.md)).


### Archived Entity
An agent or session whose archival is recorded in SQL (agents with `archived_at`, sessions with `archived_at`) but whose rows and Gitea repositories survive; the Gitea organization is renamed to `archived-agent-{hex}` and the entities disappear from the live `HarnessStore`. Archived entities are soft-deleted, not removed: archiving is reversible in principle, while hard deletion (`DELETE`) is not.


### Archived Catalog
The per-request, read-only reconstruction of archived `Agent`/`Session`/`Attempt`/`Thread` graphs from SQL (`load_archived_entities`, `build_archive_graph`, `ArchiveIndex`) that serves the archive browser. A catalog entity is a frozen snapshot: it is never registered in `HarnessStore`, never handed to a runner, the steerable registry, or the credential resolver, and never hydrated through the cold-thread LRU. Because it is rebuilt on every request it cannot go stale, and because it is frozen it cannot be mutated by accident. See [0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md) and [INV-090](./invariants.md#inv-090-archived-state-isolation-read-only-surface-and-fabrication-free-thread-resolution).


### Archive Workspace Cache
The lazy, process-wide cache of read-only Git clones of archived repositories, materialized under `<workspace_root>/_archive/<agent.hex>/<session.id>` (session deliverables) and `<workspace_root>/_archive/<agent.hex>/_agent` (agent baseline). Three levels below the workspace root is deliberate: `sync_unpushed_local_commits` only walks depth 2, so an archived clone can never be pushed back. `ensure` is idempotent, clones are per-path serialized, and the only refresh entry point is `POST /api/v-alpha/archive/.../refresh`; nothing prunes stale clones (see [backlog.md](./backlog.md)).


### Display Thread (Archived)
The thread an archived session is shown with, resolved by `resolve_display_thread`: an explicit thread identifier when given, else the head attempt's most recently created thread, else the session's most recent thread, else none. `Session.get_open_thread()` must never be used for an archived session because it *creates* a thread when an `ACTIVE` session has none — that would fabricate transcript history the session never had.


### Composer Draft & Draft Space
A **Composer Draft** is the unsent text currently held by the `ChatArea` message composer, retained per entity in browser `localStorage` and never transmitted to the backend unless the user sends it. A draft is stored as `{ text, expiresAt }` and expires 72h after its last text edit; viewing or restoring a draft does not extend that lifetime, and expired drafts are ignored and swept. A **Draft Space** is the identity a draft is keyed against: the session view and that session's open thread share one space (`session:<sessionId>`), while a closed thread viewed on its own has its own space (`thread:<threadId>`). Navigation swaps drafts between spaces; a successful send clears the space, a failed send keeps it. Tabs showing the same draft space share edits live, last write wins. See [0107-composer-drafts-and-tree-expansion-persistence.md](../decisions/0107-composer-drafts-and-tree-expansion-persistence.md) and [INV-085](./invariants.md#inv-085-draft-space-scoping-single-write-path-clearing--idempotent-expansion-persistence).

### Entity Metadata (User-Only)
The operator-owned annotation triple `{notes, labels, properties}` carried by `Agent`, `Session`, and `Thread` — never by `Attempt`. `notes` is free-form Markdown, `labels` is a deduplicated list of slug identifiers, and `properties` is a flat mapping of `JsonPrimitive` values (no collections, no non-finite floats). Metadata is persisted in SQL (`metadata_json`), copied to new sessions/threads on branching and forking, exposed on every read model, and mutated through `PATCH .../metadata`, where an omitted field is left untouched and an explicit `null` clears it. It is stored and rendered beside the conversation but is never part of an event, checkpoint, prompt, or transcript history, so it cannot influence inference. See [0124-user-metadata-and-comments.md](../decisions/0124-user-metadata-and-comments.md) and [INV-094](./invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible).

### Thread Comment (Annotation)
A user-authored note attached to a position in a thread's conversation, persisted in the `thread_comments` table and never in `thread.events`. A comment is *spliced* into the rendered chat stream by aggregation as a synthetic `COMMENT` pseudo-event (rendered `id="comment-{id}"`, `role="system"`), between real events — it is invisible to `format_thread_history`, checkpoints, prompts, and branchable-bubble extraction. Comments are addressed through the owning thread's route or a merged session view that resolves an `attempt_id` + owning `thread_id` (or an anchoring bubble id). Unlike events, a single comment may be deleted (`DELETE .../comments/{comment_id}`), the scoped exception to [INV-007](./invariants.md#inv-007-scoped-resource-deletion-invariant).

### Comment Anchor (`anchor_seq`)
The ordinal that positions a comment inside a thread: the number of resolved owning-thread events that precede it, so `0` means *before the first event* and `N` (the event count) means *after the last*. An anchor supplied as an event id or bubble id (or as another comment's id, inheriting that comment's boundary) is resolved to that ordinal at write time and rejected with `400` if it cannot be resolved. Comments sort by `(anchor_seq, sort_order, created_at, id)`, where `sort_order` is a sparse midpoint integer (`SORT_ORDER_STEP = 1024`) allowing later insertions between neighbours without renumbering the whole thread; a sibling collision triggers a renumber persisted in the same SQL transaction as the mutation. Because it counts events rather than duplicating them, an anchor survives pagination and never displaces a real event.

### JSON Config Editor
An in-browser modal interface for inspecting and updating raw JSON configurations for the singleton ConfigTemplate, Agents, and Sessions with client-side syntax validation. Editing execution-relevant fields (`execution_fingerprint()`) on a non-empty or `FAILED` session automatically forks a `RECONFIGURE` `Attempt`.

### Telemetry & Spans
OpenTelemetry-compatible observability constructs powered by Pydantic Logfire:
- **Span**: A timed duration representing a single unit of execution or lifecycle operation (e.g., `agent`, `session`, `thread`). Spans contain start/end timestamps, structured attributes (`agent_id`, `session_id`, `attempt_id`, `attempt_index`, `attempt_trigger`, `thread_id`, `model`), and child spans.
- **Trace**: A directed acyclic tree of nested spans representing a complete end-to-end operation, such as an agent run or an HTTP request.
- **Scrubbing**: Automatic redaction of sensitive credentials and tokens; configured in Seamus to whitelist domain `session` attributes while redacting secrets.

### External System Links & Navigation Footer
Pinned shortcut interface located at the bottom of the navigation tree left panel. Houses quick-launch icons linking to external companion platforms: Logfire telemetry dashboard, Gitea Home, and contextual composite buttons for the selected Agent Git repository (`agent-{hex}/agent/src/branch/main`) and Session Git repository (`agent-{hex}/session-{session_id}/src/branch/main`). Display is conditionally controlled based on integration availability and active selection.

### Agent Organization
A dedicated Gitea organization (`agent-{agent_id.hex}`) isolating all versioned repositories and persistent resources belonging to an Agent.

### Agent Baseline Repository
A dedicated Git repository in Gitea named `agent` inside the agent's organization (`agent-{agent_id.hex}/agent`) tracking baseline state for the Agent. Its `main` branch stores the base configuration (`agent/config/config.json`), a state placeholder (`agent/state/.gitkeep`), and an empty workspace baseline (`data/.gitkeep`).

### Session Repository
An isolated Git repository (`session-{session_id}`) created within the agent's Gitea organization (`agent-{agent_id.hex}/session-{session_id}`), forked from the baseline `agent` repository (or from a parent session repository for branched sessions). Works on `main` branch, holding session configuration, thread conversation and checkpoint state in `agent/state/threads/{thread_id}/`, and agent workspace files in `data/`.

### Checkpoint Commit
An automated Git commit generated whenever a LangGraph checkpointer saves state, committing all new, modified, or deleted files under `data/` and `agent/state/` with the commit message prefix `checkpoint:`. Turn-completion event updates commit with the prefix `state:`.

### Store Hydration
The startup process wherein `HarnessStore` reconstructs in-memory domain entities (`Agent`, `Session`, `Thread`). Once `system_state["sql_backfill_status"]["completed"] == True`, hydration reads directly from the operational SQL database (`hydrate_from_sql()`); otherwise it discovers organizations (`agent-*`) and repositories (`agent`, `session-*`) on Gitea (ignoring prefixed/archived orgs) and runs crash-safe `backfill_store_to_sql()`.

### Transactional Outbox (`git_outbox`)
A durable SQL write-ahead log table queuing deferred Git/Gitea mutations (branch pushes, config commits, turn-boundary state snapshots, archives, and hard deletes) for asynchronous execution by `GitOutboxWorker`, eliminating Gitea HTTP latency from the inference and delete hot paths.

### WAL Bundle (`unpushed_bundle`)
A binary Git bundle (`git bundle create - <remote_head_sha>..HEAD`) stored in `git_outbox` alongside pending push jobs so unpushed local commits survive workspace loss or container crashes until `GitOutboxWorker` completes the push to Gitea.

### Git Reconciler (`GitReconciler`)
A background/pre-turn synchronization helper comparing `git ls-remote` against `git_sync_state.remote_head_sha` to skip unnecessary `git pull --rebase` operations when the remote has not diverged.

### Diff Cache (`diff_cache`)
An operational SQL table caching locally computed Sync PR diffs (`get_local_sync_diff()`) so `GET .../diff` and `ChangesViewer` polling avoid hitting Gitea REST APIs.

### Execution Sandbox (`OpenSandbox`)
An isolated container environment managed by a locally hosted `opensandbox-server` and bridged to DeepAgent via `langchain-sandbox-opensandbox` (`SeamusOpenSandboxBackend`). All agent file operations and shell commands execute inside the sandbox container.

### Toolchain Manifest (`ToolchainManifest`)
The per-session desired set of sandbox language versions (`java`, `python`, `node`), checkpointed in `AgentConfig.toolchains`. Its defaults equal the image's baked set in `opensandbox/toolchains.json`. Distinct from *manager versions* (SDKMAN/pyenv/nvm are image-pinned, not declared per session) and from *runtime installs* performed by the agent, which are not part of the manifest.

### Toolchain Reconciliation
The harness-driven step that makes a freshly created or recreated sandbox container agree with its session's `ToolchainManifest` by running `seamus-toolchains ensure`, selecting an already-installed version as the manager default or installing a missing one first. Runs before the agent gets control; unlike a *runtime install*, it is not agent-initiated and is reproduced after every recreation.

### Toolchain Capability Catalog (`toolchain_catalog`)
The bounded system-prompt section describing available sandbox commands and their versions, consisting of a *declarative* tier derived from the manifest with zero I/O and a *probed* tier from `seamus-toolchains describe --json` once a container exists. Distinct from the static `/etc/seamus-sandbox.json` image metadata, which describes the image rather than one session's resolved selections.

### Operational Directory (`/workspace`)
The mount path inside an agent's execution sandbox container where the session's Git-tracked `data/` directory is mounted. Files inside `/workspace` are version-controlled and persisted across checkpoints; all paths outside `/workspace` in the sandbox container are transient.

### Agent Inspector
An introspection subsystem (accessible via the `GET .../inspect` endpoint and the UI `[Inspector]` tab) surfacing the full runtime manifest of an agent as of its latest inference run: decomposed system prompt layers, registered tool parameter schemas, execution backend bindings, inference configuration with credential masking, Gitea repository/commit provenance, and message trajectory.

### Plan Document
The plan document the Inspector's **Planning** tab reports as `plan_document`: `/workspace/plan.md` (Markdown), falling back to `/workspace/plan.txt` (verbatim), and finally to the session's active plan artifact when artifacts are enabled. It is rendered untrimmed — distinct from the size-bounded, truncated plan text quoted into prompts by `read_active_plan_text` — and above a 2 MB ceiling it is replaced by an explicit *oversized* report rather than a partial body.


### Composite System Prompt
The effective prompt received by the language model assembled dynamically per-inference in structured LMXML from base scaffolding (`build_scaffold_prompt`), dynamic runtime context (timestamps, workspace path, session/agent identifiers), and user-configured custom instructions.

### LMXML
Language Model XML; an opinionated, predictable serialization format mapping Python data structures and Pydantic models to human- and model-readable XML tags without attributes (except list item indexing), ensuring deterministic structural parsing by language models.

### Sync PR
An automated Gitea cross-fork pull request opened from a session repository (`session-{session_id}:main`) targeting the baseline repository (`agent:main`) within the agent's organization. Created upon session workspace initialization and renewed after each thread acceptance.

### Thread Acceptance
The explicit human-in-the-loop lifecycle transition triggered by the top bar "Accept" action. Closes the active thread, merges the session's active cross-fork Sync PR into `agent:main`, spawns a fresh thread on the same session repository, and opens a new Sync PR to `agent:main`.

### Tool Call Lifecycle States
The deterministic execution phases of an invoked agent tool: `Pending` (arguments preparing / streaming), `WIP` (tool executing within backend sandbox), `Done` (execution finished successfully with output result), and `Failed` (tool execution errored).

### Artifact
A structured, declarative UI surface or deliverable component generated by or for the agent, persisted under `<session_workspace>/artifacts/<family>/<uuid>/`, mounted into OpenSandbox containers at `/artifacts` strictly read-only (`readOnly=True`), and committed to Git on the session repository (`session-{session_id}:main`).

### A2UI
Adaptive Agent User Interface; a declarative UI specification (v1.0) structuring user interface lifecycles and component hierarchies. In Seamus, the A2UI v1.0 basic component schema is used as the canonical declarative UI representation for artifacts (`body.json`), with the runtime event stream generated dynamically in-memory for the web renderer. See the [upstream A2UI specification](https://github.com/a2ui-project/a2ui) and [artifacts.md](./artifacts.md).

### Questionnaire
A specialized interactive artifact (`family="questionnaires"`, `exposition="embedded"`, `blocking=true`) presented inline in the chat conversation to collect answers, preferences, or choices via structured chips and inputs. Created atomically via `make_questionnaire`. See [artifacts.md](./artifacts.md).

### Form
A specialized interactive artifact (`family="forms"`, `exposition="tabbed"`, `blocking=false`) presented in a dedicated sidebar tab to collect multi-field inputs or structured configuration options without blocking conversational dialogue. Created atomically via `make_form`. See [artifacts.md](./artifacts.md).

### Plan Artifact
A specialized declarative Markdown document artifact (`family="plans"`, `exposition="tabbed"`, `blocking=false`, `commentable=true`) representing a session-level implementation plan. Rendered in a dedicated tab to the right of `Changes` in the Web UI with a "Proceed" button that advances the session from `plan/make` to `plan/execute` and an inline commenting system for section-level review. Created atomically via `make_plan`. See [artifacts.md](./artifacts.md), [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), and [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md).

### Past Plans
The `/workspace/past-plans/` directory holding plan files archived when a session leaves Plan mode: `plan-<n>.<ext>` where `n` is `max(existing n) + 1` starting at `1`, never reusing gaps, and both `.md` and `.txt` for one archival share the same `n`. Archival moves `/workspace/plan.md` and `/workspace/plan.txt` out of the working tree on `resume_discussing()`, a mode switch out of `plan`, or accepting a plan-mode thread, so a stale plan cannot be mistaken for the current one ([0112-planning-tab-and-plan-archival.md](../decisions/0112-planning-tab-and-plan-archival.md), [0125-chat-to-plan-transition-and-resume-discussing-tool.md](../decisions/0125-chat-to-plan-transition-and-resume-discussing-tool.md)).

### Bundled Skill
A core harness platform skill maintained directly in repository source (`src/seamus/skills/bundled/`), mounted into OpenSandbox at `/skills/bundled` with highest precedence over session and system skills, and surfaced in the Agent Inspector.

### Steerable Model
A distinct inference provider format (`inference.format = "steerable"`) that replaces the live LLM with a queue of scripted assistant turns, each carrying optional text, optional reasoning, and optional tool calls. Requires no credentials and no network access, making agent behaviour deterministic and reproducible for local testing. See [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md).

### Steerable Instance
One steerable model within a session, addressed by a session-scoped id: `session:{session_id}:agent` for the session's main model and `session:{session_id}:daemon:{daemon}` for a daemon. Each instance owns an independent response queue, so the agent model and a daemon model are steered separately. Queued responses are consumed in order, one per model turn.

### Empty-Queue Strategy
The configured behaviour of a steerable instance when its response queue is empty: `wait` (the default — block until a response is queued, letting a human drive the session turn by turn), `error` (fail the turn loudly), or `repeat` (return the configured default response).

### Steerable Queue
The ordered list of scripted assistant turns belonging to a steerable instance, editable live from the Agent Inspector's "Steerable" section. The queue lives in memory in the process-wide steerable registry. It can be exported to a JSON file and imported back; an import either replaces the queue of the target instance or extends it with the uploaded responses.

### Secret Reference
A symbolic string interpolation expression (`${secret('/path')}` or `${secret(path='/path', field='value')}`) embedded inside configuration fields (`InferenceConfig`, `AgentConfig`, `ConfigTemplate`). Evaluated strictly in memory against the OpenBao KV v2 vault (`secret/`) so cleartext credentials are never persisted to disk or Git. See [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md).

### Exploded Secret Reference
The canonical, version-pinned form of a secret reference (`${secret(path='/path', field='value', version=N)}`) written exclusively to on-disk `agent/config/config.json` during checkpoint commits to record the exact OpenBao secret version active prior to that checkpoint while keeping live in-memory session configs unversioned. See [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md).

### External Repository
A user-configured remote Git repository mounted into an agent session's OpenSandbox environment under `/projects/{mount_name}`. When discussing persistence and versioning of agent state and external repositories, Seamus uses four context-specific terms for the synchronization chain `Upstream ↔ Mirror ↔ Fork ↔ Sandbox`:
- **Upstream**: the original external Git repository (`ExternalRepositoryConfig.url`).
- **Mirror**: the harness-wide Gitea repository in the `mirrors` organization holding the same data as Upstream — cloned and pushed directly by Seamus without using Gitea's built-in pull-mirror facility.
- **Fork**: the session-owned Gitea repository forked (in Gitea terms) from the Mirror (or from a parent session's fork) inside `agent-{agent_id.hex}`.
- **Sandbox**: the working clone inside the agent's execution sandbox (`/projects/{mount_name}`), cloned from the Fork (`origin`).

Agents run normal Git commands (`git status`, `git commit`, `git diff`) in their Sandbox copy without polluting Mirrors or coupling semantic history to Seamus internals.

### Mirrors Organization
A dedicated, system-wide Gitea organization named `mirrors` hosting harness-wide Mirror repositories for external Git repositories configured across Seamus agents.

### External Repository Mirror
A harness-wide writable Gitea repository in `mirrors/project-{project_name}-{url_hash_8}` (e.g. `mirrors/project-seamus-a1b2c3d4`) holding the mirrored contents of an Upstream repository (cloned and pushed directly by Seamus rather than via Gitea's pull-mirror facility).

### External Repository Session Fork
A dedicated writable Gitea repository created in the agent's organization under `agent-{agent_id.hex}/project-{project_name}-{url_hash_8}-{session_hash_8}` forked from the Mirror (or from the parent session's mount fork for branched sessions). Cloned directly into the execution sandbox at `/projects/{mount_name}`. Dual-index checkpoint commits push snapshots (`refs/seamus/sessions/{session_id}/attachments/{id}/checkpoints/{checkpoint_id}`) directly to this session-specific Fork; internal `seamus/*` branches represent agent state and are never automatically pushed to the Mirror (though an operator may manually push/pull them via the matrix).

### Dual-Index Checkpoint
An automated filesystem snapshot mechanism that stages the working tree into an isolated, out-of-tree Git index (`.seamus_indexes/{attachment_id}.idx`) via `GIT_INDEX_FILE` and creates snapshot commits pushed to the session fork on Gitea (`refs/seamus/sessions/{session_id}/attachments/{id}/checkpoints/{checkpoint_id}`). Dual-index checkpointing ensures that Seamus snapshots capture all modified and untracked files (respecting `.gitignore`) without altering the agent's active `.git/index`, `HEAD`, or working tree.

### Project Attachment ID
A unique 8-character identifier (`uuid4().hex[:8]`) distinguishing a specific repository attachment in a session's configuration (`ExternalRepositoryConfig.id`) from the underlying project identity (`project_id = f"proj-{url_hash_8}"`), allowing independent mount configurations and collision-free index storage.

### Local Model Provider (Ollama)
An inference backend running entirely locally (either via the Docker Compose `ollama` service or on the host machine) that does not require external cloud API keys and enables private, offline execution of open-weights models (`InferenceFormat.OLLAMA`).

### Active Model Execution Management
The harness responsibility of explicitly verifying daemon responsiveness via HTTP healthchecks, checking model availability, and pre-loading models into GPU/CPU memory (`POST /api/generate`)—including automated model pulling (`POST /api/pull`) when missing—prior to initializing LangChain execution, ensuring local models are immediately operational.

### UAX #31 Identifier
The identifier syntax standard defined in Unicode Standard Annex #31 and strictly enforced by the A2UI v1.0 specification (`^[\p{XID_Start}_][\p{XID_Continue}]*$`, matching Python's `str.isidentifier()`). Disallows hyphens (`-`) and special characters in component IDs, requiring snake_case or alphanumeric naming.

### Reasoning Effort
A tiered execution setting (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `default`) supported by frontier reasoning models (such as `o1` and `o3-mini`) that governs the depth of the model's internal chain-of-thought tokens, trading inference latency and compute cost against reasoning rigor.

### Retained Skills
A designated subset of active skills explicitly carried forward across thread boundaries and Plan Mode phase transitions (`discuss` -> `make` -> `execute`), guaranteeing workflow continuity for core capabilities (e.g. `artifacts`) while dropping ephemeral exploratory skills.

### Tool Labeling Resource
The centralized JSON mapping resource (`src/seamus/harness/resources/tool_labeling.json`) defining semantic tool domains (`opensandbox`, `sandbox`, `harness`, `seamus`, `deepagents`, `planning`, `artifacts`, `a2ui`, `skills`, `web`, `duckduckgo`) and their associated hex color badges for structured presentation and filtering in the Agent Inspector.

### Artifacts Implementation
An enum setting (`none` | `seamus`) on `AgentConfig` governing whether interactive A2UI artifacts, questionnaires, forms, and plan artifacts are enabled for an agent session. When set to `none`, the harness excludes all artifact-related tools (`make_artifact`, `make_questionnaire`, `make_form`, `make_plan`, `update_plan`, `edit_plan`, `wait_for_click`), suppresses discovery of bundled skills (`artifacts`, `a2ui_components`), and sanitizes system prompts of all artifact instructions and `/artifacts` mount paths.

### Chat Bubble
A single atomic visual unit in the conversational message pane representing a user message, an assistant reasoning block, a text paragraph/part, an individual tool call card, or an inter-thread transition delimiter.

### API Batch Size
The number of chat bubbles fetched per HTTP request from the paginated `/messages` REST API endpoint (`api_batch_size`, default 50).

### UI Batch Size
The maximum number of chat bubbles rendered into the browser DOM before and after the active viewport anchor (`ui_batch_size`, default 200), keeping total DOM elements bounded to at most $2 \times \text{ui\_batch\_size} + 1$.

### Memory Batch Size
The maximum number of chat bubbles retained in browser memory before and after the active viewport anchor (`memory_batch_size`, default 300) as lightweight JSON objects, avoiding network requests during localized scrolling while strictly bounding JavaScript heap consumption.

### Compact Stream Mode
A chat stream presentation mode (decisions 0094/0095) toggled via the `[...]` ellipsis button in the top-bar toggle cluster (`[...] | [R] | [T]`), distinct from the individual reasoning `[R]` and tool-call `[T]` visibility toggles (decision 0086). While enabled, both hidden-content categories are omitted from `/messages` fetches, the remembered R/T state renders grayed but stays clickable (clicking one flips it and turns compact off), and one compact stream separator — a full-viewport-width non-bubble row with per-category counts and a pixel trace capped at 25 slots (exactly 3 gray omitted middle squares when truncated) — renders above each visible text bubble (user or assistant), summarizing exactly the hidden content hidden since the previous visible text bubble (the "gap").

### State Archive
A single `.tar.gz` file, produced by `scripts/dump_state.py`, containing everything needed to re-create a Seamus installation's durable state: the two PostgreSQL dumps (`seamus` and `gitea`), the archived Gitea data volume, and the state manifest. Vault secrets, the workspace volume, model caches, OpenSandbox volumes, and `.env` are deliberately outside its scope. See [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md).

### State Manifest
The `manifest.json` member inside a state archive. It records the format name and version, creation time, compose project, Seamus clone state, discovered image versions, Gitea users/orgs/repositories with ref shas, the schema fingerprint, per-table row counts, selected `system_state` keys, per-member SHA-256 checksums, warnings, and the explicit list of excluded surfaces. It is both the archive's provenance record and the sole input to the destructive restore plan.

### Restore Verification
The post-restore comparison of a live installation against its state manifest: per-table row counts, `system_state` key values, Gitea users, organizations, repositories and their ref shas, and backend `/health`. Divergences are reported as hard failures (nonzero exit) rather than being silently tolerated; schema drift, a missing `.env`, and a Seamus commit mismatch remain warnings.

### Strengthen Visual Organization
A UI refinement directive meaning: improve readability and component delineation in views where items or sections visually merge together, by introducing structured cards, subtle outlines/borders, section dividers, shaded headers, responsive grids, and clear spacing/badges—without overdoing visual noise. In the Seamus Web UI, styling must be implemented with semantic CSS classes in `ui/src/App.css` using the app's CSS custom properties (the UI does not use Tailwind CSS, so unbacked utility classes are ignored at runtime).

### Cost Source
The provenance classification recorded on every `llm_usage` row ([0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md)):
- `provider`: Monetary USD cost returned directly by OpenRouter (`cost` or `cost_details.upstream_inference_cost`).
- `estimated`: Monetary USD cost calculated locally from the cached OpenRouter `/models` pricing catalog (`PricingCatalog`).
- `unavailable`: No provider cost or catalog rate was available (for example, `openai`/`ollama` providers or `-1` dynamic-router sentinels).

### Usage Source
Indicates which OpenAI SDK extraction path captured a `RawUsage` measurement: `stream` (from the usage-bearing final streaming chunk in `_convert_chunk_to_generation_chunk`) or `response` (from a non-streaming completion in `_create_chat_result`).

### Daemon Spend
Token usage and USD cost attributed to one-shot non-agentic background daemons (`role="daemon"`, `daemon_kind` in `{"naming", "autocontinue"}`). Tracked distinctly in `llm_usage` and shown as a separate subtotal in the Inspector while included in session totals by default.

### Active vs. Total Agent Cost
The two agent-level cost aggregates displayed in the navigation tree (`<slug> <active> (<total>)`) and Inspector: **active agent cost** sums spend over unarchived sessions only, whereas **total agent cost** sums spend across all existing sessions including archived ones (hard-deleted sessions cascade-remove their usage rows and are not accounted).

### Session Health Supervisor
The zero-LLM per-session runtime state machine (`SessionHealthSupervisor` in `src/seamus/harness/health.py`) that monitors transient provider errors, tool loops, stagnation, and empty terminal turns, scores session health, and executes or previews tiered recovery responders ([0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md)).

### Health Mode
The three-way operating mode governing `SessionHealthConfig.mode`: `observe` (default — detect signals and record Trigger → Observed cards without altering prompts, tools, seeds, attempts, or pause state), `active` (run the automated tiered recovery ladder), or `off` (bypass both detection and UI telemetry).

### LLM Health Judge (Tier N)
The structured final-fallback LLM evaluator (`src/seamus/harness/health_judge.py`, `HealthJudgeConfig` under `AgentConfig.health.judge`, replacing legacy `daemons.autocontinue` per [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md)). Invoked only after \$0 deterministic classifiers/retries cannot resolve an unclassified runtime crash or stubborn pre-pause stall, emitting structured `HealthJudgeDecision` actions (`retry_clean_point`, `retry_with_reseed`, `inject_guidance`, `pause_consult`, `fail`) recorded as `HEALTH_INTERVENTION(llm_judge)` cards.

### Stall Signal
A typed diagnostic event (`HEALTH_SIGNAL`, `StallSignal`) emitted when a health detector or crash classifier trips across four families: F1 (`transient_provider_error`, `permanent_provider_error`, `ambiguous_execution_error`), F2 (`identical_tool_call`, `identical_tool_output`, `tool_error_cluster`), F3 (`same_mistake_signature`, `workspace_stagnation`), and F4 (`continue_needed`).

### Health Intervention
A typed recovery or observation record (`HEALTH_INTERVENTION`, `HealthIntervention`) paired by `signal_id` with a `StallSignal` (`EvidenceNote`, `ToolkitSwap`, `CleanPointReseed`, `AutoContinue`, `BackoffHold`, `PauseConsult`, or `LLMJudge`), surfaced in chat as a single Trigger → Fix `HealthEventCard`. Prompt/tool steering stays inside the active `Attempt`, while failure retries and seed increments (`BackoffHold`, `CleanPointReseed`, `LLMJudge` retry actions) explicitly fork a `RECOVERY` `Attempt`.

### Health Score
An exponential moving average (`0–100`) maintained by `SessionHealthSupervisor` that decays on health signals and recovers gradually on clean tool executions; serves as a UI display projection (`health_status`) while responders remain driven by typed signal triage.

### Resample Seed & `resample_k`
An unbounded deterministic SHA-256 hash-chained sampling seed (`derive_session_seed(session_id, resample_k) -> 31-bit non-negative int`) sent to compatible OpenAI/OpenRouter endpoints and incremented cleanly via `InferenceConfig.resample_k` whenever a `Clean-Point Reseed` occurs.

### Clean-Point Reseed
Combined recovery action (**R4-B + R5**) that cooperatively drains the active run (`RunControl.request_drain("health_reseed")`) and forks a `RECOVERY` `Attempt` via `HarnessStore.fork_attempt_async()` from the last clean bubble while incrementing `inference.resample_k` and seeding a carryover corrective note.

### Agent Supervision Middleware
The reusable DeepAgents middleware (`SupervisionMiddleware` in `src/seamus/harness/supervision.py`) that embeds periodic external supervision directly into a DeepAgent's LangGraph execution loop, owning schedule countdowns, incremental message windowing, Thread-scoped history persistence, and safe directive injection ([0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md)).

### Supervisor
A sync or async callable conforming to the `Supervisor` protocol (`(SupervisionContext) -> SupervisionResult | Awaitable[SupervisionResult]`) that evaluates an incremental window of main-agent messages and prior supervision history to produce an optional `directive` and/or opaque `record`.

### Scheduler
A sync or async callable conforming to the `Scheduler` protocol (`(ScheduleContext) -> int | None | ScheduleDefer | Awaitable[...]`) invoked initially before the first main-agent inference and after each completed supervision to decide how many main-agent inferences should elapse before the next supervision (`0` for immediate, positive `N`, `None` to disable, or `ScheduleDefer.NEXT_USER_MESSAGE` to suspend until the user speaks; consecutive `0`s without an intervening inference raise `ValueError`).

### Supervision Directive & Record
The two independent fields of `SupervisionResult`: `directive` (`str | None`) is an optional instruction injected into the agent's conversation as a tagged `HumanMessage` (never surfaced in subsequent `SupervisionContext.messages`, only in `previous_results`), while `record` (`Any`) is opaque supervisor-owned data persisted in LangGraph Thread state for subsequent supervisors and schedulers.

### Supervisor Prompt (Chat)
The explicit, LLM-authored goal anchor used by Chat-mode supervision. Unlike a phase prompt or an approved plan, it is re-derived from the conversation transcript by the prompt-prep daemon and circulated to the directive supervisor, which reads nothing else about the user's intent ([0110-chat-mode-supervision.md](../decisions/0110-chat-mode-supervision.md)).

### Prompt-Prep Daemon
The Chat-mode daemon (`ChatPromptPrepSupervisor`, attributed as `chat_prompt_prep`) that maintains the Supervisor Prompt: it reads the full transcript and prior prep checkpoint and returns `status` (`ready` | `needs_more_context`), `goal_summary`, `supervisor_prompt`, `change_reason`, `next_check`, and `supervision_adjustment_pct`. It emits no directives itself.

### Defer Until Next User Message
`ScheduleDefer.NEXT_USER_MESSAGE`, a scheduler return value meaning "suspend until the user speaks again" as opposed to `None` ("never schedule again"). It persists as `awaiting_user_message` on the schedule entry and re-arms on the next non-directive `HumanMessage` ([0110-chat-mode-supervision.md](../decisions/0110-chat-mode-supervision.md)).

### Spend Budget
A declarative cap on LLM spend within one usage scope, expressed as "spend at most X of Y, report at thresholds T1, T2, …" where the scope (`agent`, `session`, `thread`, `attempt`, `mode`) bounds the spend and the unit is either USD or one token metric. Several spend budgets may be active at once; each reports and latches independently ([0122-budgeting-and-spend-limits.md](../decisions/0122-budgeting-and-spend-limits.md)).


### Budget Rule
One entry of `BudgetConfig.rules`: an `id`, a `scope` (plus `mode` when the scope is `mode`), exactly one of `usd_limit` / `token_limit`, the `token_kind` for the token case, the report-at `thresholds`, and the `include_daemons` / `follow_forks` switches. It is configuration only — the accumulated meter lives in `BudgetEvaluator`.


### Spend Total vs Allowance Offset
The two scalars the meter tracks. `spend_total` is true cumulative spend and drives the inspector, the chip and the audit trail. `allowance_offset` is cumulative spend captured at the last reset and is shared by *every* rule in the session, because the exhaustion policy is global. The enforced counter is `spend_total − allowance_offset`, so a reset is a meter zero rather than a limit change.


### Exhaustion Latch
The edge-triggered state that makes a spend budget safe: crossing a limit latches the rule exactly once, so a user resume (`dispatch_user_input()` auto-unpauses) cannot immediately re-pause the session. The latch clears only on reset, explicit extend, disable, or a resume under a non-pausing policy ([INV-093](./invariants.md#inv-093-budget-accounting-and-edge-triggered-exhaustion)).


### Exhaustion Policy
The pair of session-wide settings that decide what happens at the limit: `on_exhausted` (`pause` | `grace_then_pause` | `autoresume`) and `when_over_budget` (`nothing` | `complain` | `reset`). `grace_then_pause` first emits one phase-aware wrap-up advisory and allows `grace_inferences` more calls before the drain; `reset` turns each user resume into a fresh meter.


### Subagent Lane
The subset of a session's AG-UI event stream attributable to one delegated subagent run, identified by `subagent_run_id` / `subagentRunId`. Lane events (`SUBAGENT_STARTED` / `SUBAGENT_FINISHED` / `SUBAGENT_ERROR` plus every `TEXT_MESSAGE_*`, `REASONING_*`, `TOOL_CALL_*`, and `STEP_*` event carrying the id) interleave with parent events in the same single stream, so consumers must classify lane traffic before any last-message fallback. It is distinct from the parent transcript, which is the lane-free event sequence that yields chat bubbles ([0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md)).

### Subagent Card
The nested transcript block rendered inside a parent `task` tool card for one delegated run, driven entirely by `ToolCallRecord.subagent` (`SubagentRunSchema`: name, description, status `wip` | `done` | `error`, lane parts, `result`, `error`). The card is presentation only: the parent `task` card stays exactly one bubble and one hidden `tool` pixel, and the card is gated by the `showSubagents` stream toggle — never by bubble extraction or compact-gap accounting ([0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md)).

### Pinned Session
A session whose server-persisted `pinned` flag is true. Pinning is purely advisory navigation state: it never reorders sessions and never affects execution. The Pinned sidebar mode renders the pinned, non-archived sessions of the active tree as a flat cross-agent roster; archiving preserves the flag but removes the session from the roster, so archived sessions are never shown as pinned. Distinct from the `RowActionGroup` inline-edit "pinned" accept tick, which is a transient UI affordance on the same row (see [0126-01](../decisions/0126-01-pinned-sessions-and-status-filter.md)).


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
- [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md)
- [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md)
- [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md)
- [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md)
- [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md)
- [0044-interactive-web-terminal.md](../decisions/0044-interactive-web-terminal.md)
- [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md)
- [0046-daemons-naming.md](../decisions/0046-daemons-naming.md)
- [0050-web-search-tool.md](../decisions/0050-web-search-tool.md)
- [0051-chat-bubble-timestamps-and-sequence-indexing.md](../decisions/0051-chat-bubble-timestamps-and-sequence-indexing.md)
- [0052-backlog-low-hanging-fruits.md](../decisions/0052-backlog-low-hanging-fruits.md)
- [0055-artifacts-implementation-toggle.md](../decisions/0055-artifacts-implementation-toggle.md)
- [0070-SUPERSEDED-autocontinue-daemon.md](../decisions/0070-SUPERSEDED-autocontinue-daemon.md)
- [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md)
- [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md)
- [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md)
- [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md)
- [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md)
- [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md)
- [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md)
- [0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md)
- [0122-budgeting-and-spend-limits.md](../decisions/0122-budgeting-and-spend-limits.md)
- [artifacts.md](./artifacts.md)
- [threads_modes_personas.md](./threads_modes_personas.md)
- [architecture.md](./architecture.md)
- [persistence.md](./persistence.md)
- [abstractions.md](./abstractions.md)
- [backlog.md](./backlog.md)
