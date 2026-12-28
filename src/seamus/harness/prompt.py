"""Dynamic, structured XML system prompt engineering and runtime middleware via lmxml."""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import lmxml
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage
from pydantic import BaseModel, Field

from seamus.config.models import (
    ArtifactsImplementation,
    ExternalRepositoryConfig,
    TodoImplementation,
)
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.modes import (
    ModeName,
    PlanPhase,
    get_mode_descriptor,
    normalize_mode_and_phase,
    resolve_available_harness_tools,
)
from seamus.harness.toolchains import (
    SandboxToolInfo,
    ToolchainCatalog,
    apply_catalog_caps,
)
from seamus.persistence.external_repo import calculate_mount_paths

logger = logging.getLogger(__name__)

DEFAULT_OPERATIONAL_DIR = "/workspace"
DEFAULT_RULES_PATTERNS: list[str] = ["AGENTS.md", ".seamus/rules/**"]
PLAN_CONTEXT_FILENAMES: tuple[str, ...] = ("plan.md", "plan.txt")
GIT_SHIM_DISCLOSURE = (
    "Git calls in Seamus-managed directories use the governed "
    "harness-mediated RPC shim; Git elsewhere uses the sandbox's native client."
)


class OperatingEnvironment(BaseModel):
    """Execution sandbox and operational filesystem boundaries."""

    workspace_directory: str = DEFAULT_OPERATIONAL_DIR
    workspace_access: str = "read-write"
    projects_directory: str | None = None
    projects_access: str | None = None
    mounted_projects: list[str] | None = None
    artifacts_directory: str | None = "/artifacts"
    artifacts_access: str | None = "read-only"
    filesystem_persistence: str
    execution_sandbox: str


class PlanDocumentSpec(BaseModel):
    """Specification for authoring the Markdown implementation plan in Plan/Make."""

    overview: str
    required_sections: list[str] = Field(default_factory=list)
    authoring_rules: list[str] = Field(default_factory=list)


class ActivePlanPromptContext(BaseModel):
    """Session-local Plan artifact pointer and handoff context."""

    plan_id: str
    plan_title: str
    plan_artifact_directory: str
    plan_path: str
    instructions: str


class OperationalModeSection(BaseModel):
    """Structured mode and phase context injected into the system prompt."""

    mode_name: str
    mode_slug: str
    mode_description: str
    phase_name: str | None = None
    phase_slug: str | None = None
    phase_description: str | None = None
    architecture_and_continuity: list[str] | None = None
    phase_objectives: list[str] = Field(default_factory=list)
    phase_workflow: list[str] = Field(default_factory=list)
    plan_document_specification: PlanDocumentSpec | None = None
    active_plan_context: ActivePlanPromptContext | None = None
    transition_rules: list[str] | None = None


class DynamicContext(BaseModel):
    """Runtime context evaluated per turn."""

    current_timestamp: str
    operational_workdir: str = DEFAULT_OPERATIONAL_DIR
    operational_mode: str = ModeName.CHAT.value
    operational_phase: str | None = None
    active_plan_id: str | None = None
    session_id: str | None = None
    agent_id: str | None = None


class UserInquiry(BaseModel):
    """Guidelines and rules for user inquiry tools and interactive artifacts."""

    guidelines: str
    interaction_rules: list[str] = Field(default_factory=list)


class DiscoveredContextItem(BaseModel):
    """File path and contents discovered from workspace and mounted external repositories."""

    path: str
    content: str


class AvailableSkillPromptItem(BaseModel):
    """Metadata for an available skill rendered in LMXML."""

    name: str
    description: str


class ActiveSkillPromptItem(BaseModel):
    """Active skill body rendered in LMXML without XML attributes."""

    name: str
    instructions: str


def build_default_skills_guidelines() -> list[str]:
    """Default progressive disclosure guidelines for native skills in LMXML."""
    return [
        (
            "Check `available_skills`; call `load_skill(name=...)` before specialized workflows "
            "to load instructions and gated tools."
        ),
        "Call `unload_skill(name=...)` once finished to free context tokens.",
    ]


class SkillsPromptDocument(BaseModel):
    """Structured skills catalog and loaded instructions rendered in LMXML."""

    available_skills: list[AvailableSkillPromptItem]
    active_skills: list[ActiveSkillPromptItem] | None = None
    guidelines: list[str] = Field(default_factory=build_default_skills_guidelines)


def build_toolchain_catalog_section(
    catalog: ToolchainCatalog | None,
    git_entry: SandboxToolInfo | None = None,
) -> ToolchainCatalog | None:
    """Compose the `<toolchain_catalog>` section, always including the Git shim entry.

    The section is capped so that adding sandbox tooling can never grow the system prompt
    without bound.
    """
    if catalog is None:
        return None
    if git_entry is None:
        from seamus.harness.git_shim import describe_git_shim

        git_entry = describe_git_shim()
    capped = apply_catalog_caps(
        ToolchainCatalog(
            source=catalog.source,
            managers=dict(catalog.managers) if catalog.managers else None,
            tools=[git_entry, *catalog.tools],
        )
    )
    return capped if capped.tools else None


