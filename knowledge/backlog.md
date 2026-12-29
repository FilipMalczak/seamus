# Backlog

Persistent record of work intentionally left outstanding across the project, maintained in accordance with [AGENTS.md](../AGENTS.md).

## Core harness features

### Operational Execution Modes and Thread Transition Triggers (act, analyse, routing)
- **Description**: Following the initial implementation of `chat` and `plan` modes in [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), expand the operational mode set to include:
  1. `act`: Direct task execution; executes user commands and edits promptly without upfront planning cycles.
  2. `analyse`: Read-only workspace investigation; answers questions and analyzes code without modifying persistent files.
  3. `routing`: Uses a classifier model (such as Jev or an LLM wrapped in dedicated tools) to triage user input and dispatch to an appropriate operational mode.
  Switching between operational modes closes non-empty threads and opens a fresh thread (reusing empty initial threads).
- **Rationale**: Aligns agent behavior with specific user intents while using threads as deterministic boundaries between planning, discussion, analysis, and execution.
- **Provenance**: [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md), [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), [threads_modes_personas.md](./threads_modes_personas.md), [REQ-025](./requirements.md#req-025-operational-modes-and-thread-transition-triggers), [INV-028](./invariants.md#inv-028-mode-transition-thread-spawning-boundary).


### Pluggable Agent Personas (Coder, Office Worker, Designer, etc.)
- **Description**: Support an extensible architecture for agent personas, with immediate near-term focus on the `Coder` persona to support self-hosting / dogfooding development (developing Seamus with Seamus), while supporting custom persona registration in the long term. Personas establish baseline `<identity>`, domain instructions, and specialized tool suites/backends (exact rules for persona switching/inheritance across sessions remain TBD).
- **Rationale**: Expands Seamus from a purely code-focused assistant into a versatile multi-domain autonomous harness while prioritizing autonomous coding for Seamus self-development.
- **Current State**: `AgentConfig.persona` (default `"coder"`) and `build_persona_identity` / `build_effective_system_prompt(persona=...)` are implemented; `tests/test_personas.py` covers the default Coder identity, custom instructions, and configurable persona selection (5 passing unit tests). Full pluggable persona registration and runtime switching rules remain future work.
- **Provenance**: [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md), [threads_modes_personas.md](./threads_modes_personas.md), [REQ-024](./requirements.md#req-024-agent-personas-and-baseline-archetypes), `tests/test_personas.py`.


### Minimalistic Dashboard View for Agents and Sessions
- **Description**: Implement an alternative, lightweight "Dashboard" view alongside the rich developer/IDE-like navigation tree and inspector:
  1. Plain agent grid: Displays all configured agents as a clean, uncluttered card grid.
  2. Session grid: Selecting an agent transitions to a grid of its sessions. Each session card displays rows showing a `(...)`-collapsed preview of the last couple task/thread names.
  3. Seamless view transitions: Provides a quick, distraction-free conversational interface for goal-oriented interaction, with prominent links to navigate into the "hydrated" developer/IDE view when in-depth runtime inspection or advanced configuration is required.
- **Rationale**: Accommodates both lightweight conversational workflows focused on getting tasks done and deep engineering/debugging sessions requiring full inspectability.
- **Provenance**: [0003-SUPERSEDED-react-web-ui.md](../decisions/0003-SUPERSEDED-react-web-ui.md), [architecture.md](./architecture.md#system-overview).


## Deferred

### Dedicated OpenAI, Anthropic, and Gemini Inference Providers
- **Description**: Implement dedicated `InferenceProvider` subclasses for direct OpenAI, Anthropic, and Google Gemini APIs (covering `list_models()`, `get_model()`, `estimate_price()`, credential requirements, and provider-specific request/usage normalization) and expose them in `InferenceFormat`, `get_provider()`, and the UI config modal.
- **Why Deferred**: Extracting the `InferenceProvider` abstraction ([0148-provider-abstraction.md](../decisions/0148-provider-abstraction.md)) focused on replacing the generic `(format, base_url)` heuristic with dedicated `OpenRouterProvider`, `OllamaProvider`, and `SteerableProvider` implementations first, before adding direct vendor integrations.
- **Revisit Trigger**: When direct first-party API access to OpenAI, Anthropic, or Gemini (outside OpenRouter) is needed.
- **Provenance**: [0148-provider-abstraction.md](../decisions/0148-provider-abstraction.md), `src/seamus/providers/`, `src/seamus/config/models.py`.

### Audio, Video, File Input and Non-Text Tool-Result Routing
- **Description**: Extend user multimodal input beyond images to audio, video, and custom files, and route non-text tool results according to `ModelModalities.tool_result` when providers expose those capabilities.
- **Why Deferred**: Image-only input is implemented in [0149-image-attachments.md](../decisions/0149-image-attachments.md). The remaining modalities need their own transport, payload normalization, persistence, and provider-compatibility contracts; non-text tool-result capability remains undiscovered for current providers.
- **Revisit Trigger**: When a concrete workflow requires audio/video/file prompts or a provider advertises usable non-text tool-result types.
- **Provenance**: [0148-provider-abstraction.md](../decisions/0148-provider-abstraction.md), [0149-image-attachments.md](../decisions/0149-image-attachments.md), `src/seamus/providers/base.py`.

### Per-Sandbox KVM MicroVMs with Native Docker Daemons and CoW Snapshots
- **Description**: Replace the per-sandbox privileged DinD sidecar and host Docker socket dependency ([0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md)) with lightweight per-sandbox KVM microVMs (e.g., QEMU/KVM or Firecracker/Kata Containers), each running its own isolated kernel and native `dockerd` instance backed by `qcow2` Copy-on-Write overlay disks for instant snapshotting and branching of OCI state.
- **Why Deferred**: OpenSandbox currently targets `[runtime] type = "docker"`, so building or integrating a KVM runtime backend (`virtiofs`, `execd`, `qcow2` lifecycle) is significantly higher effort than DinD sidecars when the immediate goal is making agents OCI-enabled.
- **Revisit Trigger**: When hardening sandbox isolation boundaries against privileged DinD sidecars, or when `/var/lib/docker` cloning overhead requires instant CoW disk snapshots. Note: implementing this item implicitly supersedes and removes the **Gitea Container Registry & Deduplicated OCI State Snapshotting** deferred item below.
- **Provenance**: [0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md), `src/seamus/harness/dind.py`, `src/seamus/harness/sandbox.py`, `opensandbox/sandbox.toml`.

### Gitea Container Registry & Deduplicated OCI State Snapshotting
- **Description**: Replace full `/var/lib/docker` directory snapshotting/cloning on session branch-offs with Gitea's built-in Container Registry (for built/pulled OCI images) and Generic Packages (for named volumes), or a central Gitea-wide OCI object/layer store that deduplicates identical base image layers (e.g., `postgres`, `node`, `python`) across sessions via Git object caching.
- **Why Deferred**: Direct `/var/lib/docker` persistence and `cp -a --reflink=auto` cloning ([0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md)) captures all images, container layers, and volumes with minimal complexity for initial rollout.
- **Revisit Trigger**: If per-session `/var/lib/docker` duplication or branch-cloning time becomes a storage or latency bottleneck before KVM microVMs are adopted. (Implicitly superseded and deleted if **Per-Sandbox KVM MicroVMs with Native Docker Daemons and CoW Snapshots** is implemented first.)
- **Provenance**: [0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md), `src/seamus/harness/dind.py`, `src/seamus/harness/store.py`.

### Harness-Mediated OCI Image Push/Pull Buffer (Twin Registry)
- **Description**: Introduce an intermediate Gitea-backed OCI registry twin between sandbox `docker push`/`docker pull` operations and external upstream registries, mirroring the chained Git shim model ([0139-git-shim-upstream-remotes-and-chained-sync.md](../decisions/0139-git-shim-upstream-remotes-and-chained-sync.md)). Agent `docker push` targets a session/agent-scoped Gitea Container Registry twin without holding direct upstream registry push credentials inside the sandbox; the harness mediates pulling from upstream into the mirror/twin and promoting/pushing approved image tags from the twin to the external target registry (with UI/API promotion controls analogous to **GIT details**).
- **Why Deferred**: Initial OCI support ([0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md)) focuses on local image building and container execution inside the sandbox's DinD daemon; registry push mediation, credential scoping, and promotion workflows require a dedicated registry-proxy/credential design.
- **Revisit Trigger**: When agents are tasked with building and publishing OCI images to external registries (e.g. Docker Hub, GHCR, GAR) and require human/harness-mediated promotion and credential isolation.
- **Provenance**: [0145-per-sandbox-dind-oci-support.md](../decisions/0145-per-sandbox-dind-oci-support.md), [0139-git-shim-upstream-remotes-and-chained-sync.md](../decisions/0139-git-shim-upstream-remotes-and-chained-sync.md), `src/seamus/harness/dind.py`.

### Configurable Git Shim Remote URL Policies (Asymmetric Pull/Push Targets)
- **Description**: Add higher configurability for how the in-sandbox Git RPC shim maps `origin` for read/pull vs. push operations in managed directories (e.g., allowing a repository or agent to pull from upstream while pushing only to the Gitea session fork/mirror instead of chaining all the way to upstream, or configuring distinct fetch/push URLs).
- **Why Deferred**: [0139-git-shim-upstream-remotes-and-chained-sync.md](../decisions/0139-git-shim-upstream-remotes-and-chained-sync.md) standardizes on exposing the actual upstream as `origin` and chaining `git pull` (`Upstream → Mirror → Fork → Sandbox`) and `git push` (`Sandbox → Fork → Mirror → Upstream`) behind a single `git` command. Per-repo or per-direction URL policy overrides add configuration surface that is not yet needed.
- **Revisit Trigger**: When workflows require agents to push autonomously to Gitea only while still pulling from upstream, or require asymmetric pull/push remote policies per mounted repository.
- **Provenance**: [0139-git-shim-upstream-remotes-and-chained-sync.md](../decisions/0139-git-shim-upstream-remotes-and-chained-sync.md), `src/seamus/harness/git_shim.py`.

### Search and Filtering over User Metadata and Comments
- **Description**: Provide a way to find annotated work by its own annotations: query/filter agents, sessions, and threads by `labels` and `properties`, free-text search over `notes`, and jump-to-hit over thread comments from the sidebar and the merged session view. Would need a SQL-side query surface (JSONB/GIN indexes on `metadata_json` in PostgreSQL, with a degraded fallback on SQLite) plus matching UI affordances.
- **Why Deferred**: [0124-user-metadata-and-comments.md](../decisions/0124-user-metadata-and-comments.md) ships metadata and comments as *read and write* annotation only. The tree is small enough that indicators and pills are sufficient for discovery, and designing the query surface before real annotation habits exist risks indexing the wrong thing. The JSON representation and the slug/property validation are already in place, so the storage work stays additive.
- **Revisit Trigger**: When annotations accumulate to the point that scanning the navigation tree or archive browser no longer finds the work being looked for, or when a multi-operator setup needs to slice work by label.
- **Provenance**: [0124-user-metadata-and-comments.md](../decisions/0124-user-metadata-and-comments.md), [REQ-080](./requirements.md#req-080-user-only-entity-metadata-and-inline-thread-comments), [INV-094](./invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible), `src/seamus/domain/entities.py`, `src/seamus/persistence/db/tables.py`.


### Exposing User Metadata and Comments to the Agent
- **Description**: Optionally make entity metadata and/or thread comments visible to the model — e.g. injecting a task-relevant subset of `labels`/`properties` into the system prompt, or letting the agent read and author comments as a first-class tool. Requires an explicit per-session opt-in because it breaks the current guarantee that annotations are user-only.
- **Why Deferred**: [INV-094](./invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible) deliberately keeps annotations out of `thread.events`, checkpoints, prompts, and `format_thread_history` so that inference stays reproducible from the durable event stream and so an operator can label work candidly (including "discard this", "wrong approach", "review later"). Making annotations model-visible is a semantic change to what an annotation *is*, not an additive feature, and it needs its own decision entry covering prompt-injection surface, branch/fork semantics for injected metadata, and how agent-authored comments would interact with the splice-only rendering invariant.
- **Revisit Trigger**: When a concrete workflow needs the agent to act on operator annotations (for example handing a labelled "needs tests" thread to the agent), or when deciding whether the operator's annotation layer should become a general collaboration channel.
- **Provenance**: [0124-user-metadata-and-comments.md](../decisions/0124-user-metadata-and-comments.md), [REQ-080](./requirements.md#req-080-user-only-entity-metadata-and-inline-thread-comments), [INV-094](./invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible).


### Read-Only `/projects/*` Mounts During Early Planning Phases (`plan/discuss`, `plan/make`)
- **Description**: Carefully explore enforcing read-only (`readOnly=True`) mounts on mounted external repositories (`/projects/{mount_name}`) during early planning phases (`plan/discuss` and `plan/make`) while keeping `/workspace` read-write for notes and `/workspace/plan.md`. Must account for build/diagnostic tools that write temporary files, `git` read-only invocations, and avoiding disruptive sandbox container recycles when transitioning into `plan/execute`.
- **Why Deferred**: Removing `MountPolicy` and making `/workspace` and `/projects/*` uniformly read-write ([0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md)) eliminates inverted RO `/workspace` vs. RW `/projects/*` behavior and needless container teardown/recreation at the current stage of maturity. Adding RO enforcement specifically for `/projects/*` requires careful sandbox and toolchain ergonomics testing.
- **Revisit Trigger**: When hardening safety boundaries against accidental codebase edits during planning, or alongside implementing the read-only `analyse` operational mode.
- **Provenance**: [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md), [INV-041](./invariants.md#inv-041-operational-mount-permissions-non-blocking-tabbed-plans-and-recursion-limit), `src/seamus/harness/sandbox.py`.

### Automatically Persist Plan Markdown to `/workspace/plan.md` When Artifacts Are Enabled
- **Description**: Automatically write and keep `/workspace/plan.md` in sync whenever `make_plan`, `update_plan`, or `edit_plan` mutates the session's active Plan artifact (`artifacts_implementation="seamus"`), matching the `/workspace/plan.md` workspace file produced in `plan/make` when `artifacts_implementation="none"`.
- **Why Deferred**: When artifacts are enabled, `/artifacts/plans/<plan_id>/plan.md` already provides the authoritative read-only handoff to `plan/execute`. Automatically mirroring to `/workspace/plan.md` touches `PlanBuilder` / Sync PR diff scoping and is deferred until plan file conventions are unified. Note that plan archival ([0112-planning-tab-and-plan-archival.md](../decisions/0112-planning-tab-and-plan-archival.md)) only moves workspace plan files, so artifact-only plans are never archived.
- **Revisit Trigger**: When unifying plan consumption across artifact-enabled and artifact-disabled sessions or auditing Plan mode artifact lifecycle.
- **Provenance**: [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md), `src/seamus/harness/artifacts.py`, `src/seamus/harness/prompt.py`.

### Continuous Two-Color Merged Line for Oversized Compact Gap Pixel Traces
- **Description**: When a compact stream gap contains more than 25 reasoning/tool-call sections (the current `CompactStreamSeparator` pixel-trace cap with 3 gray omitted middle squares), replace the discrete square sequence with a **continuous line** — actually two lines that visually merge with a tiny gradient at their junction. The two segments are rendered in the category colors (sky for reasoning, amber for tool calls) and their relative proportions match the reasoning-to-tool-call ratio of the hidden content in that gap.
- **Why Deferred**: The 25-square cap with grayed middle squares is a sufficient low-priority aesthetic placeholder; oversized gaps are rare in practice, and the continuous two-color line needs small visual-design decisions (gradient width, blending behavior at the junction, minimum segment length before switching representations) that should be settled with the feature's next visual pass rather than rushed into the separator rework (decision 0095).
- **Revisit Trigger**: When polishing compact stream mode visuals (e.g., alongside the next chat-stream presentation tweak) or when users report oversized gaps rendering poorly.
- **Provenance**: [0126-02-compact-stream-gap-separator-ownership.md](../decisions/0126-02-compact-stream-gap-separator-ownership.md), [0095-SUPERSEDED-compact-stream-per-gap-separators.md](../decisions/0095-SUPERSEDED-compact-stream-per-gap-separators.md), `buildDisplayPixels()` (`ui/src/components/MessageItem.tsx`), `CompactStreamSeparator`, [Compact Stream Mode](./vocabulary.md#compact-stream-mode).

### Agent Slug Sync to Gitea Organization Full Name
- **Description**: When a slug or custom name is assigned to an agent (by user edit or automated daemon), update the Gitea organization's full name (`full_name`) to match that slug, while retaining the immutable `agent-{agent_id.hex}` org username.
- **Why Deferred**: Core persistence functions using the immutable `agent-{agent_id.hex}` identifier. Org display name synchronization is a cosmetic metadata enhancement on the Gitea UI.
- **Revisit Trigger**: When agent slug editing or automated daemon slug assignment is hooked up to external companion link naming and Gitea profile visibility.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), `src/seamus/persistence/workspace.py`.

### Teams and Branch Protection within Agent Organizations
- **Description**: Create dedicated teams (e.g., `owners`, `agents`, `reviewers`) and configure branch/PR protection rules within each agent's Gitea organization (`agent-{agent_id.hex}`). This closely connects with dedicated Gitea user accounts per agent/persona.
- **Why Deferred**: Seamus operates with a single configured Gitea service user. Multi-user RBAC and branch protection require dedicated Gitea credential management.
- **Revisit Trigger**: When multi-agent collaboration, fine-grained access control, or strict branch protection policies on `agent` and `session-*` repos are implemented.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md).

### Project Sync for Mounted External Repositories (Downstream Upstream → Gitea Pull)
- **Description**: Add a project sync workflow for external mounted repositories that: (1) triggers a manual pull mirror sync from upstream to `mirrors/project-{name}-{hash}`, (2) pulls new commits from mirror to the session-specific fork (`agent-{hex}/project-{name}-{hash}-{session_hash}`), and (3) surfaces a downstream **Pull from Upstream** action in the **GIT details** tab alongside the existing Sandbox ↔ Gitea and Gitea → Upstream controls.
- **Why Deferred**: Background automatic pull mirror syncs (`mirror_interval: "10m"`) keep mirrors up to date without manual intervention. On-demand sync requires triggering Gitea mirror sync API (`/repos/{owner}/{repo}/mirror-sync`) followed by Git fetch/merge between mirror and fork.
- **Revisit Trigger**: When an agent or user explicitly requests fetching the latest upstream commits into Gitea / an active session working copy mid-session.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), [0080-git-details-tab.md](../decisions/0080-git-details-tab.md), `src/seamus/persistence/external_repo.py`.

### Two-Row Branch Synchronization Matrix Layout with Per-Repo Commit Links
- **Description**: Split each branch row in the **Repo / Branch Matrix** (`ui/src/components/BranchSyncMatrix.tsx`) into two stacked rows: an upper row whose cell spans match the staggered repository header cells (`Upstream`, `Mirror`, `Fork`, `Sandbox`) and displays each repository's short commit SHA as a direct link to the branch in that repository, and a lower row holding the current synchronization controls (`Push ↖`, ahead/behind status, `↘ Pull`).
- **Why Deferred**: The initial matrix implementation (`0081`) prioritizes functional cross-repo synchronization and staggered repository headers; adding per-repo branch SHAs and URLs requires extending the backend matrix row payload and designing compact two-row table styling.
- **Revisit Trigger**: When enhancing the **Repo / Branch Matrix** with per-repository commit visibility and deep links.
- **Provenance**: [0081-git-details-tab-reorg.md](../decisions/0081-git-details-tab-reorg.md), `ui/src/components/BranchSyncMatrix.tsx`, `src/seamus/persistence/external_repo.py`.

### Agile Divergence Resolution Options in GIT Details Branch Matrix
- **Description**: When an adjacent repository edge in the **Repo / Branch Matrix** (`ui/src/components/BranchSyncMatrix.tsx`) reports diverged history (`ahead > 0` and `behind > 0`), offer selectable resolution strategies rather than only switching Push to `--force`: for example, merging remote changes, rebasing onto the remote tip, force-pushing (`--force` / `--force-with-lease`), or dropping local commits / hard-resetting to match the peer branch.
- **Why Deferred**: Switching diverged matrix push cells to **Force push** (`--force`) handles the most common rebase/amend workflow cleanly without adding action-picker UI complexity, conflict-resolution flows, or destructive reset confirmations.
- **Revisit Trigger**: When operators frequently encounter true two-sided divergence across `Upstream ↔ Mirror ↔ Fork ↔ Sandbox` edges and need non-destructive merge/rebase or explicit local-discard controls directly from the **GIT details** tab.
- **Provenance**: [0081-git-details-tab-reorg.md](../decisions/0081-git-details-tab-reorg.md), `ui/src/components/BranchSyncMatrix.tsx`, `src/seamus/persistence/external_repo.py`, `src/seamus/server/routes/sessions.py`.

### Seamus-Driven Background Auto-Sync for Upstream Mirrors
- **Description**: Add a background polling and sync task in Seamus that periodically fetches external upstream repositories and fast-forward pushes new upstream commits/branches to their writable Gitea mirrors (`mirrors/project-{name}-{hash8}`), along with automatic conversion/migration of any legacy read-only Gitea pull mirrors (`mirror=True`) to standard writable repositories (`mirror=False`). Auto-polling must only fast-forward or create refs and never force-overwrite branches where the Mirror is ahead of or diverged from Upstream.
- **Why Deferred**: Since [0081-git-details-tab-reorg.md](../decisions/0081-git-details-tab-reorg.md) provisions mirrors as standard writable repositories (`mirror=False`), Gitea no longer auto-polls upstream, but operators already have manual `Upstream ↔ Mirror` sync controls in the **Repo / Branch Matrix** (`BranchSyncMatrix.tsx`).
- **Revisit Trigger**: When operators want `mirrors/*` to stay automatically up to date with upstream in the background without triggering manual matrix pulls.
- **Provenance**: [0081-git-details-tab-reorg.md](../decisions/0081-git-details-tab-reorg.md), [vocabulary.md](./vocabulary.md#mirror), `src/seamus/persistence/external_repo.py`.

### Unarchiving Features for Agents and Sessions
- **Description**: Support reversing archived agents and sessions (unarchiving in Gitea by renaming `archived-agent-...` back to `agent-...` or clearing `archived: false` on session repositories and mount forks, and re-hydrating into active store).
- **Why Deferred**: Archival currently focuses on cleanly hiding finished or dead projects and freeing resources without destroying history. Browsing and inspecting archived work now exists ([0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md)), but that surface is deliberately read-only; restoring archived entities into the live store still requires a dedicated mutation workflow.
- **Revisit Trigger**: When users require restoring historical archived projects, or when the read-only archive browser proves insufficient for inspecting archived work.
- **Provenance**: [0069-SUPERSEDED-archive-and-delete-lifecycle.md](../decisions/0069-SUPERSEDED-archive-and-delete-lifecycle.md), `src/seamus/harness/store.py`, `src/seamus/persistence/client.py`.

### Granular Deletion and Archival Permissions
- **Description**: Provide fine-grained control over archive and delete capabilities in system settings (e.g. allowing session deletion while forbidding agent deletion, or adding an explicit toggle for archiving).
- **Why Deferred**: The global `enable_delete` boolean in `SystemSettings` sufficiently prevents accidental hard deletion across all entities for single-operator workflows.
- **Revisit Trigger**: When multi-user roles, operator guardrails, or more granular repository governance policies are needed.
- **Provenance**: [0069-SUPERSEDED-archive-and-delete-lifecycle.md](../decisions/0069-SUPERSEDED-archive-and-delete-lifecycle.md), `src/seamus/config/settings.py`.

### Granular Navigation Tree Cost Visibility Controls
- **Description**: Allow independently showing or hiding navigation tree cost badges per node type (agent, session, and thread) in `SystemSettings`, rather than a single global toggle.
- **Why Deferred**: The global `show_tree_costs` boolean in `SystemSettings` cleanly handles showing or hiding tree spend across all node types without adding per-level settings clutter for single-operator workflows.
- **Revisit Trigger**: When operators want to keep high-level agent or session totals visible in the navigation tree while hiding lower-level thread costs (or vice versa).
- **Provenance**: [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/config/settings.py`, `ui/src/components/SettingsModal.tsx`, `ui/src/components/Sidebar.tsx`.

### Prune Stale Navigation-Tree Expansion Keys
- **Description**: Navigation-tree expansion entries (`seamus.tree.expandedAgents` / `.expandedSessions` / `.expandedStatusGroups`, each with its `.archived` variant, in `localStorage`) are never garbage-collected, so entries for deleted or archived agents and sessions accumulate and the three maps grow without bound. (Composer drafts are now TTL-bounded and swept, so only expansion state and drafts of deleted entities within their 72h lifetime remain.)
- **Why Deferred**: All three maps are small and bounded by the operator's own tree, and pruning requires the browser to learn which entities no longer exist — a purely client-side concern that would add a cross-check against the agents tree. The visible cost today is negligible.
- **Revisit Trigger**: A storage-budget concern, a navigation-tree cleanup pass, or the first report of stale entries confusingly affecting a re-created entity that reuses an id.
- **Provenance**: [0107-composer-drafts-and-tree-expansion-persistence.md](../decisions/0107-composer-drafts-and-tree-expansion-persistence.md), [0120-collapsible-status-groups.md](../decisions/0120-collapsible-status-groups.md), `ui/src/utils/treeExpansion.ts`.


### Time-Window Budget Rules (Spend per Clock Interval)
- **Description**: `when_over_budget: "complain"` counts inferences since the last complaint (`complaint_interval_inferences`), not elapsed time, so an operator cannot express "tell me if a session burns more than \$5 per hour" or cap a rolling hourly window. A future extension would add a clock-window dimension to `BudgetRule` (window duration + sliding/fixed semantics) alongside the existing cumulative allowance.
- **Why Deferred**: Per-clause time windows need their own reset semantics, a wall-clock source that survives restarts, and rehydration from events; the inference-counted cadence covers the "this run is drifting" case that motivated [REQ-079](./requirements.md#req-079-spend-budgets-and-exhaustion-policies) at a fraction of the complexity.
- **Revisit Trigger**: The first time a spend overrun is only visible as "too much money in an hour" rather than "too much money in this run", or when long-lived sessions make cumulative caps meaningless.
- **Provenance**: [0122-budgeting-and-spend-limits.md](../decisions/0122-budgeting-and-spend-limits.md), `src/seamus/harness/budget.py` (`BudgetConfig.complaint_interval_inferences`), `src/seamus/config/models.py`.


### Backend Enforcement of `enable_delete` Setting on DELETE Endpoints
- **Description**: If the system settings flag `enable_delete` is `false`, calling any HTTP `DELETE` endpoint (`DELETE /api/v-alpha/agent/{id}` or `DELETE /api/v-alpha/agent/{id}/session/{id}`) should be rejected with an HTTP 400 Bad Request error rather than executing the deletion. Currently, `enable_delete` gates UI button visibility in the navigation tree, but the backend endpoints remain reachable directly via API.
- **Why Deferred**: In a single-operator environment, the client-side UI gate and confirmation dialogs prevent accidental deletion. Direct unauthorized curl/API requests represent a low probability outside malicious or rogue clients.
- **Revisit Trigger**: When hardening security boundaries for multi-user or exposed environments.
- **Priority**: Medium priority (high impact if triggered accidentally via API, low chance of happening outside of malicious users).
- **Provenance**: [0069-SUPERSEDED-archive-and-delete-lifecycle.md](../decisions/0069-SUPERSEDED-archive-and-delete-lifecycle.md), `src/seamus/server/routes/agents.py`, `src/seamus/server/routes/sessions.py`.

### Agent Work and Time Tracking Across Repositories
- **Description**: Provide work and time tracking where the agent (or harness telemetry) tracks and reports how much active working/execution time was spent in specific repositories. Leverage Gitea's native time-tracking APIs (`/repos/{owner}/{repo}/issues/{index}/times`) and PR/issue integration to associate agent labor and turn iterations with repository deliverables and milestones.
- **Why Deferred**: Core harness execution and repository persistence prioritize accurate deliverable snapshotting and sandboxing. Time metrics and Gitea time tracking integration represent an auxiliary project management and accounting layer.
- **Revisit Trigger**: When multi-agent cost accounting, task-level time audits, or project progress tracking across mounted repositories is required.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), `src/seamus/persistence/client.py`.

### Optional Persistence of Steerable Model Queues
- **Description**: Optionally persist steerable model response queues (for example under `<session_workspace>/data/steerable/<instance_id>.json`, committed alongside session state) so that a scripted session survives a backend restart and its queue becomes visible in the Changes diff view. The queue is currently held in memory in the process-wide steerable registry only, so a restart discards it and the session must be re-armed. The Inspector's queue export/import covers the manual case (download a queue as JSON, upload it into another session), but not automatic, session-scoped persistence.
- **Why Deferred**: The queue is a live steering surface for the current process. Persisting it would require resolving the same multi-worker consistency caveats the in-memory store already carries (see the technical-debt entry on in-memory store state isolation), and Git-backed persistence would commit what is essentially scratch state into the session history.
- **Revisit Trigger**: When scripted sessions need to survive backend restarts, or when the same scripted scenario must be replayed across processes. The end-to-end suite added in [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md) runs in-process and therefore does not require persistence; cross-process replay remains the open case.
- **Provenance**: [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md), [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md), `src/seamus/harness/steerable.py`.

### Automated Plan Cleanup & Task Pruning Tool
- **Description**: Add a specialized planning maintenance tool (e.g. `clean_todo_plan` / `prune_todos`) that automatically garbage-collects completed subtrees, purges abandoned tasks, and compacts the active task tree to conserve context tokens in long multi-turn sessions.
- **Why Deferred**: The core planning toolset (`create_todo_item`, `edit_todo_item`, `delete_todo_item`) fully supports explicit task management and deletion. Automated pruning and garbage-collection policies require additional heuristics to ensure users and agents do not lose necessary audit context mid-session.
- **Revisit Trigger**: When long, complex execution sessions with extensive task breakdowns produce bloated `<plan>` prompt sections that exceed token budgets.
- **Provenance**: [0049-native-lmxml-todo-planning.md](../decisions/0049-native-lmxml-todo-planning.md).

### Session-Level Task Plans vs. Thread-Scoped Plans
- **Description**: Investigate promoting hierarchical task plans from thread-scoped collections (`thread.todos`) to session-level entities (`session.todos` or dedicated plan entity).
- **Why Deferred**: Scoping todos to the thread aligns with `active_skills` and keeps thread contexts clean across operational mode changes. Cross-thread plan sharing requires formal migration and synchronization protocols.
- **Revisit Trigger**: When multi-thread workflows (such as switching from `plan` mode to `act` mode across thread boundaries) frequently require continuing the same structured todo checklist without re-creating it.
- **Provenance**: [0049-native-lmxml-todo-planning.md](../decisions/0049-native-lmxml-todo-planning.md), [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md).

### Daemon Manifest Normalization, Generic Event Filters, and Custom Selection Strategies
- **Description**: Extracting and normalizing daemon manifests, defining arbitrary trigger event types and filter pipelines, and supporting customizable daemon execution selection strategies beyond the initial geometric step-off ($2^k - 1$).
- **Why Deferred**: One-shot daemons are currently scoped specifically to thread and session naming using fixed geometric stepback and user-turn boundaries, keeping the engine minimal and focused.
- **Revisit Trigger**: When additional background daemon capabilities are introduced (e.g. summarization, tag extraction, memory compaction) requiring varied trigger events and custom scheduling algorithms.
- **Provenance**: [0046-daemons-naming.md](../decisions/0046-daemons-naming.md).

### GPU Passthrough Acceleration for Containerized Ollama
- **Description**: Add GPU acceleration support (e.g. NVIDIA Container Toolkit `--gpus all` directives in `docker-compose.yml` or ROCm runtime for AMD) and direct host socket bridging for Ollama inference in Seamus.
- **Why Deferred**: Running Ollama in CPU mode via containerized `ollama/ollama:latest` on the internal Docker network provides out-of-the-box local inference without requiring host GPU drivers, CUDA setups, or NVIDIA Container Toolkit installation.
- **Revisit Trigger**: When executing larger parameter models (e.g. 20B+) or when users require hardware-accelerated local inference for reduced turn latency.
- **Provenance**: [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md), `docker-compose.yml`.

### Multi-Thread Conversational History Inclusion Strategy
- **Description**: Expand thread history overlap beyond the immediate predecessor thread (`currentSession.threads[-1].messages[-n:]`) to a multi-thread sliding window budget across all historical session threads. For example, budgeting up to 20 messages total from prior threads across arbitrary thread boundaries (e.g., 10 from $T_1$, 7 from $T_2$, 3 from $T_3$ when initializing $T_4$).
- **Why Deferred**: Seeding the last $N$ messages from the immediate preceding thread is simple, deterministic, and sufficient for the initial implementation before building multi-thread aggregation and token budgeting algorithms.
- **Revisit Trigger**: When multi-phase sessions span several short threads (e.g. rapid mode toggling or brief review threads) where context from older threads is lost with single-predecessor overlap.
- **Provenance**: [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md), `knowledge/backlog.md`.

### Alternative Button Action Level Notations in Artifact Manifests
- **Description**: Experiment with consolidated or level-based notations for manifest button configurations (e.g. `someLevelName = data | unblocking | closing`) rather than discrete orthogonal boolean flags (`unblocking: bool`, `closing: bool`).
- **Why Deferred**: Independent boolean flags (`unblocking: bool = False`, `closing: bool = False`) are explicit, orthogonal, and simple to validate in early iterations.
- **Revisit Trigger**: When authoring experience reveals repetitive button configuration patterns across custom artifacts.
- **Provenance**: [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [artifacts.md](./artifacts.md).

### Synthetic Tool Call Injection for Blocking Artifact Unblocks
- **Description**: Investigate synthetic tool call injection (e.g. injecting a synthetic `wait_for_click` tool call and tool result pair) into the model's message trajectory instead of injecting a synthetic user message (`<SYNTHETIC MESSAGE INDICATOR>`) when an agent finishes a blocking turn without calling `wait_for_click`.
- **Why Deferred**: Synthetic user messages avoid manipulating tool call history in provider-specific LLM adapters, but synthetic tool call injection might feel more natural to the model's tool-use reasoning loop.
- **Revisit Trigger**: When evaluating model adherence and conversational flow across various LLM providers (Anthropic, OpenAI, Gemini) during blocking artifact unblocks.
- **Provenance**: [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [artifacts.md](./artifacts.md).

### Fine-Grained Arity Controls for Questionnaire Inquiry Tools
- **Description**: Expand selection constraints for `make_questionnaire` (and future inquiry tools) from boolean `multiple_choice: bool` to fine-grained arity bounds: `arity: int | tuple[int, int | Literal["*"]]` (e.g. `1` for single choice, `(1, "*")` for at least one choice, `(0, "*")` for optional multiple selection, `(2, 4)` for a bounded range).
- **Why Deferred**: Boolean `multiple_choice` matches standard `ChoiceSet` primitives cleanly without requiring custom client-side validation logic or complex input validators.
- **Revisit Trigger**: When UI input validators support custom min/max arity bounds or when complex survey forms require mandatory zero-or-more / range constraints.
- **Provenance**: [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [artifacts.md](./artifacts.md).

### Custom Interactive Artifact Authoring
- **Description**: Provide advanced agent workflows and templates for authoring custom multi-surface A2UI interactive artifacts via `make_artifact` with arbitrary button hierarchies and state models under `/artifacts/custom/`. Note: pre-render surface validation (`validate_a2ui_surface`) was established in [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md), root container auto-synthesis with static structure warnings in [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md), and loose normalization with mutation log feedback in [0039-loose-artifact-normalization-and-mutation-log.md](../decisions/0039-loose-artifact-normalization-and-mutation-log.md).
- **Why Deferred**: Prioritized specialized, validated artifact families (questionnaires, forms, plans) to establish disk structure and rendering contracts before opening raw artifact creation.
- **Revisit Trigger**: When introducing custom agent generative UI authoring workflows.
- **Provenance**: [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [0037-validate-a2ui-surface-render-on-make-artifact.md](../decisions/0037-validate-a2ui-surface-render-on-make-artifact.md), [0038-a2ui-root-component-and-incomplete-structure-warning.md](../decisions/0038-a2ui-root-component-and-incomplete-structure-warning.md), [0039-loose-artifact-normalization-and-mutation-log.md](../decisions/0039-loose-artifact-normalization-and-mutation-log.md), [artifacts.md](./artifacts.md).

### Pushing External Repository Semantic Commits Back to Remote Upstream
- **Description**: Provide an explicit mechanism, command, or agent tool for pushing semantic commits created on `/projects/{mount_name}` back to the remote upstream repository (e.g., creating feature branches and opening pull requests on GitHub or GitLab).
- **Why Deferred**: External repositories are currently cloned from session-specific forks (`agent-{hex}/project-{name}-{hash8}-{session8}`) backed by read-only downstream mirrors (`mirrors/project-{name}-{hash8}`). Upstream push integration requires managing push credentials and remote PR lifecycle management.
- **Revisit Trigger**: When agents are tasked with publishing completed features directly to remote upstream hosts.
- **Provenance**: [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md), [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md).

### UI "Pull from Git" (Upstream → Gitea) for Mounted Repositories
- **Description**: Add a **"Pull from Git"** action in the **GIT details** tab for syncing from the external upstream repository into the Gitea mirror/fork using the configured `login_password` / `ssh_key` credential (mirroring the "Push to Git" upstream workflow), while agent `git pull` inside the sandbox pulls from Gitea via the Git RPC shim. Sandbox ↔ Gitea pull (`pull_from_gitea`) is already implemented in **GIT details** ([0080-git-details-tab.md](../decisions/0080-git-details-tab.md)).
- **Why Deferred**: Stage 3 of [0078-credentials-layer.md](../decisions/0078-credentials-layer.md) and [0080-git-details-tab.md](../decisions/0080-git-details-tab.md) prioritized upstream push and Sandbox ↔ Gitea sync first.
- **Revisit Trigger**: When users need on-demand mid-session upstream pulls from the UI.
- **Provenance**: [0078-credentials-layer.md](../decisions/0078-credentials-layer.md), [0080-git-details-tab.md](../decisions/0080-git-details-tab.md), `src/seamus/persistence/external_repo.py`, `ui/src/components/GitDetailsView.tsx`.

### Git Forge Credentials & Automated PR Creation / Review Thread Interaction
- **Description**: Introduce Git forge credentials (e.g. GitHub/GitLab API tokens) to enable automated Pull Request creation from the harness, and provide agent tools/capabilities to read PR review threads and reply to them after making requested code changes.
- **Why Deferred**: Stage 3 of [0078-credentials-layer.md](../decisions/0078-credentials-layer.md) intentionally scopes Git auth to plain Git transport (`login_password` / `ssh_key`) without forge-specific APIs.
- **Revisit Trigger**: When implementing end-to-end automated PR creation and review-feedback loops with external Git forges.
- **Provenance**: [0078-credentials-layer.md](../decisions/0078-credentials-layer.md).

### Automated Upstream Forking via Git Forge Credentials
- **Description**: Building on **Git Forge Credentials & Automated PR Creation / Review Thread Interaction**, when a user mounts an upstream repository they lack direct push access to (e.g. an open-source GitHub repository), automatically fork it to the user's private space using the configured Git forge credentials so Seamus can push branches and open PRs seamlessly.
- **Why Deferred**: Depends on Git forge API credentials and automated PR lifecycle support.
- **Revisit Trigger**: Alongside or immediately after **Git Forge Credentials & Automated PR Creation / Review Thread Interaction**.
- **Provenance**: [0078-credentials-layer.md](../decisions/0078-credentials-layer.md).

### Comprehensive End-to-End Testing of Credentials Layer, Git Shim & Upstream Push
- **Description**: Circle back to execute comprehensive end-to-end and manual/integration testing of the typed credentials layer (`api_token`, `login_password`, `ssh_key`), OpenBao secret rotation, non-terminal session blocking/recovery, the in-sandbox Git RPC shim (including custom sandbox image shadowing warnings and `.git/config` credential absence), and UI **Push to Git** workflows (`--all`, `--tags`, branch selection).
- **Why Deferred**: Unit/API tests and UI component tests/builds pass, but full end-to-end verification is blocked by an unrelated bug elsewhere in the system.
- **Revisit Trigger**: Immediately once the blocking bug elsewhere is resolved.
- **Provenance**: [0078-credentials-layer.md](../decisions/0078-credentials-layer.md), `tests/test_credentials.py`, `tests/test_git_shim_and_push.py`.

### Extended Manual Testing of External Git Mounts (Especially Multiple Concurrent Mounts)
- **Description**: Conduct comprehensive manual end-to-end testing of external repository mounting across edge cases:
  1. Multiple concurrent mounts in a single session (including naming collisions producing `_0`, `_1` suffixes).
  2. Large upstream repositories (multi-gigabyte histories, binary objects, deeply nested directory structures).
  3. Concurrent sessions sharing the same underlying Gitea mirror repository (`mirrors/project-{name}-{hash8}`).
  4. Dynamic unmounting, remounting, and branch reconfiguration mid-session.
  5. Multi-repo checkpointing performance and atomic rollback if one repository fails to snapshot.
- **Why Deferred**: Core dual-index snapshotting, URL derivation, Gitea mirroring, and single-mount execution were verified through automated unit tests (`tests/test_external_repos.py`) and single-repo manual verification. Extended manual scenarios require setting up multiple mock/real remote repositories with varying commit topologies and stress-testing container I/O.
- **Revisit Trigger**: Before running production agents tasked with complex, multi-repository monorepo or microservice refactorings.
- **Provenance**: [0042-SUPERSEDED-mount-external-git-repositories.md](../decisions/0042-SUPERSEDED-mount-external-git-repositories.md), [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), `tests/test_external_repos.py`.

### Granular Gitea Commit Authors
- **Description**: Automated commits use the single author identity `Seamus Agent <agent@seamus.local>`. Per-agent, per-session, or per-user commit authors were postponed (agent organizations were implemented in [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), and organization teams/RBAC are tracked separately above).
- **Why Deferred**: Kept persistence initialization and API interaction simple and single-tenant for early development.
- **Revisit Trigger**: When introducing multi-tenant support or distinct audit identities per agent or human turn.
- **Provenance**: [0008-SUPERSEDED-git-persistence.md](../decisions/0008-SUPERSEDED-git-persistence.md), [vocabulary.md](./vocabulary.md#agent-baseline-repository).

### Alternative Git-Base Iconography for Sidebar Branch Navigation
- **Description**: The navigation sidebar footer uses composite buttons with an entity base icon (`Bot` or `MessageSquare`) badged with a mini `GitBranch` icon (Option A). An alternative layout with a Git base icon badged with an entity icon (Option B) was evaluated and postponed.
- **Why Deferred**: Option A provided clearer visual alignment with the selected entity context, but Option B remains a viable alternative if the badge hierarchy needs adjustment.
- **Revisit Trigger**: Revisit during future sidebar UI/UX design reviews if users report ambiguity with the current branch buttons.
- **Provenance**: [0008-SUPERSEDED-git-persistence.md](../decisions/0008-SUPERSEDED-git-persistence.md).

### Historical Time-Travel in Agent Inspector
- **Description**: The Agent Inspector provides semi-live inspection reflecting the agent state as of the latest inference run. Historical time-travel inspection (inspecting the agent's prompts, tool schemas, and checkpoint state at an arbitrary past point in time or specific historical commit/checkpoint) was postponed.
- **Why Deferred**: Inspecting the latest inference state provides immediate observability for debugging current agent behavior. Historical time-travel is a low-priority nicety rather than an essential power feature for the initial inspector release.
- **Revisit Trigger**: When users require step-by-step historical regression debugging or auditing past tool configurations across lengthy agent trajectories.
- **Provenance**: [0011-SUPERSEDED-agent-inspector.md](../decisions/0011-SUPERSEDED-agent-inspector.md).

### Merge Rules on Gitea Sync PRs
- **Description**: Cross-fork Sync PRs from `session-{session_id}:main` to `agent:main` are automatically created, approved, and merged upon user acceptance without enforced branch protection rules, required review approvals, or automated CI/CD status check validations.
- **Why Deferred**: Kept initial Sync PR synchronization and thread acceptance responsive and single-operator-friendly without blocking on multi-user review workflows or external CI runner infrastructure.
- **Revisit Trigger**: When multi-operator review requirements, automated compliance checks, or CI-based test gating are introduced for agent repository merges.
- **Provenance**: [0012-SUPERSEDED-sync-prs-and-thread-accept.md](../decisions/0012-SUPERSEDED-sync-prs-and-thread-accept.md), [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), [vocabulary.md](./vocabulary.md#sync-pr).

### Model Context Protocol (MCP) Client and Subprocess Server Integration
- **Description**: Add MCP client capabilities to Seamus agents.
  > [!IMPORTANT]
  > MCP support requires not only connecting over remote HTTP/SSE transports to external services, but orchestrating local stdio subprocess servers, managing server process lifecycles and environment variables, and configuring scoped local filesystem access boundaries safely.
- **Why Deferred**: Native tools, OpenSandbox container execution, and bundled skills cover current capabilities cleanly; protocol integration and local stdio process orchestration add substantial runtime surface.
- **Revisit Trigger**: When external tools or data sources required by Seamus agents are exposed primarily as MCP servers, or when users request running local stdio-based MCP servers alongside agent sandboxes.
- **Provenance**: `src/seamus/harness/runner.py`, `knowledge/backlog.md`.

### Modular Disablement of Harness Layers and Components
- **Description**: Provide fine-grained switches to disable specific harness subsystems (e.g. context compaction, specific artifact types) while retaining generic capabilities. Note: artifacts subsystem disablement (`artifacts_implementation = none | seamus`) was implemented in [0055-artifacts-implementation-toggle.md](../decisions/0055-artifacts-implementation-toggle.md) and [REQ-050](./requirements.md#req-050-configurable-artifacts-implementation-toggle--gating-guard).
- **Why Deferred**: Subsystems currently have unified configuration toggles; granular layer-by-layer disablement requires deep modularization.
- **Revisit Trigger**: When custom deployment profiles require stripping down harness capabilities to minimal subsets.
- **Provenance**: `knowledge/backlog.md`.

### Enforce Benchmark Performance Regression Gates in CI/CD
- **Description**: Fail the CI/CD `benchmark` job when key latency percentiles (`avg_ms` or `p90_ms`) regress beyond a configured threshold relative to committed baseline reports in `benchmarks/baseline/`.
- **Why Deferred**: Shared CI runner variance and host load fluctuations must be observed across multiple runs (via `hostname`, `load_avg_before`, and `load_avg_after` metadata) before calibrating reliable regression thresholds that do not cause flaky build failures.
- **Revisit Trigger**: Once sufficient baseline reports are collected in `benchmarks/baseline/` and acceptable regression thresholds per persistence mode (`docker` / `in-memory`) are established.
- **Provenance**: [0075-benchmark-suite.md](../decisions/0075-benchmark-suite.md), `.github/workflows/ci.yml`, `scripts/benchmark_report.py`.

### Per-Attempt Dedicated Gitea Repositories (Approach B)
- **Description**: Give each `Attempt` its own Gitea repository (`attempt-{attempt_id}` forked off `session-{session_id}` or parent attempt) instead of multiplexing attempts on `session-{session_id}:main` with monotonic `rewind:` commits and `refs/seamus/attempts/{id}/tip` ref pinning (Approach A / G1).
- **Why Deferred**: Approach A keeps the single-session Gitea repository, Sync PR number, mounted external repo forks, and OpenSandbox `/workspace` mount topology intact for this first iteration while avoiding multi-fork Gitea cleanup and cross-attempt PR rewiring complexity.
- **Revisit Trigger**: If dogfooding shows that monotonic `rewind:` commits on `main` or shared-repo `Changes` diffs across attempts confuse users or complicate Sync PR review.
- **Provenance**: [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md), `src/seamus/persistence/workspace.py`.

### Non-OpenRouter Cost Estimators (OpenAI, Anthropic, Gemini)
- **Description**: Add rate-card or API-driven cost estimation (`cost_source="estimated"`) for non-OpenRouter inference providers (`openai`-compatible endpoints, direct OpenAI, Anthropic, Gemini) when no provider cost is returned in the response payload.
- **Why Deferred**: OpenRouter returns per-call `cost` directly and publishes a public `/models` pricing catalog, covering the primary provider immediately; generic `openai`-format endpoints span diverse self-hosted/third-party servers without a standard rate source.
- **Revisit Trigger**: When operators run sustained workloads on direct OpenAI or other non-OpenRouter paid endpoints and need estimated USD accounting there.
- **Provenance**: [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/harness/usage.py`.

### `llm_usage` Table Compaction and Retention Pruning
- **Description**: Introduce background rollup/compaction (e.g., summarizing old per-call `llm_usage` rows into closed-thread or closed-session summaries) and/or configurable retention pruning policies.
- **Why Deferred**: Retaining one append-only row per LLM call keeps SQL queries simple and preserves exact historical auditability while per-instance row volume remains modest.
- **Revisit Trigger**: When `llm_usage` table size noticeably slows `/tree` or `/inspect` aggregations or storage footprints require retention caps.
- **Provenance**: [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/persistence/db/tables.py`, `src/seamus/persistence/db/repository.py`.

### Vault, Workspace, and `.env` Inclusion in State Archives
- **Description**: Extend the state dump/restore tooling (`src/seamus/ops/`, [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md)) to optionally include the OpenBao database and `openbao-auth` volume, the `seamus-workspaces` volume, `ollama-data`, OpenSandbox volumes, and `.env`, behind an explicit opt-in flag (e.g. `--include-vault`, `--include-workspaces`) plus an encrypted archive mode.
- **Why Deferred**: Those surfaces are key material, machine-specific configuration, cache, or reconstructible runtime state. Moving them by default would turn every state archive into a credential-leak risk and would bind archives to a specific host layout. A safe inclusion feature needs encryption or a documented key-handling story first.
- **Revisit Trigger**: When a real migration requires carrying agent workspace contents alongside the databases, or when an encrypted-archive design is settled.
- **Provenance**: [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md), `src/seamus/ops/state_archive.py` (`EXCLUDED_SURFACES`), `scripts/dump_state.py`.


### Incremental and Partial State Exports
- **Description**: Support incremental state archives (a base archive plus delta dumps) and scoped exports/imports (a single agent organization with its sessions, attempts, and Gitea repositories) instead of only whole-installation snapshots.
- **Why Deferred**: Whole-installation dumps are simple to verify and reason about, and the current cost (full `pg_dump` plus a full Gitea volume tar) is acceptable for the installation sizes in use. Partial exports require a cross-database dependency model (`sessions` → `attempts` → `threads` → `lg_checkpoint_*`, plus the matching Gitea org and repositories) that is not yet specified.
- **Revisit Trigger**: When archive size or dump duration becomes a practical problem, or when users need to move a single agent between installations.
- **Provenance**: [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md), `src/seamus/ops/dump.py`, `src/seamus/ops/restore.py`.

### R3 `HistoryPrune` & R4-A In-Place Checkpoint Replay
- **Description**: Add mid-flight LangGraph checkpoint message tail replacement (`HistoryPrune`) to strip repetitive failed tool-call/result turns in place and rewind/replay a clean checkpoint state (`R4-A`) inside the current `Attempt` before falling back to a full `RECOVERY` `Attempt` fork (`R4-B CleanPointRetry`).
- **Why Deferred**: Checkpoint surgery on live LangGraph state requires dedicated verification against tool-call balance and inference history preservation guarantees ([INV-078](./invariants.md#inv-078-exact-inference-history-preservation-non-duplicated-overlap-seeding--rewind-non-truncation)); clean-point `RECOVERY` forks (`fork_attempt_async`) deliver deterministic recovery safely in v1.
- **Revisit Trigger**: When frequent clean-point recovery forks justify lower-overhead in-place trajectory pruning for long-horizon agent runs.
- **Provenance**: [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md), `src/seamus/harness/health.py`, `src/seamus/persistence/checkpointer.py`.

### R1 Automated Environment Repair Playbooks (`EnvRepair`)
- **Description**: Add an automated environment-repair tier (`R1 EnvRepair`) to `SessionHealthSupervisor` that diagnoses deterministic infrastructure blockers (such as broken virtualenv symlinks, proxy/DNS hiccups, or sandbox daemon state beyond existing stale `.git/*.lock` cleanup and sandbox recreation) and runs bounded remediation playbooks before escalating to `EvidenceNote` or `PauseConsult`.
- **Why Deferred**: Generic container/toolchain repair playbooks carry side-effect risk and vary widely across project toolchains; v1 focuses on transient backoff (`R0`), loop/stagnation guidance (`R2`/`R6`), and clean-point reseeding (`R4-B + R5`).
- **Revisit Trigger**: When observed `TOOL_ERROR_CLUSTER` / `TRANSIENT_PROVIDER_ERROR` telemetry highlights recurring deterministic environment failures across sessions.
- **Provenance**: [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md), `src/seamus/harness/health.py`, `src/seamus/harness/sandbox.py`.

### Fuzzy Near-Repeat Argument Detection & Per-Seed Cooldown Memory
- **Description**: Extend `SessionHealthSupervisor`'s loop detectors from exact canonicalized JSON argument hashes (`canonicalize_tool_args`) to fuzzy/normalized near-repeat argument similarity matching (e.g., identical tool calls varying only pagination offsets or trailing timestamps), and track per-`resample_k` cooldown history across clean-point retries.
- **Why Deferred**: Canonical exact-argument hashing, sliding-window identical output matching, same-mistake signature clustering, and workspace stagnation detection cover primary loop pathologies with zero false positives in v1.
- **Revisit Trigger**: When production transcripts show models oscillating across trivially varying parameters (such as offset sweeps or minor query tweaks) that evade exact canonical hashing.
- **Provenance**: [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md), `src/seamus/harness/health.py`.

### Generalized Agent Runtime Control, Execution Graph & Policy/Trigger Systems
- **Description**: Evolve agent supervision into a generalized Agent Runtime Control / Agent Flow / Execution Graph framework featuring configurable loop topology and a visual flow editor; generalized policy and trigger systems (event-, state-, sequence-, time-, predictive-, and externally-triggered execution, building on **Daemon Manifest Normalization, Generic Event Filters, and Custom Selection Strategies** above); multiple concurrent policies with intervention arbitration and conflict resolution; intervention lifetimes, generalized flow-control operations, reentrancy protection, activation limits, and cooldowns; and execution graph versioning, provenance, and deterministic replay.
- **Why Deferred**: Deliberately scoped the initial supervision capability to a minimal, reusable `SupervisionMiddleware` with inference-countdown scheduling to validate supervision ergonomics before investing in generalized runtime-control infrastructure.
- **Revisit Trigger**: When multiple concurrent control policies, non-inference triggers, or customizable agent loop topologies become recurring requirements across modes and phases.
- **Provenance**: [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/supervision.py`.

### Generalized Supervision Context Management
- **Description**: Extend supervision beyond appending text directives to support generalized context management operations: context injection, transformation, compaction, pruning, reset, and reconstruction (complementing **R3 `HistoryPrune` & R4-A In-Place Checkpoint Replay** above).
- **Why Deferred**: Directive injection via tagged `HumanMessage`s satisfies the supervision MVP without introducing invasive checkpoint/message-history mutation or risking tool-call balance invariants ([INV-078](./invariants.md#inv-078-exact-inference-history-preservation-non-duplicated-overlap-seeding--rewind-non-truncation), [INV-082](./invariants.md#inv-082-supervision-tool-call-safety-directive-exclusion-thread-scoped-persistence--schedule-discipline)).
- **Revisit Trigger**: When long-horizon supervised runs require supervisors to compact, prune, or reconstruct working context rather than only steer with directives.
- **Provenance**: [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/supervision.py`.

### Multi-Supervisor Orchestration, Supervisory Workflows & Detached Execution
- **Description**: Support more sophisticated scheduling strategies, coordinated multi-supervisor execution, multi-step supervisory workflows and subflows, daemon execution spans, and detached auxiliary execution alongside the main agent loop.
- **Why Deferred**: A single `Supervisor` + `Scheduler` pair per middleware instance keeps execution semantics deterministic, synchronous with the agent loop, and easy to reason about in v1.
- **Revisit Trigger**: When supervision tasks require multi-step tool-using subflows or asynchronous background execution decoupled from main-agent supersteps.
- **Provenance**: [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/supervision.py`.

### Named, Hierarchical & Cross-Thread Supervision Histories
- **Description**: Expand supervision result storage beyond LangGraph Thread scope to support named, hierarchical, or global supervision histories, cross-Thread sharing, and history filtering.
- **Why Deferred**: Thread-scoped shared history in LangGraph state is simple, automatically checkpointed, and matches Seamus's Thread lifecycle boundaries for the initial implementation.
- **Revisit Trigger**: When supervision findings need to carry across Thread rollovers (e.g. `plan/discuss` -> `plan/make`) or be partitioned into independent named channels.
- **Provenance**: [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/supervision.py`.

### Unifying `SessionHealthSupervisor` Into Generalized Runtime Control
- **Description**: Generalize `SessionHealthSupervisor` and integrate it into a broader runtime-control / supervision architecture rather than maintaining separate health and supervision middleware mechanisms.
- **Why Deferred**: `SessionHealthSupervisor` ([0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md)) is already deployed and tightly coupled to session recovery ladders, Attempt forking, and UI health cards; preserving it unchanged avoids unnecessary churn while supervision matures.
- **Revisit Trigger**: When a generalized runtime-control layer can cleanly express both periodic supervision and synchronous health/recovery responders without regressing health observability or recovery semantics.
- **Provenance**: [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md), [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/health.py`, `src/seamus/harness/supervision.py`.

### Reflective Agent Capabilities (Live Introspection & Self-Modification)
- **Description**: Enable more advanced reflective agent capabilities including live introspection of execution state/policies and controlled self-modification of supervision or runtime configuration.
- **Why Deferred**: Deliberately out of scope for the initial external-supervision MVP, which keeps supervision authority cleanly external to the supervised agent.
- **Revisit Trigger**: When autonomous long-horizon workflows require agents to inspect or adapt their own supervision schedules or runtime policies under explicit guardrails.
- **Provenance**: [0102-agent-supervision-middleware.md](../decisions/0102-agent-supervision-middleware.md), `src/seamus/harness/supervision.py`.


### Subagent Prompt Composition, Execution Isolation & Parallel Lane Rendering
- **Description**: Extend subagent integration beyond the current adapter-only attribution: (1) decide whether subagents inherit parent workspace rules and engineering discipline or use specialized task prompts; (2) decide whether subagents operate in the parent session's container workspace or in isolated workspace subtrees/ephemeral containers; and (3) improve SPA rendering of parallel subagent executions and their returns (e.g. lane-interleaved live ordering, dedicated sub-threads, or side-by-side cards).
- **Why Deferred**: [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md) deliberately scoped itself to visibility of the stock `general-purpose` subagent inside the parent workspace; prompt/AGENTS inheritance, sandbox isolation, and thread-level presentation each change execution or persistence semantics and were explicitly excluded.
- **Revisit Trigger**: When subagents must follow Seamus engineering discipline, run untrusted or long-running work, or when interleaved parallel lanes make the single nested card hard to read.
- **Provenance**: [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md), `src/seamus/harness/runner.py`, `deepagents.middleware.subagents`, [abstractions.md](./abstractions.md).
> See https://chatgpt.com/share/6b1a98d3-f240-83eb-b665-5351cee0f92f


### Additional Subagent Types Beyond Stock `general-purpose`
- **Description**: Allow configuring additional DeepAgents subagent specs (named types with their own prompt, tool subset, and model), surfaced in `AgentConfig`, the config modal, and the Agent Inspector roster instead of the single stock `general-purpose` entry.
- **Why Deferred**: The visibility MVP keeps the roster fixed so attribution, nesting, and the `deepagents` / `none` off-switch can be validated against one well-understood subagent before introducing per-type prompt and tool-surface semantics.
- **Revisit Trigger**: When delegation needs specialized roles (e.g. read-only researcher vs. executing implementer) or per-type model selection.
- **Provenance**: [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md), `src/seamus/harness/inspector.py`, `deepagents.middleware.subagents`.


### Commit Message Generation Daemon
- **Description**: Run a daemon that watches each mounted working copy for uncommitted changes and proposes commit messages (for agent turns or for the user), so committing does not require the user to author the message by hand.
- **Why Deferred**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md) ships the manual message field first, so the commit path, author identity, and diff surface are validated before automating how the message is worded. Message generation needs its own model call, trigger policy, and failure handling.
- **Revisit Trigger**: When manual commit messages become the main friction point, or when the agent tool below exists and needs a proposal source.
- **Provenance**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md), `src/seamus/persistence/external_repo.py`. Related: **Agent Tool to Propose a Commit Message** below.

### Agent Tool to Propose a Commit Message
- **Description**: Give the agent a tool that proposes a commit message and ends its turn with a statement such as "I finished working, changes are ready, click commit if you agree", leaving the human in control of whether the commit happens.
- **Why Deferred**: The tool depends on the human-in-the-loop commit surface from [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md) plus a durable way to surface the proposal (and prefill it) in the GIT details panel. It is deliberately separate from the message-generation daemon: this is agent-initiated and turn-scoped, the daemon is ambient.
- **Revisit Trigger**: When the manual commit surface exists and agents are expected to hand off finished work explicitly rather than leaving the user to inspect `git status`.
- **Provenance**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md), `ui/src/components/GitDetailsView.tsx`. Related: **Commit Message Generation Daemon** above.

### File Selection Tree for Committing & Reverting Individual Changes
- **Description**: Replace the all-or-nothing commit control with a tree of changed paths, each with a checkbox, so the user can stage/commit a subset and revert selected changes individually.
- **Why Deferred**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md) deliberately implements the simplest semantic (`git add -A` plus a commit over the whole mounted repository). Partial staging needs a per-path diff surface, index manipulation that will not collide with checkpoint snapshots, and safeguards for destructive revert actions.
- **Revisit Trigger**: When users routinely need to commit one logical change out of a working copy that also contains unrelated or unfinished edits.
- **Provenance**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md), `src/seamus/persistence/external_repo.py`, `ui/src/components/GitDetailsView.tsx`.

### Embedded File Browser & Editor Beside the Terminal
- **Description**: Let the user browse and edit workspace files in a panel next to the terminal, or integrate a file browser/editor into the terminal surface, instead of relying on the agent or external tooling to inspect and change files.
- **Why Deferred**: Orthogonal to the Git commit flow and a large standalone UI surface (tree, editor, save/conflict semantics, large-file and binary handling). [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md) only needed a commit surface, not a general editing surface.
- **Revisit Trigger**: When review work is blocked by having no way to read or amend files that the agent changed without asking the agent to do it.
- **Provenance**: [0044-interactive-web-terminal.md](../decisions/0044-interactive-web-terminal.md), `ui/src/components/`.


### Steerable Showcase Queue for Commit-All
- **Description**: Add a ready-to-import `steerable` provider queue under `examples/steerable/` that edits files inside a mounted external repository (modifying a tracked file, adding an untracked file, and deleting one) and then ends the turn **without** running `git commit`, so the GIT details **Commit all** panel can be exercised manually against a genuinely dirty working copy.
- **Why Deferred**: Deferred out of [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md) at the user's request: it is a separate, self-contained demo-authoring task rather than part of the feature itself. Because `commit_all` runs host-side through `ExternalRepositoryManager` while the queue only drives in-sandbox tools, the queue can dirty a working copy but cannot itself call the commit path, so the scenario is only meaningful once a session has a mounted repository configured.
- **Revisit Trigger**: When preparing a hands-on walkthrough of the new commit surface, or when adding further `examples/steerable/` showcases alongside the `session-health` and `subagents` directories.
- **Provenance**: [0109-commit-all-in-git-details.md](../decisions/0109-commit-all-in-git-details.md), [REQ-071](./requirements.md#req-071-git-details-commit-all), `examples/steerable/`.

### Independent Models and Self-Adapting Cadence for Chat Supervision Daemons
- **Description**: Give the two Chat-mode supervision daemons independent model/provider selection (the prompt-prep daemon benefits from a stronger model than the directive supervisor, which mostly stays silent) and let the directive supervisor adjust its own cadence instead of inheriting the prep daemon's `supervision_adjustment_pct` recommendation.
- **Why Deferred**: A single `ChatSupervisionConfig.model`/`provider` and prep-driven cadence are sufficient to validate the two-daemon design; splitting the surface doubles the config, inspector, and usage-attribution work before the cadence tuning is understood.
- **Revisit Trigger**: When Chat supervision becomes a default-on user-facing feature or when cost/perf data shows the prep daemon dominating daemon spend.
- **Provenance**: [0110-chat-mode-supervision.md](../decisions/0110-chat-mode-supervision.md), `src/seamus/harness/chat_supervision.py`, `src/seamus/config/models.py`.

### Backend `include_daemons` Fetch Pruning for `/messages`
- **Description**: Add an `include_daemons` query parameter to the paginated `/messages` endpoints so a client with `showDaemons` off can omit daemon answer bubbles from the payload instead of receiving and discarding them, mirroring how `include_reasoning` / `include_tool_calls` prune hidden categories and how the omitted-bubble upfetch path restores them.
- **Why Deferred**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md) ships `showDaemons` as a strictly presentation-only toggle, which keeps bubble counts, `hiddenBefore` maps, and sequence indexes invariant and requires no backend change. Fetch pruning would make the toggle participate in pagination accounting and needs its own `hiddenBefore`/upfetch story, so it is deliberately left out of the first cut.
- **Revisit Trigger**: When daemon answers dominate a long session's payload or an operator asks to stop transferring them, or when a general "hidden category pruning" refactor covers daemons alongside reasoning/tool calls.
- **Provenance**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), [REQ-073](./requirements.md#req-073-daemon-answer-visibility-in-chat), `ui/src/components/ChatArea.tsx`, `src/seamus/server/routes/sessions.py`.


### Branching From a Moved Session Parent Loses the Fork Optimization
- **Description**: When a session is branched from a parent whose repository has since moved to another agent's Gitea organization, the child cannot be forked from the parent's session repository. It is forked from the target agent's baseline `agent` repository instead, so the parent's history is not directly inherited at the Git level.
- **Why Deferred**: Correct cross-organization forking would need either a temporary fork in the source org followed by a transfer (two extra Gitea round trips and a race window) or a Git-level clone-and-push from the parent's repository into the target org. `SessionBranchProvenance.parent_agent_id` already records where the parent lives, so the conversation-level provenance and the UI navigation link are correct today; only the Git ancestry shortcut is lost.
- **Revisit Trigger**: When branching off moved sessions becomes common, or when a branch needs the parent's full `data/` baseline rather than the agent baseline.
- **Provenance**: [0115-session-movability-and-manual-ordering.md](../decisions/0115-session-movability-and-manual-ordering.md), `src/seamus/persistence/workspace.py` (`create_session_workspace`, `_find_session_repo_org`).


### Reopened Sync PR Diffs Against the Moved Session's Source Baseline
- **Description**: A moved session keeps the Git history it had under its original agent, so the Sync PR opened in the target organization diffs `session-{id}:main` against the target agent's `main`. Because the two baselines diverged, the reopened PR can report a large diff until the next thread accept reconciles the trees.
- **Why Deferred**: The alternative is rewriting the session's history on move (resetting `main` to the target baseline), which would destroy the session's own record of its deliverables and is strictly worse. Reconciling at accept time is already how the Sync PR lifecycle converges.
- **Revisit Trigger**: When operators report confusing diffs immediately after a move, or when a move-time baseline reconciliation can be done without discarding session history.
- **Provenance**: [0115-session-movability-and-manual-ordering.md](../decisions/0115-session-movability-and-manual-ordering.md), [0112-planning-tab-and-plan-archival.md](../decisions/0112-planning-tab-and-plan-archival.md), `src/seamus/persistence/workspace.py` (`open_sync_pr`, `move_session_between_agents`).


### Auto-Sync Between External Forge PR and Gitea Session Fork PR
- **Description**: Automatically synchronize state, title, description, and branch/head updates between the external forge Pull Request (e.g. GitHub) and the paired Pull Request in the session's Gitea fork (`agent-<hex>/project-<name>-<hash8>-<session_hash>`).
- **Why Deferred**: [0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md) establishes creation-time pairing (0/1 open PR per mounted repo per session, created on both the external forge and the Gitea session fork). Keeping both PRs continuously synchronized requires webhook/polling infrastructure and conflict-resolution rules for edits made outside Seamus.
- **Revisit Trigger**: When operators routinely edit PR metadata or merge/close PRs externally and want Gitea fork PRs (and Seamus's local PR state) to stay automatically in sync.
- **Provenance**: [0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md), `src/seamus/forges/`, `src/seamus/persistence/external_repo.py`.


### Reading and Writing External Forge PR Comments and Review Threads
- **Description**: Support fetching, displaying, and posting PR comments and inline code review threads between Seamus and external forges (starting with GitHub), including surfacing reviewer feedback in the session UI or to the agent.
- **Why Deferred**: Initial forge integration ([0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md)) scopes to PR creation, branch selection, and AI-assisted title/description generation. Review-thread ingestion and reply workflows require dedicated UI surfaces, forge API pagination/mutation methods, and clear rules for whether/when comments become agent-visible.
- **Revisit Trigger**: When operators want to review and respond to external PR feedback or feed PR review comments directly into an agent session from Seamus.
- **Provenance**: [0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md), `src/seamus/forges/`.


### Standalone Session Archive Replay Tool
- **Description**: Build a standalone replay tool that loads an exported `.seamus.tar.gz` session archive without requiring a full Seamus backend/database/sandbox stack and animates a Seamus-like UI to mimic the conversation, tool calls, daemon answers, and thread transitions happening over time (e.g., for attaching interactive session replays to PRs for documentation and review).
- **Why Deferred**: [0143-session-export-import.md](../decisions/0143-session-export-import.md) establishes the portable `.seamus.tar.gz` archive format, export/import endpoints, and Markdown transcript derivation first. The standalone animated player is a separate presentation layer out of scope for the initial export/import milestone.
- **Revisit Trigger**: Next priority in the session export/import subdomain once archive export and import are landed.
- **Provenance**: [0143-session-export-import.md](../decisions/0143-session-export-import.md), `src/seamus/export/archive.py`.


## Technical debt

### Whole Plan Document Rides on Every Inspect Response
- **Current Problem**: The Inspector's `plan_document` is reported untrimmed ([INV-088](./invariants.md#inv-088-plan-documents-are-read-from-workspace-and-archived-out-of-it)), so `GET .../inspect` now serializes the entire plan on every fetch and every refresh — up to the 2 MB ceiling — even when the operator is looking at an unrelated inspector tab and never opens the Planning section. The document is read from disk on each report build with no dedicated route, caching, or conditional-request support.
- **Improvement**: Split the plan document out of the inspect report into its own endpoint, or serve it conditionally (`ETag`/`If-None-Match`, or a size/mtime fingerprint) so an unchanged plan is not re-serialized on refresh; the Planning tab then fetches the body only when its section is expanded.
- **Provenance**: [INV-088](./invariants.md#inv-088-plan-documents-are-read-from-workspace-and-archived-out-of-it), `src/seamus/harness/inspector.py` (`_read_plan_document`), `ui/src/components/AgentInspector.tsx`.

### `read_active_plan_text` Ignores `/workspace/plan.txt`
- **Current Problem**: The `<plan>` prompt section built by `read_active_plan_text` (`src/seamus/harness/execution_context.py`) falls back only to `/workspace/plan.md`, while the Inspector Planning tab and the discovered-context plan fallback ([0121](../decisions/0121-plan-file-context-discovery.md)) both accept `plan.md` then `plan.txt`. In an artifact-less session whose plan was written as `plan.txt`, the model now sees the document in `<discovered_context>` but the plan/supervision section reports no active plan.
- **Improvement**: Give `read_active_plan_text` the same workspace precedence as `PLAN_CONTEXT_FILENAMES` (`plan.md`, then `plan.txt`) and return the matching `/workspace/<file>` label, keeping plan-artifact precedence unchanged.
- **Provenance**: [0121-plan-file-context-discovery.md](../decisions/0121-plan-file-context-discovery.md), [0112-planning-tab-and-plan-archival.md](../decisions/0112-planning-tab-and-plan-archival.md), `src/seamus/harness/execution_context.py`.

### Archived Workspace Clone Cache Is Never Pruned
- **Current Problem**: `ArchiveWorkspaceCache` materializes read-only clones of archived repositories under `<workspace_root>/_archive/<agent.hex>/<session.id>` and `<workspace_root>/_archive/<agent.hex>/_agent` and keeps them forever. Neither `ensure` nor the only refresh route (`POST /api/v-alpha/archive/.../refresh`) prunes anything, so every archived session an operator ever opens leaves clones on disk — including after the entity is hard-deleted from SQL and Gitea, at which point no archive view can reference them again.
- **Improvement**: Add a conservative sweep that removes cache entries whose owning archived session no longer exists (or has been hard-deleted), driven from the archive catalog rather than from a timer, plus an explicit operator-facing purge. Keep the depth-3 layout unchanged so the clones remain unreachable by `sync_unpushed_local_commits`.
- **Provenance**: [0114-archived-agents-and-sessions-browser.md](../decisions/0114-archived-agents-and-sessions-browser.md), [INV-090](./invariants.md#inv-090-archived-state-isolation-read-only-surface-and-fabrication-free-thread-resolution), `src/seamus/harness/archive.py`, [persistence.md](./persistence.md).

### Timing-Sensitive Status Assertion in `test_wait_for_click_nonexistent_fresh_and_button_filter`
- **Current Problem**: `tests/test_artifacts.py::test_wait_for_click_nonexistent_fresh_and_button_filter` asserts a thread status of `WAITING_USER` but intermittently observes `EXECUTING_TOOL` instead, depending on scheduling. Observed at roughly 2/10 passing runs on feature branch `0112` versus 10/10 on `master` at the same commit base; the failing invocation took ~9.7s against ~1.7s when passing, pointing to a race rather than a deterministic difference. The test exercises artifact click-dispatch and touches no plan-archival or inspector code, so the cause is unconfirmed and possibly machine-load dependent. It was left unresolved deliberately rather than chased further.
- **Improvement**: Determine whether the status is genuinely racy (e.g. status set before/after an awaited dispatch) and make the assertion deterministic — assert on the settled status after awaiting the dispatch, or wait for the expected status with a bounded poll — so the test cannot fail from timing.
- **Provenance**: `tests/test_artifacts.py`, `src/seamus/harness/runner.py` (`handle_wait_for_click`).

### Simplify Synthetic 3-Level Telemetry Span Hierarchy
- **Current Problem**: `SessionAgentRunner._run_loop()` wraps inference inside a synthetic 3-level Logfire span hierarchy (`agent -> session -> thread`, [INV-014](./invariants.md#inv-014-opentelemetry-logfire-instrument-context-and-domain-scrubbing)), even after `Attempt` was introduced and telemetry attributes (`attempt_id`, `attempt_index`, `attempt_trigger`) were added alongside `session_id` and `thread_id`. Maintaining nested artificial hierarchy spans duplicates request context instead of tying agent execution cleanly to incoming HTTP requests.
- **Improvement**: Remove the synthetic 3-layered `agent -> session -> thread` span wrapper and attach agent execution spans directly inside the originating HTTP request span (carrying `agent_id`, `session_id`, `attempt_id`, `thread_id` span attributes).
- **Provenance**: [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md), [INV-014](./invariants.md#inv-014-opentelemetry-logfire-instrument-context-and-domain-scrubbing), `src/seamus/harness/runner.py`, `src/seamus/telemetry.py`.

### Ambiguity in Git Credentials Selection for Gitea Mirrors vs. Per-Agent Config
- **Current Problem**: Gitea pull mirrors in the system-wide `mirrors` organization will require Git credentials to mirror private upstream repositories once Git authentication is re-introduced (see **Git Credentials and In-Sandbox Git RPC Shim** under **Deferred**). Because mirrors are system-wide downstream copies shared across multiple agents, selecting credentials per agent/session would be ambiguous if multiple agents configure the same upstream repository with different or rotating credentials.
- **Improvement**: When re-introducing Git credentials on top of the system-level `CredentialStore` ([0078-credentials-layer.md](../decisions/0078-credentials-layer.md)), track host/repository-to-credential bindings at the harness/system level for mirror provisioning rather than relying on ambiguous per-agent overrides.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), [0078-credentials-layer.md](../decisions/0078-credentials-layer.md), `src/seamus/persistence/external_repo.py`, `src/seamus/credentials/store.py`.

### Thorough Security Review and Hardening of MVP OpenBao Secrets Integration
- **Current Problem**: The initial OpenBao integration is an MVP design: `openbao-init` and the self-unsealing `openbao/entrypoint.sh` guardian initialize a single-share unseal key and root token stored in the shared `openbao-auth` volume (`/var/run/seamus-openbao`), the backend authenticates using this root token, and `/api/v-alpha/vault/token` exposes the login token to the UI for convenience.
- **Improvement**: Conduct a comprehensive security review and hardening pass on the OpenBao integration: replace root token usage in the backend with scoped AppRole/token policies, evaluate auto-unseal mechanisms or KMS integration instead of plaintext unseal key storage on a Docker volume, restrict token exposure endpoints, enable TLS, and audit secret interpolation boundaries so resolved secrets cannot be exfiltrated via prompt injection or error logs.
- **Provenance**: [0041-SUPERSEDED-openbao-secrets-vault-integration.md](../decisions/0041-SUPERSEDED-openbao-secrets-vault-integration.md), [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md), `openbao/init.sh`, `openbao/entrypoint.sh`, `src/seamus/vault/`, `src/seamus/server/routes/vault.py`.

### Session Branching Interaction with Session-Local Non-Blocking Artifacts and Multi-Repo Git Mounts
- **Current Problem**: Session branching (`branch_session`) copies thread checkpoint history and Git commits from a specific parent assistant turn (and `fork_attempt` creates a new `Attempt` epoch within the same session via monotonic workspace rewind). However, non-blocking artifacts (such as `plan`) and session-level directories (such as notes and specs in `/workspace`) are session-scoped and encompass multi-turn, multi-phase exchanges. In addition, when future multi-repository mounts are introduced, multiple Git repositories must remain synchronized across branches, attempt forks, phases, and thread checkpoints. We need to rethink and review how session branching, attempt forking, session-local non-blocking artifacts, and multi-repo Git mounts interact safely without orphaned artifacts, desynchronized working trees, or broken plan lineage.
- **Improvement**: Formally model artifact provenance and multi-repo checkpoint synchronization in `branch_session` and `fork_attempt`, ensuring child branched sessions and forked attempts cleanly copy or scope active plan artifacts and multi-mount Git states without conflicting with parent epochs.
- **Provenance**: [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md), `src/seamus/harness/runner.py`, `src/seamus/harness/store.py`, `src/seamus/persistence/workspace.py`.

### In-Memory Store State Isolation Across Multiple Server Workers
- **Current Problem**: `HarnessStore` maintains an in-memory dictionary of agents and sessions hydrated at startup (from SQL or Gitea). Running multiple server worker processes or replicas leads to desynchronized in-memory state, as mutations in one worker process are not reflected in the memory of another.
- **Improvement**: Introduce cross-worker synchronization or transition `HarnessStore` to a read-through/write-through cache against the operational SQL store for multi-worker deployments.
- **Provenance**: [0002-SUPERSEDED-harness-server-mvp.md](../decisions/0002-SUPERSEDED-harness-server-mvp.md), [0074-SUPERSEDED-persistence-performance-and-wal.md](../decisions/0074-SUPERSEDED-persistence-performance-and-wal.md), [architecture.md](./architecture.md#system-overview).

### Cross-Platform macOS and Windows Runner Support in CI
- **Current Problem**: The CI test suite and host environment assumptions currently only support Linux (`ubuntu-latest`). Running the test suite on macOS and Windows fails due to OS-specific path assumptions, process signal/subprocess differences, and absence of standard container runtimes on hosted runners.
- **Improvement**: Audit and resolve cross-platform compatibility issues (e.g., path normalization across Windows/macOS, process lifecycle handling, and conditional test skipping or container mocking) and re-enable macOS and Windows runners in `.github/workflows/ci.yml`.
- **Provenance**: [0023-github-actions-ci-pipeline.md](../decisions/0023-github-actions-ci-pipeline.md), [conventions.md](./conventions.md#continuous-integration-conventions).

### Plan State Recovery Across `todo_implementation` Setting Toggles
- **Current Problem**: Toggling `todo_implementation` between `seamus` (default), `deepagents`, and `none` hides/switches active task state while leaving prior `thread.todos` / `todos.json` / `PlanningState` intact on disk. Recovery when toggling back happens incidentally rather than via a deliberate lifecycle transition policy.
- **Improvement**: Think through and deliberately define the desired behavior when toggling between planning implementations (`seamus` / `deepagents` / `none`): decide whether prior plan state should be retained, migrated, cleared, or archived across implementation switches.
- **Provenance**: [0025-SUPERSEDED-todo-list-middleware.md](../decisions/0025-SUPERSEDED-todo-list-middleware.md), [0049-native-lmxml-todo-planning.md](../decisions/0049-native-lmxml-todo-planning.md), [invariants.md](./invariants.md#inv-033-configurable-todo-and-skills-middleware-and-system-prompt-composition).

### Testing and Verification of Session Termination and Branching Lifecycle
- > Lost in agentic translation: I originally meant manual testing, but it makes more sense to automate these tests
- **Current Problem**: Session killing (stopping ongoing model execution) and thread branching from historical checkpoints were introduced in [0022-SUPERSEDED-branching-out-and-session-lifecycle.md](../decisions/0022-SUPERSEDED-branching-out-and-session-lifecycle.md). The lifecycle mechanics were only lightly tested; edge cases around subprocess signals, container process cleanup, checkpoint consistency during mid-stream stops, and Gitea branch consistency during rapid branching remain undertested and may harbor latent bugs.
- **Improvement**: Write comprehensive unit and integration tests exercising mid-turn cancellation, sandbox cleanup, thread termination status propagation, and branching edge cases.
- **Current State**: Largely addressed by [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md). `tests/e2e/test_session_lifecycle.py` now covers sandbox teardown on kill, rejection of further input on a terminal session, mode-switch rejection on a terminal session, branch-before/branch-after slicing, multi-level lineage chains, mode/phase preservation across branches, and thread acceptance spawning a successor. *Mid-turn* cancellation is covered at unit level by `tests/test_session_branching_and_lifecycle.py::test_kill_session_mid_tool_cleans_up_and_errors` and `::test_kill_session_while_thinking_cleans_up_and_errors`, which assert the interrupted `TOOL_CALL_RESULT` (`is_error=True`) and the `RUN_ERROR` event described in [INV-029](./invariants.md#inv-029-session-terminal-immutability--resource-teardown). What remains uncovered is mid-turn cancellation *through the HTTP surface* (the e2e suite kills a session between turns, not during an in-flight tool call) and Gitea branch consistency during rapid branching.
- **Provenance**: [0022-SUPERSEDED-branching-out-and-session-lifecycle.md](../decisions/0022-SUPERSEDED-branching-out-and-session-lifecycle.md), [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md), `tests/e2e/test_session_lifecycle.py`.

### Rigorous and Detailed Automated Testing Matrix for Granular Bidirectional Session Branching
- **Current Problem**: While initial unit tests cover basic granular branching slice points (`before` / `after` across user messages, system events, bot messages, thinking, and tool groups) in `tests/test_session_branching_and_lifecycle.py`, branching mechanics remain fragile and undertested under real-world usage. Edge cases around multi-level cascading branches ($S_1 \to S_2 \to S_3$), rapid branching during active LLM/tool execution, complex multi-part message histories, Git commit alignment across dirty/uncommitted workspaces, mode/phase continuity across deep branch trees, and UI indicator rendering across varied sequence topologies are not yet exhaustively covered by automated integration tests.
- **Improvement**: Build a comprehensive, heavy automated test matrix exercising granular bidirectional session branching:
  1. Multi-level nested branching chains with mixed `before` and `after` operations verifying event slices, lineage preservation, and provenance tracking.
  2. Branching during active stream generation and mid-turn execution, verifying cancellation, thread status resolution (`AWAITING_USER` vs `AWAITING_LLM`), and sandbox consistency.
  3. Git workspace and Gitea PR synchronization across branched sessions with dirty working directories, external repository mounts, and custom commit topologies.
  4. End-to-end UI component testing for `MessageItem`, `ChatArea`, and `BubbleBranchActions` covering braced tool groups, odd/even call distributions, indicator line placements, and sequence index recalculations.
- **Current State**: Items 1 and 4 are addressed by [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md): `tests/e2e/test_session_lifecycle.py` covers multi-level lineage chains and mode/phase continuity across branches, and `ui/tests/messageItem.test.mjs` covers `BubbleBranchActions`, `BranchProvenanceSeparator`, `ToolGroupProvenanceIndicator`, and `SyntheticMessageBlock` rendering. Item 3 is substantially covered by [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md) (`tests/restart/driver.py` and `tests/e2e/test_restartability_e2e.py` verify branching across server restarts with Gitea forks and mounted external `master` repositories). Item 2 (branching concurrently during active stream generation) remains open.
- **Provenance**: [0054-SUPERSEDED-granular-bidirectional-session-branching.md](../decisions/0054-SUPERSEDED-granular-bidirectional-session-branching.md), [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md), [0073-SUPERSEDED-restartability-and-container-resilience.md](../decisions/0073-SUPERSEDED-restartability-and-container-resilience.md), `src/seamus/harness/store.py`, `ui/src/components/MessageItem.tsx`, `ui/src/components/ChatArea.tsx`.

### Review and Rethink Error Reporting Architecture and Semantics
- **Current Problem**: Error reporting across the harness stack is unclear and fragmented. Errors originating from tool execution (e.g. argument validation or malformed artifact specs), sandbox execution, runner loops, and SSE event streaming (`RUN_ERROR` vs `TOOL_CALL_RESULT` with `is_error=True`) lack a clear taxonomy, consistent propagation rules, and transparent visibility in both agent reasoning context and frontend user feedback.
- **Improvement**: Review and redesign error reporting systematically: define distinct error categories (recoverable tool feedback intended for model correction vs fatal harness/system faults), establish consistent propagation through SSE events and thread status, and provide clear, actionable error indicators in the web UI.
- **Current State**: `tests/e2e/test_error_diagnostics.py` covers `RUN_ERROR` recording, `error_type` and `traceback` persistence and SSE streaming, and `ERROR` status transitions end-to-end. `SessionAgentRunner._run_loop` now persists `attempts.failure_reason` even when `LangGraphAgent.run()` yields `RUN_ERROR` without raising, `GET .../status` exposes `last_error`, `aggregate_events_to_chat_messages` / `useThreadStream` render `RUN_ERROR` inline in the chat stream, and `ATTEMPT_TRANSITION` markers display inline failure-to-retry narratives. The broader taxonomy review across recoverable tool feedback vs fatal faults remains open.
- **Provenance**: `src/seamus/harness/runner.py`, [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md), [architecture.md](./architecture.md), `tests/e2e/test_error_diagnostics.py`.

### Artifact Lifecycle and Retention During Thread Acceptance
- **Current Problem**: Accepting a thread (`accept_thread`) explicitly closes `session.active_plan_id`, but other artifacts (questionnaires, forms, custom artifacts) and their interaction states lack a defined lifecycle: it is unclear whether unclosed artifacts should be forcibly closed, preserved, archived, or carried over into the new thread's workspace view.
- **Improvement**: Review and define formal closing, retention, and archiving rules for all artifact families upon Sync PR acceptance and thread transition.
- **Provenance**: `src/seamus/harness/store.py`, [artifacts.md](./artifacts.md), `src/seamus/domain/artifacts.py`.

### Logfire Telemetry Span Hierarchy and HTTP Polling Noise Reduction
- **Current Problem**: Logfire telemetry traces do not properly reflect the nested hierarchy of agents, sessions, and threads as intended. Additionally, frequent HTTP GET polling requests (e.g. fetching agents trees, status, and health checks) pollute the trace view, and inspecting traces requires navigating to external SaaS dashboards rather than having an integrated local trace inspection experience.
- **Improvement**: Refine OpenTelemetry/Logfire context propagation to ensure child runner and tool spans cleanly nest under thread and session spans; exclude high-frequency polling GET endpoints in `instrument_fastapi(app, excluded_urls=...)`; and evaluate embedding a lightweight local trace/span viewer (e.g. Jaeger or OpenTelemetry UI) into the local `docker-compose` stack.
- **Provenance**: `src/seamus/telemetry.py`, `src/seamus/server/app.py`, `docker-compose.yml`.

### Persistence of Installed Sandbox Tooling and Environment State
- **Current Problem**: System packages, libraries, and tools installed by the agent during sandbox execution (e.g. via `apt`, `pip`, or `npm`, or via runtime `sdk install` / `pyenv install` / `nvm install`) are ephemeral and discarded across container restarts. Only the versions declared in `AgentConfig.toolchains` are reproduced, because reconciliation reinstalls exactly the manifest set; anything an agent adds beyond it is lost. The operational workspace files are persisted via Git, but the rest of the execution environment state resets, breaking multi-turn agent workflows that depend on ad-hoc installed dependencies.
- **Improvement**: Ensure arbitrary sandbox environment state and agent-installed tooling persist across session turns and container restarts, rather than resetting to a clean base image. A shared package volume or a per-session environment snapshot captured at checkpoint time would both work; the deferred design question is which layer owns that state, given that only `/workspace` is Git-tracked.
- **Provenance**: [0091-sandbox-toolchain-images.md](../decisions/0091-sandbox-toolchain-images.md), `src/seamus/harness/sandbox.py`, `src/seamus/harness/prompt.py`, `opensandbox/`.

### Duplicated Sandbox `PATH` Constant Between Image and Harness
- **Current Problem**: `SANDBOX_PATH` in `src/seamus/harness/sandbox.py` and the image's `ENV PATH` in `opensandbox/Dockerfile.sandbox` must be identical strings with manager directories in the same order. They are maintained by hand, so an edit to one without the other makes the image's interactive/build-time environment disagree with what the harness actually supplies at container creation.
- **Improvement**: Generate one of the two from a single source at build or import time — for example render `ENV PATH` into the Dockerfile from a small template checked by `test_dockerfile_path_matches_harness_constant`, or pass the manager directory list through the toolchain manifest.
- **Provenance**: [0091-sandbox-toolchain-images.md](../decisions/0091-sandbox-toolchain-images.md), `src/seamus/harness/sandbox.py`, `opensandbox/Dockerfile.sandbox`.

### `_gdbm` Missing From the Prebuilt Sandbox CPython
- **Current Problem**: The image registers a uv-provided prebuilt CPython under pyenv instead of compiling with `python-build` (≈5 s vs ≈10.6 min per cold image build). That build ships without the `_gdbm` module, so `dbm.gnu`/`shelve` with the `gnu` backend fails, while `ssl`, `sqlite3`, `lzma`, `bz2`, `ctypes`, and `readline` all work.
- **Improvement**: Either obtain a prebuilt artifact that includes `_gdbm`, or install the module against the prebuilt interpreter (requires the matching `libgdbm` development package and headers). Until then, source builds remain available in-session because the pyenv build dependencies are baked into the image.
- **Provenance**: [0091-sandbox-toolchain-images.md](../decisions/0091-sandbox-toolchain-images.md), `opensandbox/seamus-toolchains.sh`, `opensandbox/Dockerfile.sandbox`.

### Config Model Modularization & Grouping (Backend)
- **Current Problem**: `AgentConfig` in `src/seamus/config/models.py` has grown into a flat list of diverse concerns (inference, planning, skills, search, git mounts, daemons, sandbox image, rules, thread overlap) with fragile manual copying in `copy_with_overrides`. (Note: The UI side in `ui/src/components/ConfigModal.tsx` and `ui/src/components/config/` was modularized into collapsible cards with an overview strip and read-only Inspector links in [0076-ui-config-modularization.md](../decisions/0076-ui-config-modularization.md).)
- **Improvement**: Refactor `AgentConfig` into cohesive sub-models (e.g. `HarnessConfig`, `EnvironmentConfig`, `PlanningConfig`) and streamline override merging.
- **Provenance**: [0076-ui-config-modularization.md](../decisions/0076-ui-config-modularization.md), `src/seamus/config/models.py`, `ui/src/components/ConfigModal.tsx`.

### Backward Compatibility and Migration for Historical Pre-0071 Session Event Streams
- **Current Problem**: Historical sessions generated prior to bubble aggregation standardization and paginated message slicing ([0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md)) may have stored disparate raw event shapes or un-indexed bubble chunks in Gitea checkpoint history, causing irregular initial rendering or pagination cursor mismatch when re-opened in the modernized UI.
- **Improvement**: Add a resilient backward-compatibility fallback / migrator in `aggregate_events_to_chat_messages` that gracefully synthesizes missing IDs and part wrappers for legacy event records so historical pre-0071 sessions load cleanly without requiring fresh session re-creation.
- **Provenance**: [0071-paginated-chat-scroll-and-memory-limits.md](../decisions/0071-paginated-chat-scroll-and-memory-limits.md), `src/seamus/harness/messages.py`, `ui/src/hooks/useThreadStream.ts`.

### Nondeterministic `system.git` `main` Push Race Under Parallel Tests
- **Current Problem**: Under `pytest-xdist` parallel execution (`./test.sh --backend`, `-n auto`), concurrent workers share the test Gitea `seamus/system.git` repository. When multiple workers initialize or persist system-level state (e.g., `seamus.credentials.store` persisting `credentials.json` during fixture setup), `git push origin main` in `_system` can race and fail with `GitWorkspaceError`: `remote: error: cannot lock ref 'refs/heads/main': is at <sha> but expected <old_sha>` / `! [remote rejected] main -> main (incorrect old value provided)`.
- **Observed Occurrences**:
  - `2026-12-15`: `tests/test_artifacts.py::test_wait_for_click_nonexistent_fresh_and_button_filter` (`[gw10]` setup, `tests/test_artifacts.py:1651` / `seamus/credentials/store.py:104` -> `seamus/persistence/workspace.py:206`); passed cleanly when re-run sequentially.
- **Improvement**: Accumulate failure details as occurrences appear, then serialize, retry-with-rebase/fetch, or isolate per-worker `system.git` pushes in test fixtures (and verify whether production `system.git` writes need similar optimistic retry/locking).
- **Provenance**: `src/seamus/persistence/workspace.py`, `src/seamus/credentials/store.py`, `tests/conftest.py`.

## TODO

### Rename "Attempt" Vocabulary to "Epoch" (Needs Design Pass)
- **Description**: Revisit the `"attempt"` terminology (`Attempt`, `head_attempt`, `fork_attempt`, `ATTEMPT_TRANSITION`, etc.) and evaluate renaming it to `"epoch"` (or an equivalent term) across [vocabulary.md](./vocabulary.md), the domain/persistence/API layers, and the UI.
- **Rationale**: With session branching, reconfiguration, and checkpoint-resumable execution, an "attempt" now represents a lineage/execution epoch rather than a simple retry attempt. Because the term is deeply woven into events, SQL/Git persistence, and UI contracts, it needs a dedicated design pass to think through exact semantics, naming consistency, and backwards-compatibility/migration before changing code.
- **Provenance**: [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md), [0092-dynamic-attempt-thread-resolution.md](../decisions/0092-dynamic-attempt-thread-resolution.md), [vocabulary.md](./vocabulary.md).

### Branchable Daemon Answer Bubbles
- **Description**: Let the operator branch a session at a daemon answer bubble (or retry the daemon from that point), instead of only at user/assistant/tool bubbles. This requires a defined rewind/reseed meaning for a daemon answer, since the answer is derived output rather than conversation content.
- **Rationale**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md) deliberately excludes daemon bubbles from `extract_branchable_bubbles` so a branch can never anchor on derived text; restoring the affordance needs an explicit semantic first (re-run the daemon with the same inputs vs. branch the conversation after it).
- **Provenance**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), [INV-089](./invariants.md#inv-089-daemon-answer-single-bubble-boundary-and-presentation-only-visibility), `src/seamus/harness/messages.py` (`extract_branchable_bubbles`).


### Per-Kind Daemon Answer Toggles
- **Description**: Replace the single `showDaemons` switch with per-kind controls (for example hide health-judge verdicts while keeping naming answers), likely as a small popover behind the `Cpu` toggle.
- **Rationale**: A single toggle keeps the first cut small, but the kinds differ in noise level: naming fires rarely and is short, while health-judge JSON and supervision verdicts can be verbose during a long autonomous run.
- **Provenance**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), [REQ-073](./requirements.md#req-073-daemon-answer-visibility-in-chat), `ui/src/components/ChatStreamToggles.tsx`.


### Retroactive Backfill of Historical Daemon Answers
- **Description**: Recover or synthesize daemon answer bubbles for sessions recorded before [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md). Historical events carry no `metadata.daemon`, so replaying an old session shows no daemon cards; the derived name in a `THREAD_NAMED` / `SESSION_NAMED` event is the only recoverable fragment today.
- **Rationale**: Without a backfill, the feature looks inconsistent across the session list: older sessions show the resulting names but not the answers that produced them. A faithful backfill needs either a replay of daemon inputs or an accepted partial reconstruction, and both are separate design work.
- **Provenance**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), `src/seamus/harness/daemon_messages.py`, `src/seamus/harness/daemons/naming.py`.


### Residual `SteerableChatModel` Daemon Callback-Leak Investigation
- **Description**: Finish diagnosing the underlying callback plumbing that once let daemon text surface as ordinary assistant output. `tests/test_chat_supervision.py` now asserts that no `role="assistant"` `TEXT_MESSAGE_START` is emitted while chat prep, chat supervisor, plan-execute supervisor, health judge, or naming daemons run, which covers the observed symptom but does not prove `SteerableChatModel` itself cannot pass callbacks through a nested invocation.
- **Rationale**: The regression test guards the symptom at the harness boundary; a future daemon invoked on a different path could leak the same way without tripping it. Confirming (or removing) the leak at the model layer would close the class of bug rather than one instance.
- **Provenance**: [0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), [conventions.md](./conventions.md#event--stream-handling-conventions), `src/seamus/harness/steerable.py`, `src/seamus/harness/daemons/engine.py`, `tests/test_chat_supervision.py`.


### Steerable Chat-Supervision Showcase and Prompt-Payload Snapshots
- **Description**: Add a steerable demo under `examples/steerable/` that scripts both Chat supervision daemons (greeting → `needs_more_context` → user restates the goal → `ready` → drift → directive) so the zero-cost idle path and the re-arm path can be observed end-to-end without a live provider. Also add golden-snapshot tests for the `ChatPromptPrepSupervisor` and `ChatSupervisionSupervisor` payload strings.
- **Rationale**: The unit tests assert verdict parsing and scheduler arithmetic, but not the full prompt payload wording or the multi-turn daemon handoff, so an accidental payload regression would slip past the suite. The existing `commit-demo` deferral sets the convention for scripted steerable showcases.
- **Provenance**: [0110-chat-mode-supervision.md](../decisions/0110-chat-mode-supervision.md), `src/seamus/harness/chat_supervision.py`, `tests/test_chat_supervision.py`.

### Hide the Subagent-Level Result Duplicated by the Parent `task` Result
- **Description**: `SUBAGENT_FINISHED.result` renders in the nested subagent card while the parent `task` `TOOL_CALL_RESULT` renders substantially the same text directly beneath it, so a finished delegation shows the same content twice. Add a presentation rule (collapse, or omit the subagent-level result when it matches the parent result).
- **Rationale**: Duplication costs vertical space in every delegated call and reads like a rendering bug, but unconditionally suppressing it would hide useful divergence when the parent summarizes rather than echoes the subagent output.
- **Provenance**: [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md), `ui/src/components/ToolCallItem.tsx`.


### Reconfiguration When Branching Off a Session
- **Description**: Allow reconfiguring a newly branched session (for example, changing the model, inference provider, or other session config fields) before resuming execution on the new branch. Today, `branch_session` immediately resumes execution when branching from a resumable point (`should_resume=True`) using a deep copy of the parent session's config.
- **Rationale**: When a session produces unsatisfactory results or is killed and the user wants to branch from a recent point and retry with a different model or configuration, they need a way to edit the new branch's config before the first inference/tool step runs on it.
- **Provenance**: [0054-SUPERSEDED-granular-bidirectional-session-branching.md](../decisions/0054-SUPERSEDED-granular-bidirectional-session-branching.md), `src/seamus/harness/store.py`, `src/seamus/server/routes/sessions.py`.

### Gitea Repository Feature Flags, Healthchecks, Protection Rules, and Merge Styles
- **Description**: Review and configure repository-level capabilities across the multi-layer Gitea topology:
  1. For downstream pull mirrors in the `mirrors` organization: explicitly disable the issue tracker (`has_issues=false`), time tracking (`has_track_times=false`), and wiki (`has_wiki=false`) via Gitea API.
  2. For state repositories (`agent` baseline and `session-*` session repos): review these feature flags (determine whether issues, time tracking, or wiki are beneficial for agent memory or audit trails).
  3. Repository healthchecks: evaluate setting up automated Gitea repository healthchecks and maintenance tasks (e.g. `git gc` or mirror check hooks).
  4. Rules and merge styles: review branch protection rules, push protections, and allowed merge styles (e.g. merge commit vs squash vs rebase) on `agent` and `session-*` repos to align with automated cross-fork Sync PRs and clean deliverable tracking.
- **Rationale**: Keeps mirrors clean and lightweight without confusing dormant issue trackers, while securing state repositories and ensuring predictable merge behavior during thread acceptance.
- **Provenance**: [0068-organization-and-session-gitea-layers.md](../decisions/0068-organization-and-session-gitea-layers.md), `src/seamus/persistence/client.py`, `src/seamus/persistence/workspace.py`.

### Extract Pure Event Reducer from `useThreadStream` for Direct Unit Testing
- **Description**: `ui/tests/chatArea.test.mjs` exercises `useThreadStream` indirectly through `ChatArea` and a scripted SSE `fetch` stub. Extract a pure state-reduction function for AG-UI event sequences (streaming deltas, tool calls, reasoning chunks, `RUN_ERROR`, reconnects, and malformed frames) out of `ui/src/hooks/useThreadStream.ts` and cover every transition directly in `ui/tests/`.
- **Rationale**: Recorded during [0058-coverage-baseline-and-tiering.md](../decisions/0058-coverage-baseline-and-tiering.md) when production refactors were kept out of scope; separating pure reduction from React hook wiring enables deterministic edge-case testing.
- **Provenance**: [0058-coverage-baseline-and-tiering.md](../decisions/0058-coverage-baseline-and-tiering.md), `ui/src/hooks/useThreadStream.ts`, [REQ-032](./requirements.md#req-032-ui-url-state-synchronization-live-refresh-and-verbose-error-diagnostics).

### Tool Card Header Layout and Label Overflow in Agent Inspector
- **Description**: Fix formatting and wrapping of semantic tool labels in the Agent Inspector tool cards (`AgentInspector.tsx` and `App.css`). Ensure multiple labels wrap gracefully within the card header boundary without overflowing into the card padding or overlapping the "View Schema" toggle button.
- **Rationale**: When multiple labels (e.g. `artifacts`, `harness`, `seamus`, `a2ui`) are attached to a tool card, flex header content can overflow beyond the header boundary on standard card widths.
- **Provenance**: `ui/src/components/AgentInspector.tsx`, `ui/src/App.css`.

### Agent Runtime Warnings Panel in Web UI
- **Description**: Add a runtime warnings panel or banner in the Web UI (and Agent Inspector) capturing and displaying non-fatal operational diagnostics. Candidate diagnostics include:
  1. Context discovery skips: files matched by `rules_patterns` that were skipped due to exceeding maximum size limits (e.g. > 1 MB) or failing UTF-8 binary decoding.
  2. Skill parser errors: malformed YAML frontmatter or unreadable `SKILL.md` documents.
  3. Secret resolution issues: missing or unreadable OpenBao symbolic secret references.
  4. Collision warnings: shadowed skills and project mount path collisions.
- **Rationale**: Currently non-fatal discovery and runtime issues are logged to server stderr/debug logs, which makes it hard for users in the browser to diagnose why a specific rule or skill was omitted.
- **Provenance**: [0047-discovered-context-and-project-skills.md](../decisions/0047-discovered-context-and-project-skills.md), `src/seamus/harness/prompt.py`.

### Polymorphic Input Request Specification for Predefined Artifact Builders
- **Description**: Rephrase atomic inquiry builders from `make_questionnaire(questions: list[Question])` to generalized polymorphic builders `make_...(items: list[InputRequest]) -> ...`, where `InputRequest = SingleChoiceQuestion | MultipleChoiceQuestion | OpenQuestion | ColorChoice | DateChoice | ...` (or alternatively modeling the `answers` property of `Question` as an extensible enum/union of input widgets).
- **Rationale**: Predefined artifact builders should accommodate a broader palette of input widgets (color pickers, date pickers, freeform text boxes, file uploads) beyond simple single/multiple-choice questions while preserving atomic generation.
- **Provenance**: [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [artifacts.md](./artifacts.md).

### A2UI Text Heading Variants Support (`h1`–`h5`) vs Normalization
- **Description**: `make_artifact` surface validation and normalization currently reject heading variants such as `variant: "h2"` / `"h3"` on `Text` components and rewrite them to `variant: "body"` with markdown heading syntax (`## ...`), despite `a2ui_components/SKILL.md` documenting `h1` through `h5` as valid. Align the A2UI validation schema, component normalization, and skill documentation so agents and builders can reliably author proper section headings without unexpected rewrites.
- **Rationale**: Agents attempting to structure complex multi-section forms or custom surfaces using standard A2UI heading variants encounter silent rewrites or validation friction. Harmonizing the schema and renderer ensures predictable typography and component declarations.
- **Provenance**: `src/seamus/harness/artifacts.py`, `src/seamus/skills/bundled/a2ui_components/SKILL.md`, [artifacts.md](./artifacts.md).

### Review and Audit Plan Mode Implementation
- **Description**: Conduct a thorough review and audit of the Plan mode and planner implementation (`PlanBuilder`, prompt composition, `make_plan` tool lifecycle, phase transitions, and UI presentation). In particular, evaluate whether the current A2UI structure and tool mechanics provide optimal model steerability, assess how user comments and section-level revisions should be incorporated, and review whether the prompt instructions and sandbox handoff (`/artifacts/plans/<id>/plan.md`) cleanly support execution across long tasks.
- **Rationale**: Plan mode was quickly composed across multiple iterations (initial mode scaffolding, Adaptive Cards migration, and A2UI decoupling). A dedicated review pass will consolidate lessons learned, eliminate residual rough edges, and prepare the foundation for rich plan commenting and section-level revisions.
- **Provenance**: [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md), [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md), [0033-decouple-plans-and-submissions-from-a2ui.md](../decisions/0033-decouple-plans-and-submissions-from-a2ui.md), `src/seamus/harness/artifacts.py`, `src/seamus/harness/prompt.py`.

### Configuration Synchronization (Template-to-Agent and Agent-to-Session)
- **Description**: Implement mechanisms to synchronize configurations across entity hierarchies:
  1. Template to Agent: Allow updating an agent's `config` from its base `ConfigTemplate`, propagating newly added settings, models, or defaults while preserving agent-specific overrides.
  2. Agent to Session: Provide an explicit sync or inheritance mechanism to propagate updated agent configurations down to existing active sessions, and ensure newly spawned sessions accurately reflect the latest agent configuration state.
- **Rationale**: Agents and sessions currently take snapshot copies of configs during creation. When a template or agent configuration is updated, existing downstream entities remain on stale configuration snapshots with no automated or selective synchronization path.
- **Provenance**: `src/seamus/config/models.py`, `src/seamus/domain/entities.py`, `src/seamus/server/routes/config.py`.


### Thorough Security Review of Containerized OpenSandbox Server & Docker Socket Configuration
- **Description**: Perform an in-depth security review and hardening pass on the containerized `opensandbox-server` deployment (`opensandbox/Dockerfile`, `opensandbox/sandbox.toml`, and `docker-compose.yml`). Review the security implications of mounting `/var/run/docker.sock`, tighten `allowed_host_paths` in `[storage]`, evaluate Docker socket proxies or rootless/gVisor (`runsc`)/Kata isolation runtimes (`[secure_runtime]`), review container capability drops/seccomp/AppArmor profiles, and audit sandbox network egress policies and port range exposure.
- **Rationale**: Mounting `/var/run/docker.sock` and provisioning sibling containers grants privileged daemon control to the sandbox server; hardening these boundaries is critical before untrusted or multi-tenant workloads run in sandboxes.
- **Provenance**: [0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md](../decisions/0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md), [architecture.md](./architecture.md#component-boundaries).


### Robust Testing and Usability Hardening for Ollama Integration
- **Description**: Conduct comprehensive automated and manual testing of Ollama integration across realistic workloads, focusing on both edge-case reliability and developer usability:
  1. **Usability & UX**:
     - Provide visual UI indicators/progress states during slow model loading or downloading phases so users understand cold-start latency (especially for CPU execution of multi-gigabyte models like `gemma4:e4b`).
     - Surface clearer model download progress or timeout warnings in the UI instead of generic stream delays.
     - Explore dynamic enumeration and auto-completion of downloaded models directly by querying Ollama's `/api/tags` endpoint in the UI configuration modal.
  2. **Reliability & Edge Cases**:
     - Test behavior when Ollama runs out of memory (OOM), model loading times out, or the host/container daemon is killed mid-stream.
     - Test switching between cloud providers (e.g. OpenAI/OpenRouter) and local Ollama within the same session or across branched sessions.
     - Verify auto-pull behavior under network interruptions or invalid model tags.
     - Test concurrent sessions/threads hitting the local Ollama instance simultaneously and verify request queuing and CPU contention.
- **Rationale**: While baseline containerized execution, candidate endpoint probing, model pre-loading, and auto-pull work correctly, local inference introduces unique latencies and resource constraints. Usability enhancements and thorough test coverage will ensure seamless day-to-day developer workflows.
- **Provenance**: [0045-ollama-local-model-provider.md](../decisions/0045-ollama-local-model-provider.md), `src/seamus/harness/runner.py`, `ui/src/components/ConfigModal.tsx`.

### Steerable Wait Timeout Editing in the Inspector
- **Description**: Expose the per-instance steerable `wait_timeout` in the Agent Inspector's "Steerable" section, next to the empty-queue strategy selector and the default-response field. The `PATCH .../strategy` route already accepts `wait_timeout`, and the API client already forwards it; only the Inspector control is missing, so the timeout is currently configuration-only.
- **Rationale**: The `wait` strategy blocks a model turn until a response is queued. With the timeout fixed at configuration time, a developer who steps away mid-turn cannot extend the wait from the UI, and the turn fails at an arbitrary point of the scenario.
- **Provenance**: [0056-steerable-model-provider.md](../decisions/0056-steerable-model-provider.md), `src/seamus/server/routes/sessions.py`, `ui/src/api/client.ts`, `ui/src/components/SteerableInspector.tsx`.

### Type-Specific Renderers in Session Changes Diff View
- **Description**: Extend the "Rendered" view mode in the Changes tab to support type-specific visual rendering: render A2UI `body.json` as live UI components, `manifest.json` as UI plus state inspection, and `.md` files as formatted markdown.
- **Rationale**: Diff inspections for UI surfaces and structured documentation are much more productive when viewed in their rendered form rather than raw JSON/Markdown diffs.
- **Provenance**: `ui/src/components/ChangesViewer.tsx`, [0015-SUPERSEDED-session-changes-diff-tab.md](../decisions/0015-SUPERSEDED-session-changes-diff-tab.md).

### Large Changelog Rendering Performance and Page Crash in Changes Tab
- **Description**: When a session or mounted repository accumulates a large diff/changelog, `ChangesViewer` fetches and renders the entire monolithic diff payload at once, causing the browser tab to become unresponsive or crash. Paginate, virtualize, or lazily fetch per-file diffs (and cap/stream oversized patches) so the Changes tab remains responsive on large repositories.
- **Rationale**: Git details and push/pull controls were separated into the dedicated **GIT details** tab ([0080-git-details-tab.md](../decisions/0080-git-details-tab.md)) so Git management is never blocked by large diffs, but the Changes tab itself still needs scalable diff rendering.
- **Provenance**: [0080-git-details-tab.md](../decisions/0080-git-details-tab.md), `ui/src/components/ChangesViewer.tsx`, `src/seamus/server/routes/sessions.py`.

### Holistic Contextual Grounding for Plan Review Comments
- **Description**: When delivering user plan review feedback back to the agent in Plan/Make phase, structure the injected prompt to instruct the agent to evaluate line-anchored comments within the context of the entire implementation plan and architectural intent, rather than making myopic isolated edits.
- **Rationale**: Agents tend to fixate on the exact quoted snippet in review comments and disregard the surrounding plan structure.
- **Provenance**: `spike-plan-comments`, `src/seamus/harness/runner.py`.

### Plan Artifact Presentation & A2UI Surface Rendering Overhaul
- **Description**: Redesign the visual layout, typography, and component structure used when rendering implementation plans and translating the internal plan entity into A2UI surfaces, making plan reviews visually engaging and ergonomic.
- **Rationale**: The current plan artifact presentation is visually raw, unpolished, and difficult to scan during detailed architectural reviews.
- **Provenance**: `ui/src/components/ArtifactRenderer.tsx`, `ui/src/components/A2UIArtifactRenderer.tsx`, `src/seamus/harness/artifacts.py`, [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md).

### Comprehensive Web UI Design System and CSS Architecture Overhaul
- **Description**: Undertake a comprehensive design review of the Web UI: harmonize color schemes, borders, elevations, component proportions, typography, and simplify the monolithic CSS layout in `App.css`.
- **Rationale**: Features and controls were added incrementally across dozens of spikes and tasks, resulting in visual drift and disjointed component styling.
- **Provenance**: `ui/src/App.css`, `ui/src/components/`.

### OpenRouter Generation ID Reconciliation & Per-Bubble Cost Inspection
- **Description**: Reconcile captured `provider_generation_id` values asynchronously against OpenRouter `GET /api/v1/generation?id=...` when provider cost was missing from a streaming/response envelope, and expose per-turn / per-bubble token and cost attribution directly in chat bubble inspection (`MessageItem.tsx`). (Session correlation metadata, `session_id` tracking, and thread/session/agent/model cost accounting were delivered in [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md).)
- **Rationale**: Completes turn-level cost granularity and backfills edge-case generations where OpenRouter omits inline cost.
- **Provenance**: [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/harness/runner.py`, `src/seamus/harness/usage.py`, `ui/src/components/MessageItem.tsx`.

### Finer-Grained Agent & Daemon Cost Inclusion Controls
- **Description**: Add persisted/configurable controls (such as a `SystemSettings` or `/tree` query parameter) to include or exclude background daemon spend and estimated costs from navigation tree agent/session summaries and chat top-bar chips, complementing the ephemeral toggles already available in the Agent Inspector.
- **Rationale**: Gives operators who want agent-only spend in the sidebar tree a persistent toggle without altering default session-inclusive accounting.
- **Provenance**: [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/server/routes/agents.py`, `ui/src/components/AgentInspector.tsx`.

### Alternative Formatting and Presentation Formats in `answers.md`
- **Description**: Explore and evaluate alternative markdown representations for structured questionnaire and form responses in `answers.md`. In particular, test displaying multiple-choice sets and checkbox options explicitly showing both affirmative and negative selections (e.g. `<option label>: yes/no` or markdown task list checkmarks `- [x] <option>` / `- [ ] <option>`), tabular answer matrices, or grouped question sections.
- **Rationale**: The current format lists only selected options under blockquotes (`> <picked label>`). While concise, explicit boolean indicators (`<choice>: yes` vs `<choice>: no` or checkboxes) make it immediately clear to readers and LLMs which options were actively declined versus simply unselected.
- **Provenance**: [0053-artifact-event-snapshots-and-static-context.md](../decisions/0053-artifact-event-snapshots-and-static-context.md), `src/seamus/harness/artifacts.py`.

### Live Manual Verification of Session Health Recovery & Tier-N LLM Health Judge
- **Description**: Perform live manual end-to-end verification of the unified Session Health recovery pipeline and Tier-N LLM Health Judge (`health.judge`, replacing legacy `daemons.autocontinue`) against real OpenRouter/OpenAI/Ollama endpoints and live OpenSandbox containers across rate limit spikes (429), proxy timeouts, quota exhaustion, ambiguous provider errors, and stubborn stall loops, verifying seed compatibility fallback and real-world judge model output reliability (e.g. `gpt-oss-20b` vs `gpt-oss-120b`).
- **Rationale**: Steerable unit and E2E simulation tests cover deterministic detectors, Attempt forks, and structured judge actions, while live provider testing validates prompt alignment and provider quirks in production.
- **Provenance**: [0099-session-health-and-recovery.md](../decisions/0099-session-health-and-recovery.md), [0070-SUPERSEDED-autocontinue-daemon.md](../decisions/0070-SUPERSEDED-autocontinue-daemon.md), [0072-steerable-model-error-fixtures.md](../decisions/0072-steerable-model-error-fixtures.md), `src/seamus/harness/health.py`, `src/seamus/harness/health_judge.py`, `tests/e2e/test_session_health_e2e.py`.

### Make Benchmark Measurements More Consequential
- **Description**: Revisit the `--benchmark` suite ([0075-benchmark-suite.md](../decisions/0075-benchmark-suite.md)) once baseline history accumulates to make measurements more actionable and consequential: (1) calibrate statistical regression thresholds and enable the deferred CI regression gate (`Enforce Benchmark Performance Regression Gates in CI/CD`), (2) expand scenario scale/realism (e.g. larger conversation histories, concurrent sessions, heavier mounted-repo diffs) where current small-scale happy paths hide bottlenecks, and (3) normalize or flag noisy runs using `load_avg_before` / `load_avg_after` and `hostname` metadata.
- **Rationale**: The initial `--benchmark` suite establishes repeatable timing collection and CSV comparison, but currently only records and prints numbers without enforcing quality bars or stressing high-cardinality state.
- **Provenance**: [0075-benchmark-suite.md](../decisions/0075-benchmark-suite.md), `tests/benchmark/test_benchmarks.py`, `scripts/benchmark_report.py`, `.github/workflows/ci.yml`.

### Audit the UI Against `knowledge/design.md`
- **Description**: Review every UI surface — `Sidebar`, `ChatArea` (incl. `MessageItem`, `MarkdownRenderer`, `ChatStreamToggles`), `ChangesViewer`, `AgentInspector` and `SteerableInspector`, `SettingsModal` / `CredentialsTab` / `ConfigModal`, `TerminalView`, artifact renderers, `TranscriptExportModal`, `Header` — against the rules in [design.md](./design.md) (`UI-001`…`UI-007`) and turn each violation into its own concrete backlog entry. Known gaps to start from: branch names outside the `GIT details` tab that are still bare text or hand-assembled icons; icon-only controls missing one of `title`/`aria-label`; remaining Tailwind/utility class strings emitted by components (reported as dead markup since the UI ships no framework, see [0100](../decisions/0100-credentials-tab-visual-organization.md)); ad-hoc clipboard implementations (`MessageItem.CopyBubbleButton`, `MarkdownRenderer`, `TranscriptExportModal`, `AgentInspector`, `ChangesViewer`, `SettingsModal`) that duplicate `copyText` and its feedback contract; and status colors or labels that contradict `UI-005`.
- **Scope note**: the `GIT details` tab itself has no remaining `UI-001`/`UI-004` gaps — every branch-name token there (header pills, `Original Upstream` `Branch:` line, sandbox and session-fork rows, matrix cells, `Push to Git` popover rows) renders through `BranchName`. Branch names that appear inside sentences or action labels (``Pull 'master' from Gitea into sandbox``, commit-panel hints) are inline text by rule and need no change. The audit therefore covers the *other* surfaces listed above.
- **Rationale**: [0119](../decisions/0119-ui-design-rules-and-branch-name-copy.md) established the rulebook and made only the `GIT details` tab compliant; the rest of the UI diverges in ways that will otherwise stay invisible and keep accumulating. The audit is deliberately scoped to *producing the per-surface entries* so the actual realignment stays reviewable feature by feature.
- **Provenance**: [design.md](./design.md), [0119-ui-design-rules-and-branch-name-copy.md](../decisions/0119-ui-design-rules-and-branch-name-copy.md), [conventions.md](./conventions.md#ui-design-rules), `ui/src/utils/clipboard.ts`.

### Automatically Add Timing Details and Labels to Created PRs
- **Description**: Extend the PR session-details prefix ([0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md), which already prepends total and per-stage/role/model cost and token usage when `add_session_details` is enabled) to also include timing details (e.g. elapsed wall-clock / active duration such as `"took 2h"`) and automatically apply relevant labels (models, modes/phases, or cost/duration tags) on the external forge PR and Gitea twin.
- **Rationale**: Completes full operational provenance on created PRs without manual tagging or timing lookups.
- **Provenance**: [0138-01-forges-and-pull-requests.md](../decisions/0138-01-forges-and-pull-requests.md), [0097-llm-usage-and-cost-tracking.md](../decisions/0097-llm-usage-and-cost-tracking.md), `src/seamus/forges/`, `src/seamus/harness/usage.py`.

## Not formalized

MULTIMODALITY UNFINISHED (some might be duplicated above):
- other modalities than images
- tools for binary reads (and synthetic responses when model doesnt support modal tools)
- file IDs/path/filenames in metadata (currently the images are sent as base64, no filename etc)
- non-text output modalities (maybe a dedicated model to produce images or stuff like that? daemon? tool encapsulation? hard to tell rn)

- [CRITICAL] agent can push directly to the upstream from the sandbox (unclear how)
- plan/execute suprvisor is great for tracking the plan, but counterproductive when working on follow ups

- [HIGH] I think that the exact context (the inference-level message stream) is incorrect after branching off; it happened a bunch of times that after the error, when branched to retry, the agent asked for clarifications on what its supposed to do now (well, more like a confirmation) ; put lots of work here, unclear if still occurs, so keeping this entry for a while [not sure if still happening]

- UI around compact mode: instead of `[...] | [A] [B]` make two dropdowns: `[...] [<eye icon>]` which list bubble types and have checkboxes; whats checked in ... gets compacted, whats checked in the eye one gets shown normally; we should add the [...] to the bottom of map panel too to enable compacted sections in focused mode

- we should present "branched off here" (both directions - where other session spawned from current, but also were did current one spawn from another session) markers in convoersation map too

- unarchive agents and sessions (no explicit "unarchive agent" - as soon as any session unarchives or branches off, as soon as there is any non-archived session, agent is not archived)

- session and agent metadata and search - not just label, but also notes on agent/session/thread + notes inlined in event stream

- autocontinue/-retry daemon should be more granular - eg should be able to express "wait for <amount of time> and retry" or "present <instructions> to the user, let UI expose them to the user with 'I followed them' button", retry on click"  // NOT SURE IF THIS STILL APPLIES AT ALL

- In scenario examples/steerable/budgeting/03-grace-then-pause.json the supervisor message about busget has duplicated line
- More thorough manual testing is needed
- "no thresholds" should be allowed

- "Show/Hide external" (about branches in GIT details tab) sould be right-aligned, next to "Show/hide internal"
- Bug in GIT details tab: toggling "Show external" also reveals internal branches, shadowing the "Show internal" directive (`ui/src/components/GitDetailsView.tsx`).

- costs per thread should be summed across thread attempts; they should always sum to toal cost of session (so, session cost is also taken across attempts) // this might be already done

- comments should be addable in arbitrary place in bubble stream; they can be added only at specific points (around text message bubbles)

- when looking up archived agents and sessions:
  - we cannot see the external repo details
  - the active|archived toggle moves to the right in archived mode and to the middle of the column in active mode
- unarchiving is yet to be supported

- message overlap on thread switch may not work when calling `resume_discussing()` (formerly `discard()`)

-limit FS-related tool exposure (agents tend to do `execute(grep | ...)` and often do `execute(X)` instead of calling X tool, like `write_file`; also, `write/edit` is misleading)

- more health signals, this time more about unbounded exploration

- Team and Git-user avatars: add avatar behavior when those identity types are introduced. Agent UUID avatars and static user/Seamus assets are implemented in [0127-02-agent-avatars.md](../decisions/0127-02-agent-avatars.md); the future identity types are intentionally out of scope until there is a domain model for them.
- Fully remove Git subprocessing: eliminate the remaining `SubprocessGitClient` fallbacks in `NativeGitClient` (CLI pass-throughs, `rebase`, `SSH_ASKPASS`, `GIT_INDEX_FILE` staging) and migrate test fixtures/assertions from `subprocess.run(["git", ...])` to `GitClient` ([0142-git-encapsulation.md](../decisions/0142-git-encapsulation.md)).

- deep-seamus variant of skills and todos: An intentional hybrid architecture combining DeepAgents execution and middleware mechanics with Seamus LMXML structured prompt composition (rather than raw markdown appending or vanilla prompt injection), intentionally kept outstanding.
- instructional documentation (as in "to achieve this do this")
- text field (the one for user message) is annoyingly small
- still some bullshit about branching indicator moving with new bubbles
- instruct the agent to prepare walkthrough artifact after implementation
- track errors (including failed tools) across sessions and agents, together with used model and other environmental factors; use to prepare hints for future usage, gauge model/task quality, etc
- another daemon that observes the inference message stream and calls todo-related tools for the agent after every nth message to keep the local plan up to date

Way ahead:
- integrate with backlog.md or smth like that (in parallel to todo stack? as a separate todo impl?)
- add multimodality support
- add decision models support

 - agent execution graph - higher-level DAG runner where agents, claws and daemons are some of the graph nodes; should replace the reflection loops, continuation daemons, etc
