# Agent, Session, Attempt, Thread, Mode & Persona Architecture

Seamus organizes long-running agentic work into a four-level execution hierarchy—**`Agent → Session → Attempt → Thread`** (plus transient per-inference **`Turn`**)—backed by explicit operational modes (`chat` vs `plan`) and phase state machines.

## The Discrimination Rule

> **A change of intent creates a Session. A change of execution epoch creates an `Attempt`. A change of operational mode/phase or Sync PR acceptance creates a Thread.**

This rule governs every split in the runtime:
- **New `Session`**: the user explores an alternative trajectory via bubble branching (**Branch before** / **Branch after**), or explicitly restarts work as a separate line of intent (`own Gitea repo session-{id}`, `Sync PR`, human-readable `name`, `sandbox key`, sidebar node).
- **New `Attempt`**: the runtime enters a new execution epoch *within* the same user intent—for example:
  - autonomous **Autocontinue recovery** after a transient execution failure (`trigger = "recovery"`),
  - manual **"Retry from here"** / `POST .../attempts/retry` (`trigger = "retry"`),
  - **execution-relevant config reconfiguration** on a non-empty `Attempt` (`trigger = "reconfigure"` via `AgentConfig.execution_fingerprint()`), including reviving a `FAILED` session ([D3-A](../decisions/0087-SUPERSEDED-session-attempt-layer.md#4-auto-reconfigure-d3-a--failed-session-revival)),
  - **crash or state recovery**.
- **New `Thread`**: an operational mode switch (`chat ↔ plan`), structured phase advancement (`discuss → make → execute`), or Sync PR acceptance splits the conversation inside the **head `Attempt`** (`INV-028`, `INV-022`).

## 4-Layer State Ownership Matrix

```text
Agent   (persistent identity, baseline config & skills, Gitea org agent-{hex})
└── Session   (user intent: name, Gitea repo session-{id}, Sync PR, mounted repo forks, sandbox key)  ← sidebar node
    └── Attempt   (execution epoch: config snapshot, active_plan_id, status, trigger, provenance)  ← compact strip / inline marker
        └── Thread   (mode/phase boundary, LangGraph checkpoints, AG-UI events, todos, active_skills)  ← sidebar node
            └── Turn   (transient AG-UI run_id / runner inference iteration)
```

| Layer | Owns | Sidebar Visibility | Git / Storage Mapping |
| :--- | :--- | :--- | :--- |
| **`Agent`** | Baseline `AgentConfig`, `persona_id`, instructions, baseline files/skills | Top-level tree root | Gitea org `agent-{hex}`, baseline repo `agent` (`main`) |
| **`Session`** | User intent `name`, `status` (`SessionStatus`), `sync_pr_number`, mounted external repo forks, `head_attempt_id`, OpenSandbox mount key | Direct child of `Agent` (shows `N att` badge when `attempt_count > 1`) | Dedicated fork repo `session-{session_id}` on `main` (and `mounted_repo_forks`) |
| **`Attempt`** | Epoch `index` (`1`-based), `config` (`AgentConfig` snapshot), `active_plan_id`, `status` (`AttemptStatus`), `trigger` (`AttemptTrigger`), `AttemptProvenance` (parent DAG pointer, slice, `commit_sha`) | Compact read-only **Attempts** header strip + inline `ATTEMPT_TRANSITION` fork markers (`[View #N]`) | `attempts` SQL table, `attempts[]` in `config.json`, outgoing tip ref `refs/seamus/attempts/{attempt_id}/tip`, monotonic `rewind:` commit on `main` |
| **`Thread`** | `attempt_id`, `mode` (`chat` / `plan`), `phase` (`discuss` / `make` / `execute`), `status` (`ThreadStatus`), `title`, `todos`, `active_skills`, AG-UI event stream | Nested under `Session` (ordered for head `Attempt`) | `threads` SQL table (`attempt_id` FK), LangGraph `AsyncSqlCheckpointSaver` & `GitCheckpointSaver` (`checkpoints/{thread_id}/`) |

## Operational Modes & Phases (`Thread` Level)

- **`chat` mode**: Direct conversational execution without gated planning phases (`phase = None`). Supports live steering, ad-hoc tools, and workspace edits.
- **`plan` mode** ([0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md)): Structured three-phase workflow:
  1. **`discuss`**: Research codebase/requirements, emit clarification questionnaires (`make_questionnaire`) when needed, and build alignment before drafting a plan.
  2. **`make`**: Author and iterate on the structured plan artifact (`make_plan_artifact` -> `plans/{plan_id}/`), respond to review comments, and transition via user **Proceed** or `start_executing` (`plan_phase=execute`).
  3. **`execute`**: Execute the approved plan's todos; emits deliverable artifacts and code edits, and participates in Sync PR acceptance.
- Mode switches (`chat ↔ plan`) or phase transitions create a successor `Thread` inside `session.head_attempt` via `RunnerRegistry` / `HarnessStore.switch_thread_mode()`, preserving `INV-005` (at most one active/waiting/paused open thread per active head Attempt).

## Unified Feed Display (F3) & Historical Inspection

- **Head-Only Unified Stream**: `stream_session_events` and `ChatArea` render threads belonging to `session.head_attempt` so users see a single uninterrupted conversation with **zero duplicated history bubbles** across retries or reconfigurations.
- **Inline Fork Markers**: When a non-initial `Attempt` forks from a parent bubble (`AttemptProvenance`), `build_attempt_chat_messages()` emits an `ATTEMPT_TRANSITION` marker at the fork point in the head feed (showing trigger, parent attempt index, optional error/summary context, and a `[View #N]` control).
- **Read-Only Historical Inspection (`?attempt_id=`)**: Selecting an earlier `Attempt` pill in the `ChatArea` header strip or clicking `[View #N]` loads `GET /api/v-alpha/agent/{agent_id}/session/{session_id}/messages?attempt_id={id}` and `.../stream?attempt_id={id}` in read-only mode with a historical banner and disabled composer, leaving `head_attempt` untouched.

## Attempt Epoch Mechanics

- **Parent-Pointer DAG (`AttemptProvenance`, D5)**: Every `Attempt` stores `parent_attempt_id` (`UUID | None`), `parent_thread_id`, `parent_target_id`, `parent_slice_index`, `position`, `item_type`, and `commit_sha`. An ancestor `Attempt` can be retried even if a later head `Attempt` failed before producing any successful bubble.
- **Deterministic Legacy Attempt ID (D6)**: Single-epoch sessions created before `Attempt` persistence hydrate an implicit Attempt #1 with deterministic `uuid5(SEAMUS_LEGACY_ATTEMPT_NS, str(session.id))`, keeping session and attempt ID namespaces strictly disjoint.
- **Monotonic Git Rewind on `main` (G1)**: Before `fork_attempt()` resets the workspace to `commit_sha`, Seamus pins the outgoing tip via `pin_attempt_tip_ref()` (`OutboxOpType.PUSH_REF` -> `refs/seamus/attempts/{old_attempt_id}/tip`) and commits a monotonic tree-restore (`rewind:` prefix) on `session-{session_id}:main` for workspace directories (`data/`, `artifacts/`, `notes/`), never force-pushing `main`. Commit lookup (`find_commit_for_event`) resolves `thread_events.git_commit_sha` first and excludes `^rewind:` commits from fallback `git log` searches.
- **Config Reconfiguration (D3-A) & `FAILED` Revival**: Saving `Session` config compares `old_config.execution_fingerprint()` against `new_config.execution_fingerprint()`. If execution-relevant settings change (`provider`, `model`, `temperature`, `max_tokens`, `instructions`, `tools`, `skills`, `todo_implementation`, `mcp_servers`, `mounted_repos`, `sandbox`, `system_prompt_mode`, etc.) on a non-empty active `Attempt`—or on a `FAILED` session—Seamus forks a `RECONFIGURE` `Attempt` (preserving live sandbox and Sync PR, or reopening a closed Sync PR and reviving `FAILED → ACTIVE`); purely cosmetic, daemon-threshold, or `default_mode` updates mutate in place (`INV-034`).
- **Retry vs. Branch (D4)**:
  - **Retry this turn / Retry from here** (`POST .../attempts/retry` with optional `attempt_id`, `thread_id`, `target_id`, `position`): forks a `RETRY` `Attempt` within the same `Session`, preserves sandbox/Sync PR, slices checkpoints cleanly, and schedules resume on the next runner pass (`_pending_attempt_resume`).
  - **Branch before / after** (`POST .../branch` with optional `attempt_id`): creates a brand-new `Session` (new repo, Sync PR, name, and sidebar node) recording `SessionBranchProvenance.parent_attempt_id` and stripping `ATTEMPT_TRANSITION` synthetic events from copied child checkpoints.

## Personas

A **Persona** (`PersonaDefinition` in `src/seamus/domain/personas.py`, resolved via `/api/v-alpha/personas`) provides curated baseline archetypes (`default`, `coder`, `researcher`, `architect`, etc.) seeding an `Agent`'s instructions, initial skills, and defaults at creation time. Persona metadata sits at the `Agent` baseline layer and feeds into `Session`/`Attempt` config snapshots.

## Cross-References

- [decisions/0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md) — First-iteration `Attempt` execution-epoch architecture (note: subject to post-dogfooding iteration).
- [decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md) — Original Threads, Modes & Personas design (superseded in part by `0087`).
- [decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md) — `plan` mode workflow (`discuss` → `make` → `execute`).
- [decisions/0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md) — Always-RW operational mounts, prompt overhaul, and prefix-cache preservation.
- [decisions/0040-SUPERSEDED-session-level-ui-view-and-unified-thread-feed.md](../decisions/0040-SUPERSEDED-session-level-ui-view-and-unified-thread-feed.md) — Unified thread feed (superseded in part by `0087` F3).
- [decisions/0054-SUPERSEDED-granular-bidirectional-session-branching.md](../decisions/0054-SUPERSEDED-granular-bidirectional-session-branching.md) — Bidirectional branching (superseded in part by `0087` D4 retry vs branch).
- [decisions/0070-SUPERSEDED-autocontinue-daemon.md](../decisions/0070-SUPERSEDED-autocontinue-daemon.md) — Autocontinue recovery (superseded in part by `0087` in-session Attempt recovery).
- [vocabulary.md](./vocabulary.md) — Canonical definitions for `Agent`, `Session`, `Attempt`, `Thread`, `Turn`, and `Run`.
- [inference_history.md](./inference_history.md) — Exact inference-level message history semantics across branching, retries, and thread switches (`REQ-063`, `INV-078`).
- [persistence.md](./persistence.md) — SQL `attempts` schema, `BACKFILL_SCHEMA_VERSION = 2`, `PUSH_REF` tip pinning, and G1 rewind persistence.
- [invariants.md](./invariants.md) — Thread/Attempt boundary invariants (`INV-005`, `INV-028`, `INV-029`, `INV-034`, `INV-065`, `INV-070`, `INV-071`–`INV-074`, `INV-078`).