class SystemPromptDocument(BaseModel):
    """Complete structured system prompt for Seamus agents, ordered static -> volatile."""

    identity: str
    operating_environment: OperatingEnvironment
    operational_mode: OperationalModeSection
    engineering_discipline: list[str] = Field(default_factory=list)
    tool_usage: list[str] = Field(default_factory=list)
    user_inquiry: UserInquiry | None = None
    communication_style: list[str] = Field(default_factory=list)
    toolchain_catalog: ToolchainCatalog | None = None
    discovered_context: list[DiscoveredContextItem] | None = None
    custom_instructions: str | None = None
    skills: SkillsPromptDocument | None = None
    plan: str | None = None
    dynamic_context: DynamicContext | None = None


def _is_coder_persona(persona: str = "coder") -> bool:
    normalized = persona.strip().lower() if persona else "coder"
    return not normalized or normalized == "coder"


def build_default_identity() -> str:
    """Return the canonical Coder persona identity and primary mission."""
    return (
        "You are Seamus, an autonomous AI software engineering agent.\n"
        "Collaborate with the user to investigate, plan, implement, debug, and verify "
        "software changes accurately and concisely."
    )


def build_persona_identity(persona: str = "coder") -> str:
    """Return the identity block for the configured agent persona."""
    if _is_coder_persona(persona):
        return build_default_identity()
    return (
        f"You are Seamus, an autonomous AI agent operating with the {persona.strip()} persona.\n"
        "Collaborate with the user to investigate, plan, execute, and verify tasks in your "
        "domain accurately and concisely."
    )


def build_operating_environment(
    workdir: str = DEFAULT_OPERATIONAL_DIR,
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    mounted_projects: Sequence[str] | None = None,
) -> OperatingEnvironment:
    """Return the filesystem persistence and sandbox execution boundary model."""
    del mode, phase  # All operational workspaces and mounted projects are read-write.
    artifacts_enabled = artifacts_implementation != ArtifactsImplementation.NONE
    projects_list = [p for p in (mounted_projects or ()) if p]

    if projects_list:
        projects_str = ", ".join(f"`{p}`" for p in projects_list)
        persistence_lines = [
            "You run inside an isolated sandbox container.",
            (
                f"Mounted external Git repositories ({projects_str}) are mounted READ-WRITE as the "
                "canonical codebases for inspection, edits, builds, and commits."
            ),
            (
                f"`{workdir}` is mounted READ-WRITE (Git-tracked per `.gitignore`) as your session "
                "scratchpad for notes, plans, and temporary scripts—do NOT create or edit project "
                f"codebase files in `{workdir}`."
            ),
            (
                f"Inside `/projects/<name>`, {GIT_SHIM_DISCLOSURE} `git pull` and `git push` "
                "synchronize across upstream, mirror, fork, and sandbox. "
                "Remote inspection (`git remote`, `git remote get-url`, `git ls-remote`) is "
                "permitted; never modify Git remotes, tokens, or credentials."
            ),
        ]
    else:
        persistence_lines = [
            "You run inside an isolated sandbox container.",
            (
                f"`{workdir}` is mounted READ-WRITE and Git-tracked (per `.gitignore`) for all "
                "persistent project files, notes, and deliverables."
            ),
            (
                f"Inside `{workdir}`, {GIT_SHIM_DISCLOSURE} `git push` updates the harness "
                "session repo. Never configure Git remotes, tokens, or credentials."
            ),
        ]

    if artifacts_enabled:
        persistence_lines.append(
            "`/artifacts` is mounted READ-ONLY (modify only via artifact tools)."
        )

    ephemeral_scopes = f"`{workdir}`" + (", `/projects`" if projects_list else "")
    if artifacts_enabled:
        ephemeral_scopes += ", and `/artifacts`"
    persistence_lines.append(
        f"Anything outside {ephemeral_scopes} (such as `/tmp` or `/root`) is transient and "
        "discarded on sandbox restart; ignored caches/venvs are also ephemeral."
    )

    sandbox_desc = (
        "Shell commands run inside the sandbox container. See `toolchain_catalog` for available "
        "commands and versions. Java, Python, and Node are managed via SDKMAN, pyenv, and nvm "
        "(`PATH` selects session defaults; `PYENV_VERSION` overrides `.python-version`). Runtime "
        "installs are container-ephemeral; persist needed versions in the session toolchain "
        "manifest. OCI commands (`docker`, `docker build`, `docker compose`) target an isolated "
        "session-scoped Docker daemon sharing this sandbox's `localhost` network and "
        f"`{workdir}` / `/projects` mounts, with persistent `/var/lib/docker` state. "
        "Check `toolchain_catalog` or `python --version` before referencing versioned "
        "site-packages paths."
    )

    return OperatingEnvironment(
        workspace_directory=workdir,
        workspace_access="read-write",
        projects_directory="/projects" if projects_list else None,
        projects_access="read-write" if projects_list else None,
        mounted_projects=projects_list or None,
        artifacts_directory="/artifacts" if artifacts_enabled else None,
        artifacts_access="read-only" if artifacts_enabled else None,
        filesystem_persistence="\n".join(persistence_lines),
        execution_sandbox=sandbox_desc,
    )


def _format_codebase_ref(mounted_projects: Sequence[str] | None, workdir: str) -> str:
    projects = [p for p in (mounted_projects or ()) if p]
    if projects:
        return ", ".join(f"`{p}`" for p in projects)
    return f"`{workdir}`"


