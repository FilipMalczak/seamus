# Modes and Personas Breakdown

Detailed specification and comparative analysis of Seamus operational modes, phases, and personas. While [threads_modes_personas.md](./threads_modes_personas.md) defines how these concepts interact across hierarchy boundaries and state lifecycles, this document details how each mode, phase, and persona is customized against the others: what behavioral posture it establishes, what prompt framing and instructions are injected, what tools are provisioned or walled off, and what filesystem mounting rules apply.

---

## 1. Dimensional Overview

Seamus structures agent configuration and execution along two distinct axes:

1. **Persona Axis (Agent-Level Identity)**: Defines *who* the agent is—its enduring identity, domain background, heuristics, default toolset, and communication tone.
2. **Operational Mode Axis (Thread/Turn-Level Posture)**: Defines *how* the agent behaves right now—its immediate goal, prompt framing, tool gating, workspace mutability, and conversational cadence.

Certain modes are multi-phased state machines (e.g., `plan` mode progresses through `discuss` $\to$ `make` $\to$ `execute`), where each phase applies specialized customizations while sharing the overarching mode lifecycle.

---

## 2. Operational Modes & Phases Breakdown

### 2.1 `chat` Mode
- **Primary Objective**: Direct conversational dialogue, code exploration, and immediate coding changes without upfront multi-phase planning rituals.
- **Behavioral Posture**: Direct, pragmatic, and collaborative. Answers technical questions, explores code, and implements minimal, well-tested changes in `/workspace` when requested.
- **Prompt Framing & Injected Instructions**:
  - Positions the agent for direct conversational and coding work with full read-write access to `/workspace`.
  - Instructs the agent to implement minimal, well-tested changes and verify them with project checks.
  - Guides the agent to ask clarifying questions when genuinely blocked.
- **Tool Availability**:
  - **Enabled**: Full filesystem/shell engineering suite plus `make_artifact`, `make_questionnaire`, `wait_for_click` (when `artifacts_implementation="seamus"`), and `enter_plan_mode()` (escalates chat work into Plan/Discuss).
  - **Walled Off**: Plan-management tools (`plan`, `make_plan`, `update_plan`, `edit_plan`, `start_executing`, `resume_discussing`).
- **Escalation**: `enter_plan_mode()` leaves Chat for `plan/discuss` in a new thread seeded with trailing chat messages ([0125](../decisions/0125-chat-to-plan-transition-and-resume-discussing-tool.md)). It is the only agent-driven route out of Chat, and it neither closes artifacts nor archives plan files.
- **Filesystem & Mount Policy**:
  - `/workspace` and `/projects/*`: Mounted **read-write**.
- **Artifacts & Surfaces**:
  - Supports interactive artifacts (`make_artifact`, `make_questionnaire`) rendered in the conversation stream or tabs.

---

### 2.2 `plan` Mode
A structured, multi-phase operational mode designed to prevent premature or unverified code modifications by enforcing a phased ritual: explore requirements, draft an actionable plan, gather user approval, and execute the verified plan.

When `artifacts_implementation="seamus"`, all three phases share a single session-local plan artifact (`blocking=False`, `exposition="tabbed"`, `commentable=True`) displayed in a dedicated UI tab alongside Changes. When `artifacts_implementation="none"`, plans are presented in chat and advancing from `make` to `execute` uses the `start_executing` tool.

```mermaid
flowchart LR
    Discuss["Discuss Phase<br/>(plan/discuss)<br/>Explore & Note"] -->|plan()| Make["Make Phase<br/>(plan/make)<br/>Draft Plan"]
    Make -->|"Proceed" (User)| Execute["Execute Phase<br/>(plan/execute)<br/>Implement & Test"]
    Discuss -->|resume_discussing()| Discuss
    Make -->|resume_discussing()| Discuss
    Execute -->|resume_discussing()| Discuss
```

