# Seamus: Features & Capabilities

> **A deep agent harness that I fully own and can customize.**

Seamus is an open, self-hosted, deep agent execution harness and developer workspace. Engineered from the ground up for total developer ownership, Seamus frees you from opaque cloud agent silos, proprietary platforms, and insecure local scripts. Every component—from multi-container sandbox execution and Git-native checkpoint persistence to interactive adaptive UI surfaces and zero-leak secrets management—is transparent, inspectable, and under your absolute control.

---

## Table of Contents

1. [At a Glance](#at-a-glance)
   - [Why Seamus? The Value Proposition](#why-seamus-the-value-proposition)
   - [Architectural Highlights](#architectural-highlights)
   - [Competitive Matrix](#competitive-matrix)
2. [Deep-Dive Feature Breakdown](#deep-dive-feature-breakdown)
   - [1. Agent, Session & Thread Architecture](#1-agent-session--thread-architecture)
   - [2. Multi-Container Execution & Filesystem Sandboxing](#2-multi-container-execution--filesystem-sandboxing)
   - [3. Git-Native Persistence, Checkpointing & Provenance](#3-git-native-persistence-checkpointing--provenance)
   - [4. Operational Modes & Structured Plan Lifecycle](#4-operational-modes--structured-plan-lifecycle)
   - [5. Adaptive UI (A2UI v1.0) & Dynamic Artifacts](#5-adaptive-ui-a2ui-v10--dynamic-artifacts)
   - [6. Anthropic Skills System & Precedence Engine](#6-anthropic-skills-system--precedence-engine)
   - [7. Enterprise Secrets Vault (OpenBao KV v2)](#7-enterprise-secrets-vault-openbao-kv-v2)
   - [8. Developer Web UI & Workspace Ergonomics](#8-developer-web-ui--workspace-ergonomics)
   - [9. DeepAgent Runtime Introspection & Inspector](#9-deepagent-runtime-introspection--inspector)
   - [10. Telemetry & Observability (Pydantic Logfire & OpenTelemetry)](#10-telemetry--observability-pydantic-logfire--opentelemetry)
   - [11. 1-Click Zero-Friction Stack Launch](#11-1-click-zero-friction-stack-launch)
   - [12. Local Model Inference & Active Ollama Lifecycle Management](#12-local-model-inference--active-ollama-lifecycle-management)
   - [13. Non-Agentic Daemons, Automated Naming & Autocontinue Recovery](#13-non-agentic-daemons-automated-naming--autocontinue-recovery)
   - [14. Steerable Model Provider & Inspector Queue Editor](#14-steerable-model-provider--inspector-queue-editor)
   - [15. LLM Usage & Cost Tracking](#15-llm-usage--cost-tracking)
   - [16. Installation State Dump & Restore](#16-installation-state-dump--restore)
   - [17. Session Health Monitoring & Stall Recovery](#17-session-health-monitoring--stall-recovery)
   - [18. Archived Agents & Sessions Browser](#18-archived-agents--sessions-browser)
   - [19. Spend Budgets & Adaptive Exhaustion Policies](#19-spend-budgets--adaptive-exhaustion-policies)
   - [20. User Metadata & Inline Thread Comments](#20-user-metadata--inline-thread-comments)
3. [Every Goddamn Flag (Exhaustive Configuration & Reference Manual)](#every-goddamn-flag-exhaustive-configuration--reference-manual)
   - [CLI Flags & Scripts (`run.sh`)](#cli-flags--scripts-runsh)
   - [State Archive Scripts (`scripts/dump_state.py`, `scripts/restore_state.py`)](#state-archive-scripts-scriptsdump_statepy-scriptsrestore_statepy)
   - [Complete Environment Variables Reference](#complete-environment-variables-reference)
   - [Agent & Inference Configuration Schema (`AgentConfig` & `InferenceConfig`)](#agent--inference-configuration-schema-agentconfig--inferenceconfig)
   - [System Settings Schema (`SystemSettings`)](#system-settings-schema-systemsettings)
   - [Docker Compose Topology, Ports & Volumes](#docker-compose-topology-ports--volumes)
   - [Sandbox Filesystem Mount Paths](#sandbox-filesystem-mount-paths)
   - [Harness Tools Palette & Lifecycle Transitions](#harness-tools-palette--lifecycle-transitions)
   - [REST API Endpoints Reference (`/api/v-alpha/`)](#rest-api-endpoints-reference-apiv-alpha)

---

## At a Glance

### Why Seamus? The Value Proposition

| Core Problem in Modern AI Agents | The Seamus Solution |
| :--- | :--- |
| **Black-box hosted agent clouds** lock your data, prompt techniques, and agent workflows inside proprietary vendor platforms. | **100% self-hosted & developer-owned.** Run on your own Linux machine or private cluster. Full source access across the entire stack. |
| **Unsafe local execution** lets agents run arbitrary bash commands and mutate files directly on your workstation. | **Heavyweight container sandboxing (OpenSandbox + Docker).** Agents execute strictly inside isolated disposable Linux containers with read-write workspace/project mounts and read-only harness artifact/skill mounts. |
| **Volatile, ephemeral memory** that vanishes on crash, with no audit trail or rollback capability. | **Git-native persistence (Gitea + GitCheckpointSaver).** Every turn, tool call, checkpoint, and file mutation is an immutable Git commit with branches, commit logs, and Sync Pull Requests. |
| **Uncontrolled runaway coding loops** where agents start editing critical code before understanding the task or architecture. | **Rigorous three-phase Plan Mode (`discuss` &rarr; `make` &rarr; `execute`).** Enforces exploration, self-sufficient notes authoring, disciplined plan synthesis, and explicit human-in-the-loop review before code mutation. |
| **Flat, unformatted text chat** incapable of collecting structured answers or presenting interactive forms. | **Adaptive UI (A2UI v1.0).** Agents render interactive questionnaires that block until answered, tabbed configuration forms, and dedicated Plan tabs with inline section comments and Proceed gates. |
| **Leaked API keys and plaintext secrets** committed to git repositories, logged in traces, or saved in disk files. | **Integrated OpenBao Secrets Vault (KV v2).** Symbolic `${secret('/path')}` references, strictly in-memory resolution, zero disk secrets, and version-pinned snapshotting in checkpoint commits. |
| **Static, rigid agent configurations** that cannot be extended with modular capabilities. | **Anthropic Skills Standard (`SKILL.md`).** Drop in modular skills with a multi-tiered priority engine spanning bundled, session, background, and system directories. |
| **Opaque reasoning and invisible prompts** making it impossible to debug hallucinations or bad tool calls. | **DeepAgent Inspector.** Deconstructs composite LMXML system prompts into layered cards, exposes registered JSON tool schemas, tracks active todos, and surfaces live diffs. |

### Architectural Highlights

```
+------------------------------------------------------------------------------------+
|                                    React 19 SPA                                    |
|   [Hierarchical Sidebar] <---> [Multi-Thread Chat & A2UI] <---> [Changes Diff Tab] |
|   [DeepAgent Inspector]  <---> [In-Browser Modal & Raw JSON Config Editor]         |
+------------------------------------------------------------------------------------+
                                         │ (HTTP REST & Real-Time SSE Streams)
                                         ▼
+------------------------------------------------------------------------------------+
|                                 FastAPI Backend                                    |
|   • Singleton ConfigTemplate & SystemSettingsStore                                 |
|   • SessionAgentRunner (DeepAgent Runtime + ReasoningChatOpenAI)                   |
|   • OpenBao Secrets Vault Client & Symbolic Expression Interpolator                |
|   • AG-UI Event Broadcaster (Pub-Sub & History Replay)                            |
|   • DynamicSystemPromptMiddleware (Structured LMXML Scaffold)                     |
+------------------------------------------------------------------------------------+
                   │                                             │
                   ▼                                             ▼
+-------------------------------------+       +--------------------------------------+
|       OpenSandbox Execution         |       |      Git Persistence & State         |
|  • Containerized execution sandbox  |       |  • Gitea Git Server (Port 3001)      |
|  • Mounts /workspace (data/)        |       |  • Repository per Agent (agent-{id}) |
|  • Mounts /artifacts (read-only)    |       |  • Branch per Session (session/{id}) |
|  • Mounts /skills/bundled (ro)      |       |  • Automated GitCheckpointSaver      |
|  • Mounts system skills (ro)        |       |  • Automated Sync PR Lifecycle       |
|  • Dynamic mode mount policies      |       |  • Zero database in harness backend  |
+-------------------------------------+       +--------------------------------------+
                   │                                             │
                   ▼                                             ▼
+-------------------------------------+       +--------------------------------------+
|          OpenBao Secrets            |       |         Observability Stack          |
|  • OpenBao KV v2 Engine             |       |  • Pydantic Logfire Tracing          |
|  • Token & Key Management           |       |  • OpenTelemetry Native Exporters    |
|  • Version-pinned snapshots         |       |  • Sensitive Credential Scrubbing    |
+-------------------------------------+       +--------------------------------------+
```

### Competitive Matrix

| Feature | Generic Python Frameworks (LangChain vanilla, CrewAI, AutoGen) | Cloud Coding Agents (Cursor, Claude Code, Windsurf) | Seamus Deep Agent Harness |
| :--- | :---: | :---: | :---: |
| **Self-Hosted Ownership** | Partial (requires custom wiring) | No (Vendor Cloud) | **Yes (100% owned & self-hosted)** |
| **Execution Sandboxing** | None (runs directly on host) | Local Process / Cloud VM | **Docker Container (OpenSandbox)** |
| **Persistence Engine** | SQLite / Vector DB / In-memory | Proprietary Cloud DB | **Native Git Repository (Gitea)** |
| **State Rollback & Audit** | Difficult / Manual | Opaque Cloud History | **Git Commits & Branch Provenance** |
| **Workflow Discipline** | Single loop / Freeform | Uncontrolled coding loop | **Phased Plan Mode (`discuss` &rarr; `make` &rarr; `execute`)** |
| **Interactive UI Artifacts** | Text only | Basic diff views | **A2UI v1.0 (Questionnaires, Forms, Plans)** |
| **Secrets Management** | Plaintext `.env` files | Proprietary Cloud Vault | **OpenBao KV v2 + Symbolic References** |
| **Skill Extensibility** | Custom python functions | Proprietary extensions | **Anthropic Skills Standard (`SKILL.md`)** |
| **Inspection & Debugging** | Print statements / loggers | Minimal | **DeepAgent Inspector + LMXML Prompts** |
| **One-Click Local Launch** | Multi-step manual setup | N/A (Desktop app) | **Automated `./run.sh` Stack Orchestration** |

---

## Deep-Dive Feature Breakdown

### 1. Agent, Session, Attempt & Thread Architecture

Seamus organizes work into a clean four-tiered entity hierarchy governed by the **Discrimination Rule** (*"A change of intent creates a Session. A change of execution epoch creates an Attempt. A change of operational mode/phase or Sync PR acceptance creates a Thread"*):

- **Agent**: An autonomous software identity configured with a baseline **Persona** (such as `Coder`), inference configuration, custom system prompts, and tools. Each agent owns a dedicated Gitea organization (`agent-{agent_id.hex}`) isolating its baseline repository (`agent`) and session repositories.
- **Session (Conversation)**: An isolated user-intent task and conversational context. A session creates a dedicated Git repository (`session-{session_id}`) within the agent organization, forked from the baseline `agent` repository (or from a parent session repository during session branching), executing on `main`, with its own cross-fork Sync PR, mounted external repo forks, and OpenSandbox mount key. Sessions support lifecycle states (`ACTIVE`, `KILLED`, `FAILED`), a single-session **Pause** toggle (blue **Pause** button next to **Kill Session** that lets currently executing tools finish and checkpoint before suspending new tools, inference requests, and daemons, renders queued tools as **Paused**, permits live reconfiguration, and lets a user message cancel pending tools and auto-resume), and **Granular Bidirectional Session Branching**, allowing you to fork a new child **intent** `Session` from any historical item either *before* or *after* the item with commit-level provenance.
- **Attempt (Execution Epoch)**: An ordered, parent-linked execution epoch inside a `Session` (`trigger` in `initial`, `retry`, `reconfigure`, `recovery`). An `Attempt` owns the runtime config snapshot, `active_plan_id`, `AttemptStatus` (`ACTIVE`, `FAILED`, `SUPERSEDED`), and parent DAG provenance (`AttemptProvenance`), separating *what the user is trying to do* (`Session`) from *how the runtime executes it right now*. Autocontinue recovery, manual **Retry from here**, and execution-relevant config edits fork a new `Attempt` inside the same `Session` (using monotonic `rewind:` commits on `main` and `refs/seamus/attempts/{id}/tip` ref pinning) instead of multiplying `FAILED` sibling sessions or closing the Sync PR.
- **Thread**: A sequential execution segment inside an `Attempt` (`attempt_id`) representing a discrete operational mode or plan phase. Only the most recent thread in the active head Attempt is open; earlier threads are sealed. Mode switches automatically close the active thread and spawn a fresh thread, reusing empty threads to eliminate clutter.
- **Manual Session Ordering & Cross-Agent Session Moves**: The sidebar lists each agent's sessions in a persisted, operator-owned order. Drag a session onto a sibling to reorder it, drag it onto another agent's header (or use the **Move to agent…** action) to hand it to that agent, and the move carries the session's workspace directory, Gitea `session-{id}` repository and every `project-*` mount fork, usage-ledger rows, and sync state with it — the Sync PR is reopened in the target organization and the session's own config, attempts, threads and history are untouched. Busy sessions are refused with "Session is busy — pause or kill it first."; idle and paused sessions move, and a name clash in the target agent is resolved with a numeric suffix instead of being rejected.
- **Collapsed Row Actions in the Sidebar**: Agent, session, and thread row actions (edit name, archive, delete, move, config) are collapsed behind a single rightmost sliders trigger (`Row actions`) in every tree node. Hovering, focusing, or tapping the trigger unfolds the action group inline to its left, pushing row content (including status pills and `+ New Session`) left; clicking any action folds it immediately, and the inline-edit accept tick stays visible beside the trigger. The agent row's `+ New Session` button remains outside the group ([0116](./decisions/0116-collapsed-row-action-group.md)).
- **Dual Identifier Resolution**: Every Agent, Session, Attempt (UUID or 1-based index), and Thread can be addressed by its canonical identifier or by a human-readable URL-safe slug (e.g. `agent/frontend-bot/session/auth-refactor/thread/discuss-requirements`).

### 2. Multi-Container Execution & Filesystem Sandboxing

Never trust an LLM to run arbitrary commands on your host workstation. Seamus delegates all execution to **OpenSandbox**:

- **Strict Container Isolation**: Agents execute inside containerized Linux environments (default `seamus-sandbox:latest` based on Ubuntu 24.04 with SDKMAN-managed Java, pyenv-managed Python, nvm-managed Node.js, Astral `uv`, build essentials, and the harness Git shim; fully customizable per agent/session via `sandbox_image` or globally via `OPENSANDBOX_IMAGE`). Commands outside the sandbox cannot touch host files or networks.
- **Per-Session Toolchain Manifest**: Each session declares the Java, Python, and Node versions it needs via `toolchains`. After a container is created or recreated, the harness reconciles the sandbox to that manifest before the agent gets control, installing a version the image lacks and always selecting it as the manager default. Runtime `sdk install` / `pyenv install` / `nvm install` results last only for the container's lifetime.
- **Sandboxed Operational Directory (`/workspace`)**: The agent's persistent workspace is mounted at `/workspace`, mapped directly to the session's Git-tracked `data/` directory. Files created or modified inside `/workspace` are tracked, committed, and version-controlled. Everything outside `/workspace` inside the container is transient.
- **Mounted External Git Repositories (`/projects/{name}`)**: Arbitrary user-configured Git repositories are mounted under `/projects/{name}`. Each directory contains a fully functional Git working copy with `.git/`, allowing agents to run `git status`, `git diff`, `git add`, `git commit`, and `git branch` directly inside the container without modifying the host or commingling project code with agent harness internals.
- **Consistent Operational Mounts**: `/workspace` and `/projects/{name}` stay mounted **read-write** across all operational modes and phases (`chat`, `plan/discuss`, `plan/make`, `plan/execute`), avoiding container recycles across phase transitions, while `/artifacts`, `/skills/bundled`, `/skills/system/*`, and the Git RPC shim remain strictly **read-only**. Non-mutation of codebases during `plan/discuss` and `plan/make` is enforced by phase prompt boundaries.
- **Per-Command Timeouts & TTL**: Configurable per-command execution timeout (default: 300s) and container lifetime TTL (default: 3600s).

### 3. Git-Native Persistence, Operational SQL & Provenance

Seamus uses a clean **SQL + Git/Gitea Storage Split** where SQL owns all harness state and configuration while Git/Gitea owns user-facing deliverables and code:

- **Dedicated Agent Organizations**: Each agent owns a dedicated Gitea organization (`agent-{agent_id.hex}`) hosting a baseline repository (`agent`) and session repositories (`session-{session_id}`) executing on `main`.
- **SQL-Authoritative Harness State & Event Deduplication**: Entities (`agents`, `sessions`, `attempts`, `threads`), filtered & streaming-coalesced `thread_events` with immutable (`git_commit_sha`, `checkpoint_id`) time-travel anchors, zero-copy intra-session `Attempt` slicing, content-addressed LangGraph checkpoints (`lg_blob_data` SHA-256 deduplication in `AsyncSqlCheckpointSaver`), external-repo manifests (`thread_external_checkpoints`), and durable `git_outbox` queues persist authoritatively in SQLite/PostgreSQL with lazy SQL hydration, bounded LRU caching, full soft-archive/hard-delete SQL cleanup, and `BACKFILL_SCHEMA_VERSION = 3` compaction migration.
- **Monotonic Attempt Rewinds & Tip Ref Pinning**: Forking an `Attempt` (`retry`, `reconfigure`, `recovery`) pins the outgoing attempt tip under `refs/seamus/attempts/{attempt_id}/tip` and commits a monotonic tree-restore (`rewind:` prefix) on `session-{session_id}:main` rather than force-pushing `main`, keeping the Sync PR monotonic.
- **Zero-Data-Loss Crash Recovery & Multi-Container Continuity**:
  - *Crash-Safe Atomic Persistence*: Artifacts and Git/system workspace files use sibling temp-file atomic writes (`write -> flush -> fsync -> os.replace`), while SQL ACID transactions back harness state, pending waits, todos, and events.
  - *Self-Healing Hydration & Staggered Wakeups*: Hydrates directly from SQL (falling back to Gitea REST `/raw/` and Git Smart HTTP only for legacy pre-0088 repos), self-heals truncated `thread_events` streams from LangGraph SQL checkpoints while preserving commit anchors, syncs unpushed local commits once Gitea returns online, retries hydration in the background if infrastructure wakes up out of order, and automatically resumes mid-turn interrupted `ACTIVE` sessions on startup.
  - *Self-Unsealing Vault, Dynamic Upstream DNS & Sandbox Recreation*: `openbao` automatically unseals itself on every container restart without manual intervention, `frontend` Nginx dynamically re-resolves `backend` container IPs (`resolver 127.0.0.11 valid=5s`), and `SeamusOpenSandboxBackend` transparently re-provisions dead or pruned sandbox containers (`404/409/410` and `502/503/504` dead-`execd` errors) against intact `/workspace` and `/projects/*` mounts.
- **Cross-Fork Sync Pull Requests**: Upon session creation, an automated cross-fork Sync PR is opened from `session-{session_id}:main` targeting `agent:main` within the agent organization. The PR status and live deliverable diff are tracked in real-time. Moving a session to another agent closes that PR, transfers the session repository and its mount forks to the new organization (Gitea repository transfer, with an explicit create/push/delete fallback), and opens a fresh Sync PR there.
- **Operator-Owned Sidebar Order**: Each agent's sessions carry a persisted `position` (`(position, created_at, id)` is the sort key, new sessions append at the end, archived sessions leave a gap that is never compacted), so the sessions an operator cares about stay where they were put across refreshes and restarts.
- **Atomic Thread Acceptance**: Clicking "Accept" in the top bar merges the session's deliverables into `agent:main`, closes the active thread, spawns a fresh thread, and opens a renewed cross-fork Sync PR.
- **Deliverable Isolation**: Git session and agent repositories store exclusively deliverables and code (`data/`, `artifacts/`, `notes/`), never harness config (`agent/config/`) or thread state (`agent/state/`). Pure chat turns produce zero Git commits, and Sync PR merges target `data/` deliverables cleanly.
- **Multi-Tier External Repository Mirroring & Session Forking**: External repositories follow a robust multi-tier topology:
  - System-wide read-only downstream pull mirrors in the `mirrors` organization (`mirrors/project-{project_name}-{url_hash_8}`) synced every 10 minutes.
  - Dedicated writable session-specific forks in the agent's organization (`agent-{hex}/project-{project_name}-{url_hash_8}-{session_hash_8}`) cloned into OpenSandbox at `/projects/{mount_name}`.
  - Snapshots are pushed directly to the session-specific fork in Gitea under `refs/seamus/checkpoints/...` before each agent repository commit using Git's alternate index mechanism (`GIT_INDEX_FILE`), without altering the agent's staged `.git/index`, `HEAD`, or upstream mirror. Session branching restores exact historical states (`semantic_head`, `staged_tree`, and `snapshot_tree`).

### 4. Operational Modes & Structured Plan Lifecycle

Prevent premature code churn with Seamus's opinionated operational mode engine:

```mermaid
stateDiagram-v2
    [*] --> Chat: Direct Dialogue
    [*] --> Plan_Discuss: Systematic Task
    
    state Chat {
        [*] --> Chat_Active: /workspace Read-Write
    }
    
    state Plan_Mode {
        Plan_Discuss --> Plan_Make: Agent calls plan()
        note right of Plan_Discuss
            /workspace: Read-Write
            Explore code, ask questions,
            author self-sufficient notes in /workspace.
            NO code implementation.
        end note
        
        Plan_Make --> Plan_Execute: User clicks "Proceed"
        note right of Plan_Make
            /workspace: Read-Write (prompt boundary)
            Synthesize notes into
            Markdown Plan artifact (or /workspace/plan.md).
            User reviews & adds inline comments.
        end note
        
        note right of Plan_Execute
            /workspace: Read-Write
            Implement & verify code.
        end note
    }
```

- **Chat Mode (`chat`)**: Unconstrained conversational dialogue and immediate code editing. Useful for quick fixes, queries, and interactive debugging. When chat work turns out to need the phased workflow, the agent calls `enter_plan_mode()` ([0125](./decisions/0125-chat-to-plan-transition-and-resume-discussing-tool.md)) to open a new `plan/discuss` thread seeded with the trailing chat messages, so the decision to plan does not cost the user their context. This works with or without artifacts. A ready-to-import steerable queue under `examples/steerable/chat-to-plan/` demonstrates the whole handoff.
  - *Chat Intent Supervision*: Because chat never auto-switches threads, two daemons keep the user's actual goal anchored ([0110](./decisions/0110-chat-mode-supervision.md)). The prompt-prep daemon (`ChatPromptPrepSupervisor`, cadence `chat_supervision.prep_interval`) re-reads the transcript and authors a short **Supervisor Prompt**, marking `ready` or `needs_more_context`. The directive supervisor reads only that prompt plus the incremental activity window and stays silent unless the work drifts, the user reorients, or the goal is met. Greetings and unstated goals cost **zero** directive-supervisor LLM calls: its scheduler defers until a prompt exists and, when the prep daemon asks, until the next user message. A newly authored or changed prompt is verified on the next inference (`1`), otherwise cadence shifts by the prep daemon's bounded `max_adjustment_pct` recommendation. The latest prompt, status, goal, and directive appear in the Agent Inspector's **Chat Supervision** tab.
- **Plan Mode (`plan`)**: A structured three-phase pipeline:
  1. **Discuss (`plan/discuss`)**: The agent reads the codebase, gathers requirements, interviews the user via blocking questionnaires (`make_questionnaire`) or non-blocking forms (`make_form`), and records self-sufficient notes in `/workspace`. Code modification is strictly forbidden. When ready, the agent calls `plan()` to advance to Make.
  2. **Make (`plan/make`)**: The agent synthesizes Discuss notes into the session's Markdown Plan artifact via `make_plan` (or saves `/workspace/plan.md` and presents it in chat when `artifacts_implementation="none"`). The user reviews the rendered plan in a dedicated UI tab, adds section-level comments, and clicks **Proceed** (or approves in chat for `start_executing()`) to authorize execution.
  3. **Execute (`plan/execute`)**: With the plan approved, the agent implements and verifies the deliverables surgically.
  - *Periodic Plan Supervision*: `plan/discuss` and `plan/make` run phase-specific consolidation checkpoints every `plan_supervision_interval` inferences (default `10`, inference `0` omitted) via `SupervisionMiddleware`, while `plan/execute` runs dynamic, plan-aware LLM supervision (`PlanExecuteSupervisor` + adaptive `PlanExecuteScheduler`, [0105](./decisions/0105-plan-execute-supervision-and-health.md)) that reads the approved plan, mounted-repo Git snapshot, and todos, stays silent when on track, and intervenes concisely on debugging thrash, plan drift, scope creep, or wrap-up readiness.
- **Escalation (`enter_plan_mode()`)**: A chat session can enter the Plan workflow on the agent's own initiative. The tool opens a new `plan/discuss` thread seeded with the trailing chat messages and continues the turn there, so the context that motivated planning is not lost. It is exposed only in `chat`, works with or without artifacts, and closes or archives nothing ([0125](./decisions/0125-chat-to-plan-transition-and-resume-discussing-tool.md)).
- **Escape Hatch (`resume_discussing()`)**: The user or agent can abort the plan workflow at any time; the active plan is closed and the session returns to a fresh Discuss thread. Entering Plan mode never closes or archives anything.
- **Plan Archival**: Leaving Plan mode (via `resume_discussing()`, a mode switch, or accepting a plan-mode thread) moves `/workspace/plan.md` and `/workspace/plan.txt` into `/workspace/past-plans/plan-<n>.<ext>` so a stale plan can never be mistaken for the current one. Numbering is monotonic and never reuses gaps.

### 5. Adaptive UI (A2UI v1.0) & Dynamic Artifacts

Move beyond text chat. Seamus implements the open **A2UI (Adaptive Agent User Interface) v1.0** standard to render dynamic, interactive components directly in the browser:

- **Direct Filesystem Persistence**: Artifacts are stored under `<session_workspace>/artifacts/<family>/<uuid>/`, capturing `manifest.json`, `body.json`, pretty-printed `state.json` (recording `state.last_event`), untrimmed event logs (`/interactions/<button_id>.jsonl`), and auxiliary `answers.md` for question-centric artifacts.
- **Automatic Input Snapshots & Static Context**: Interactive buttons automatically capture a value snapshot of all interactive input widgets across the surface into event `data` on click without requiring manual context definitions. Dynamic context pointers (`{path: ...}`) on button actions are disallowed and automatically dropped during normalization with educational mutation logs, while non-dynamic static context (such as `{approved: true}`) is preserved.
- **Embedded Questionnaires (`make_questionnaire`)**: Rendered directly in the chat stream with `blocking=true`. The agent calls `wait_for_click`, pausing execution until the user selects chips, radio options, or fills in text inputs. Answers and context are summarized automatically into `answers.md`.
- **Tabbed Forms (`make_form`)**: Non-blocking forms rendered in dedicated workspace tabs for complex configuration input while the agent continues background tasks.
- **Interactive Implementation Plans (`make_plan`)**: Markdown-rendered plan artifacts with section-level inline commenting, approval indicators, and the interactive **Proceed** action.
- **Conversational Anchors & Tab Close Lifecycle**: Tabbed artifacts (Plans and Forms) surface clickable conversational anchor chips directly beneath the originating tool call in chat, support local tab dismissal via header `×` buttons, and remain accessible from their anchor chips in explicit read-only mode when closed.
- **Auto-Repair & Normalization**: The harness includes automatic component tree normalization (`normalize_a2ui_components`), button declaration auto-synthesis, pre-render surface validation, and structural warning checks to ensure invalid LLM UI JSON never breaks the frontend.
- **Strict UAX #31 Compliance & Reference Remapping**: Component IDs strictly adhere to Unicode Standard Annex #31 (`c_id.isidentifier()`). Hyphenated identifiers and illegal characters are automatically sanitized into snake_case (`submit_btn`, `review_btn`, `proceed_btn`) with all child, trigger, content, and action context references remapped dynamically.
- **Negative Constraint on Redundant Options**: Harness prompts and bundled skills strictly instruct agents never to author explicit "Other" or "Custom" choices when `write_in=True` is enabled on questionnaires, as the A2UI renderer automatically supplies the necessary freeform text input.

### 6. Native LMXML Skills System & Precedence Engine

Extend your agents using the open [Anthropic Agent Skills standard](https://docs.langchain.com/oss/python/deepagents/skills). Skills are self-contained directories with a `SKILL.md` file featuring YAML frontmatter:

- **Native LMXML Progressive Disclosure**: Available skills are rendered directly into the dynamic LMXML system prompt (`<skills><available_skills>...</available_skills></skills>`), allowing the agent to discover capabilities without polluting the context window.
- **Explicit Context Lifecycle (`load_skill` & `unload_skill`)**: The agent explicitly loads full skill instructions into its dynamic prompt using `load_skill(name=...)` when needed, and unloads them with `unload_skill(name=...)` once the workflow is completed to conserve context tokens.
- **Cross-Phase Skill Retention**: Essential active skills (e.g. `artifacts`) can be designated for retention across thread boundaries and Plan Mode phase transitions (`discuss` -> `make` -> `execute`) via `retained_skills`, maintaining capability continuity while shedding exploratory skills.
- **Dynamic Tool Gating**: Tools declared in a skill's `allowed_tools` metadata are gated until the skill is loaded via `load_skill`.
- **Resilient Frontmatter Parsing**: Fault-tolerant parsing handles unquoted colons, JSON-like braces, folded multiline descriptions, and inline tool arrays without silently dropping real-world skills.
- **Multi-Tiered Precedence Engine (INV-035)**: Skills are resolved through an implementation-agnostic hierarchy where higher tiers override lower tiers on naming collisions:
  1. **Bundled Platform Skills** (`/skills/bundled`): Core harness capabilities built directly into Seamus (Highest Priority).
  2. **Visible Session Skills** (`/workspace/skills`): Git-tracked skills inside the session repository.
  3. **Background Session Skills** (`/workspace/.skills`): Hidden, Git-tracked project skills.
  4. **Auxiliary Project Skills** (`/projects/<repo>/skills` and `.skills`): External repository skills.
  5. **System-Wide Host Skills** (`/skills/system/{idx}`): Host directories configured via system settings (mounted read-only).
- **In-Sandbox Mounts**: All skills are mounted into the OpenSandbox container, enabling the agent to read instructions and execute companion scripts safely.

### 7. Enterprise Secrets Vault (OpenBao KV v2)

No more API keys leaked in git commits or environment logs:

- **OpenBao KV v2 Integration**: Native integration with OpenBao (the open-source, community-driven Vault fork) backed by PostgreSQL.
- **Symbolic Secret References**: Configurations use symbolic expressions rather than raw tokens:
  - `${secret('/api-key/inference/openrouter')}`
  - `${secret(path='/api-key/custom', field='token')}`
- **Zero Cleartext on Disk or in Git**: Secret references are resolved strictly in-memory during inference. Files written to disk or pushed to Gitea repositories never contain cleartext secrets.
- **Version-Pinned Exploded Snapshots**: To guarantee reproducible execution, checkpoint commits pin the exact active secret version at the time of execution:
  - `${secret(path='/api-key/inference/openrouter', field='value', version=3)}`
- **In-Browser Vault Management**: Web UI includes a dedicated Secrets tab with token reveal toggles, expression copy-to-clipboard, and live key/value authoring.

### 8. Developer Web UI & Workspace Ergonomics

A desktop-grade React 19 single-page application built with Vite and TypeScript:

- **Persisted Chat Focus Mode**: An icon-only toggle persists its browser-local preference across reloads (off by default when unset) and presents the Chat surface without changing the selected tab or URL, preserving mounted Chat and Terminal state. In standard mode the toggle sits beside the Chat tab; in focus mode it moves immediately before the coordinates in the chat header. Focus mode hides navigation controls and diagnostic transcript content, showing only ordinary user bubbles and assistant response text; focus history fetches page only eligible text for active and archived sessions/threads, and older eligible messages remain reachable. Toggling focus reloads history without reconnecting the shared live stream; leaving focus restores ordinary transcript pagination. In focused session view (`focusMode && isSessionView`), a session-wide **Conversation Map** rail sits to the right of the chat viewport (left of the focus right panel), summarizing normal user/assistant messages, thread-switch boundaries, and inline comments with viewport range highlighting and click/drag navigation across loaded and unloaded history. Its compact header keeps coordinates on the left and mode, budget, cost, and activity controls on the right of one row. Active paused sessions can be resumed directly from focus mode through the existing pause control. See [0127-03](./decisions/0127-03-SUPERSEDED-chat-focus-mode.md), [0129-02](./decisions/0129-02-chat-focus-mode-preference-and-header.md), [0130](./decisions/0130-focus-header-and-paused-resume.md), [0132](./decisions/0132-03-chat-focus-aware-pagination.md), and [0141](./decisions/0141-focused-session-conversation-map.md).
- **Stable Agent Avatars**: Each agent has a locally generated SVG identity derived only from its immutable UUID. The same avatar appears in active/archived sidebar trees, assistant chat messages, and the corresponding Gitea organization logo. User and Seamus/bot chat messages use bundled local SVGs; daemon, supervisory, and synthetic messages retain role icons. No external image service or generated-avatar persistence is used. Team and Git-user avatars remain out of scope until those identities exist. See [0127-02](./decisions/0127-02-agent-avatars.md).
- **Portable Session Export & Import (`.seamus.tar.gz`)**: The **Export** button (`.session-export-btn`) in the chat header opens a unified export modal offering one-click **Download Archive** (`GET /api/v-alpha/agent/{agent}/session/{session}/export`, plus `/archive/.../export` for archived sessions) alongside **Markdown Transcript** generation. The `.seamus.tar.gz` archive packs all session/attempt/thread state, events (including daemon answers and health/supervisory records), comments, external-repo checkpoints, mounted-PR metadata, LLM usage rows, LangGraph checkpoints/blobs, un-resolved configs, referenced `Credential` definitions (never resolving `${secret(...)}` values), and the workspace Git repository (`workspace.bundle` + uncommitted overlay), while excluding external `/projects/*` clones. An **Import Session Archive** icon inside each agent's `RowActionGroup` opens `ImportSessionModal` (`POST /api/v-alpha/agent/{agent}/sessions/import`) to upload an archive under a chosen landing agent, preserving unused UUIDs or minting fresh ones on collision while recording provenance in `Session.past_ids`, preserving existing target credentials, and surfacing any external-repo provisioning failure as a recoverable `FAILED` session. See [0143](./decisions/0143-session-export-import.md).
- **Session Transcript Export to Markdown**: In the same export modal (and derivable directly from any exported `.seamus.tar.gz` archive via `render_transcript_from_archive`), renders the whole session — every Attempt, thread and branch — as one merged Markdown transcript ready to paste into a PR description. Each speaker opens a level-1 heading (`# User`, `# Assistant`, `# Supervisor`, `# Synthetic event`), with continued assistant output staying under the heading that opened the run. Shared prefix content appears exactly once and content discarded by an Attempt fork is shown as a collapsed `<details>` "Rewound" block, so the history of retries and phase changes stays readable. Four presets (**PR** [default], **Showcase**, **Full audit**, **Minimal**) plus per-element toggles (reasoning, tool call names, health events, timestamps, hidden-gap summaries, synthetic/supervisory messages, daemon answers, artifacts, run errors, truncation length) control the output; **PR** and **Minimal** leave daemon answers out by default while **Showcase** and **Full audit** keep them. Messages longer than the truncation length (default 1000 characters, `0` = unlimited) keep their first `floor(n/2)` and last `ceil(n/2)` characters around an `_[… elided N characters]_` marker. The result is generated server-side from the authoritative event stream (never the pruned browser window) and can be copied to the clipboard or downloaded as `.md`. See [0111](./decisions/0111-session-transcript-export.md).
- **Opt-In Session Status Grouping**: The navigation tree can group sessions under non-empty `IDLE`, `WORKING`, `FINISHED`, and `ERROR` headings without changing their persisted manual order within each group. Each heading is a collapsible toggle: clicking its chevron hides or reveals that agent's sessions in the group, persisted per agent and per Active/Archived mode in browser `localStorage` with the same mechanism as agent/session expansion (absent state renders expanded, corrupt state is ignored). Grouping is off by default; cross-agent moves remain available while same-agent sibling reordering is disabled in grouped mode. See [0117](./decisions/0117-session-status-grouping.md) and [0120](./decisions/0120-collapsible-status-groups.md).
- **Awaiting-Interaction Emphasis in the Navigation Tree**: Open thread nodes whose status is `AWAITING_USER` render their green `OPEN` pill with a bold label, while running (`AWAITING_LLM`, `EXECUTING_TOOL`), error, and closed nodes keep the normal weight. See [0108](./decisions/0108-awaiting-thread-open-pill-emphasis.md).
- **1:2 Ergonomic Layout Resizer**: Split layout defaulting to 1:2 (`33.33%` navigation tree / `66.67%` main panel). Features boundary clamping, double-click instant 1:2 reset, and persistent local storage sizing.
- **URL State Synchronization**: Active agent, session, thread, and workspace tab are synchronized with browser URL query parameters (`?agent=...&session=...&thread=...&tab=...`), enabling browser back/forward history navigation and shareable deep links.
- **Real-Time SSE Streaming & Inline Diagnostics**: Live AG-UI event streaming with token-by-token text generation, expandable reasoning blocks, lifecycle state badges, persisted inline `RUN_ERROR` diagnostic cards (error type badge, message, copy-to-clipboard, expandable traceback) rendered directly in the conversation timeline across reloads, and an inline `InferenceStoppedSeparator` marker whenever a run terminates without a trailing text response (such as an empty provider stop after tool calls).
- **Auto-Growing Composer with Expand Toggle & Per-Entity Drafts**: The message composer grows line by line with the draft from a 2-row floor up to 10 rows, then scrolls its own overflow instead of squeezing the transcript; an expand toggle (`Maximize2` / `Minimize2`) raises the floor and cap to 10–24 rows for unusually long prompts. Sizing is always additionally capped at half the window height (never below the current row floor), so the field stays usable on short screens. Each session and each closed thread keeps its own draft in browser `localStorage` (the session view and its open thread share one space), so navigating away clears the composer and returning restores exactly what was typed — including across page reloads and browser restarts, and without the draft ever leaving the browser. Drafts expire 72h after their last text edit (viewing them does not extend that), expired entries are swept automatically, and tabs showing the same session share edits live. A sent message clears the draft; a failed send keeps it. See [0082](./decisions/0082-composer-auto-grow-textarea.md) and [0107](./decisions/0107-composer-drafts-and-tree-expansion-persistence.md).
- **Persisted Agent and Session Ordering**: Drag active agent rows above or below one another to persist their sidebar order across refreshes. Session rows retain their independent per-agent ordering and cross-agent move behavior. Order changes are optimistic and recover from server rejection; archived/read-only trees cannot be reordered. See [0118](./decisions/0118-persisted-agent-ordering.md).
- **Persisted Navigation-Tree Expansion**: Collapsing or expanding agents, sessions, and (in grouped mode) status-group headings in the sidebar tree persists to browser `localStorage`, so the tree keeps its shape across page reloads and browser restarts. Newly created agents/sessions default to expanded, and corrupt stored state is ignored. See [0107](./decisions/0107-composer-drafts-and-tree-expansion-persistence.md) and [0120](./decisions/0120-collapsible-status-groups.md).
- **Changes Diff Viewer**: Dedicated `[Changes]` tab with hierarchical directory tree navigation, flat list view, git status badges (`[A]` Added, `[M]` Modified, `[D]` Deleted, `[R]` Renamed), diff stats (`+N / -M`), syntax-highlighted unified diffs, external Sync PR link, and mounted external repository commit history and uncommitted/staged/untracked file breakdowns.
- **GIT Details Tab**: Dedicated `[GIT details]` tab next to `[Changes]` surfacing mounted repository remote topology (Original Upstream, Gitea Session Fork, Gitea Mirror), Gitea deep links (compare, semantic branch, checkpoints), sandbox and Gitea branch lists with directional ahead/behind counts per peer (`↑N`/`↓M` with "N ahead, M behind <peer>" tooltips), independent **Show external** and **Show internal** controls on Session Fork Branches and Repo / Branch Matrix (initial/current branches remain visible by default; external means branches other than initial/current), bidirectional Sandbox ↔ Gitea push/pull controls, **Push to Git** upstream publishing (supporting both sandbox and Gitea-only branches), and an upstream-only **Fetch** action (per repository card and tab-wide) that refreshes `seamus_upstream/*` and reports failures inline per repository. Every branch name rendered in the tab — the repo-card `initial`/`current` pills, the `Original Upstream` branch line, sandbox and session-fork rows, matrix cells, and the **Push to Git** branch list — carries a copy quick action (`Copy` → `Check` feedback, visible failure state) that copies the name without toggling the surrounding control. Each repository card also carries a **Commit all** panel: a message field plus a button that stages and commits every uncommitted change in that sandbox working copy on the current branch (`git add -A` + `git commit`), refreshes the tab on success, refuses empty messages, clean trees, and unresolved merge conflicts, and never pushes.
- **Interactive Web Terminal & Shell Emulator**: Dedicated `[Terminal]` tab connected directly to the active session's OpenSandbox container. Features real-time Server-Sent Events (SSE) streaming output, command history navigation (`↑`/`↓`), `Tab` shell autocomplete (with inline completion progress indicator and multi-candidate cycling), quick action shortcuts, process interruption (Cancel / `Ctrl+C`), dynamic working directory tracking across commands, and configurable idle session timeouts (`SystemSettings.terminal_session_timeout_seconds`) with reset notices.
- **Granular Bidirectional Chat Branching, In-Session Retry & Tool Grouping**: Every chat bubble, reasoning block, tool execution, user message, and synthetic event features contextual **Branch Before** / **Branch After** buttons (creating a new child **Session**) alongside **Retry from here** (forking a new **Attempt** inside the same session without spawning a sibling session):
  - *Attempt History Strip & Inline Fork Markers*: The `ChatArea` header displays a compact **Attempts** strip (when `attempts.length > 1`) and sidebar session rows show an `N att` badge. The unified stream renders the head Attempt's resolved timeline (ancestor phase threads preceding the fork point plus the head Attempt's own threads, zero duplicated bubbles) with inline `ATTEMPT_TRANSITION` fork markers (`[View #N]`) carrying failed-attempt error types and failure reasons alongside the retry/recovery transition, and `AgentInspector` lists attempt statuses and failure reasons under Runtime & Attempts. Individual sidebar thread rows carry an `N attempts` badge when that phase was retried. Selecting an earlier attempt opens it read-only (`?attempt_id=`) with a banner and disabled composer.
  - *Execution-Relevant Config Auto-Reconfigure & Revival*: Editing execution-relevant config fields (`execution_fingerprint()`) in `ConfigModal` on a non-empty or `FAILED` session automatically forks a `RECONFIGURE` `Attempt` (reviving `FAILED → ACTIVE` and reopening the Sync PR), while cosmetic/daemon edits update in place.
  - *Vertical Layout & Header Pinning*: Branch buttons are arranged vertically at constant fixed size (matching the ~32px height of a collapsed bubble). When a bubble is expanded or multi-line, "Branch Before" sticks to the top of the bubble and "Branch After" sticks to the lower border of the bottom.
  - *Tool Grouping & Visual Brace*: When a single model inference results in multiple tool calls, they are grouped with a visual brace on the left. Individual calls size to fit their content, with "Branch Before" placed directly to the right of the first tool call and "Branch After" placed directly to the right of the last tool call. Branching before restarts all tool executions in the group; branching after keeps all tool results. Single-call inferences omit the brace to minimize visual clutter.
  - *Precise Provenance Indicators & Mode Continuity*: Branched sessions preserve the parent thread's operational mode and phase (`chat`, `plan/discuss`, `plan/make`, `plan/execute`). In child sessions, the "branched before/after" provenance line is placed directly relative to the branch point: above or below target user messages, synthetic events, bot messages, or reasoning blocks; and for tool calls or braced tool groups, running underneath the tool call bubble(s) at the vertical midpoint (or between them for an even number of calls) with the provenance pill to the right when branched before, or below the tool/group when branched after.
  - *Branch Before*:
    - **User Message / System Event**: Reverts the session state to prior to the message being sent, returning to `AWAITING_USER`.
    - **Bot Message / Thinking**: Truncates history prior to the generation and re-runs inference (`AWAITING_LLM`) to generate a fresh response or reasoning block.
    - **Tool Call / Group**: Slices the thread before tool execution (before `TOOL_CALL_RESULT`) and re-executes all tools in the group in the branched session.
  - *Branch After*:
    - **User Message / System Event**: Branches with the user prompt or synthetic event intact and initiates turn inference (`AWAITING_LLM`).
    - **Bot Message**: Retains the assistant text; if the turn finished without subsequent tools, transitions cleanly to `AWAITING_USER`, otherwise continues processing.
    - **Bot Thinking**: Retains reasoning tokens and continues inference (`AWAITING_LLM`).
    - **Tool Call / Group**: Preserves all existing tool execution results from the parent session and continues processing (`AWAITING_LLM`).
- **Chat Bubble Timestamps & Autonomous Sequence Indexing**: Per-bubble localized timestamps sourced from backend/LLM event emission times (`ts` / `created_at`) with seconds precision (`HH:MM:SS`) and ISO tooltips on hover. When an agent produces a contiguous streak exceeding 5 bubbles (`BUBBLE_SEQUENCE_THRESHOLD`), each bubble in the sequence displays a high-contrast 1-based index badge (`#1`, `#2`, ..., `#N`) at its top-left corner, providing instant visibility into autonomous multi-step execution duration and step-by-step progress.
- **Browser/Desktop Notifications**: Optional Web Notifications toggle (`Notify`) in the header alongside tab-title indicators (`●` / `!`) that alert the user when a background or hidden session pauses awaiting user input, blocking artifact interaction, or hits an error.
- **Unmasked Symbolic Secret Expressions**: Configuration and settings modal input fields automatically unmask from password to readable text when containing symbolic `${secret(...)}` expressions, keeping secret paths clearly verifiable while preserving password masking for raw strings.
- **Modular Collapsible Config Editor**: `ConfigModal` groups `AgentConfig` into collapsible cards (`Model & Inference`, `Harness & Behavior`, `Environment & Context`, `Background Daemons`) with a quick-navigation overview strip and read-only cards (`Disabled Tools`, `Steerable Model Settings`) that deep-link directly to the owning `AgentInspector` subtab.
- **Daemon Answer Bubbles**: Every background daemon's raw model answer — thread/session naming, chat prompt prep, chat supervisor, plan-execute supervisor, health judge — is surfaced as its own right-aligned emerald card in the chat stream instead of vanishing into the logs. Each card is collapsed by default and expands to show the answer: a badge with the daemon's kind ("Thread Naming", "Prompt Prep", "Chat Supervisor", "Plan Execute Supervisor", "Health Judge"), the proposed name and model, and the raw text (pretty-printed when it is JSON, as with health verdicts). When a daemon response includes model reasoning, the expanded card shows it in its own collapsed, independently togglable section alongside the collapsed Prompt (prefill) section. The cards are read-only: no branch/retry actions, because a daemon answer is not a conversation turn, and they do not appear in branch points, "last successful bubble" recovery, or thread-history prompts. A `Cpu` stream toggle (`showDaemons`, persisted in `localStorage` as `seamus.chat.showDaemons`, default on) shows or hides them; like `showSubagents` it is purely presentational and never changes bubble counts, sequence indexes, or `/messages` fetches, so a checkpoint can show both a daemon card and the violet Supervisor directive card. See [0113](./decisions/0113-daemon-answer-bubbles.md).
- **Right-Aligned System and Daemon Events**: Background system notifications, phase shifts, and daemon events are styled and right-aligned to clearly distinguish harness logs from user inputs and assistant dialogue.
- **Paginated Chat Loading, Upward Infinite Scroll & Bubble Virtualization**: Long-horizon agentic conversations with hundreds or thousands of messages load instantly without freezing the browser:
  - *Tail-First Initial Load*: Opening a session or thread fetches only the latest `api_batch_size` (default 50) messages and scrolls smoothly to the bottom. Live events from active turns append seamlessly via SSE without full-history reloads (`replay=false`).
  - *Upward & Downward Infinite Scroll*: Scrolling up dynamically fetches older batches of messages on demand using bubble cursor pagination, while maintaining continuous scroll-height calibration to prevent visual jumps.
  - *Bidirectional DOM Virtualization*: Limits rendered chat bubbles in the DOM to at most `ui_batch_size` (default 200) ahead of and behind the current scroll anchor (~400 bubbles rendered max), avoiding DOM bloat and layout thrashing.
  - *In-Memory JSON Buffering*: Retains up to `memory_batch_size` (default 300) bubbles before and after the scroll anchor in browser RAM as lightweight JavaScript objects, pruning bubbles farther away. Re-scrolling within buffer range renders instantly without network hits.
  - *Direct Jump on "Scroll to Bottom"*: Clicking "Scroll to bottom" immediately re-anchors to the latest batch of messages, clearing out-of-range historical bubbles without traversing intermediate history.
  - *Reasoning & Tool Call Visibility Toggles*: Compact bordered icon toggles (`Brain` and `Wrench`) pinned to the right edge of the main workspace tab bar let you show or hide reasoning blocks and tool calls (persisted in `localStorage`). Hiding a category removes it only from the DOM while retaining already-loaded bubbles in memory, and omits that category from new `/messages` pagination fetches; toggling it back on renders immediately from memory if nothing was omitted, or upfetches missing bubbles around the active viewport anchor (`around_id`) or tail without disconnecting the live SSE stream, while preserving parallel vs. sequential tool grouping (`groupId`).
  - *Subagent Visibility Toggle*: A `Bot` icon toggle in the same cluster (persisted in `localStorage` as `seamus.chat.showSubagents`) shows or hides the nested subagent cards rendered inside `task` tool cards. Unlike `[R]`/`[T]` it is purely presentational: it never changes `/messages` fetches, bubble extraction, or compact-gap accounting, so hiding it leaves the `task` card (arguments plus final result) intact.
  - *Compact Stream Mode*: An ellipsis toggle (`[...]`) in front of a vertical divider and the `[R]`/`[T]` toggles enables one-click compact streaming of long autonomous runs. While enabled, both hidden-content categories are omitted from `/messages` fetches and one full-width compact stream separator renders between any two consecutive visible text bubbles — user or assistant — summarizing exactly the hidden content in the gap (colored pixel trace — sky per hidden reasoning section, amber per hidden tool call — capped at 25 pixels with exactly 3 gray middle squares when truncated, plus counts); the backend provides `hiddenBefore` gap maps and a `trailingHidden` tail summary for fetched pages, and live in-memory messages compute gaps locally. The remembered `[R]`/`[T]` state renders grayed but stays clickable (clicking one flips it and turns compact off). Turning compact off restores the remembered toggles and upfetches omitted bubbles via the existing visibility-window restore. State persists in `localStorage`.
- **Interactive Markdown Renderer**: GitHub Flavored Markdown (GFM) with one-click code block copying, responsive tables, and sanitized external links.
- **Dual-Mode Config Editor**: Edit agent and session configurations using either a guided form interface (with reasoning effort selection placed adjacent to the model identifier) or a raw JSON editor with client-side syntax validation.

### 9. DeepAgent Runtime Introspection & Inspector

Inspect exactly what the language model sees and executes via the UI `[Inspector]` tab:

- **Decomposed Composite Prompt Layers**: View the exact LMXML system prompt generated for the active turn, split cleanly into Scaffolding, Dynamic Runtime Context (paths, IDs, dates), and Custom Instructions, with one-click copy.
- **Registered Tool Schemas, Semantic Label Badges & Interactive Disabling**: Interactive accordion displaying formatted JSON Schema parameter definitions for every tool exposed to the agent, augmented by semantic colored badges (`opensandbox`, `harness`, `planning`, `web`, `skills`) loaded from `tool_labeling.json` with interactive category filtering and a per-tool enable/disable checkbox in each card header persisted to `AgentConfig.disabled_tools`.
- **Planning Tab**: Three stacked sections — the planning-implementation header, a collapsible **Todos** section (compact task cards for the active planning middleware), and a collapsible **Plan Document** section. Each collapsible section starts expanded when populated and collapsed when empty, and both show their item count / source path without expanding. The plan document is rendered in full with no inner scroll viewport, so it scrolls with the inspector page: `/workspace/plan.md` as Markdown wins, then `/workspace/plan.txt` verbatim, then the session's active plan artifact (`/artifacts/plans/<id>/plan.md (<title>)`) when artifacts are enabled. Plans above 2 MB are not truncated or clipped; the section shows an explicit "too large to display" notice with the document size instead of a partial body.
- **Runtime Inference Parameters & Attempt Summaries**: Model identifier, base URL, sampling parameters, masked credential references, and per-session `attempts` execution-epoch history (`head_attempt_id`, `attempt_count`).
- **Subagent Delegation Surface**: The Inspector reports the effective `subagents` mode plus the configured subagent roster (stock `general-purpose` when `deepagents`), so the delegated tool surface is visible next to the tool schemas.

### 10. Telemetry & Observability (Pydantic Logfire & OpenTelemetry)

Full distributed tracing and production observability:

- **Pydantic Logfire Tracing**: Integrated tracing capturing end-to-end latency, model generation metrics, tool call executions, HTTP API requests, and attempt attributes (`attempt_id`, `attempt_index`, `attempt_trigger`) on `session` and `thread` spans.
- **OpenTelemetry Standard**: Native LangChain and LangGraph OTEL instrumentation (`LANGSMITH_OTEL_ENABLED=true`, `LANGSMITH_OTEL_ONLY=true`).
- **Privacy & Credential Scrubbing**: Custom sanitizers automatically redact API tokens, secrets, and authorization headers while preserving domain structure (e.g. whitelisting `session`).
- **One-Click External Links**: Navigation tree footer features pinned deep links to your Logfire project dashboard, Gitea server home, agent baseline repository (`agent`), and active session repository (`session-{session_id}`).

### 11. 1-Click Zero-Friction Stack Launch

Start the entire multi-service stack with a single command:

```bash
./run.sh
```

- **Automated Health Polling**: Checks UI, backend health endpoint (`/health`), and Gitea API health, polling until all containers are fully ready.
- **Auto-Provisioning**: Provisions default Gitea administrator (`seamus`) and initializes OpenBao database tables on first launch.
- **Automatic Browser Launch**: Opens `http://localhost:3000` automatically in your system's default browser (supporting Linux `xdg-open` / `sensible-browser`, macOS `open`, and Windows/WSL `powershell.exe`).

### 12. Local Model Inference & Active Ollama Lifecycle Management

Run agents completely offline without external cloud API dependencies or recurring subscription fees:

- **First-Class Ollama Provider**: Native `InferenceFormat.OLLAMA` support with optional API key validation and built-in model presets (`gemma4:e4b`, `llama3.2:3b`, `qwen3.8:latest`).
- **Containerized Ollama Service**: Out-of-the-box `ollama` container running `ollama/ollama:latest` in CPU mode with persistent model volume `ollama-data`.
- **Intelligent Candidate Probing**: Automatically attempts candidate endpoints (`base_url`, `http://ollama:11434`, `http://host.docker.internal:11434`) when localhost is configured, bridging container and host environments seamlessly.
- **Active Model Verification & Pre-Loading**: Dispatches healthchecks and pre-loads the model into memory (`POST /api/generate`) before agent execution starts.
- **Automated Model Pulling**: When the target model is not present, automatically triggers Ollama's model pull API (`POST /api/pull` with `stream: False`) and retries the load, providing zero-configuration setup for local models.

### 13. Non-Agentic Daemons, Automated Naming & Health Judge Escalation

Lightweight, non-agentic one-shot LLM utilities using plain `Instructions: ... Input: ... Output:` prefill prompts on fast, cheap, or local models:

- **Automated Thread & Session Naming**: Automatically generates descriptive, URL-safe slugs for threads and sessions from conversational exchanges and constituent thread topics.
- **Deterministic Agent Naming**: Automatically generates URL-safe agent slugs upon creation using `coolname` (e.g. `sticky-grinning-skua-of-camouflage`), following the same parallel slug fallback rules as threads and sessions.
- **Geometric Stepback Scheduling**: Triggers daemon runs on full completed user/assistant exchanges at doubling intervals ($N = 2^k - 1$: $1, 3, 7, 15, \dots$), balancing fresh naming with low token consumption.
- **Parallel Slug Model**: User-assigned custom names take precedence over daemon-generated slugs while auto-naming continues running in the background, providing instantaneous fallback if the user clears their custom slug.
- **Defensive Preemptive Output Parsing**: Resiliently cleans markdown code fences, triple quotes, blockquotes, and conversational prefixes from small or local model outputs into valid slug strings.
- **Tier-N LLM Health Judge (Unified Replacement for Legacy Autocontinue)**: Unhandled crash recovery and stubborn stall escalation are unified under `health.judge` (Section 17 below, [0099](./decisions/0099-session-health-and-recovery.md)), running only after \$0 deterministic classifiers and retries cannot decide — returning structured JSON actions (`retry_clean_point`, `retry_with_reseed`, `inject_guidance`, `pause_consult`, `fail`) surfaced as inline `HEALTH_SIGNAL` → `HEALTH_INTERVENTION` cards (`session:{id}:daemon:health_judge`). Legacy `daemons.autocontinue` configs migrate transparently into `health.judge`.
- **External Forge PR Creation & PR Description Daemon**: Recognizes supported upstream forges (currently GitHub) via `detect_forge`, uses a separate `api_token` `forge_credential` on `ExternalRepositoryConfig`, enforces 0/1 open PR per mounted repo per session paired with a Gitea session fork PR, lets the user pick `from` (default current) and `to` (default initial) branches, and includes a `pr_description` daemon that drafts a customizable PR title and description from the diff and clean user/assistant chat history. See [0138](./decisions/0138-01-forges-and-pull-requests.md).

### 14. Steerable Model Provider & Inspector Queue Editor

Drive agents deterministically, without inference cost, by scripting the model responses yourself:

- **First-Class Steerable Provider**: A distinct `InferenceFormat.STEERABLE` that replaces the live LLM with a queue of scripted assistant turns. No API key, no network access, no provider latency. Select it as the inference format for the agent or for the naming daemon in the configuration editor.
- **Rich Scripted Responses & Error Simulation**: Each queued turn may carry assistant text, reasoning content (surfaced as AG-UI reasoning events), any number of tool calls, or scripted model failures (`SteerableError`). Simulates network timeouts (`APITimeoutError` 408), depleted provider credits / out of cash (`RateLimitError` 429), rate limit spikes (429), authentication failures (`AuthenticationError` 401), and internal server errors (`InternalServerError` 500), as well as custom error classes with exact dynamic type representation.
- **Mid-Stream Failure Simulation**: When reasoning or text is scripted alongside an error, the model emits those chunks first before raising the exception, enabling deterministic verification of mid-turn failure handling and last-successful-bubble recovery in the Autocontinue Daemon.
- **1-Click Error Fixtures in the Inspector**: Each instance card in the Agent Inspector offers quick fixture buttons (Network Timeout, Out of Cash / Quota Exceeded, Rate Limit, Auth Failure, Server Error) that immediately append the chosen failure to the active queue with a single click.
- **Dual-Mode Composer**: The queue composer supports `Assistant Response` and `Simulated Error` modes. Error mode allows configuring the error class name (with datalist suggestions), HTTP status code, error message, and optional pre-failure reasoning.
- **Configurable Empty-Queue Strategy**: `wait` (the default) blocks the model call until a response is queued, turning the Inspector into a live remote control for driving a session turn by turn; `error` fails the turn loudly and `repeat` returns a fixed default response. The strategy can be switched at runtime, per instance.
- **Separate Agent & Daemon Cards**: Each steerable model is addressed by a session-scoped instance id (`session:{id}:agent`, `session:{id}:daemon:naming`, `session:{id}:daemon:health_judge`), so the agent model and each daemon/judge model are steered independently and shown as separate cards in the Inspector.
- **Unknown-Tool Warnings**: A scripted call to a tool the model never had bound is still emitted exactly as written — so the failure is reproduced — but it is logged as a warning, which makes a typo in a scripted tool name visible instead of silent.
- **Live Queue Editor in the Agent Inspector**: The `Steerable` sub-tab lists the queued responses in order with distinct visual styling for error items, and lets you append, remove, replace, or clear them, and change the empty-queue strategy at runtime.
- **Multi-Tool-Call Composer**: One queued turn can request several tool calls at once. The composer accepts any number of tool-call rows (name plus JSON arguments, with known-tool suggestions and validation), and clears every field — including the tool-call rows — once the response is queued.
- **Queue Import & Export**: Download the queue of any steerable instance as a JSON file, edit it offline, and upload it back. Uploaded files accept both the exported envelope and a bare list of responses, preserving error definitions. A per-instance toggle decides what an upload does: `Replace` swaps the whole queue, `Extend` keeps the current responses and appends the uploaded ones after them.
- **Test-Ready by Design**: The provider is a plain LangChain chat model with canonical presets (`SteerableResponse.for_error("timeout")`, `SteerableResponse.for_error("out_of_cash")`), so tests can script full multi-turn failure and retry lifecycles deterministically without any live endpoint.

### 15. LLM Usage & Cost Tracking

Full per-call token and USD spend observability across agents, sessions, attempts, threads, models, and background daemons:

- **First-Class OpenRouter Provider (`openrouter`)**: Separates OpenRouter (`InferenceFormat.OPENROUTER`, the default format) from generic `openai`-compatible endpoints, auto-migrating legacy `openai` + `openrouter.ai` configs seamlessly without breaking execution fingerprints.
- **UUID-Only Request Correlation**: Attaches `user` (`agent_id.hex`), `extra_body.metadata`, `extra_body.trace`, and toggleable `extra_body.session_id` (`inference.openrouter_session_tracking`, default `true`) strictly to `openrouter` requests—never to generic `openai` or `ollama` requests.
- **Explicit Cost Provenance (`provider` / `estimated` / `unavailable`)**: Prefers provider-reported USD cost (`cost` / `cost_details.upstream_inference_cost`), falls back to cached OpenRouter `/models` catalog pricing (`PricingCatalog` persisted in SQL `system_state`, TTL configurable via `SEAMUS_OPENROUTER_PRICING_TTL_S`), and marks unpriced or non-OpenRouter models as `unavailable`.
- **Daemon Attribution**: Naming daemon, Tier-N LLM Health Judge, Plan-Execute Supervisor, and Chat prompt-prep / directive supervisors are recorded under `role="daemon"` (`daemon_kind` in `naming` | `health_judge` | `plan_execute_supervisor` | `chat_prompt_prep` | `chat_supervisor` | legacy `autocontinue`), included in session totals by default and surfaced separately in the Inspector.
- **Multi-Surface UI & Live Deltas**:
  - **Agent Inspector → Inference & Runtime**: `Usage & Cost` card with Thread, Attempt, Session, Daemons subtotal, Agent (active), Agent (incl. archived), and per-model breakdown, plus ephemeral `Include daemons` and `Include estimates` toggles.
  - **Chat Top Bar**: Best-effort `Thread / Session` cost chip immediately left of the `Chat | Plan` mode switcher, updated live via broadcast-only `USAGE_UPDATED` SSE deltas.
  - **Navigation Tree**: Agent nodes display `<agent-slug> <active-cost> (<all-sessions-cost>)`, session nodes display session cost (incl. daemons), and thread nodes display thread cost once usage exists — keeping archived session spend accounted in SQL and updating live via `USAGE_UPDATED`. Visibility across all tree node types (agent, session, thread) is governed by `SystemSettings.show_tree_costs` (default `true`).

### 16. Installation State Dump & Restore

Snapshot an entire installation into one portable archive, and put it back - including every agent repository and conversation:

```bash
python3 scripts/dump_state.py --output seamus-state.tar.gz
python3 scripts/restore_state.py seamus-state.tar.gz --force
```

- **One-File Portability**: A single `.tar.gz` state archive carries both PostgreSQL dumps (`seamus` and `gitea`), the archived Gitea data volume, and a self-describing manifest.
- **Self-Describing Manifest**: Records the archive format version and timestamp, compose project, Seamus clone state (commit, branch, tag, dirty files), discovered container image versions, Gitea users/orgs/repositories with ref SHAs, the Seamus schema fingerprint, per-table row counts, selected `system_state` keys, per-member SHA-256 checksums, and the explicit exclusion list.
- **Minimal-Downtime Capture**: Only `backend` and running `sandbox-*` containers stop for the copy (`--stop-gitea` additionally quiesces Gitea); stopped services are restarted and health-checked unless `--no-restart` is given.
- **Refuses Destructive Actions by Default**: A restore without `--force` unpacks and verifies the archive, prints exactly which databases and volumes would be replaced (and which survive), and exits `2` having changed nothing.
- **Drop-and-Replace Semantics**: With `--force`, every object in the `public` schema of both databases is dropped (preserving `vault_kv_store`/`vault_ha_locks`) and replayed from the dumps, original object ownership is restored, and the Gitea volume contents are replaced.
- **Post-Restore Verification**: Compares per-table row counts, `system_state` values, Gitea users/orgs/repositories and their ref SHAs, and backend `/health`, reporting each divergence as a hard failure with exit code `1`.
- **Deliberate Exclusions**: Vault secrets (the `openbao` database and `openbao-auth` volume), `seamus-workspaces`, `ollama-data`, OpenSandbox volumes, and `.env` are never archived - the archive is state, not credentials or machine configuration.
- **Stdlib-Only Operator Tooling**: Both scripts run under a plain `python3` (no FastAPI, Pydantic, or project dependencies), so they still work when the backend will not boot.
- **Proven by the Container-Chaos Suite**: The `state-dump-restore-roundtrip` scenario dumps a live isolated stack, asserts the `--force` refusal, restores, and re-asserts sessions, message bubbles, conversation text, and Gitea refs.

### 17. Session Health Monitoring & Stall Recovery

Detect non-fatal agentic loops, stagnation, empty terminal stops, and transient provider failures early — with full operator visibility and opt-in autonomous recovery ([0099](./decisions/0099-session-health-and-recovery.md)):

- **Default `observe` Mode (`observe` | `active` | `off`)**: Runs deterministic, zero-LLM stall detectors and emits Trigger → Fix timeline cards in `observe` mode by default without altering prompts, tools, seeds, attempts, or pause state until switched to `active` (or disabled via `off`).
- **Four Stall Signal Families**:
  - **F1 `infra_transient`**: `TRANSIENT_PROVIDER_ERROR` (HTTP 429 excluding quota exhaustion, 408/5xx, timeouts/network blips).
  - **F2 `model_loop`**: `IDENTICAL_TOOL_CALL`, `IDENTICAL_TOOL_OUTPUT`, and `TOOL_ERROR_CLUSTER`.
  - **F3 `progress_stagnation`**: `SAME_MISTAKE_SIGNATURE` and `WORKSPACE_STAGNATION` (suppressed automatically in `plan/discuss` and `plan/make`, and ignoring read-only inspection tools).
  - **F4 `user_intent_stall`**: `CONTINUE_NEEDED` when `RUN_FINISHED` ends without assistant text after tool/reasoning activity (respecting exempt inquiry/transition tools).
- **Tiered Recovery Ladder & Unified Defense-in-Depth (`active` mode)**:
  - **R0 `BackoffHold` (Explicit `Attempt` Fork)**: Classifies model/runner crashes via `ErrorDisposition` (`transient` | `permanent` | `ambiguous`). `PERMANENT` failures (`401`/`403`/billing/quota exhaustion/`404`/`422`) fail fast at \$0 cost; `TRANSIENT` failures (`429`, `408`/`5xx`, timeouts) wait with jittered exponential backoff and explicitly fork a new `AttemptTrigger.RECOVERY` `Attempt` from the last clean bubble (`max_transient_retries`).
  - **F4 `AutoContinue`**: Bounded supervisory continuation turn (`<SUPERVISORY MESSAGE INDICATOR>`) when an agent stops empty mid-task (`max_empty_continues`, stays in the current `Attempt`).
  - **R2 `EvidenceNote`**: Deterministic `FACTS + CONSTRAINT + OPTIONS` corrective guidance injected as a one-shot `<SUPERVISORY MESSAGE INDICATOR>` supervision directive via `SessionHealthMiddleware` (regardless of whether `SupervisionMiddleware` is active), resolving automatically when subsequent tool behavior recovers (same `Attempt`).
  - **R6 `ToolkitSwap`**: Attempt-scoped temporary tool ban overlay removing a looping non-exempt tool for clean steps or until lifted manually (same `Attempt`).
  - **R4-B `CleanPointRetry` + R5 `ResampleKick`**: Cooperative drain and `RECOVERY` `Attempt` fork from the last clean bubble, incrementing `inference.resample_k` for a deterministic unbounded SHA-256 hash-chained `seed` (`derive_session_seed(session_id, resample_k)`, with one-time 400 fallback).
  - **Tier-N `LLM_JUDGE` (`health.judge`)**: Final fallback invoked only on unclassified (`AMBIGUOUS`) or R0-exhausted crashes and on pre-pause stall exhaustion before `R7`. Emits structured actions (`retry_clean_point`, `retry_with_reseed`, `inject_guidance`, `pause_consult`, `fail`) surfaced directly in chat health cards and `AgentInspector`.
  - **R7 `PauseConsult`**: Cooperative drain and session pause (`paused=true`) when budgets or judge options exhaust or in conservative planning phases.
- **Non-Forking Live Controls & Web UI Visibility**:
  - Top bar **Health** status pill (`0–100` EWMA score projection) with 1-click live `Observe only` / `Active` / `Off` switching (`PATCH /health`) that excludes `health` (including `health.judge`) from `execution_fingerprint()` (no `RECONFIGURE` attempt fork).
  - Inline **Trigger → Fix** `HealthEventCard` messages in chat, filterable via the top-right `[H]` stream toggle (`showHealth` persisted in `localStorage` and `include_health` query parameter).
  - **Config → Session Health & Recovery** collapsible settings section (`HealthSection`) managing static detectors/budgets plus the **Final-Fallback LLM Health Judge (Tier N)** (`enabled`, `model`, custom `provider`, `invoke_on_ambiguous_error`, `invoke_before_pause`, `max_judge_interventions_per_session`), alongside **Inspector → Health** (`score`, live mode buttons, seed/reseed controls, retry & judge budgets, active guidance/bans management, and incident ledger).
  - Ready-to-import deterministic steerable showcase queues under `examples/steerable/session-health/` (`01` through `07`), plus subagent delegation queues under `examples/steerable/subagents/` (`01` through `04`: single delegation, sequential child tool calls, parallel lanes, and a subagent error), a commit-all demo under `examples/steerable/commit-demo/`, and a plan-context queue under `examples/steerable/plan-context/` that writes `/workspace/plan.md` and `/workspace/plan.txt` to show the discovered-context plan fallback.

### 18. Archived Agents & Sessions Browser

Archiving is a soft delete — SQL rows, events, checkpoints, and renamed Gitea repositories all survive — but archived entities are absent from the live store, so the UI used to have no way to reach finished work. A strictly **read-only** browsing mode now makes it inspectable ([0114](./decisions/0114-archived-agents-and-sessions-browser.md), [REQ-074](./knowledge/requirements.md#req-074-read-only-browsing-and-inspection-of-archived-agents-and-sessions), [INV-090](./knowledge/invariants.md#inv-090-archived-state-isolation-read-only-surface-and-fabrication-free-thread-resolution)):

- **Sidebar `Pinned | Active | Archived` toggle**: A segmented control (`role="tablist"`) switches the navigation tree between the pinned roster (client-filtered from the live `GET /tree`), the live `GET /tree`, and `GET /archive/tree`, with independent expansion state per mode (`...expandedAgents.archived`; Pinned reuses the Active keys) and a read-only hint line in Archived. Archived agents and archived sessions of still-active agents both appear; deep links keep `?agent=...&session=...&thread=...&tab=...` and add `archive=1` or `pinned=1` (mutually exclusive).

- **Pinned Sessions**: Every session row (Active and Pinned modes) carries a **Pin session** / **Unpin session** toggle in its row actions. Pins are persisted server-side (`pinned` column on `sessions`, `POST …/session/{id}/pin`), survive restarts, and are preserved when a session is archived — but the Pinned view reads only the active tree, so archived sessions never appear there. The Pinned tab renders a flat cross-agent roster with an agent-context chip per row, a pinned-count badge, drag reordering and "Move to agent…" disabled, and status-group collapse scoped to the pinned view. Pinning never reorders any persisted list. See [0126-01](./decisions/0126-01-pinned-sessions-and-status-filter.md).

- **Sidebar Status Preferences**: A **Status** dropdown next to *Group by status* exposes `IDLE`/`WORKING`/`FINISHED`/`ERROR` checkboxes; unchecked groups' sessions are hidden across every sidebar view — Active, Archived, Pinned, grouped and ungrouped — composing on top of the pin filter. The grouping toggle and hidden-group selection persist in browser `localStorage` across reloads and Sidebar remounts, defaulting to grouping off and all groups visible when storage is absent, invalid, or unavailable. See [0128](./decisions/0128-sidebar-status-preferences.md).
- **Frozen per-request catalog**: Archived `Agent`/`Session`/`Attempt`/`Thread` graphs are rebuilt from SQL on every request. They are never registered in `HarnessStore`, never handed to a runner, the steerable registry, or the credential resolver, and never hydrated through the cold-thread LRU. The display thread is resolved explicitly (identifier → head attempt's newest thread → session's newest thread → none) rather than via `get_open_thread()`, which would fabricate a thread.
- **Transcript, artifacts and plans**: The archived session renders through the same chat pipeline and renderer as live sessions — paginated messages, per-thread messages, the Markdown transcript export (`preset`/`include_*`/`max_message_chars`), and rendered A2UI artifacts and plan documents, all read-only.
- **Read-only Inspector**: `build_inspect_report(..., read_only=True)` renders composite/scaffold prompts, tools, todos, inference parameters, attempts, and workspace file listings with runner, credential, and steerable lookups skipped (credential status reported as `unknown`). Health/tool toggles, reseed, and lift-ban controls are hidden.
- **Best-effort workspace & diff**: Archived workspace files are restored lazily into read-only clones under `<workspace_root>/_archive/<agent.hex>/<session.id>` and `.../_agent` — three levels deep, so `sync_unpushed_local_commits` (depth ≤ 2) can never push them. The Changes tab shows a best-effort diff against the archived agent baseline and reports `available=false` with a note when the clones cannot be restored (including when Git persistence is disabled, in which case the SQL-backed views still work).
- **No mutation surface**: No branching, retry, unarchive, move, terminal, GIT details, pause/kill, mode switch, or artifact submission exists in archived mode — the tabs are removed and, as defense in depth, the stream hook drops every write path.
- **Identifier resolution**: UUIDs first, then unique archived slugs; an ambiguous archived slug answers `409` instead of guessing.

---

### 19. Spend Budgets & Adaptive Exhaustion Policies


Session Health polices *behaviour*; spend budgets police *cost* ([0122](./decisions/0122-budgeting-and-spend-limits.md), [REQ-079](./knowledge/requirements.md#req-079-spend-budgets-and-exhaustion-policies), [INV-093](./knowledge/invariants.md#inv-093-budget-accounting-and-edge-triggered-exhaustion)). A budget is a declarative rule of the form "spend at most **X** of **Y**, report at thresholds **T₁, T₂…**":


- **Five scopes, two units**: `session`, `thread` (with an optional follow-forks switch), `attempt`, `agent`, or `mode`; the cap is either USD or one token metric (`input`, `output`, `cached_input`, `reasoning`, `total`). Any number of rules can be active, each metering and latching independently, and each can include or exclude daemon spend.
- **Coalesced, phase-aware advisories**: Crossing a report-at threshold injects exactly one supervisory directive that lists every rule that just crossed — percentages and rounded remaining units only, never dollar figures — and, in `plan` modes, points at the current phase's job (consolidate and `plan()`, finalize for approval, or converge on the plan and prioritize verification). Advisories queue behind pending tool calls so the tool-call protocol is never broken.
- **Edge-triggered exhaustion**: At 100% a session-wide policy applies — `pause` (cooperative drain → persisted `paused`, **no** automatic wake), `grace_then_pause` (one wrap-up directive plus `grace_inferences` more calls, then the drain), or `autoresume` (record and keep going). Because a user message auto-unpauses, crossing *latches* the rule so the same spend cannot re-pause the session immediately; the latch clears only on reset, extend, disable, or a resume under a non-pausing policy. A second policy, `when_over_budget`, decides whether an over-budget session stays silent, complains every `complaint_interval_inferences` inferences, or resets the meter on each resume.
- **True spend vs. allowance**: The meter tracks cumulative `spend_total` (inspector, chip, audit trail) separately from a single session-wide `allowance_offset` captured at the last reset. Enforced spend is the difference, so **Reset** is a meter zero — never a limit change — and the offset is shared by all rules because exhaustion is a session-wide decision.
- **Operator surfaces**: **Config → Spend Budgets** edits the rule list and both policies (validated in the form and mirrored server-side); **Inspector → Inference** shows a per-rule meter with fired thresholds, latch/suspend state, `Extend 2x` / `Reset` / `Disable` controls and the session's true spend; the chat top bar carries a `chat-budget-chip` next to the cost chip showing the tightest rule's utilisation, with true spend in its tooltip. Budget edits never fork a `RECONFIGURE` Attempt and never reset on an Attempt fork.
- **Live controls**: `POST …/session/{id}/budget/extend`, `…/reset`, and `…/disable` mutate a running session's meter (409 without a live runner), append the matching `BUDGET_*` audit event, and return the refreshed inspector block.
- **Zero-cost demos**: Steerable scripted responses can declare `input_tokens` / `output_tokens` / `cached_input_tokens`, so budget thresholds, advisories, and pauses are reproducible without a provider. Ready-to-import queues live in `examples/steerable/budgeting/` (`01` threshold advisories, `02` pause at the limit, `03` grace-then-pause).


---
### 20. User Metadata & Inline Thread Comments

Two operator-only annotation surfaces let a human record intent, status, and review remarks without ever touching the model's context ([0124](./decisions/0124-user-metadata-and-comments.md), [REQ-080](./knowledge/requirements.md#req-080-user-only-entity-metadata-and-inline-thread-comments), [INV-094](./knowledge/invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible)).

- **Entity metadata on Agent / Session / Thread**: Each carries `{notes, labels, properties}` — never `Attempt`. `labels` are validated, deduplicated slugs; `properties` is a flat mapping of JSON primitives (collections and non-finite floats are rejected with `400`). Metadata is persisted in SQL (`metadata_json`), copied to new sessions and threads on branching/forking, returned on every read model, and mutated through `PATCH .../metadata` where an omitted field is untouched and an explicit `null` clears it.
- **Spec notes editor**: `MetadataModal` edits notes, labels, and typed properties (string, number, boolean, null) in one place, reachable from the tag (`Tag`) metadata action in the row's actions on any agent, session, or thread row. Validation errors are reported inline before saving.
- **Sidebar indicators**: Annotated tree rows carry a compact metadata subrow inside the node's label group: a 11px note icon when `notes` is non-empty, a 11px property icon (`Braces`) when `properties` is non-empty, and label pills; the row keeps a fixed 42px height so indicators stay discoverable without opening the modal.
- **Inline thread comments**: A comment is anchored to a conversation position — `anchor_seq` counts the owning thread's resolved events preceding it (`0` before the first event, `N` after the last) and is resolvable from a bubble id or from another comment's id (inheriting its anchor boundary). Comments live in the `thread_comments` table and are *spliced* into the rendered chat only at aggregation time as synthetic `COMMENT` cards, so they never enter `thread.events`, checkpoints, prompts, `format_thread_history`, or branchable-bubble extraction.
- **Comment lifecycle**: Add, edit, and delete a comment from either the thread route or the merged session view (`attempt_id` + `thread_id`, or an anchoring bubble/comment id); in chat, `+ comment` opens an inline composer after a bubble and `+ comment before` on the first bubble. Ordering is `(anchor_seq, sort_order, created_at, id)` with a sparse midpoint `sort_order` (`1024`) so insertions between neighbours need no renumbering; a collision triggers a renumber of that anchor group persisted in the same transaction. Single-comment deletion is the one scoped exception to [INV-007](./knowledge/invariants.md#inv-007-scoped-resource-deletion-invariant).
- **Transcript export**: `include_comments` (default on for `pr`, `showcase`, and `audit`; off for `minimal`) renders comments as their own transcript blocks.
- **Archive mode**: Metadata and comments are readable for archived entities and strictly read-only — no mutation route is mounted under `/api/v-alpha/archive` and the UI hides every comment affordance.
- **Manual walkthrough**: `examples/steerable/metadata-comments/` ships a `steerable` queue that produces a short multi-bubble conversation plus a README covering metadata editing, comment anchoring (before/between/after, same-anchor ordering, merged view), transcript presets, and archived read-only behaviour.

---
## Every Goddamn Flag (Exhaustive Configuration & Reference Manual)

### CLI Flags & Scripts (`run.sh`)

The `./run.sh` script is the primary entrypoint for managing the Seamus containerized stack.

```bash
./run.sh [OPTIONS]
```

| Flag | Short | Default | Description |
| :--- | :---: | :---: | :--- |
| `--help` | `-h` | - | Displays usage instructions, available flags, and exits immediately. |
| `--restart` | `-r` | `false` | Rebuilds and recreates only application containers owned by Seamus (`backend`, `frontend`, `opensandbox`) via `docker compose up -d --build opensandbox backend frontend`. Preserves all persistent database volumes (`gitea-data`, `postgres-data`, `openbao-auth`). |
| `--clean` | `-c` | `false` | **Full stack reset (preserving OpenBao & Ollama).** Stops and removes application/Gitea containers (`frontend`, `backend`, `opensandbox`, `gitea`, `gitea-init`) and any orphaned `sandbox-*` containers, wipes Docker volumes (`seamus-workspaces`, `gitea-data`, `opensandbox-data`, `opensandbox-auth`), drops all tables and sequences in both the `gitea` and `seamus` PostgreSQL databases (leaving the `openbao` database, `openbao-auth`, and `ollama-data` intact), removes local workspace/sandbox state (`.seamus/workspaces`, `.seamus/opensandbox`), and rebuilds everything from scratch. |
| *(None)* | - | - | **Default behavior.** Checks if services are running; if already healthy, immediately launches your browser; if not running or degraded, starts all containers via `docker compose up -d --build`, waits for health checks, provisions the default Gitea admin user, and opens the UI. |

> **Test Suite Entrypoint (`./test.sh`)**: Run `./test.sh` with `--backend`, `--e2e`, `--ui`, `--static` (all backend and frontend static analysis: `ruff format --check`, `ruff check`, `mypy`, and the frontend TypeScript typecheck/production build), `--restart` (isolated full-stack Docker Compose container-chaos & restartability suite), `--benchmark` (sequential steerable-LLM system-overhead benchmarks emitting `.benchmarks/bench-*.json` with `hostname` and before/after load averages, with `--repeat N` for multi-sample runs), or `--all` across `--docker` / `--in-memory` and `--parallel true|false|N`. `--static` is the single entrypoint for static verification; CI invokes it rather than calling the analyzers directly. Aggregate benchmark reports into CSV (`min`, `max`, `avg`, `median`, `p90`, grouped by `(scenario, persistence_mode)`) via `uv run python scripts/benchmark_report.py .benchmarks/bench-*.json [--baseline benchmarks/baseline/*.json]`. The CI `benchmark` job runs 25x `--in-memory` and 3x `--docker` and uploads JSON + CSV reports as the `benchmark-reports` artifact.

#### State Archive Scripts (`scripts/dump_state.py`, `scripts/restore_state.py`)


Both scripts accept `--project-dir PATH` (Seamus checkout, default `.`) and repeatable `--compose-file PATH` (default `docker-compose.yml`; repeat to add overlays). They run with a plain interpreter and never read `.env` through Compose interpolation.


| Flag | Script | Default | Description |
| :--- | :--- | :---: | :--- |
| `--project NAME` | both | Compose project | Docker Compose project name override. |
| `--output PATH` | `dump_state.py` | `seamus-state-<project>-<timestamp>.tar.gz` | Destination archive path. |
| `--stop-gitea` | `dump_state.py` | `false` | Also stop Gitea while copying, for a fully quiescent capture. |
| `--no-restart` | both | `false` | Leave the services the run stopped stopped. |
| `--helper-image IMAGE` | both | `postgres:16-alpine` | Container image used to tar/untar the Gitea volume. |
| `--git-mismatch {warn,checkout}` | `restore_state.py` | `warn` | What to do when the Seamus clone is not at the archived commit: warn, or detach at that commit. |
| `--force` | `restore_state.py` | `false` | Required to actually replace the databases and the Gitea volume. |


Exit codes: `0` success, `2` refusal (`--force` missing, or an unreadable/tampered archive), `1` failure or post-restore verification hard failures.


#### Script Environment Variable Overrides

| Environment Variable | Default Value | Description |
| :--- | :--- | :--- |
| `COMPOSE_ENV_FILES` | `/dev/null` | Prevents Docker Compose from attempting shell variable interpolation on `${secret(...)}` expressions in `.env`. |
| `COMPOSE_PROJECT_NAME` | Directory name | Controls Docker Compose project name for container and volume naming prefixes. |
| `TIMEOUT_SECONDS` | `60` | Maximum time in seconds to poll service health before failing with a timeout error. |
| `POSTGRES_USER` | `gitea` | Database user for clean-reset PostgreSQL drop-table commands. |
| `POSTGRES_DB` | `gitea` | Database name for clean-reset PostgreSQL drop-table commands. |
| `SEAMUS_WORKSPACE_DIR` | `.seamus/workspaces` | Directory path wiped during a clean reset. |

---

### Complete Environment Variables Reference

Seamus reads environment variables from the host environment and your local `.env` file (copied from `.env.template`).

#### 1. Server Network & Core Settings

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `HOST` | `string` | `0.0.0.0` | Bind IP address for the FastAPI backend application server. |
| `PORT` | `integer` | `8000` | Port for the FastAPI backend application server. |

#### 2. Model Inference & Runtime Configuration

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `OPENROUTER_API_KEY` | `string` | `${secret('/api-key/inference/openrouter')}` | Primary API key for model inference. Can be a raw key or a symbolic OpenBao secret reference. |
| `OPEN_ROUTER_API_KEY` | `string` | `""` | Alternative fallback variable name for `OPENROUTER_API_KEY`. |
| `OPENROUTER_BASE_URL` | `string` | `https://openrouter.ai/api/v1` | Base URL for OpenAI-compatible inference endpoints. |
| `OPENROUTER_MODEL` | `string` | `deepseek/deepseek-v4.1-flash-1017` | Default model identifier passed to inference providers. |
| `MODEL_NAME` | `string` | `""` | Alternative fallback variable name for `OPENROUTER_MODEL`. |
| `DEFAULT_MODE` | `string` | `chat` | Default operational mode for new agents and sessions (`chat` or `plan`). |
| `SEAMUS_MODE` | `string` | `""` | Alternative fallback variable name for `DEFAULT_MODE`. |
| `SEAMUS_THREAD_MESSAGE_OVERLAP` | `integer` | `5` | Number of previous thread messages copied into a newly spawned thread for conversational continuity. |
| `SEAMUS_RECURSION_LIMIT` | `integer` | `5000` | Default maximum recursion / turn limit for LangGraph execution loops before raising a recursion exception (also configurable at runtime via `SystemSettings.recursion_limit` in Settings → General). |

#### 3. OpenBao Secrets Vault

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `OPENBAO_URL` | `string` | `http://localhost:8200` | Internal API URL for the OpenBao server (inside Docker: `http://openbao:8200`). |
| `OPENBAO_EXTERNAL_URL` | `string` | `http://localhost:8200` | External URL used by browsers to access the OpenBao Web UI. |
| `OPENBAO_TOKEN` | `string` | `""` | Static root or service authentication token for OpenBao. If empty, loaded from token file. |
| `OPENBAO_TOKEN_FILE` | `string` | `""` | Filesystem path to file containing OpenBao token (inside Docker: `/var/run/seamus-openbao/root_token`). |
| `OPENBAO_MOUNT` | `string` | `secret` | OpenBao KV v2 mount path where secrets are stored. |

#### 4. Git Persistence (Gitea & PostgreSQL)

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `GITEA_URL` | `string` | `http://localhost:3001` | Internal API endpoint for Gitea (inside Docker container network: `http://gitea:3000`). |
| `GITEA_EXTERNAL_URL` | `string` | `http://localhost:3001` | External URL used by web browsers and UI deep links to access Gitea. |
| `GITEA_ADMIN_USER` | `string` | `seamus` | Administrator and service account username on Gitea. |
| `GITEA_ADMIN_PASSWORD` | `string` | `seamus-password-123` | Administrator and service account password on Gitea. |
| `GITEA_ADMIN_EMAIL` | `string` | `seamus@seamus.local` | Email address registered for Gitea administrator user. |
| `GITEA_SECRET_KEY` | `string` | `seamus-gitea-secret-key-12345` | Internal cryptographic secret key for Gitea server. |
| `POSTGRES_DB` | `string` | `gitea` | PostgreSQL database name backing Gitea and OpenBao tables. |
| `POSTGRES_USER` | `string` | `gitea` | PostgreSQL database user. |
| `POSTGRES_PASSWORD` | `string` | `gitea` | PostgreSQL database password. |
| `SEAMUS_WORKSPACE_DIR` | `string` | `.seamus/workspaces` | Host filesystem directory where local session workspace clones are stored (in Docker: `/app/workspaces`). |
| `SEAMUS_PERSISTENCE_ENABLED` | `boolean` | `true` | Enables or disables Git-backed workspace persistence and checkpoint saving. |

#### 5. OpenSandbox Container Execution

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `OPENSANDBOX_DOMAIN` | `string` | `localhost:8080` | Hostname and port for the OpenSandbox lifecycle management server (in Docker: `opensandbox:8080`). |
| `OPENSANDBOX_PROTOCOL` | `string` | `http` | HTTP protocol scheme for OpenSandbox (`http` or `https`). |
| `OPENSANDBOX_IMAGE` | `string` | `seamus-sandbox:latest` | Default base container image instantiated for agent session execution sandboxes (Ubuntu 24.04 with SDKMAN-managed Java, pyenv-managed Python, nvm-managed Node.js, Astral `uv`, build essentials, and the harness Git shim; overridable per agent/session via `sandbox_image`). |
| `OPENSANDBOX_WORKDIR` | `string` | `/workspace` | Target mount point inside the sandbox container for Git-tracked session data deliverables. |
| `OPENSANDBOX_TIMEOUT` | `integer` | `300` | Default execution timeout in seconds for individual shell commands and tool calls. |
| `OPENSANDBOX_SANDBOX_TIMEOUT` | `integer` | `3600` | Inactivity TTL in seconds before an idle sandbox container is automatically destroyed. |
| `OPENSANDBOX_WORKSPACE_VOLUME` | `string` | `""` | Named Docker volume backing `/workspace` when running backend inside Docker (`seamus-workspaces`). |
| `OPENSANDBOX_USE_SERVER_PROXY` | `boolean` | `true` | Proxies command executions through the OpenSandbox server lifecycle daemon. |
| `SEAMUS_OPENSANDBOX_KEY_FILE` | `string` | `.seamus/opensandbox/api_key` | Path to shared runtime authentication key file generated by OpenSandbox. |
| `OPENSANDBOX_SERVER_API_KEY` | `string` | `""` | Direct override for OpenSandbox server API key. |

#### 6. Observability, Telemetry & OpenTelemetry

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `LOGFIRE_TOKEN` | `string` | `""` | Authentication token for Pydantic Logfire cloud dashboard. If unset, operates safely in local mode. |
| `LOGFIRE_SERVICE_NAME` | `string` | `seamus` | Service identifier reported in Logfire traces and span trees. |
| `LOGFIRE_ORG` | `string` | `""` | Logfire organization slug used for generating direct UI dashboard deep links. |
| `LOGFIRE_BASE_URL` | `string` | `https://logfire-eu.pydantic.dev` | Logfire cloud platform base ingestion URL. |
| `LOGFIRE_SEND_TO_LOGFIRE` | `string` | `if-token-present` | Telemetry transmission mode: `if-token-present`, `true`, or `false`. |
| `LOGFIRE_ENVIRONMENT` | `string` | `development` | Deployment environment tag attached to traces (e.g. `development`, `staging`, `production`). |
| `LANGSMITH_OTEL_ENABLED` | `boolean` | `true` | Enables OpenTelemetry-compatible tracing within LangChain and LangGraph. |
| `LANGSMITH_OTEL_ONLY` | `boolean` | `true` | Restricts LangChain tracing strictly to OpenTelemetry exporters without third-party vendor calls. |
| `LANGSMITH_TRACING` | `boolean` | `true` | Activates LangChain tracer hooks globally. |

#### 7. Skills & Filesystem Integration

| Variable | Type | Default | Description |
| :--- | :---: | :--- | :--- |
| `SEAMUS_HOST_HOME` | `string` | `$HOME` | Host machine user home directory path passed to Docker containers for resolving `~` paths. |
| `HOST_HOME` | `string` | `""` | Alternative fallback variable for `SEAMUS_HOST_HOME`. |
| `SEAMUS_OPENROUTER_PRICING_TTL_S` | `float` | `86400` | TTL in seconds for the cached OpenRouter `/models` pricing catalog in memory and `system_state`. |

---

### Agent & Inference Configuration Schema (`AgentConfig` & `InferenceConfig`)

The core configuration models defined in `seamus.config.models`:

```python
class SteerableConfig(BaseModel):
    empty_queue_strategy: SteerableEmptyQueueStrategy = SteerableEmptyQueueStrategy.WAIT
    default_response: str = "No scripted response available."
    wait_timeout: float = 300.0


class InferenceConfig(BaseModel):
    format: InferenceFormat = InferenceFormat.OPENROUTER
    base_url: str = "https://openrouter.ai/api/v1"
    credential: str | None = None
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT
    openrouter_session_tracking: bool = True
    resample_k: int = 0
    steerable: SteerableConfig = Field(default_factory=SteerableConfig)


class ExternalRepositoryConfig(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    url: str
    branch: str = "main"
    credential: str | None = None


class DaemonNamingConfig(BaseModel):
    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-20b"


class DaemonAutocontinueConfig(BaseModel):
    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-120b"


class HealthJudgeConfig(BaseModel):
    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-120b"
    max_judge_interventions_per_session: int = 3
    invoke_on_ambiguous_error: bool = True
    invoke_before_pause: bool = True


class DaemonsConfig(BaseModel):
    naming: DaemonNamingConfig = Field(default_factory=DaemonNamingConfig)
    pr_description: DaemonPrDescriptionConfig = Field(default_factory=DaemonPrDescriptionConfig)


class AgentConfig(BaseModel):
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    model_name: str = "openai/gpt-oss-120b"
    mode: str = OperationalMode.PLAN.value
    system_prompt: str | None = None
    todo_implementation: TodoImplementation = TodoImplementation.SEAMUS
    skills_implementation: SkillsImplementation = SkillsImplementation.SEAMUS
    subagents: SubagentsImplementation = SubagentsImplementation.DEEPAGENTS
    web_search: WebSearchImplementation = WebSearchImplementation.DUCKDUCKGO
    thread_message_overlap: int = 5
    plan_supervision_interval: int | None = 10
    repositories: list[ExternalRepositoryConfig] = Field(default_factory=list)
    rules_patterns: list[str] = Field(default_factory=lambda: ["AGENTS.md", ".seamus/rules/**"])
    sandbox_image: str | None = None
    toolchains: ToolchainManifest | None = None
    disabled_tools: list[str] = Field(default_factory=list)
    daemons: DaemonsConfig = Field(default_factory=DaemonsConfig)
    health: SessionHealthConfig = Field(default_factory=SessionHealthConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
```

#### Field Details

- `inference.format`: Format of inference API (`openrouter` [default], `openai`, `ollama`, or `steerable`).
- `inference.openrouter_session_tracking`: Sends UUID `session_id` in OpenRouter `extra_body` for sticky provider routing and prompt-cache affinity (default: `true`; applies only to `openrouter`).
- `inference.base_url`: Target endpoint URL for inference API requests (presets: OpenRouter, OpenAI, and local Ollama `http://localhost:11434/v1`).
- `inference.api_key`: API key or symbolic vault reference (`${secret('/path')}`). Optional when using Ollama (`ollama` format or port `11434`) and when using the steerable provider.
- `inference.reasoning_effort`: Reasoning token tier for reasoning models (`default`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`). `"default"` leaves provider parameters untouched.
- `inference.steerable.empty_queue_strategy`: Behaviour of a steerable model when its queue is empty (`wait` — the default —, `error`, or `repeat`).
- `inference.steerable.default_response`: Text returned by the `repeat` strategy when the queue is empty (default: `"No scripted response available."`). Editable at runtime from the Inspector.
- `inference.steerable.wait_timeout`: Seconds the `wait` strategy blocks for a response before the turn fails (default: `300`). Configuration-only — the Inspector exposes the strategy and the default response, not the timeout.
- `rules_patterns`: Glob patterns evaluated per inference turn across `/workspace` and mounted `/projects/...`, injecting matching context files into `<discovered_context>`. After all patterns, a fixed workspace-only fallback injects at most one plan document (`/workspace/plan.md`, then `/workspace/plan.txt`) as the least-important item, enforced even when `rules_patterns` is empty ([0121](./decisions/0121-plan-file-context-discovery.md)).
- `repositories`: List of external Git repositories mounted into `/projects/{mount_name}`.
- `toolchains`: Desired sandbox language versions (`java`, `python`, `node`), checkpointed with the session and reconciled into the container before the first turn and after each recreation. `null` means "image defaults, do not reconcile".
- `daemons.naming.enabled`: Enables automated thread and session naming daemons (default: `true`).
- `daemons.naming.provider`: Optional provider configuration for naming daemons; if unset, inherits the agent's main `inference` settings.
- `daemons.naming.model`: Dedicated model identifier for naming daemons (default: `openai/gpt-oss-20b`), keeping naming costs and latency minimal.
- `health`: Session Health monitoring and recovery configuration (`SessionHealthConfig`: `mode` defaulting to `"observe"`, detector toggles/thresholds, retry/intervention/reseed budgets, `pause_on_exhausted`, and `health.judge` for the Tier-N LLM Health Judge final fallback replacing legacy `daemons.autocontinue`). Excluded from `execution_fingerprint()` so live mode/threshold/judge edits never fork `RECONFIGURE` attempts. Legacy `daemons.autocontinue` JSON fields auto-migrate into `health.judge` on load.
- `budget`: Spend budget rules and the session-wide exhaustion policy (`BudgetConfig`: `rules`, `on_exhausted` `pause` | `grace_then_pause` | `autoresume`, `when_over_budget` `nothing` | `complain` | `reset`, `grace_inferences`, `complaint_interval_inferences`). Each `BudgetRule` has an `id`, a `scope`, exactly one of `usd_limit` / `token_limit` (plus `token_kind`), report-at `thresholds`, `include_daemons`, and `follow_forks`. Excluded from `execution_fingerprint()` so edits never fork `RECONFIGURE` attempts ([0122](./decisions/0122-budgeting-and-spend-limits.md)).
- `model_name`: Provider model identifier (e.g. `anthropic/claude-3.5-sonnet`, `openai/gpt-4o`, `openai/gpt-oss-120b`, `llama3.2:3b`, `qwen3.8:latest`, `gemma4:e4b`). When targeting Ollama, Seamus actively verifies daemon health and loads the requested model into memory prior to execution.
- `mode`: Initial operational mode for sessions (`chat` or `plan`).
- `system_prompt`: Optional custom prompt instructions appended to the dynamic LMXML scaffold.
- `todo_implementation`: Task list planning middleware (`seamus` [default], `deepagents`, or `none`).
- `skills_implementation`: Skills discovery and disclosure implementation (`seamus` [default], `deepagents`, or `none`).
- `subagents`: DeepAgents subagent delegation surface (`deepagents` [default] exposes the `task` tool with attributed `SUBAGENT_*` visibility; `none` removes `task` entirely). Changes the tool surface, so it participates in `execution_fingerprint()`.
- `web_search`: Web search and page extraction implementation (`duckduckgo` [default] or `none`). Powered by DuckDuckGo with zero API keys or external credentials required.
- `thread_message_overlap`: Number of prior thread messages retained when branching or switching modes (default: `5`).
- `plan_supervision_interval`: Periodic supervision checkpoint cadence (in completed main-agent inferences, omitting inference `0`) shared by `plan/discuss` and `plan/make` phases via `SupervisionMiddleware` (`PlanDiscussSupervisor` / `PlanMakeSupervisor`) and inherited as the default base interval by `plan_execute_supervision`; set to `null` to disable (default: `10`, excluded from `execution_fingerprint()`).
- `plan_execute_supervision`: Configuration for dynamic, plan-aware `plan/execute` supervision (`PlanExecuteSupervisionConfig`: `enabled` defaulting to `true`, `model` defaulting to `"openai/gpt-oss-120b"`, optional custom `provider`, and optional `interval` override; excluded from `execution_fingerprint()`, [0105](./decisions/0105-plan-execute-supervision-and-health.md)).
- `chat_supervision`: Configuration for two-daemon Chat-mode intent supervision (`ChatSupervisionConfig`: `enabled` defaulting to `true`, `model` defaulting to `"openai/gpt-oss-120b"`, optional custom `provider`, `interval` / `prep_interval` defaulting to `10`, and `max_adjustment_pct` defaulting to `10` bounded to `0..50`; excluded from `execution_fingerprint()`, [0110](./decisions/0110-chat-mode-supervision.md)).
- `disabled_tools`: List of tool names disabled for the session via the Agent Inspector (filtered out on subsequent inference turns).
- `inference.resample_k`: Attempt-scoped resample counter (`0` on initial attempt) incremented on clean-point recovery forks to derive deterministic hash-chained provider seeds via `derive_session_seed(session_id, resample_k)`.

---

### System Settings Schema (`SystemSettings`)

System-wide settings defined in `seamus.config.settings`, persisted to the `system` repository in Gitea:

```python
class SystemSettings(BaseModel):
    skill_directories: list[str] = Field(default_factory=lambda: ["~/.seamus/skills", "~/.skills"])
    terminal_session_timeout_seconds: int = Field(default=300, ge=0)
    enable_delete: bool = Field(default=False)
    show_tree_costs: bool = Field(default=True)
    api_batch_size: int = Field(default=50, ge=1)
    ui_batch_size: int = Field(default=200, ge=1)
    memory_batch_size: int = Field(default=300, ge=1)
```

- `skill_directories`: Host directories containing system-wide Anthropic skills, mounted read-only into OpenSandbox containers at `/skills/system/{idx}`. Supports `~` and environment expansion.
- `terminal_session_timeout_seconds`: Idle timeout in seconds for the interactive web terminal session (`0` disables automatic expiration; default `300`).
- `enable_delete`: Global safety toggle governing hard delete capabilities across agents and sessions. When `false` (default), only Archiving is exposed in the UI navigation tree. When `true`, permanent Delete buttons become available.
- `show_tree_costs`: Global UI toggle governing whether accumulated LLM cost badges are shown next to agent, session, and thread nodes in the navigation tree (default `true`).
- `api_batch_size`: Number of chat bubbles loaded per API pagination request (default `50`).
- `ui_batch_size`: Maximum number of rendered chat bubbles kept in the browser DOM before and after the active viewport anchor (default `200`, yielding up to ~400 rendered bubbles). Must be `>= api_batch_size`.
- `memory_batch_size`: Maximum number of chat bubbles retained in browser memory before and after the active viewport anchor (default `300`, yielding up to ~600 buffered bubbles). Must be `>= ui_batch_size`.

---

### Docker Compose Topology, Ports & Volumes

The production stack orchestrated by `docker-compose.yml`:

| Service Name | Base Image / Build Context | Exposed Ports | Primary Responsibility |
| :--- | :--- | :---: | :--- |
| `postgres` | `postgres:16-alpine` | `5432` (internal) | PostgreSQL database storage backing Gitea and OpenBao tables. |
| `gitea` | `gitea/gitea:latest` | `3001:3000` | Git repository server, commit log, audit history, and Sync PR engine. |
| `gitea-init` | `gitea/gitea:latest` | None | One-shot initialization script ensuring default `seamus` admin user exists. |
| `openbao-db-init` | `postgres:16-alpine` | None | Provisions dedicated `openbao` PostgreSQL role/database and vault tables (`vault_kv_store`, `vault_ha_locks`). |
| `openbao` | `openbao/openbao:latest` | `8200:8200` | OpenBao KV v2 secrets vault daemon. |
| `openbao-init` | `openbao/openbao:latest` | None | Initializes OpenBao, configures KV v2 mount at `secret/`, and outputs root token. |
| `opensandbox` | `./opensandbox` (Dockerfile) | `8080` (internal) | Docker-in-Docker sandboxing engine managing isolated execution containers. |
| `backend` | `.` (Dockerfile) | `8000:8000` | FastAPI server, DeepAgent runtime, Git workspace manager, and SSE streams. |
| `frontend` | `./ui` (Dockerfile) | `3000:3000` | React 19 SPA served via Nginx reverse-proxy with SSE buffering disabled. |
| `ollama` | `ollama/ollama:latest` | `11434` (internal) | Local model inference provider running in CPU mode. |

#### Persistent Volumes

- `postgres-data`: Persists PostgreSQL database files.
- `gitea-data`: Persists Gitea configuration, repositories, and Git objects.
- `seamus-workspaces`: Shared volume between backend and OpenSandbox mounting session workspaces.
- `opensandbox-data`: Persists runtime container images and Docker storage for sandboxes.
- `opensandbox-auth`: Shared auth token file between OpenSandbox daemon and backend.
- `openbao-auth`: Shared root token directory between OpenBao init and backend.
- `ollama-data`: Persists downloaded Ollama local models across stack restarts.

---

### Sandbox Filesystem Mount Paths

Inside every OpenSandbox execution container, the filesystem is structured as follows:

| Container Path | Host / Session Source | Permissions | Purpose |
| :--- | :--- | :---: | :--- |
| `/workspace` | `<session_workspace>/data/` | **Read-Write** | Agent deliverables, notes, plans, and Git-tracked workspace files. |
| `/projects/{name}` | `<session_workspace>/projects/{name}/` | **Read-Write** | Mounted external Git repositories with normal `.git/` working tree. |
| `/artifacts` | `<session_workspace>/artifacts/` | **Read-Only** (`readOnly=True`) | Persisted A2UI artifacts, questionnaires, and implementation plans. |
| `/skills/bundled` | Shared Volume (`seamus/skills/bundled/`) | **Read-Only** (`readOnly=True`) | Core platform skills provided by Seamus harness. |
| `/skills/system/{idx}` | Configured Host Directory (`~/.skills`, etc.) | **Read-Only** (`readOnly=True`) | System-wide external skills mounted from developer host. |

---

### Harness Tools Palette & Lifecycle Transitions

Harness tools are exposed dynamically based on the active operational mode and plan phase:

| Tool Name | Available In | Description |
| :--- | :--- | :--- |
| `make_artifact` | `chat`, `plan/discuss` | Low-level builder creating raw A2UI artifacts with custom component trees. |
| `make_questionnaire` | `chat`, `plan/discuss` | High-level atomic builder generating inline blocking questionnaires with chip/radio options. |
| `make_form` | `plan/discuss` | High-level atomic builder generating tabbed non-blocking input forms. |
| `make_plan` | `plan/make` (initial) | High-level atomic builder creating the session's Markdown implementation plan artifact. |
| `update_plan` | `plan/make` (revision) | Replaces the full Markdown content of an existing plan artifact. |
| `edit_plan` | `plan/make` (patch) | Performs targeted string replacement patches on an existing plan artifact. |
| `wait_for_click` | Whenever artifact tools are active | Explicitly suspends agent execution until the user clicks an artifact button or submits input. |
| `plan` | `plan/discuss` | Lifecycle transition tool advancing session from `plan/discuss` to `plan/make`. |
| `resume_discussing` | `plan/discuss`, `plan/make`, `plan/execute` | Closes the active plan, closes open artifacts, and returns the session to a fresh Discuss thread. |
| `enter_plan_mode` | `chat` | Escalates the session into `plan/discuss` in a new thread, seeding it with trailing chat messages. |
| `write_todos` | All (when `todo_implementation="deepagents"`) | Manages the agent's task planning checklist items. |
| `create_todo_item` | All (when `todo_implementation="seamus"`) | Creates a new task or subtask item in the active plan. |
| `edit_todo_item` | All (when `todo_implementation="seamus"`) | Updates content/status or moves an existing task item (reparenting, reordering). |
| `delete_todo_item` | All (when `todo_implementation="seamus"`) | Deletes a task item and all of its subtasks. |
| `web_search` | All (when `web_search="duckduckgo"`) | Queries DuckDuckGo for top web results, returning titles, links, and snippets. |
| `fetch_web_page` | All (when `web_search="duckduckgo"`) | Fetches page content and extracts readable Markdown via DuckDuckGo extraction. |
| `task` | All (when `subagents="deepagents"`) | Delegates a scoped task to the stock `general-purpose` subagent; its run is surfaced as a nested subagent card inside the `task` tool card. |

---

### REST API Endpoints Reference (`/api/v-alpha/`)

The backend exposes a clean, typed REST API under prefix `/api/v-alpha/`:

#### Health & System

- `GET /health`: Health check endpoint verifying backend server status.
- `GET /api/v-alpha/system/info`: Returns external companion integration status (Logfire and Gitea URLs, organization names, and connection availability).
- `GET /api/v-alpha/settings`: Retrieves global `SystemSettings` (e.g. system skill directories).
- `PUT /api/v-alpha/settings`: Updates global `SystemSettings` and persists to Gitea `system` repository.
- `GET /api/v-alpha/config/template`: Retrieves the singleton service-wide `AgentConfig` template.
- `PUT /api/v-alpha/config/template`: Updates the service-wide `AgentConfig` template.

#### Agents

- `GET /api/v-alpha/agents`: Lists all agents discovered in Gitea.
- `POST /api/v-alpha/agents`: Creates a new agent with optional custom configuration and initial slug.
- `GET /api/v-alpha/agent/{agent_id}`: Retrieves specific agent details and configuration.
- `POST /api/v-alpha/agent/{agent_id}`: Updates agent configuration or display slug.
- `PATCH /api/v-alpha/agent/{agent_id}/metadata`: Updates user-only agent metadata (`notes`, `labels`, `properties`); omitted fields are untouched, explicit `null` clears. Labels must be slugs and properties must be JSON primitives.
- `POST /api/v-alpha/agent/{agent_id}/archive`: Archives the agent by prefixing its Gitea organization with `archived-agent-` and removing local files.
- `DELETE /api/v-alpha/agent/{agent_id}`: Permanently deletes the agent, draining all repositories in its Gitea organization before deleting the organization itself.

#### Sessions

- `GET /api/v-alpha/agent/{agent_id}/session`: Lists all sessions belonging to an agent.
- `POST /api/v-alpha/agent/{agent_id}/session`: Spawns a new session with an isolated Git branch and repository.
- `GET /api/v-alpha/agent/{agent_id}/session/{session_id}`: Retrieves session details, status, and config.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}`: Updates session config or slug.
- `PATCH /api/v-alpha/agent/{agent_id}/session/{session_id}/metadata`: Updates user-only session metadata, with the same omitted-vs-null semantics as agent metadata.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/pause`: Toggles or sets a session's `paused` state (`{"paused": true|false}` optional), draining active tools through the checkpointer before suspending new tool calls, inference requests, and background daemons while allowing live reconfiguration and user-message interruption (cancelling pending tools and auto-unpausing).
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/kill`: Manually terminates a session, preventing future turns and closing Sync PR.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/move`: Moves a session to another agent (`{"target_agent_id": "..."}`), relocating its workspace directory, `session-{id}` and `project-*` forks, `llm_usage` rows, sync state and pending outbox payloads, and reopening its Sync PR in the target organization. Busy sessions are refused with 409.
- `POST /api/v-alpha/agent/{agent_id}/sessions/order`: Persists the agent's manual session order (`{"session_ids": [...]}`), requiring exactly the current non-archived session set; returns 204.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/archive`: Checkpoints uncommitted changes, marks session repo and mount forks as archived in Gitea, and cleans up local clone.
- `DELETE /api/v-alpha/agent/{agent_id}/session/{session_id}`: Hard-deletes session repo and external mount forks from Gitea and purges local clone.
- `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/attempts`: Lists all execution-epoch `Attempt` records for the session with status, trigger, index, and provenance.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/attempts/retry`: Manually forks a new `RETRY` `Attempt` within the same session (optionally from `attempt_id`, `thread_id`, `target_id`, `position`), preserving sandbox/PR and reviving `FAILED` sessions if needed.
- `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/attempts/{attempt_id}`: Retrieves detailed `Attempt` metadata and constituent threads (addressed by UUID or 1-based index).
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/diff`: Returns live unified git diff of `data/` deliverables.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/inspect`: Surfaces complete Agent Inspector runtime manifest (including `attempts` summaries, `head_attempt_id`, and `health` runtime snapshot).
- `PATCH /api/v-alpha/agents/{agent_id}/sessions/{session_id}/inspector/tools`: Enables or disables a specific tool for the session.
- `PATCH /api/v-alpha/agent/{agent_id}/session/{session_id}/health`: Live updates `health` mode/config, lifts temporary tool bans, or clears active health guidance without forking an `Attempt` (broadcasting `HEALTH_UPDATED`).
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/budget/extend`: Raise a live session's USD or token limit (`rule_id` optional, applied to every rule of the matching unit when omitted), clearing the exhaustion latch and re-arming thresholds.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/budget/reset`: Zero the live session's budget meters by moving the shared allowance offset to current spend and re-arming every threshold.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/budget/disable`: Disarm budget enforcement for the live session without discarding accumulated spend.
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/health/reseed`: Operator-triggered clean-point recovery fork incrementing `inference.resample_k` and carrying over context guidance (`AttemptTrigger.RECOVERY`).
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/messages`: Returns paginated, aggregated chat bubbles (`limit`, `before`, `after`, `tail`, `around_id`, `include_reasoning`, `include_tool_calls`, `include_health`, optional `attempt_id` defaulting to head Attempt).
- `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/transcript`: Returns the whole session's merged timeline as `text/markdown`, ready to paste into a PR description. Accepts `preset` (`pr` default, `showcase`, `audit`, `minimal`), an explicit `include_*` override for every rendering element (`include_daemons` defaults to `true`; `pr`/`minimal` set it false; `include_comments` defaults to `true`, and only `minimal` sets it false), and `max_message_chars` (`0` = unlimited, default `1000`; a capped message keeps `floor(n/2)` leading and `ceil(n/2)` trailing characters around an `_[… elided N characters]_` marker). Discarded fork content is emitted as collapsed `<details>` blocks.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/stream`: Session-level SSE feed streaming unified events for the head Attempt (or historical read-only replay with `attempt_id`). Supports optional `replay=false` to omit historical events on reconnect.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/terminal/stream`: Streams shell command execution inside the session's sandbox container via SSE.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/terminal/info`: Returns active sandbox terminal status, operational directory, and configured idle timeout.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/terminal/complete`: Returns shell autocomplete candidates (`token`, `common_prefix`, `candidates`) for the active sandbox working directory.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/branch`: Branches a new child session from an arbitrary historical item (`target_id`, `position: "before" | "after"`, optional `item_type`, optional `attempt_id`), with backward-compatibility for legacy turn branching (`message_id`, `retry_inference`).
- `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/comments`: Lists comments for the merged session view (optional `attempt_id` and `thread_id`).
- `POST /api/v-alpha/agent/{agent_id}/session/{session_id}/comments`: Creates a comment in the merged session view; the owning thread is resolved from `attempt_id` + `thread_id`, or from an anchoring bubble id.
- `PATCH /api/v-alpha/agent/{agent_id}/session/{session_id}/comments/{comment_id}`: Edits a comment's text.
- `DELETE /api/v-alpha/agent/{agent_id}/session/{session_id}/comments/{comment_id}`: Deletes one user-authored comment — one of the only deletes besides agent/session lifecycle ([INV-007](./knowledge/invariants.md#inv-007-scoped-resource-deletion-invariant)).

#### Steerable Models

- `GET /api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/steerable`: Lists the session's steerable model instances (agent model and daemons) with their queues, strategies, and known tools.
- `POST /api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/steerable/{instance_id}/responses`: Appends scripted responses (text, reasoning, tool calls) to a steerable model's queue.
- `PUT /api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/steerable/{instance_id}/responses`: Replaces a steerable model's whole queue; an empty list clears it.
- `PATCH /api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/steerable/{instance_id}/strategy`: Updates a steerable model's empty-queue strategy (`error`, `wait`, or `repeat`), default response, and wait timeout.

#### Threads

- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads`: Lists all threads in a session.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads`: Spawns a fresh thread in a specific mode/phase.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}`: Retrieves thread details and message history.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/messages`: Returns paginated, aggregated chat bubbles for a single thread (`limit`, `before`, `after`, `tail`).
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/input`: Dispatches user prompt turn to active thread.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/accept`: Executes human-in-the-loop thread acceptance (merges Sync PR to `main`).
- `PATCH /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/metadata`: Updates user-only thread metadata.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/comments`: Lists the thread's comments with their resolved `anchor_seq`.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/comments`: Creates a comment anchored by `anchor_seq`, an event id, or a bubble id (`400` when unresolvable).
- `PATCH /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/comments/{comment_id}`: Edits a comment's text or re-anchors it.
- `DELETE /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/comments/{comment_id}`: Deletes one user-authored comment.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/threads/{thread_id}/stream`: Thread-level SSE stream for real-time AG-UI events. Supports optional `replay=false` to omit historical events on reconnect.

#### Artifacts

- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts`: Lists all artifacts in the session.
- `GET /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts/{family}/{uuid}`: Retrieves artifact manifest, body, and state.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts/{family}/{uuid}/click`: Dispatches button click event with accumulated form context.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts/{family}/{uuid}/submit`: Submits input responses for an artifact.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts/{family}/{uuid}/proceed`: Authorizes an implementation plan, advancing session from `plan/make` to `plan/execute`.
- `POST /api/v-alpha/agents/{agent_id}/sessions/{session_id}/artifacts/{family}/{uuid}/comments`: Records section-level inline review comments on a plan artifact.

#### Archived Agents & Sessions (Read-Only)

All archived routes live under `/api/v-alpha/archive/` and accept an agent and session identifier resolved by UUID first, then by unique archived slug (`409` when an archived slug is ambiguous). Every route is read-only except `POST .../refresh`, which only re-fetches local clones; no route mutates entity state.

- `GET /api/v-alpha/archive/tree`: Returns the archived navigation tree (archived agents, archived sessions, and archived sessions of active agents) with `attempt_count` and `archived` flags.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}`: Returns archived session detail, including the resolved display thread, attempts, and `workspace` state (`available`, `materialized`, `reason`).
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/attempts`: Lists archived `Attempt` records for the session.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/attempts/{attempt_identifier}`: Returns one archived `Attempt` with its threads (UUID or 1-based index).
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/messages`: Paginated aggregated archived session messages (`limit`, `before_id`, `after_id`, `around_id`, `tail`, `include_reasoning`, `include_tool_calls`, `include_health`, optional `attempt_id`, optional `thread_id`).
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/thread/{thread_identifier}/messages`: Paginated aggregated messages for one archived thread.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/transcript`: Returns the archived session's merged timeline as `text/markdown` (same `preset`, `include_*`, and `max_message_chars` controls as the live transcript).
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/inspect`: Returns the read-only `AgentInspectReport` (prompts, tools, todos, attempts, workspace listings) without runner, credential, or steerable resolution.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/artifact`: Lists archived artifacts from the restored session clone.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/artifact/{kind}/{name}`: Retrieves one archived artifact's manifest, body, and state.
- `GET /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/diff`: Returns the best-effort archived diff over `data/` and `artifacts/`, degrading to `available=false` with a `note` when the restored clones are missing.
- `POST /api/v-alpha/archive/agent/{agent_identifier}/session/{session_identifier}/refresh`: Re-runs the read-only clone cache so the operator can re-fetch archived workspace files; it persists no entity state and prunes nothing.

#### Secrets Vault

- `GET /api/v-alpha/vault/secrets`: Lists all secret paths stored in OpenBao KV v2 vault.
- `POST /api/v-alpha/vault/secrets`: Writes or updates secret key/value pairs at a designated path.
- `GET /api/v-alpha/vault/token`: Returns the active OpenBao client token for authorized UI operations.