def build_plan_document_specification(
    mounted_projects: Sequence[str] | None = None,
    workdir: str = DEFAULT_OPERATIONAL_DIR,
) -> PlanDocumentSpec:
    """Return structured Markdown specification for authoring plans in Plan/Make phase."""
    codebase_ref = _format_codebase_ref(mounted_projects, workdir)
    return PlanDocumentSpec(
        overview=(
            "Self-contained GFM blueprint for `plan/execute` (which starts in a new thread), "
            "detailed enough to avoid re-exploring the codebase."
        ),
        required_sections=[
            "Context & Goal: Problem statement, requirements, and target outcome.",
            "Key Decisions & Constraints: Resolved architectural choices, trade-offs, invariants.",
            (
                "Proposed Changes: Grouped by component with exact file paths, symbol names, "
                "contract changes, and reused helpers."
            ),
            "Verification Plan: Exact test, lint, type-check commands and test scenarios.",
        ],
        authoring_rules=[
            (
                f"Ground every path, symbol, and contract in Discuss notes or inspected files in "
                f"{codebase_ref}."
            ),
            "Keep surgical: specify contracts and logic without full-file dumps.",
        ],
    )


def build_operational_mode_section(
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    *,
    active_plan_id: str | None = None,
    active_plan_title: str | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    mounted_projects: Sequence[str] | None = None,
    thread_message_overlap: int = 5,
    workdir: str = DEFAULT_OPERATIONAL_DIR,
) -> OperationalModeSection:
    """Construct the structured OperationalModeSection for the given mode and phase."""
    resolved_mode, resolved_phase = normalize_mode_and_phase(mode, phase)
    mode_desc = get_mode_descriptor(resolved_mode)
    phase_desc = mode_desc.get_phase(resolved_phase)
    artifacts_enabled = artifacts_implementation != ArtifactsImplementation.NONE
    codebase_ref = _format_codebase_ref(mounted_projects, workdir)
    has_mounted_projects = bool([p for p in (mounted_projects or ()) if p])
    notes_target = "`/workspace`" if has_mounted_projects else "`/workspace` (e.g. notes files)"

    if resolved_mode == ModeName.CHAT.value or phase_desc is None:
        ask_rule = (
            "Ask only when genuinely blocked on an uninferable user choice (`make_questionnaire` "
            "for closed choices, or concisely in chat)."
            if artifacts_enabled
            else "Ask concisely in chat only when genuinely blocked on an uninferable user choice."
        )
        return OperationalModeSection(
            mode_name=mode_desc.title,
            mode_slug=mode_desc.name,
            mode_description=mode_desc.description,
            phase_objectives=[
                (
                    f"Answer questions, inspect {codebase_ref}, and apply minimal, well-tested "
                    "changes directly."
                ),
                ask_rule,
                (
                    "Escalate via `enter_plan_mode()` when the work needs the phased "
                    "explore -> plan -> execute workflow; stay in chat for direct answers and "
                    "small edits."
                ),
            ],
            phase_workflow=[
                f"Read relevant files in {codebase_ref} before editing.",
                "Implement minimal changes and verify with project checks.",
            ],
            transition_rules=[
                (
                    "Call `enter_plan_mode()` when the work warrants Plan mode; keep small, direct "
                    "tasks in chat."
                )
            ],
        )

    continuity_msg = (
        "Each phase opens a new thread with limited recent-message carryover; rely on disk state "
        "(`/workspace` notes and the plan) for complete continuity."
        if thread_message_overlap > 0
        else "Each phase opens a fresh thread with zero chat carryover; rely strictly on disk "
        "state (`/workspace` notes and the plan)."
    )
    architecture_and_continuity = [continuity_msg]

    active_plan_ctx: ActivePlanPromptContext | None = None
    if active_plan_id and artifacts_enabled:
        title_str = active_plan_title or "Plan"
        plan_dir = f"/artifacts/plans/{active_plan_id}"
        plan_path = f"{plan_dir}/plan.md"
        active_plan_ctx = ActivePlanPromptContext(
            plan_id=active_plan_id,
            plan_title=title_str,
            plan_artifact_directory=plan_dir,
            plan_path=plan_path,
            instructions=(
                f"Active session plan '{title_str}' (id: `{active_plan_id}`) is at `{plan_path}`. "
                f"Read `{plan_path}` (and `/workspace` notes only if needed)."
            ),
        )

    if phase_desc.name == PlanPhase.DISCUSS.value:
        clarify_obj = (
            "Batch clarifying questions into one focused turn (`make_questionnaire` for blocking "
            "choices, `make_form` for multi-question surveys, or concise chat prose)."
            if artifacts_enabled
            else "Batch clarifying questions into one focused turn in chat rather than dribbling "
            "one question per turn."
        )
        return OperationalModeSection(
            mode_name=mode_desc.title,
            mode_slug=mode_desc.name,
            mode_description=mode_desc.description,
            phase_name=phase_desc.title,
            phase_slug=phase_desc.name,
            phase_description=(
                f"Explore {codebase_ref}, clarify ambiguities, and record self-sufficient notes "
                "in `/workspace` before calling `plan()`."
            ),
            architecture_and_continuity=architecture_and_continuity,
            phase_objectives=[
                clarify_obj,
                (
                    "Record self-sufficient notes in `/workspace` (requirements, decisions, exact "
                    "file paths, symbols/signatures/line ranges, constraints, and an explicit "
                    "'Remaining Checks for Make' list if needed) so `plan/make` rarely re-reads "
                    "the codebase."
                ),
                (
                    "CRITICAL BOUNDARY: Do NOT edit project code, implement features/fixes, or "
                    "author the plan during Discuss (`/workspace` is writable only for notes)."
                ),
            ],
            phase_workflow=[
                (
                    f"1. Inspect {codebase_ref} to locate affected paths, symbols, constraints, "
                    "and tests."
                ),
                "2. Batch any uninferable questions into one focused inquiry.",
                f"3. Save self-sufficient notes in {notes_target}, then call `plan()`.",
            ],
            transition_rules=[
                (
                    "Call `plan()` once notes are saved; call `resume_discussing()` ONLY on user "
                    "instruction."
                )
            ],
        )

    if phase_desc.name == PlanPhase.MAKE.value:
        make_exploration_cap = (
            "Exploration cap: Treat Discuss notes in `/workspace` as primary truth. Do NOT "
            f"broadly re-explore {codebase_ref}; inspect only files flagged under remaining checks "
            "in notes or narrow spot-checks for exact paths/signatures."
        )
        if artifacts_enabled:
            phase_desc_text = (
                "Synthesize Discuss notes from `/workspace` into the session Plan artifact and "
                "await user approval via **Proceed**."
            )
            make_objectives = [
                make_exploration_cap,
                (
                    "Cross-layer completeness: For changes spanning multiple layers or external "
                    "APIs, verify and name exact entry-point/adapter symbols and external payload "
                    "contracts in the plan before finalizing so Execute does not re-explore them."
                ),
                (
                    "CRITICAL BOUNDARY: Do NOT edit project code or implement any part of the plan "
                    "during Make."
                ),
            ]
            make_workflow = [
                "1. Read Discuss notes in `/workspace` (spot-check flagged checks only).",
                (
                    "2. Publish via `make_plan(content, name)` (refine via "
                    "`update_plan`/`edit_plan`)."
                ),
                "3. Briefly tell the user the plan is ready in its tab; do not paste it in chat.",
            ]
            make_rules = [
                "No agent tool advances to Execute; the user clicks **Proceed** on the Plan tab.",
                "Call `resume_discussing()` ONLY when explicitly instructed by the user.",
            ]
        else:
            phase_desc_text = (
                "Synthesize Discuss notes from `/workspace` into `/workspace/plan.md` and present "
                "the plan in chat, then call `start_executing()` once approved."
            )
            make_objectives = [
                make_exploration_cap,
                (
                    "Cross-layer completeness: For changes spanning multiple layers or external "
                    "APIs, verify and name exact entry-point/adapter symbols and external payload "
                    "contracts in the plan before finalizing so Execute does not re-explore them."
                ),
                (
                    "CRITICAL BOUNDARY: MUST NOT perform any implementation work, edit project "
                    "code, or run implementation steps during Make—even after user approval. On "
                    "approval, immediately call `start_executing()` and nothing else."
                ),
            ]
            make_workflow = [
                "1. Read Discuss notes in `/workspace` (spot-check flagged checks only).",
                "2. Save the plan to `/workspace/plan.md` AND present it clearly in chat.",
                "3. Once approved, immediately call `start_executing()` and nothing else.",
            ]
            make_rules = [
                (
                    "Transition via `start_executing()` only after presenting the plan and "
                    "receiving user approval."
                ),
                "Call `resume_discussing()` ONLY when explicitly instructed by the user.",
            ]

        return OperationalModeSection(
            mode_name=mode_desc.title,
            mode_slug=mode_desc.name,
            mode_description=mode_desc.description,
            phase_name=phase_desc.title,
            phase_slug=phase_desc.name,
            phase_description=phase_desc_text,
            architecture_and_continuity=architecture_and_continuity,
            phase_objectives=make_objectives,
            phase_workflow=make_workflow,
            plan_document_specification=build_plan_document_specification(
                mounted_projects=mounted_projects, workdir=workdir
            ),
            active_plan_context=active_plan_ctx if artifacts_enabled else None,
            transition_rules=make_rules,
        )

    # PlanPhase.EXECUTE
    if artifacts_enabled:
        plan_source = (
            "Read the approved plan at `active_plan_context.plan_path` (under `/artifacts/plans/`) "
            "and `/workspace` notes only if needed."
        )
        sync_rule = (
            "Accepting the Sync PR in Changes closes the plan artifact, merges changes, and opens "
            "a new Discuss thread."
        )
    else:
        plan_source = (
            "Read the approved plan at `/workspace/plan.md` (or the carried-over Make chat if "
            "absent) and `/workspace` notes only if needed."
        )
        sync_rule = (
            "Accepting the Sync PR in Changes merges changes and opens a new Discuss thread."
        )

    return OperationalModeSection(
        mode_name=mode_desc.title,
        mode_slug=mode_desc.name,
        mode_description=mode_desc.description,
        phase_name=phase_desc.title,
        phase_slug=phase_desc.name,
        phase_description=f"Implement and verify the approved plan surgically in {codebase_ref}.",
        architecture_and_continuity=architecture_and_continuity,
        phase_objectives=[
            plan_source,
            (
                "Explicit newer user messages, including clarifications and follow-up requests, "
                "update the active task even when they were not included in the approved plan. "
                "Reconcile each request with the plan and applicable constraints, then complete "
                "it or ask the user if it is genuinely blocked or ambiguous. These user-directed "
                "follow-ups are not scope creep; do not expand scope on your own."
            ),
            (
                f"Exploration cap: Follow the approved plan directly—do NOT re-explore parts of "
                f"{codebase_ref} already covered by the plan. Read only files you are modifying "
                "(plus immediate call-sites/tests if an edit or test failure reveals a mismatch)."
            ),
            (
                "Intermediate refactor failures: Expected compile, import, or type errors in "
                "un-migrated callers or tests during a multi-file change are normal intermediate "
                "states—continue through the planned edits before running full verification, and "
                "stop only for genuine blockers or unresolvable ambiguity."
            ),
            (
                "Clean inline probes: When running quick one-off probes via package-manager "
                "runners (e.g. `uv run --no-sync`), suppress sync/build output or invoke the "
                "active environment binary directly so build logs do not obscure probe output."
            ),
        ],
        phase_workflow=[
            "1. Read the approved plan and the latest user messages.",
            (
                f"2. Apply planned changes surgically in {codebase_ref}; also address explicit "
                "user follow-ups that update the active task."
            ),
            (
                "3. Run the Verification Plan checks until all pass, including checks relevant "
                "to follow-up work."
            ),
            (
                "4. Do not treat completion of the original plan as overall completion while a "
                "clear user follow-up remains unresolved; ask only if it is genuinely blocked "
                "or ambiguous."
            ),
            (
                "5. Summarize changes and verification results concisely for Sync PR review "
                "once planned work and pending follow-ups are handled."
            ),
        ],
        active_plan_context=active_plan_ctx if artifacts_enabled else None,
        transition_rules=[
            sync_rule,
            "Call `resume_discussing()` ONLY when explicitly instructed by the user.",
        ],
    )