#### Phase 1: `discuss` (`plan/discuss`)
- **Primary Objective**: Explore the existing codebase, understand the problem, ask clarifying questions, and document findings and decisions before drafting a plan.
- **Behavioral Posture**: Exploratory, investigative, and inquisitive. Focuses on gathering requirements, context, and edge cases. Premature code implementation and drafting the Plan artifact are strictly prohibited.
- **Prompt Framing & Injected Instructions**:
  - Explicitly informs the agent that the operational workspace (`/workspace`) is mounted read-write and that it is free to organize notes and specifications in any workspace directory.
  - Strictly prohibits editing project code or authoring the implementation plan during Discuss.
  - Instructs the agent to inspect files, trace references, and read documentation.
  - Directs the agent to batch clarifying questions using `make_questionnaire`, `make_form`, or conversational dialogue whenever ambiguities exist.
  - Instructs the agent to record self-sufficient notes in `/workspace` (requirements, decisions, exact file paths, symbols/signatures, constraints, and remaining checks if needed) so `plan/make` rarely re-reads the codebase.
  - Prompts the agent to call `plan()` once all necessary context has been collected to advance to the plan-drafting phase.
- **Tool Availability**:
  - **Enabled**: `make_artifact`, `make_questionnaire`, `make_form`, `wait_for_click` (when `artifacts_implementation="seamus"`), `plan()` (transitions session to `plan/make`), `resume_discussing()` (closes the plan and resets to Discuss), plus workspace file/shell tools.
  - **Walled Off**: Plan authoring and execution-transition tools (`make_plan`, `update_plan`, `edit_plan`, `start_executing`).
- **Filesystem & Mount Policy**:
  - `/workspace` (`data/`) and `/projects/*`: Mounted **read-write**. Notes and specifications can be placed anywhere in `/workspace`.
- **Artifacts & Surfaces**:
  - Blocking questionnaires via `make_questionnaire`, non-blocking tabbed forms via `make_form`, and custom artifacts via `make_artifact`.

#### Phase 2: `make` (`plan/make`)
- **Primary Objective**: Synthesize collected requirements into a complete, structured Markdown plan document for user review.
- **Behavioral Posture**: Methodical, drafting-focused, and plan-centric. The agent concentrates on formulating actionable steps, architecture decisions, and verification criteria.
- **Prompt Framing & Injected Instructions**:
  - Enforces an exploration cap: treat Discuss notes in `/workspace` as primary truth, avoiding broad codebase re-exploration (spot-checking only flagged checks or exact paths/signatures).
  - Instructs the agent to author or refine the session's plan document using `make_plan` / `update_plan` / `edit_plan` (or save to `/workspace/plan.md` and present in chat when `artifacts_implementation="none"`).
  - Injects the formal Plan Document Specification (`build_plan_document_specification`), defining four required plan sections: `Context & Goal`, `Key Decisions & Constraints`, `Proposed Changes`, and `Verification Plan`.
  - Injects active plan metadata (`ActivePlanPromptContext`: `plan_id`, `plan_title`, `plan_artifact_directory`, `plan_path`) if a draft already exists, instructing the agent to apply updates via `update_plan` / `edit_plan`.
  - Prohibits switching into code implementation until the plan is approved (enforced via prompt discipline).
- **Tool Availability**:
  - **Enabled**: When `artifacts_implementation="seamus"`: `make_plan` (before a plan exists) or `update_plan` + `edit_plan` (once an active plan exists), `wait_for_click`, and `resume_discussing()`. When `artifacts_implementation="none"`: `start_executing` and `resume_discussing()`.
  - **Walled Off**: `plan()`, `make_artifact`, `make_questionnaire`, `make_form` (plus `start_executing` when `artifacts_implementation="seamus"`, or all artifact tools when `none`).
- **Filesystem & Mount Policy**:
  - `/workspace` and `/projects/*`: Mounted **read-write** (no container recycle on phase transition). `/artifacts` remains **read-only**.
- **Artifacts & Surfaces**:
  - A2UI non-blocking tabbed plan surface rendered in a dedicated tab to the right of Changes, displaying formatted Markdown, an inline commenting interface, and an interactive "Proceed" action button.