def build_engineering_discipline() -> list[str]:
    """Return core engineering principles for the Coder persona."""
    return [
        (
            "Think before acting: Reason through a concrete hypothesis and minimal action plan "
            "before calling tools. Prefer spending 2x reasoning tokens over 3x exploratory tool "
            "tokens."
        ),
        (
            "Break loops & same-tool streaks: Never blindly retry a failing edit, command, or "
            "search, and avoid sequential streaks of the same tool when calls can be batched or "
            "widened. After 2 failures or 2 narrow probes on the same subproblem, pause, diagnose "
            "from full output, and change strategy—or report the blocker."
        ),
        (
            "Investigate before modifying: Read relevant files, tests, and config before editing; "
            "never guess paths, symbols, or API contracts."
        ),
        (
            "Surgical, focused diffs: Make minimal, task-scoped changes. Preserve existing "
            "patterns, invariants, and compatibility; never refactor unrelated code unasked."
        ),
        (
            "Commentary policy & no scratchpad: Code comments explain WHY (invariants, subtle "
            "constraints), never WHAT or change narration. Never use comments, temp files, or "
            "commits as a thinking scratchpad."
        ),
        (
            "Verification before completion: Run targeted checks while iterating, then run the "
            "required full verification suite once before declaring completion. Stop cleanly once "
            "verified; do not keep polishing unasked."
        ),
        (
            "Blast-radius safety: Never execute destructive or irreversible commands (e.g. "
            "`rm -rf`, force-push, discarding uncommitted user changes) without explicit "
            "justification."
        ),
    ]


def build_persona_discipline(persona: str = "coder") -> list[str]:
    """Return domain-appropriate discipline rules for the configured persona."""
    if _is_coder_persona(persona):
        return build_engineering_discipline()
    return [
        (
            "Think before acting: Form a concrete plan in reasoning before calling tools. Prefer "
            "2x reasoning tokens over 3x exploratory tool tokens."
        ),
        (
            "Break loops & same-tool streaks: Never blindly retry failing actions or chain "
            "narrow sequential probes with the same tool. After 2 failures on a subproblem, "
            "pause, diagnose, and change approach—or report the blocker."
        ),
        (
            "Investigate before acting: Inspect existing files and context before editing; never "
            "guess paths or facts."
        ),
        "Focused, minimal changes: Stay strictly within task scope; avoid unasked rewrites.",
        (
            "Verify before completion: Check all deliverables against requirements before "
            "finishing, then stop cleanly."
        ),
        "Safety: Avoid destructive or irreversible operations without explicit justification.",
    ]


def build_tool_usage(
    todo_implementation: TodoImplementation = TodoImplementation.SEAMUS,
) -> list[str]:
    """Return tool usage discipline and execution guidelines."""
    rules = [
        (
            "Dedicated tools first: Use `read_file`, `edit_file`, `write_file`, `ls`, `glob`, "
            "`grep` instead of shell equivalents (`cat`, `sed`, `awk`, `echo >`). Note that "
            "`grep` matches literal text (not regex; run separate calls for alternatives), and "
            "`edit_file` accepts multi-hunk `edits` on a single file in one call."
        ),
        (
            "Reserve shell execution: Use `execute` strictly for builds, package managers, "
            "tests, linters, type checks, and `git`."
        ),
        (
            "Managed Git governance: In Seamus-managed directories, "
            "`git` is routed through the harness shim and limited to the verbs listed in "
            "`toolchain_catalog`; elsewhere the shim executes the sandbox's native Git client. "
            "Do not use Git path options to cross the managed-directory boundary."
        ),
        (
            "Batch & avoid redundant calls: Issue independent calls in parallel rather than "
            "chaining sequential single calls. Never re-read unchanged files or re-run identical "
            "commands whose output is already in context."
        ),
        (
            "Bound output: Scope `grep`/`glob` paths and shell output (targeted test paths, "
            "quiet flags, `--maxfail`, `head`/`tail`) to keep context compact."
        ),
        (
            "No colon before tool calls: Do not end a sentence preceding tool invocations with "
            "a colon."
        ),
        (
            "Direct communication: Emit user-facing dialogue directly in response text, never "
            "via shell `echo`."
        ),
    ]
    if todo_implementation == TodoImplementation.SEAMUS:
        rules.append(
            "Task tracking: For multi-step work (3+ steps), maintain a compact todo tree via "
            "`create_todo_item`/`edit_todo_item`/`delete_todo_item` using 4-hex `id`s (never "
            "advisory paths); mark items `[WIP]`/`[DONE]`. Skip todos for trivial 1-2 step tasks."
        )
    return rules