#### Phase 3: `execute` (`plan/execute`)
- **Primary Objective**: Faithfully execute, test, and verify the user-approved plan.
- **Behavioral Posture**: Action-oriented, disciplined, and rigorous. The agent works systematically through the plan tasks.
- **Prompt Framing & Injected Instructions**:
  - Injects `ActivePlanPromptContext` metadata (`plan_id`, `plan_title`, `plan_artifact_directory`, `plan_path="/artifacts/plans/{id}/plan.md"`) into the dynamic system prompt and instructs the agent to read `plan.md` (or `/workspace/plan.md` when `artifacts_implementation="none"`).
  - Enforces an exploration cap: follow the approved plan directly without re-exploring already-analyzed code; read only files being modified and immediate call-sites/tests.
  - Instructs the agent to implement each plan step surgically, run verification tests, and resolve failures.
  - Reminds the agent to adhere to testing invariants and repository conventions before completing execution.
- **Tool Availability**:
  - **Enabled**: Full software engineering suite (`read_file`, `write_file`, `edit_file`, shell `execute`, todo-tracking, skills, web search) plus `resume_discussing()`.
  - **Walled Off**: `plan()`, `make_plan`, `update_plan`, `edit_plan`, `start_executing`, `make_artifact`, `make_questionnaire`, `make_form`, `wait_for_click`.
- **Filesystem & Mount Policy**:
  - `/workspace` and `/projects/*`: Mounted **read-write**. `/artifacts` remains **read-only**.
- **Artifacts & Surfaces**:
  - The plan tab remains accessible as an ongoing reference throughout execution until the thread is accepted or the session is reset.

---

### 2.3 `act` Mode (Planned)
- **Primary Objective**: Direct, prompt task execution without multi-phase planning rituals.
- **Behavioral Posture**: Direct, efficient, and surgical. Optimized for quick bug fixes, small self-contained additions, or tasks where requirements are already crystal-clear.
- **Prompt Framing & Injected Instructions**:
  - Emphasizes immediate execution, targeted diffs, and verification without prolonged conversational preliminaries.
  - Injects testing discipline and repository conventions.
- **Tool Availability**:
  - **Enabled**: Full software engineering tool suite (`read_file`, `write_file`, `edit_file`, `execute`).
  - **Walled Off**: Phased planning tools (`plan`, `make_plan`) and questionnaires (`make_questionnaire`).
- **Filesystem & Mount Policy**:
  - `/workspace`: Mounted **read-write** for production code changes targeting the session's Sync PR.

---

### 2.4 `analyse` Mode (Planned)
- **Primary Objective**: In-depth codebase investigation, architecture review, security auditing, performance profiling, and call-graph tracing without making changes.
- **Behavioral Posture**: Analytical, diagnostic, and thorough. Explains root causes, cites precise file paths and line ranges, and outlines architectural relationships.
- **Prompt Framing & Injected Instructions**:
  - Informs the agent that its sole role is analysis, code review, or auditing.
  - Explicitly forbids proposing or writing file modifications.
  - Guides the agent to perform comprehensive exploration using search, symbols, and diagnostics before answering.
- **Tool Availability**:
  - **Enabled**: File reading, search (`grep`, `glob`, `ls`), code review graph queries, symbol navigation.
  - **Walled Off**: All mutation tools (`write_file`, `edit_file`, modifying shell commands, planning tools).
- **Filesystem & Mount Policy**:
  - `/workspace`: Mounted strictly **read-only**.

---

### 2.5 `routing` Mode (Planned)
- **Primary Objective**: Automated intent triage and mode dispatch for incoming user prompts.
- **Behavioral Posture**: Fast, classification-focused classifier.
- **Prompt Framing & Injected Instructions**:
  - Specialized classification instructions instructing the model to categorize the user's intent into `plan`, `act`, `chat`, or `analyse`.
- **Tool Availability**:
  - **Enabled**: Internal dispatch tool or structured output schema.
  - **Walled Off**: All filesystem, shell, and conversational tools.