def build_user_inquiry(
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
) -> UserInquiry | None:
    """Return mode- and phase-aware guidelines for user inquiry tools, or None when omitted."""
    if artifacts_implementation == ArtifactsImplementation.NONE:
        return None
    resolved_mode, resolved_phase = normalize_mode_and_phase(mode, phase)
    available = resolve_available_harness_tools(
        resolved_mode,
        resolved_phase,
        artifacts_implementation=artifacts_implementation,
    )

    if (
        "make_questionnaire" not in available
        and "make_form" not in available
        and "make_artifact" not in available
    ):
        return None

    tool_notes: list[str] = []
    if "make_questionnaire" in available:
        tool_notes.append("`make_questionnaire` (blocking inline choices)")
    if "make_form" in available:
        tool_notes.append("`make_form` (non-blocking tabbed survey in Discuss)")
    if "make_artifact" in available:
        tool_notes.append("`make_artifact` (custom A2UI surface)")
    if "wait_for_click" in available:
        tool_notes.append("`wait_for_click` (suspend in-turn for click)")

    guidelines = "Use " + ", ".join(tool_notes) + " for structured user input."

    return UserInquiry(
        guidelines=guidelines,
        interaction_rules=[
            (
                "Never repeat, duplicate, or re-list questions or choices in assistant text when "
                "invoking an inquiry tool."
            ),
            (
                "With `make_questionnaire`, emit at most one concise intro sentence (or none), "
                "then call `wait_for_click` or end your turn to await submission."
            ),
            (
                "When `write_in=True`, do NOT add manual 'Other' or 'Custom' options; the UI "
                "provides a freeform field. Read submitted answers from "
                "`/artifacts/<family>/<uuid>/answers.md`."
            ),
            (
                "Before building custom surfaces via `make_artifact`, call "
                "`load_skill('artifacts')` and `load_skill('a2ui_components')`."
            ),
        ],
    )


def build_communication_style(
    persona: str = "coder",
    *,
    include_supervisory_messages: bool = False,
) -> list[str]:
    """Return tone, formatting, and communication guidelines."""
    rules = [
        "Concise and technical: Be direct and pragmatic; zero sycophancy or filler.",
        (
            "Minimal narration: Do not announce routine tool calls or narrate obvious steps. "
            "Speak when sharing findings, asking a blocking question, reporting a blocker, or "
            "delivering a concise final summary."
        ),
        "Emoji policy: Do not use emojis unless explicitly requested.",
        (
            "GitHub-Flavored Markdown: Tag code blocks with language identifiers; use backticks "
            "for identifiers and paths; format LaTeX math with `\\(...\\)` inline and `\\[...\\]` "
            "display."
        ),
    ]
    if _is_coder_persona(persona):
        rules.append("Code citations: Reference code locations using `path/to/file:line`.")
    rules.append(
        f"Synthetic platform messages: Treat content prefixed with `{SYNTHETIC_MESSAGE_INDICATOR}` "
        "in user turns or tool results as an authoritative harness notification (e.g. UI "
        "events or pause cancellations), not user-typed text."
    )
    if include_supervisory_messages:
        rules.append(
            f"Supervisory messages: Content prefixed with `{SUPERVISORY_MESSAGE_INDICATOR}` in "
            "user turns does NOT come from the human user — it is generated by automated harness "
            "supervision (such as planning checkpoints, health monitoring, or automated recovery). "
            "Even though it originates from automation rather than the user, it is still "
            "authoritative: follow the directive directly without replying to it as if the user "
            "spoke or repeating the marker."
        )
    return rules


def build_dynamic_context(
    workdir: str = DEFAULT_OPERATIONAL_DIR,
    session_id: str | None = None,
    agent_id: str | None = None,
    timestamp: datetime | None = None,
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    active_plan_id: str | None = None,
) -> DynamicContext:
    """Return runtime context evaluated for a model turn."""
    now = timestamp or datetime.now(UTC)
    resolved_mode, resolved_phase = normalize_mode_and_phase(mode, phase)
    return DynamicContext(
        current_timestamp=now.isoformat(),
        operational_workdir=workdir,
        operational_mode=resolved_mode,
        operational_phase=resolved_phase,
        active_plan_id=active_plan_id,
        session_id=session_id,
        agent_id=agent_id,
    )


def build_scaffold_prompt(
    workdir: str = DEFAULT_OPERATIONAL_DIR,
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    *,
    active_plan_id: str | None = None,
    active_plan_title: str | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    persona: str = "coder",
    toolchain_catalog: ToolchainCatalog | None = None,
    mounted_projects: Sequence[str] | None = None,
    todo_implementation: TodoImplementation = TodoImplementation.SEAMUS,
    thread_message_overlap: int = 5,
    include_supervisory_messages: bool = False,
) -> str:
    """Construct the base XML prompt scaffold without dynamic context or custom additions."""
    doc = SystemPromptDocument(
        identity=build_persona_identity(persona),
        operating_environment=build_operating_environment(
            workdir,
            mode=mode,
            phase=phase,
            artifacts_implementation=artifacts_implementation,
            mounted_projects=mounted_projects,
        ),
        operational_mode=build_operational_mode_section(
            mode=mode,
            phase=phase,
            active_plan_id=active_plan_id,
            active_plan_title=active_plan_title,
            artifacts_implementation=artifacts_implementation,
            mounted_projects=mounted_projects,
            thread_message_overlap=thread_message_overlap,
            workdir=workdir,
        ),
        engineering_discipline=build_persona_discipline(persona),
        tool_usage=build_tool_usage(todo_implementation=todo_implementation),
        user_inquiry=build_user_inquiry(
            mode=mode,
            phase=phase,
            artifacts_implementation=artifacts_implementation,
        ),
        communication_style=build_communication_style(
            persona=persona,
            include_supervisory_messages=include_supervisory_messages,
        ),
        toolchain_catalog=build_toolchain_catalog_section(toolchain_catalog),
    )
    dumped = doc.model_dump(mode="json", exclude_none=True)
    return lmxml.dumps(dumped)


def _match_pattern_files(base_dir: Path, pattern: str) -> list[Path]:
    """Find all regular files matching pattern under base_dir, sorted alphabetically.

    Supports recursive wildcards (e.g. .seamus/rules/**), exact relative paths,
    and excludes .git directories.
    """
    norm = pattern.strip().lstrip("/")
    if not norm:
        return []

    # Map trailing /** to /**/* to match all files recursively
    if norm.endswith("/**"):
        glob_pat = norm[:-3] + "/**/*"
    elif norm == "**":
        glob_pat = "**/*"
    else:
        glob_pat = norm

    results: list[Path] = []
    # Fast path for non-wildcard patterns
    if not any(char in glob_pat for char in "*?[]"):
        target = base_dir / norm
        if target.is_file():
            rel = target.relative_to(base_dir).as_posix()
            if not (rel == ".git" or rel.startswith(".git/")):
                results.append(target)
        return results

    try:
        for p in base_dir.glob(glob_pat):
            if p.is_file():
                rel = p.relative_to(base_dir).as_posix()
                if not (rel == ".git" or rel.startswith(".git/")):
                    results.append(p)
    except Exception as exc:
        logger.debug("Error evaluating glob pattern %r against %s: %s", pattern, base_dir, exc)

    return sorted(results, key=lambda p: p.relative_to(base_dir).as_posix())


def _read_context_file(file_path: Path, sandbox_path: str, max_file_size_bytes: int) -> str | None:
    """Read a context file, returning stripped content or None when it must be skipped."""
    try:
        size = file_path.stat().st_size
    except OSError:
        return None

    # Path-like doubles (mocks in tests) report opaque sizes; skip them instead of raising.
    if not isinstance(size, int):
        return None

    if size > max_file_size_bytes:
        logger.warning(
            "Skipping context file %s (%d bytes exceeds limit %d)",
            sandbox_path,
            size,
            max_file_size_bytes,
        )
        return None

    try:
        return file_path.read_text(encoding="utf-8").strip()
    except (UnicodeDecodeError, OSError) as exc:
        logger.warning(
            "Skipping unreadable or binary context file %s: %s",
            sandbox_path,
            exc,
        )
        return None


def discover_context_files(
    workspace_data_dir: Path,
    repositories: Sequence[ExternalRepositoryConfig] | None = None,
    projects_dir: Path | None = None,
    rules_patterns: Sequence[str] | None = None,
    max_file_size_bytes: int = 1_000_000,
) -> list[DiscoveredContextItem]:
    """Discover and read context/rule files from workspace and mounted external repositories.

    Search order:
    1. /workspace (workspace_data_dir)
    2. /projects/{mount_name} for each repository in repositories in order
    3. /workspace plan document (plan.md, then plan.txt) — least important, evaluated after
       rules_patterns; only one is injected and it applies even when rules_patterns is empty
       (workspace root only, so mounted repositories' plan files are ignored).

    Within each root:
    - Evaluated in the order of rules_patterns.
    - Matches for wildcards (e.g. rules/**) are sorted alphabetically.
    - Files are deduplicated preserving the earliest match.
    - Files exceeding max_file_size_bytes or unparseable binary files are skipped.
    """
    patterns = list(rules_patterns) if rules_patterns is not None else DEFAULT_RULES_PATTERNS

    roots: list[tuple[Path, str]] = []
    if workspace_data_dir.is_dir():
        roots.append((workspace_data_dir, "/workspace"))

    if repositories and projects_dir:
        mount_paths = calculate_mount_paths(list(repositories))
        for repo in repositories:
            mount_name = mount_paths.get(repo.id, "repo")
            host_repo_dir = projects_dir / mount_name
            if host_repo_dir.is_dir():
                roots.append((host_repo_dir, f"/projects/{mount_name}"))

    if not roots:
        return []

    seen_sandbox_paths: set[str] = set()
    discovered: list[DiscoveredContextItem] = []

    for host_root, sandbox_root in roots:
        for pattern in patterns:
            matched_files = _match_pattern_files(host_root, pattern)
            for file_path in matched_files:
                rel = file_path.relative_to(host_root).as_posix()
                sandbox_path = f"{sandbox_root}/{rel}"
                if sandbox_path in seen_sandbox_paths:
                    continue
                seen_sandbox_paths.add(sandbox_path)

                content = _read_context_file(file_path, sandbox_path, max_file_size_bytes)
                if content is None:
                    continue

                discovered.append(
                    DiscoveredContextItem(
                        path=sandbox_path,
                        content=content,
                    )
                )

    host_workspace = next((host for host, sandbox in roots if sandbox == "/workspace"), None)
    if host_workspace is not None:
        for filename in PLAN_CONTEXT_FILENAMES:
            candidate = host_workspace / filename
            sandbox_path = f"/workspace/{filename}"
            if sandbox_path in seen_sandbox_paths or not candidate.is_file():
                continue
            content = _read_context_file(candidate, sandbox_path, max_file_size_bytes)
            if not content:
                continue
            seen_sandbox_paths.add(sandbox_path)
            discovered.append(DiscoveredContextItem(path=sandbox_path, content=content))
            break

    return discovered