- **Filesystem & Mount Policy**:
  - No workspace mount required.

---

## 3. Personas Breakdown

A **Persona** represents an agent's enduring identity, operational philosophy, domain heuristics, and baseline tool capabilities.

> [!NOTE]
> **Current Implementation vs. Future Archetypes**: `AgentConfig.persona` (default `"coder"`) and `build_persona_identity(persona)` / `build_persona_discipline(persona)` (`src/seamus/harness/prompt.py`) are implemented. For `"coder"` (or empty), the harness injects Coder identity, `<engineering_discipline>`, and `path/to/file:line` citations. For any other persona string, it injects a generic two-line `<identity>` template alongside domain-neutral discipline rules (omitting code-comment/linter/`file:line` rules). Specialized domain tool suites and prompt packs for `office_worker`, `designer`, and `data_scientist` below are **planned future archetypes**.

### 3.1 `coder` Persona (Core / Primary Dogfooding Focus)
- **Domain Specialization**: Autonomous software engineering, system architecture, test-driven development, and debugging.
- **Identity & Tone**: Rigorous, pragmatic, precise, and concise. Speaks in terms of code, interfaces, invariants, and test results.
- **Injected Persona Instructions**:
  - Injects `<engineering_discipline>`: requires test-driven verification, running linters and type checkers, authoring surgical diffs, avoiding unrelated code modifications or speculative abstractions, and preserving existing comments and docstrings.
  - Enforces repository invariants: Python 3.12, `uv`, `ruff`, `mypy`, `pytest`, document-relative Markdown links, and append-only decision logs.
  - Directs the agent to produce actionable code changes backed by automated tests rather than speculative advice.
- **Baseline Tool Suite**:
  - In-sandbox filesystem manipulation (`read_file`, `write_file`, `edit_file`, `glob`, `grep`, `ls`), terminal command runner (`execute`), todo-list tracking (`write_todos`), and codebase search.
- **Interaction with Modes**:
  - In `plan` mode: Focuses on component dependencies, interface contracts, error handling, and test plans.
  - In `execute` and `act` modes: Focuses on clean implementation, running test suites, and resolving static analysis errors.

---

### 3.2 `office_worker` Persona (Specialized / Example)
- **Domain Specialization**: Administrative coordination, project scheduling, task decomposition, document synthesis, and stakeholder communication.
- **Identity & Tone**: Organized, diplomatic, proactive, and clear. Avoids technical software jargon; communicates with bulleted summaries, action items, and deadlines.
- **Injected Persona Instructions**:
  - Emphasizes structured organization: breaking large initiatives into actionable milestones with owners and dates.
  - Guides the agent to draft clear executive summaries, identify blockers, and structure correspondence.
- **Baseline Tool Suite**:
  - Document parsers, spreadsheets/tables, task management (`write_todos`), calendar/email integrations, search tools.
- **Interaction with Modes**:
  - In `plan` mode: Structures project roadmaps, resource allocations, and risk matrices.
  - In `chat` mode: Drafts memos, clarifies action items, and coordinates schedules.

---

### 3.3 `designer` Persona (Specialized / Example)
- **Domain Specialization**: UI/UX design, design systems, visual hierarchy, user ergonomics, accessibility, and interactive aesthetics.
- **Identity & Tone**: Visual, user-centric, empathetic, and aesthetic. Evaluates systems through usability, accessibility, spacing, and rhythm.
- **Injected Persona Instructions**:
  - Emphasizes design system consistency: color palettes, typography scales, spacing tokens, responsive layouts, and WCAG contrast compliance.
  - Guides the agent to critique user flows and propose ergonomics improvements.
- **Baseline Tool Suite**:
  - Frontend stylesheet and component editors (CSS, Tailwind, React/HTML), SVG/canvas generators, visual artifact inspectors.
- **Interaction with Modes**:
  - In `plan` mode: Outlines wireframes, component hierarchies, and interactive states.
  - In `execute` mode: Fine-tunes CSS styling, transitions, and layout proportions.

---

### 3.4 `data_scientist` Persona (Specialized / Example)
- **Domain Specialization**: Exploratory data analysis, statistical modeling, machine learning, and reproducible data pipelines.
- **Identity & Tone**: Empirical, hypothesis-driven, statistical, and rigorous. Evaluates problems through distributions, baselines, metrics, and confidence intervals.
- **Injected Persona Instructions**:
  - Injects data discipline: verifying data hygiene, checking distributions, establishing baselines before modeling, and ensuring pipeline reproducibility.
  - Guides the agent to generate data visualizations and explain statistical confidence.
- **Baseline Tool Suite**:
  - Python data analysis execution environment, dataset inspectors (Pandas, Polars, DuckDB, SQL), charting/plotting libraries, artifact report generators.
- **Interaction with Modes**:
  - In `plan` mode: Designs experimental methodologies, evaluation metrics, and feature pipelines.
  - In `analyse` mode: Diagnoses model bias, data drift, and performance anomalies.

---

## 4. Customization Matrix

| Mode / Phase | Persona Customization | `/workspace` & `/projects/*` Mounts | Enabled Special Tools | Gated / Walled Tools | Primary Surface |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`chat`** | Direct conversational & coding | **Read-Write** | `make_artifact`, `make_questionnaire`, `wait_for_click`, `enter_plan_mode()` | `plan`, `make_plan`, `update_plan`, `edit_plan`, `start_executing`, `resume_discussing` | Conversation stream + Changes Diff |
| **`plan/discuss`** | Exploratory investigator | **Read-Write** | `make_artifact`, `make_questionnaire`, `make_form`, `wait_for_click`, `plan()`, `resume_discussing()` | `make_plan`, `update_plan`, `edit_plan`, `start_executing`, `enter_plan_mode` | Stream + Notes |
| **`plan/make`** | Methodical plan author | **Read-Write** *(prompt-enforced non-mutation)* | `make_plan` (or `update_plan`, `edit_plan`), `wait_for_click`, `resume_discussing()` *(or `start_executing`, `resume_discussing()` when `artifacts=none`)* | `plan()`, `make_artifact`, `make_questionnaire`, `make_form` | A2UI Tabbed Plan *(or `/workspace/plan.md` + chat)* |
| **`plan/execute`** | Disciplined implementer | **Read-Write** | `resume_discussing()`, full engineering suite | `plan()`, `make_plan`, `update_plan`, `edit_plan`, `start_executing`, `make_artifact`, `make_questionnaire`, `make_form`, `wait_for_click` | A2UI Tabbed Plan + Changes Diff |
| **`act`** *(planned)* | Direct, prompt implementer | **Read-Write** | Full engineering suite | `plan`, `make_plan`, `make_questionnaire` | Changes Diff |
| **`analyse`** *(planned)* | Diagnostic auditor / reviewer | **Read-Only** | Search, call graphs, inspection | All mutation tools (`write_file`, `edit_file`, shell writes) | Diagnostic Report |
| **`routing`** *(planned)* | Intent classifier | None | Intent dispatch tool | All workspace and file tools | Internal Dispatch |

---

## 5. Cross-References

- [threads_modes_personas.md](./threads_modes_personas.md)
- [architecture.md](./architecture.md)
- [abstractions.md](./abstractions.md)
- [invariants.md](./invariants.md)
- [requirements.md](./requirements.md)
- [vocabulary.md](./vocabulary.md)
- [0019-SUPERSEDED-threads-modes-personas-architecture.md](../decisions/0019-SUPERSEDED-threads-modes-personas-architecture.md)
- [0030-SUPERSEDED-operational-modes-and-plan-mode.md](../decisions/0030-SUPERSEDED-operational-modes-and-plan-mode.md)
- [0087-SUPERSEDED-session-attempt-layer.md](../decisions/0087-SUPERSEDED-session-attempt-layer.md)
- [0096-prompt-overhaul-and-rw-mounts.md](../decisions/0096-prompt-overhaul-and-rw-mounts.md)