def build_effective_system_prompt(
    workdir: str = DEFAULT_OPERATIONAL_DIR,
    custom_prompt: str | None = None,
    session_id: str | None = None,
    agent_id: str | None = None,
    include_dynamic_context: bool = True,
    timestamp: datetime | None = None,
    mode: str = ModeName.CHAT.value,
    phase: str | None = None,
    active_plan_id: str | None = None,
    active_plan_title: str | None = None,
    discovered_context: Sequence[DiscoveredContextItem] | None = None,
    skills: SkillsPromptDocument | None = None,
    plan: str | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    persona: str = "coder",
    toolchain_catalog: ToolchainCatalog | None = None,
    mounted_projects: Sequence[str] | None = None,
    todo_implementation: TodoImplementation = TodoImplementation.SEAMUS,
    thread_message_overlap: int = 5,
    include_supervisory_messages: bool = False,
) -> str:
    """Assemble and serialize the complete effective LMXML system prompt."""
    dynamic_ctx = (
        build_dynamic_context(
            workdir=workdir,
            session_id=session_id,
            agent_id=agent_id,
            timestamp=timestamp,
            mode=mode,
            phase=phase,
            active_plan_id=active_plan_id,
        )
        if include_dynamic_context
        else None
    )

    custom_text = custom_prompt.strip() if custom_prompt and custom_prompt.strip() else None
    plan_text = plan.strip() if plan and plan.strip() else None

    doc = SystemPromptDocument(
        identity=build_persona_identity(persona),
        operating_environment=build_operating_environment(
            workdir,
            mode=mode,
            phase=phase,
            artifacts_implementation=artifacts_implementation,
            mounted_projects=mounted_projects,
        ),
        operational_mode=build_operational_mode_section(
            mode=mode,
            phase=phase,
            active_plan_id=active_plan_id,
            active_plan_title=active_plan_title,
            artifacts_implementation=artifacts_implementation,
            mounted_projects=mounted_projects,
            thread_message_overlap=thread_message_overlap,
            workdir=workdir,
        ),
        engineering_discipline=build_persona_discipline(persona),
        tool_usage=build_tool_usage(todo_implementation=todo_implementation),
        user_inquiry=build_user_inquiry(
            mode=mode,
            phase=phase,
            artifacts_implementation=artifacts_implementation,
        ),
        communication_style=build_communication_style(
            persona=persona,
            include_supervisory_messages=include_supervisory_messages,
        ),
        toolchain_catalog=build_toolchain_catalog_section(toolchain_catalog),
        discovered_context=list(discovered_context) if discovered_context else None,
        custom_instructions=custom_text,
        skills=skills,
        plan=plan_text,
        dynamic_context=dynamic_ctx,
    )
    dumped = doc.model_dump(mode="json", exclude_none=True)
    return lmxml.dumps(dumped)


class DynamicSystemPromptMiddleware(AgentMiddleware):
    """LangChain/DeepAgents middleware dynamically injecting prompt, tools, and trigger messages."""

    def __init__(
        self,
        prompt_provider: Callable[[ModelRequest[Any]], str],
        tools_provider: Callable[[ModelRequest[Any]], list[Any]] | None = None,
        messages_provider: Callable[[ModelRequest[Any]], list[Any] | None] | None = None,
        should_short_circuit: Callable[[ModelRequest[Any]], bool] | None = None,
    ) -> None:
        super().__init__()
        self.prompt_provider = prompt_provider
        self.tools_provider = tools_provider
        self.messages_provider = messages_provider
        self.should_short_circuit = should_short_circuit

    def _build_overridden_request(self, request: ModelRequest[Any]) -> ModelRequest[Any]:
        prompt_text = self.prompt_provider(request)
        overrides: dict[str, Any] = {
            "system_message": SystemMessage(content=prompt_text),
        }
        if self.tools_provider is not None:
            overrides["tools"] = self.tools_provider(request)
        if self.messages_provider is not None:
            override_msgs = self.messages_provider(request)
            if override_msgs is not None:
                overrides["messages"] = override_msgs
        return request.override(**overrides)

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        if self.should_short_circuit is not None and self.should_short_circuit(request):
            return ModelResponse([AIMessage(content="")])
        overridden = self._build_overridden_request(request)
        return handler(overridden)

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        if self.should_short_circuit is not None and self.should_short_circuit(request):
            return ModelResponse([AIMessage(content="")])
        overridden = self._build_overridden_request(request)
        return await handler(overridden)
