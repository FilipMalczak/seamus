"""Inspector service extracting agent configuration, runtime parameters, and branch state."""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from deepagents.middleware.skills import SKILLS_SYSTEM_PROMPT, SkillMetadata, SkillsMiddleware
from deepagents.middleware.subagents import DEFAULT_GENERAL_PURPOSE_DESCRIPTION
from pydantic import BaseModel, Field, model_validator

from seamus.config.models import (
    ArtifactsImplementation,
    ExternalRepositoryConfig,
    InferenceFormat,
    SkillsImplementation,
    SubagentsImplementation,
    TodoImplementation,
    WebSearchImplementation,
)
from seamus.config.settings import get_system_settings_store, resolve_skill_path
from seamus.domain.entities import Agent, AgentStatus, Session, Thread
from seamus.domain.modes import ALL_HARNESS_TOOLS, resolve_available_harness_tools
from seamus.domain.resolution import resolve_session, resolve_thread
from seamus.harness.artifacts import PlanBuilder
from seamus.harness.health import HealthSnapshot, SessionHealthSupervisor
from seamus.harness.prompt import (
    ActiveSkillPromptItem,
    AvailableSkillPromptItem,
    SkillsPromptDocument,
    build_effective_system_prompt,
    build_scaffold_prompt,
    discover_context_files,
)
from seamus.harness.runner import (
    SEAMUS_WRITE_TODOS_SYSTEM_PROMPT,
    ReasoningChatOpenAI,
    SessionAgentRunner,
    get_runner_registry,
)
from seamus.harness.sandbox import BUNDLED_SKILLS_DIR, get_sandbox_settings
from seamus.harness.skills import discover_session_skills, parse_skill_markdown
from seamus.harness.steerable import (
    SteerableResponse,
    get_steerable_registry,
)
from seamus.harness.store import get_harness_store
from seamus.harness.web_search import (
    WEB_SEARCH_TOOL_NAMES,
    get_web_search_tools,
)
from seamus.persistence import (
    calculate_mount_paths,
    derive_project_id,
    get_external_repo_manager,
    get_workspace_manager,
)
from seamus.providers import Modality, ModelModalities, get_provider
from seamus.providers.openrouter import _parse_modalities
from seamus.providers.steerable import STEERABLE_MODALITIES

logger = logging.getLogger(__name__)

SANDBOX_TOOL_NAMES = frozenset(
    {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute"}
)


@dataclass(frozen=True)
class InspectDirs:
    """Workspace directories to read when the caller restores them itself.

    Archived sessions live in a read-only clone cache with different paths, so inspection
    accepts explicit directories instead of deriving them from the workspace manager.
    """

    data_dir: Path
    artifacts_dir: Path
    projects_dir: Path | None = None


class ToolLabelInfo(BaseModel):
    """Semantic label and display color assigned to a tool."""

    title: str
    color: str


_TOOL_LABELING_CACHE: tuple[dict[str, ToolLabelInfo], dict[str, list[str]]] | None = None


def get_tool_labeling() -> tuple[dict[str, ToolLabelInfo], dict[str, list[str]]]:
    """Load and cache tool labeling configuration from tool_labeling.json."""
    global _TOOL_LABELING_CACHE
    if _TOOL_LABELING_CACHE is None:
        resource_path = Path(__file__).parent / "resources" / "tool_labeling.json"
        try:
            with open(resource_path, encoding="utf-8") as f:
                data = json.load(f)
            labels = {
                lbl["title"]: ToolLabelInfo(title=lbl["title"], color=lbl["color"])
                for lbl in data.get("labels", [])
                if "title" in lbl and "color" in lbl
            }
            tools = data.get("tools", {})
            _TOOL_LABELING_CACHE = (labels, tools)
        except Exception:
            logger.exception("Failed to load tool_labeling.json resource")
            _TOOL_LABELING_CACHE = ({}, {})
    return _TOOL_LABELING_CACHE


def get_tool_labels(name: str) -> list[ToolLabelInfo]:
    """Retrieve all assigned semantic labels for a tool by name."""
    labels_dict, tools_dict = get_tool_labeling()
    titles = tools_dict.get(name, [])
    return [labels_dict[t] for t in titles if t in labels_dict]


def categorize_tool(name: str) -> str:
    """Return taxonomy category for a tool by name."""
    lbls = get_tool_labels(name)
    if lbls:
        return lbls[0].title.capitalize()
    return "Custom"


class ToolInspectInfo(BaseModel):
    """Information about an available tool."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    backend: str = "opensandbox"
    category: str = "Sandbox"
    labels: list[ToolLabelInfo] = Field(default_factory=list)
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _default_labels_and_category(cls, data: Any) -> Any:
        if isinstance(data, dict):
            name = str(data.get("name", ""))
            if "labels" not in data or not data["labels"]:
                data["labels"] = [lbl.model_dump() for lbl in get_tool_labels(name)]
            if "category" not in data or not data["category"]:
                lbls = data.get("labels", [])
                if lbls and isinstance(lbls[0], dict) and "title" in lbls[0]:
                    data["category"] = lbls[0]["title"].capitalize()
                else:
                    data["category"] = "Custom"
        return data


class TodoInspectItem(BaseModel):
    """Information about a task todo item."""

    id: str | None = None
    content: str
    status: str = "pending"
    parent_id: str | None = None
    path: str | None = None
    depth: int = 0


class SkillInspectInfo(BaseModel):
    """Information about a discovered filesystem skill."""

    name: str
    description: str = ""
    origin_layer: str
    sandbox_path: str
    host_path: str | None = None
    content: str = ""
    active: bool = True
    loaded: bool = False
    allowed_tools: list[str] = Field(default_factory=list)


class SubAgentInspectInfo(BaseModel):
    """Information about a configured subagent."""

    name: str
    description: str
    subagent_type: str | None = None
    model: str | None = None


class MountedRepoInspectInfo(BaseModel):
    """Information about a mounted external Git repository."""

    id: str
    mount_path: str
    url: str
    branch: str
    project_id: str = ""
    gitea_repo_name: str | None = None
    gitea_repo_url: str | None = None
    credential: "CredentialInspectInfo | None" = None


class GitInspectInfo(BaseModel):
    """Git branch, commit, and remote Gitea repository information."""

    branch: str
    commit_sha: str | None = None
    commit_message: str | None = None
    commit_time: str | None = None
    repo_name: str
    gitea_url: str | None = None


class CredentialInspectInfo(BaseModel):
    """Credential reference and health status for an inference provider."""

    id: str
    type: str
    status: str
    reason: str | None = None


class InferenceInspectInfo(BaseModel):
    """Model and inference runtime configuration."""

    model_name: str
    model_url: str | None = None
    provider: str = ""
    format: str
    base_url: str
    requires_model_identifier: bool = True
    credential: CredentialInspectInfo | None = None
    modalities: ModelModalities = Field(default_factory=ModelModalities)


class PromptInspectInfo(BaseModel):
    """Decomposed system prompt information."""

    composite: str
    scaffold: str
    custom: str


class MessageHistoryItem(BaseModel):
    """Human-readable conversation message turn."""

    id: str | None = None
    role: str
    content: str | None = None
    reasoning: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class HistoryInspectInfo(BaseModel):
    """Message history and execution trajectory summary."""

    message_count: int
    checkpoint_step: int
    messages: list[MessageHistoryItem] = Field(default_factory=list)


class WorkspaceInspectInfo(BaseModel):
    """Agent operational workspace and file footprint."""

    operational_dir: str = "/workspace"
    files: list[str] = Field(default_factory=list)


class PlanDocumentInspectInfo(BaseModel):
    """Plan document rendered for the Planning inspector tab."""

    path: str
    format: Literal["markdown", "text"]
    content: str | None = None
    oversized: bool = False
    size_bytes: int | None = None


class SteerableInspectInfo(BaseModel):
    """Runtime state of a single steerable model instance."""

    instance_id: str
    role: str
    strategy: str
    default_response: str
    wait_timeout: float
    pending_count: int = 0
    known_tools: list[str] = Field(default_factory=list)
    responses: list[SteerableResponse] = Field(default_factory=list)


class AttemptInspectInfo(BaseModel):
    """Inspector summary of an execution Attempt inside a session."""

    id: UUID
    index: int
    parent_attempt_id: UUID | None = None
    status: str
    trigger: str
    trigger_reason: str | None = None
    failure_reason: str | None = None
    tip_commit: str | None = None
    thread_count: int = 1


class UsageBucketInfo(BaseModel):
    """Aggregated token and cost bucket grouped by `(role, cost_source)`."""

    role: str
    cost_source: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    call_count: int = 0


class UsageTotalsInfo(BaseModel):
    """Aggregated token usage and USD cost totals for a single scope."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float | None = None
    call_count: int = 0
    cost_sources: list[str] = Field(default_factory=list)
    buckets: list[UsageBucketInfo] = Field(default_factory=list)


class UsageBreakdownInfo(BaseModel):
    """Session usage breakdown grouped by `(model, role, cost_source)`."""

    model: str
    role: str
    cost_source: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    call_count: int = 0


class UsageInspectInfo(BaseModel):
    """Multi-scope LLM token-usage and monetary cost inspection report."""

    currency: str = "USD"
    thread: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    attempt: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    attempt_chain: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    session: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    session_excluding_daemons: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    daemons: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    agent: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    agent_including_archived: UsageTotalsInfo = Field(default_factory=UsageTotalsInfo)
    by_model: list[UsageBreakdownInfo] = Field(default_factory=list)


def _aggregate_usage_buckets(buckets: Sequence[UsageBucketInfo]) -> UsageTotalsInfo:
    input_tokens = sum(b.input_tokens for b in buckets)
    output_tokens = sum(b.output_tokens for b in buckets)
    cached_input_tokens = sum(b.cached_input_tokens for b in buckets)
    reasoning_tokens = sum(b.reasoning_tokens for b in buckets)
    call_count = sum(b.call_count for b in buckets)
    costs = [b.cost_usd for b in buckets if b.cost_usd is not None]
    total_cost = round(sum(costs), 8) if costs else None
    sources = sorted({b.cost_source for b in buckets})
    return UsageTotalsInfo(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        reasoning_tokens=reasoning_tokens,
        total_tokens=input_tokens + output_tokens,
        cost_usd=total_cost,
        call_count=call_count,
        cost_sources=sources,
        buckets=list(buckets),
    )


def build_usage_inspect_info(report_data: Mapping[str, Any]) -> UsageInspectInfo:
    """Convert raw SQL bucket mappings from ``get_usage_report`` into ``UsageInspectInfo``."""

    def _parse_buckets(key: str) -> list[UsageBucketInfo]:
        raw_list = report_data.get(key) or []
        return [UsageBucketInfo.model_validate(item) for item in raw_list]

    session_buckets = _parse_buckets("session")
    by_model_raw = report_data.get("by_model") or []
    return UsageInspectInfo(
        currency="USD",
        thread=_aggregate_usage_buckets(_parse_buckets("thread")),
        attempt=_aggregate_usage_buckets(_parse_buckets("attempt")),
        attempt_chain=_aggregate_usage_buckets(_parse_buckets("attempt_chain")),
        session=_aggregate_usage_buckets(session_buckets),
        session_excluding_daemons=_aggregate_usage_buckets(
            [b for b in session_buckets if b.role != "daemon"]
        ),
        daemons=_aggregate_usage_buckets([b for b in session_buckets if b.role == "daemon"]),
        agent=_aggregate_usage_buckets(_parse_buckets("agent")),
        agent_including_archived=_aggregate_usage_buckets(
            _parse_buckets("agent_including_archived")
        ),
        by_model=[UsageBreakdownInfo.model_validate(item) for item in by_model_raw],
    )


class BudgetRuleInspectInfo(BaseModel):
    """Per-rule enforced counter and latch state for the inspector budget card."""

    rule_id: str
    scope: str
    mode: str | None = None
    unit: str
    limit: float
    counter: float
    fraction: float
    thresholds_fired: list[float] = Field(default_factory=list)
    latched: bool = False
    suspended: bool = False


class BudgetInspectInfo(BaseModel):
    """Session spend-budget inspection block."""

    rules: list[BudgetRuleInspectInfo] = Field(default_factory=list)
    spend_total_usd: float | None = None
    allowance_offset_usd: float = 0.0
    exhausted: bool = False
    disabled: bool = False
    unavailable_cost_calls: int = 0
    on_exhausted: str = "pause"
    when_over_budget: str = "nothing"


class ChatSupervisorInspectInfo(BaseModel):
    """Chat-mode intent supervision state as of the latest checkpoint."""

    prompt: str | None = None
    status: str | None = None
    goal_summary: str = ""
    change_reason: str = ""
    next_check: str | None = None
    adjustment_pct: int = 0
    last_directive: str | None = None
    assessment: str | None = None
    issue_summary: str = ""
    inference_count: int = 0
    prep_inference_count: int | None = None


class AgentInspectReport(BaseModel):
    """Consolidated agent inspection report as of the latest inference run."""

    agent_id: UUID
    agent_name: str | None = None
    session_id: UUID
    session_name: str | None = None
    head_attempt_id: UUID | None = None
    attempt_count: int = 1
    attempts: list[AttemptInspectInfo] = Field(default_factory=list)
    thread_id: UUID
    thread_name: str | None = None
    status: AgentStatus
    git: GitInspectInfo
    inference: InferenceInspectInfo
    prompts: PromptInspectInfo
    tools: list[ToolInspectInfo] = Field(default_factory=list)
    todos: list[TodoInspectItem] = Field(default_factory=list)
    todo_implementation: TodoImplementation = TodoImplementation.DEEPAGENTS
    skills: list[SkillInspectInfo] = Field(default_factory=list)
    skills_implementation: SkillsImplementation = SkillsImplementation.DEEPAGENTS
    web_search: WebSearchImplementation = WebSearchImplementation.DUCKDUCKGO
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS
    subagents: list[SubAgentInspectInfo] = Field(default_factory=list)
    mounted_repositories: list[MountedRepoInspectInfo] = Field(default_factory=list)
    history: HistoryInspectInfo
    workspace: WorkspaceInspectInfo
    plan_document: PlanDocumentInspectInfo | None = None
    steerable_models: list[SteerableInspectInfo] = Field(default_factory=list)
    native_git_shadow_warning: str | None = None
    usage: UsageInspectInfo | None = None
    health: HealthSnapshot | None = None
    chat_supervision: ChatSupervisorInspectInfo | None = None
    budget: BudgetInspectInfo | None = None


_CACHED_DEFAULT_TOOLS: list[ToolInspectInfo] | None = None


def extract_tools_from_graph(graph: Any) -> list[ToolInspectInfo]:
    """Extract tool names, descriptions, and JSON argument schemas from a compiled agent graph."""
    if graph is None or not hasattr(graph, "nodes"):
        return get_default_tools_inspect_info()

    tools_node = graph.nodes.get("tools")
    if tools_node is None:
        return get_default_tools_inspect_info()

    bound = getattr(tools_node, "bound", None)
    tools_dict: dict[str, Any] = (
        getattr(bound, "tools_by_name", None) or getattr(bound, "_tools_by_name", None) or {}
    )

    if not tools_dict:
        return get_default_tools_inspect_info()

    results: list[ToolInspectInfo] = []
    for name in sorted(tools_dict.keys()):
        tool = tools_dict[name]
        desc = getattr(tool, "description", "") or ""
        params: dict[str, Any] = {}
        args_schema = getattr(tool, "args_schema", None)
        if args_schema is not None and hasattr(args_schema, "model_json_schema"):
            try:
                params = args_schema.model_json_schema()
            except Exception:
                params = {}
        elif hasattr(tool, "args") and isinstance(tool.args, dict):
            params = tool.args

        backend = (
            "opensandbox"
            if name in SANDBOX_TOOL_NAMES
            else ("web" if name in WEB_SEARCH_TOOL_NAMES else "harness")
        )
        results.append(
            ToolInspectInfo(
                name=name,
                description=desc,
                parameters=params,
                backend=backend,
            )
        )
    return results


def get_default_tools_inspect_info() -> list[ToolInspectInfo]:
    """Return default DeepAgents tool suite inspect definitions (cached)."""
    global _CACHED_DEFAULT_TOOLS
    if _CACHED_DEFAULT_TOOLS is not None:
        return _CACHED_DEFAULT_TOOLS

    try:
        from deepagents import create_deep_agent
        from langchain_core.tools import StructuredTool
        from pydantic import SecretStr

        from seamus.harness.runner import (
            EditPlanInput,
            EnterPlanModeInput,
            MakeArtifactInput,
            MakeFormInput,
            MakePlanInput,
            MakeQuestionnaireInput,
            PlanTransitionInput,
            ResumeDiscussingInput,
            SeamusTodoListMiddleware,
            StartExecutingInput,
            UpdatePlanInput,
            WaitForClickInput,
        )
        from seamus.harness.todos import (
            CreateTodoItemInput,
            DeleteTodoItemInput,
            EditTodoItemInput,
        )

        dummy_tools = [
            StructuredTool.from_function(
                name="make_artifact",
                description="Create a new atomic A2UI renderable artifact.",
                func=lambda *args, **kwargs: "OK",
                args_schema=MakeArtifactInput,
            ),
            StructuredTool.from_function(
                name="make_questionnaire",
                description="Create an atomic questionnaire artifact.",
                func=lambda *args, **kwargs: "OK",
                args_schema=MakeQuestionnaireInput,
            ),
            StructuredTool.from_function(
                name="make_form",
                description="Create an atomic non-blocking form artifact.",
                func=lambda *args, **kwargs: "OK",
                args_schema=MakeFormInput,
            ),
            StructuredTool.from_function(
                name="wait_for_click",
                description="Suspend agent execution until the user clicks an active button.",
                func=lambda *args, **kwargs: "OK",
                args_schema=WaitForClickInput,
            ),
            StructuredTool.from_function(
                name="plan",
                description=(
                    "Transition the session from the Discuss phase to the Make phase "
                    "in a new thread."
                ),
                func=lambda *args, **kwargs: "OK",
                args_schema=PlanTransitionInput,
            ),
            StructuredTool.from_function(
                name="start_executing",
                description=(
                    "Transition the session from the Make phase to the Execute phase "
                    "in a new thread when artifacts are disabled."
                ),
                func=lambda *args, **kwargs: "OK",
                args_schema=StartExecutingInput,
            ),
            StructuredTool.from_function(
                name="make_plan",
                description=(
                    "Create the session's Markdown implementation plan artifact in a dedicated tab."
                ),
                func=lambda *args, **kwargs: "OK",
                args_schema=MakePlanInput,
            ),
            StructuredTool.from_function(
                name="update_plan",
                description=(
                    "Overwrite the full Markdown content of the active session plan artifact."
                ),
                func=lambda *args, **kwargs: "OK",
                args_schema=UpdatePlanInput,
            ),
            StructuredTool.from_function(
                name="edit_plan",
                description="Perform an exact string replacement on the active session plan.",
                func=lambda *args, **kwargs: "OK",
                args_schema=EditPlanInput,
            ),
            StructuredTool.from_function(
                name="resume_discussing",
                description=(
                    "Close any active session plan and open a new thread back in the Discuss phase."
                ),
                func=lambda *args, **kwargs: "OK",
                args_schema=ResumeDiscussingInput,
            ),
            StructuredTool.from_function(
                name="enter_plan_mode",
                description=("Transition the session from Chat to Plan/Discuss in a new thread."),
                func=lambda *args, **kwargs: "OK",
                args_schema=EnterPlanModeInput,
            ),
            StructuredTool.from_function(
                name="create_todo_item",
                description="Create a new task item in your active plan.",
                func=lambda *args, **kwargs: "OK",
                args_schema=CreateTodoItemInput,
            ),
            StructuredTool.from_function(
                name="edit_todo_item",
                description="Update or move an existing task item.",
                func=lambda *args, **kwargs: "OK",
                args_schema=EditTodoItemInput,
            ),
            StructuredTool.from_function(
                name="delete_todo_item",
                description="Delete a task item and all of its subtasks.",
                func=lambda *args, **kwargs: "OK",
                args_schema=DeleteTodoItemInput,
            ),
            *get_web_search_tools(),
        ]

        dummy_llm = ReasoningChatOpenAI(
            model="dummy",
            api_key=SecretStr("dummy"),
            base_url="https://dummy.local/v1",
        )
        dummy_graph = create_deep_agent(
            model=dummy_llm,
            tools=dummy_tools,
            middleware=[SeamusTodoListMiddleware()],
        )
        tools_node = dummy_graph.nodes.get("tools")
        bound = getattr(tools_node, "bound", None)
        tools_dict = (
            getattr(bound, "tools_by_name", None) or getattr(bound, "_tools_by_name", None) or {}
        )
        extracted: list[ToolInspectInfo] = []
        for name in sorted(tools_dict.keys()):
            tool = tools_dict[name]
            desc = getattr(tool, "description", "") or ""
            params: dict[str, Any] = {}
            args_schema = getattr(tool, "args_schema", None)
            if args_schema is not None and hasattr(args_schema, "model_json_schema"):
                try:
                    params = args_schema.model_json_schema()
                except Exception:
                    params = {}
            backend = (
                "opensandbox"
                if name in SANDBOX_TOOL_NAMES
                else ("web" if name in WEB_SEARCH_TOOL_NAMES else "harness")
            )
            extracted.append(
                ToolInspectInfo(
                    name=name,
                    description=desc,
                    parameters=params,
                    backend=backend,
                )
            )
        _CACHED_DEFAULT_TOOLS = extracted
        return _CACHED_DEFAULT_TOOLS
    except Exception:
        logger.exception("Failed to compile dummy graph for default tools schema")
        return [
            ToolInspectInfo(
                name="ls",
                description="Lists all files in a directory.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="read_file",
                description="Reads a file from the filesystem.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="write_file",
                description="Writes content to a file.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="edit_file",
                description="Performs exact string replacements in files.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="delete",
                description="Deletes a file or directory from the filesystem.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="glob",
                description="Find files matching a glob pattern.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="grep",
                description="Search for a LITERAL text pattern across files.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="execute",
                description="Executes a shell command in an isolated sandbox.",
                backend="opensandbox",
            ),
            ToolInspectInfo(
                name="task",
                description="Launch an ephemeral subagent.",
                backend="harness",
            ),
            ToolInspectInfo(
                name="write_todos",
                description=(
                    "Use this tool to create and manage a structured task list "
                    "for your current work session."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "todos": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "content": {"type": "string"},
                                    "status": {
                                        "type": "string",
                                        "enum": ["pending", "in_progress", "completed"],
                                    },
                                },
                                "required": ["content", "status"],
                            },
                        }
                    },
                    "required": ["todos"],
                },
                backend="harness",
            ),
            ToolInspectInfo(
                name="make_artifact",
                description="Create a new atomic A2UI renderable artifact.",
                parameters=MakeArtifactInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="make_questionnaire",
                description="Create an atomic questionnaire artifact.",
                parameters=MakeQuestionnaireInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="make_form",
                description="Create an atomic non-blocking form artifact.",
                parameters=MakeFormInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="wait_for_click",
                description="Suspend agent execution until the user clicks an active button.",
                parameters=WaitForClickInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="create_todo_item",
                description="Create a new task item in your active plan.",
                parameters=CreateTodoItemInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="edit_todo_item",
                description="Update or move an existing task item.",
                parameters=EditTodoItemInput.model_json_schema(),
                backend="harness",
            ),
            ToolInspectInfo(
                name="delete_todo_item",
                description="Delete a task item and all of its subtasks.",
                parameters=DeleteTodoItemInput.model_json_schema(),
                backend="harness",
            ),
        ]


_INSPECT_ROLE_ALIASES: dict[str, str] = {
    "human": "user",
    "ai": "assistant",
}


def _normalize_inspect_role(raw_role: Any) -> str:
    role = str(raw_role or "unknown")
    return _INSPECT_ROLE_ALIASES.get(role, role)


def _normalize_inspect_content(raw_content: Any) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for block in raw_content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "".join(parts)
    if raw_content is None:
        return ""
    return str(raw_content)


def extract_thread_messages(
    agent_id: UUID,
    session_id: UUID,
    thread: Thread,
    *,
    session: Any | None = None,
) -> tuple[list[MessageHistoryItem], int]:
    """Extract message history from resolved thread events and checkpoint count from SQL."""
    _ = (agent_id, session_id)
    events = session.resolve_thread_events(thread.id) if session is not None else thread.events

    checkpoint_step = 0
    try:
        from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver

        checkpoint_step = AsyncSqlCheckpointSaver().count_thread_checkpoints_sql_sync(thread.id)
    except Exception:
        checkpoint_step = 0

    from seamus.harness.messages import aggregate_events_to_chat_messages

    aggregated = aggregate_events_to_chat_messages(events)
    items: list[MessageHistoryItem] = []
    for m in aggregated:
        if m.role not in ("user", "assistant"):
            continue
        items.append(
            MessageHistoryItem(
                id=m.id,
                role=_normalize_inspect_role(m.role),
                content=_normalize_inspect_content(m.text),
                tool_calls=[tc.model_dump(mode="json") for tc in (m.toolCalls or [])]
                if m.toolCalls
                else None,
            )
        )

    if not items and checkpoint_step > 0:
        try:
            from seamus.persistence.checkpointer import extract_readable_messages
            from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver

            sql_saver = AsyncSqlCheckpointSaver()
            cp_tuple = sql_saver.get_tuple(
                {"configurable": {"thread_id": str(thread.id), "checkpoint_ns": ""}}
            ) or sql_saver.get_tuple(
                {"configurable": {"thread_id": thread.id.hex, "checkpoint_ns": ""}}
            )
            if cp_tuple is not None:
                raw_msgs = extract_readable_messages(
                    cp_tuple.checkpoint, saver=sql_saver._cache, config=cp_tuple.config
                )
                for rm in raw_msgs:
                    norm_role = _normalize_inspect_role(rm.get("role"))
                    if norm_role not in ("user", "assistant"):
                        continue
                    items.append(
                        MessageHistoryItem(
                            id=str(rm["id"]) if rm.get("id") is not None else None,
                            role=norm_role,
                            content=_normalize_inspect_content(rm.get("content")),
                            tool_calls=rm.get("tool_calls") or None,
                        )
                    )
        except Exception:
            logger.debug("Could not extract messages from SQL checkpoint for thread %s", thread.id)

    return items, checkpoint_step or len(events)


def extract_thread_todos(
    agent_id: UUID,
    session_id: UUID,
    thread: Thread,
    runner: SessionAgentRunner | None = None,
) -> list[TodoInspectItem]:
    """Extract task todos for a thread from live thread entities or checkpoint state."""
    _ = (agent_id, session_id)
    # 0. Try live thread.todos entity collection
    if thread.todos:
        from seamus.harness.todos import compute_hierarchical_paths

        rendered = compute_hierarchical_paths(thread.todos)
        return [
            TodoInspectItem(
                id=r.item.id,
                content=r.item.content,
                status=r.item.status,
                parent_id=r.item.parent_id,
                path=r.path,
                depth=r.depth,
            )
            for r in rendered
        ]

    # 1. Try runner active graph state
    if runner is not None and hasattr(runner, "agent") and hasattr(runner.agent, "graph"):
        try:
            config = {"configurable": {"thread_id": str(thread.id)}}
            state = runner.agent.graph.get_state(config)
            if state and hasattr(state, "values") and isinstance(state.values, dict):
                raw_todos = state.values.get("todos")
                if isinstance(raw_todos, list) and raw_todos:
                    return [
                        TodoInspectItem(
                            content=str(t.get("content", "")),
                            status=str(t.get("status", "pending")),
                        )
                        for t in raw_todos
                        if isinstance(t, dict)
                    ]
        except Exception:
            logger.debug("Could not get todos from live graph state for thread %s", thread.id)

    # 2. Fallback to latest SQL LangGraph checkpoint (DeepAgents todos live in channel_values)
    try:
        from seamus.persistence.checkpointer import extract_readable_todos
        from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver

        sql_saver = AsyncSqlCheckpointSaver()
        cp_tuple = sql_saver.get_tuple(
            {"configurable": {"thread_id": str(thread.id), "checkpoint_ns": ""}}
        ) or sql_saver.get_tuple(
            {"configurable": {"thread_id": thread.id.hex, "checkpoint_ns": ""}}
        )
        if cp_tuple is not None:
            raw_todos = extract_readable_todos(cp_tuple.checkpoint)
            if raw_todos:
                return [
                    TodoInspectItem(
                        content=str(t.get("content", "")),
                        status=str(t.get("status", "pending")),
                    )
                    for t in raw_todos
                ]
    except Exception:
        logger.debug("Could not get todos from SQL checkpoint for thread %s", thread.id)

    return []


_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n(.*))?$", re.DOTALL)


def _parse_skill_markdown(raw_text: str, default_name: str) -> tuple[str, str, str]:
    """Parse SKILL.md frontmatter and body resiliently, tolerating unquoted colons/braces."""
    name, desc, body, _tools = parse_skill_markdown(raw_text, default_name)
    return name, desc, body


# Ceiling only to keep a single inspect response from becoming pathological; the plan is
# otherwise rendered untrimmed so the operator can read the document they approved.
_PLAN_DOCUMENT_MAX_BYTES = 2 * 1024 * 1024


def _plan_info_from_text(
    content: str, label: str, fmt: Literal["markdown", "text"]
) -> PlanDocumentInspectInfo | None:
    """Build plan info from already-read text, keeping the document verbatim."""
    if not content.strip():
        return None
    size = len(content.encode("utf-8"))
    if size > _PLAN_DOCUMENT_MAX_BYTES:
        return PlanDocumentInspectInfo(
            path=label, format=fmt, content=None, oversized=True, size_bytes=size
        )
    return PlanDocumentInspectInfo(
        path=label, format=fmt, content=content, oversized=False, size_bytes=size
    )


def _plan_info_from_file(
    path: Path, label: str, fmt: Literal["markdown", "text"]
) -> PlanDocumentInspectInfo | None:
    """Read a plan file, checking size first so an oversized file is never slurped."""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size > _PLAN_DOCUMENT_MAX_BYTES:
        return PlanDocumentInspectInfo(
            path=label, format=fmt, content=None, oversized=True, size_bytes=size
        )
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _plan_info_from_text(content, label, fmt)


def _read_plan_document(
    data_dir: Path,
    artifacts_dir: Path,
    active_plan_id: str | None,
    artifacts_implementation: ArtifactsImplementation,
    operational_dir: str,
) -> PlanDocumentInspectInfo | None:
    """Resolve the session's plan document for the Planning tab.

    Precedence: ``/workspace/plan.md``, then ``/workspace/plan.txt``, then the active plan
    artifact. A blank workspace file falls through to the next candidate; an oversized one
    is returned as-is because it is the document to report.
    """
    workspace_candidates: tuple[tuple[str, Literal["markdown", "text"]], ...] = (
        ("plan.md", "markdown"),
        ("plan.txt", "text"),
    )
    for name, fmt in workspace_candidates:
        info = _plan_info_from_file(data_dir / name, f"{operational_dir}/{name}", fmt)
        if info is not None:
            return info

    if artifacts_implementation != ArtifactsImplementation.NONE and active_plan_id:
        try:
            content, title = PlanBuilder.read_plan(artifacts_dir, active_plan_id)
        except Exception:
            logger.debug(
                "Could not read active plan artifact %s for the inspector",
                active_plan_id,
                exc_info=True,
            )
        else:
            info = _plan_info_from_text(
                content, f"/artifacts/plans/{active_plan_id}/plan.md ({title})", "markdown"
            )
            if info is not None:
                return info

    return None


def extract_session_skills(
    agent_id: UUID,
    session_id: UUID,
    skills_implementation: SkillsImplementation,
    repositories: Sequence[ExternalRepositoryConfig] | None = None,
    active_skill_names: Sequence[str] | None = None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    data_dir: Path | None = None,
    projects_dir: Path | None = None,
) -> list[SkillInspectInfo]:
    """Discover skills across workspace, mounted projects, and system directories."""
    skills = discover_session_skills(
        agent_id=agent_id,
        session_id=session_id,
        skills_implementation=skills_implementation,
        repositories=repositories,
        active_skill_names=active_skill_names,
        artifacts_implementation=artifacts_implementation,
        data_dir=data_dir,
        projects_dir=projects_dir,
    )
    return [
        SkillInspectInfo(
            name=s.name,
            description=s.description,
            origin_layer=s.origin_layer,
            sandbox_path=s.sandbox_path,
            host_path=s.host_path,
            content=s.content,
            active=s.active,
            loaded=s.loaded,
            allowed_tools=s.allowed_tools,
        )
        for s in skills
    ]


def build_middleware_prompt_sections(
    *,
    todo_implementation: TodoImplementation,
    skills_implementation: SkillsImplementation,
    skills: Sequence[SkillInspectInfo],
    workdir: str = "/workspace",
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
) -> str:
    """Assemble the system prompt sections appended at runtime by active DeepAgents middleware."""
    sections: list[str] = []
    norm_workdir = workdir.rstrip("/") or "/workspace"

    if todo_implementation == TodoImplementation.DEEPAGENTS:
        sections.append(SEAMUS_WRITE_TODOS_SYSTEM_PROMPT)

    if skills_implementation == SkillsImplementation.DEEPAGENTS:
        system_settings = get_system_settings_store().get_settings()
        valid_sys_dirs = [
            d for d in system_settings.skill_directories if resolve_skill_path(d) is not None
        ]
        skill_sources = [f"/skills/system/{i}" for i in range(len(valid_sys_dirs))] + [
            f"{norm_workdir}/.skills",
            f"{norm_workdir}/skills",
        ]
        if artifacts_implementation != ArtifactsImplementation.NONE and BUNDLED_SKILLS_DIR.is_dir():
            skill_sources.append("/skills/bundled")
        sm = SkillsMiddleware(backend=cast(Any, None), sources=skill_sources)
        active_meta: list[SkillMetadata] = [
            SkillMetadata(
                name=s.name,
                description=s.description,
                path=s.sandbox_path,
                license=None,
                compatibility=None,
                metadata={},
                allowed_tools=[],
            )
            for s in skills
            if s.active
        ]
        skills_section = SKILLS_SYSTEM_PROMPT.format(
            skills_locations=sm._format_skills_locations(),
            skills_load_warnings="",
            skills_list=sm._format_skills_list(active_meta),
        )
        sections.append(skills_section)

    return "\n\n".join(s for s in sections if s)


def _build_chat_supervisor_info(runner: Any) -> ChatSupervisorInspectInfo | None:
    """Assemble the chat supervision inspector section from the runner's record caches."""
    prep = getattr(runner, "_last_chat_prep_record", None)
    supervision = getattr(runner, "_last_chat_supervision_record", None)
    if not isinstance(prep, dict) and not isinstance(supervision, dict):
        return None
    prep = prep if isinstance(prep, dict) else {}
    supervision = supervision if isinstance(supervision, dict) else {}
    next_check = prep.get("next_check")
    return ChatSupervisorInspectInfo(
        prompt=supervision.get("supervisor_prompt") or prep.get("supervisor_prompt"),
        status=prep.get("status"),
        goal_summary=prep.get("goal_summary") or "",
        change_reason=prep.get("change_reason") or "",
        next_check=str(next_check) if next_check is not None else None,
        adjustment_pct=int(prep.get("supervision_adjustment_pct") or 0),
        last_directive=supervision.get("directive"),
        assessment=supervision.get("assessment"),
        issue_summary=supervision.get("issue_summary") or "",
        inference_count=int(supervision.get("inference_count") or 0),
        prep_inference_count=supervision.get("prep_inference_count"),
    )


def build_inspect_report(
    *,
    agent: Agent,
    session: Session,
    thread: Thread | None,
    usage: UsageInspectInfo | None = None,
    budget: BudgetInspectInfo | None = None,
    read_only: bool = False,
    dirs: "InspectDirs | None" = None,
    git_meta: dict[str, str | None] | None = None,
    gitea_org: str | None = None,
) -> AgentInspectReport:
    """Build a complete AgentInspectReport from explicit entities.

    Live callers pass store-resolved entities and leave the overrides unset, which keeps the
    existing behavior. Archived callers pass frozen SQL-rebuilt entities, ``read_only=True``,
    restored clone directories, and precomputed git metadata. Read-only mode never consults
    the runner registry, the credential resolver, or the steerable registry.
    """
    if thread is None:
        msg = "Session has no threads to inspect."
        raise ValueError(msg)

    ws_mgr = get_workspace_manager()
    persist_settings = ws_mgr.settings

    # Git Provenance
    if git_meta is None:
        git_meta = ws_mgr.get_session_git_info(agent.id, session.id)
    session_repo_name = ws_mgr.get_session_repo_name(session.id)
    gitea_url: str | None = None
    if persist_settings.enabled and persist_settings.gitea_external_url:
        if gitea_org is None:
            gitea_org = f"archived-agent-{agent.id.hex}" if read_only else f"agent-{agent.id.hex}"
        gitea_url = (
            f"{persist_settings.gitea_external_url.rstrip('/')}/"
            f"{gitea_org}/{session_repo_name}/src/branch/main"
        )

    git_info = GitInspectInfo(
        branch="main",
        commit_sha=git_meta.get("commit_sha"),
        commit_message=git_meta.get("commit_message"),
        commit_time=git_meta.get("commit_time"),
        repo_name=session_repo_name,
        gitea_url=gitea_url,
    )

    # Inference Configuration
    cred_info: CredentialInspectInfo | None = None
    cred_id = (session.config.inference.credential or "").strip()
    if cred_id:
        from seamus.credentials import CredentialType, get_credential_resolver, get_credential_store

        cred_obj = get_credential_store().get(cred_id)
        if read_only:
            cred_info = CredentialInspectInfo(
                id=cred_id,
                type=cred_obj.type.value if cred_obj is not None else "unknown",
                status="unknown",
                reason="Not resolved for archived sessions.",
            )
        else:
            cred_status, cred_reason = get_credential_resolver().check_status_sync(
                cred_id, expected_type=CredentialType.API_TOKEN
            )
            cred_info = CredentialInspectInfo(
                id=cred_id,
                type=cred_obj.type.value if cred_obj is not None else "unknown",
                status=cred_status.value,
                reason=cred_reason,
            )
    modalities = ModelModalities()
    if session.config.inference.provider == InferenceFormat.STEERABLE:
        modalities = STEERABLE_MODALITIES.model_copy(deep=True)
    elif session.config.inference.provider == InferenceFormat.OPENROUTER:
        from seamus.harness.usage import get_pricing_catalog

        mod_entry = get_pricing_catalog().get_model_modalities_entry(session.config.model_name)
        if mod_entry is not None:
            modalities = ModelModalities(
                input=_parse_modalities(mod_entry.get("input")),
                output=_parse_modalities(mod_entry.get("output")),
                tool_result=[Modality.TEXT],
            )

    provider_impl = get_provider(session.config.inference)
    model_url = provider_impl.get_model_link(session.config.model_name)

    inference_info = InferenceInspectInfo(
        model_name=session.config.model_name,
        model_url=model_url,
        provider=session.config.inference.provider.value,
        format=session.config.inference.provider.value,
        base_url=session.config.inference.base_url,
        requires_model_identifier=provider_impl.requires_model_identifier(),
        credential=cred_info,
        modalities=modalities,
    )

    # System Prompts
    sandbox_settings = get_sandbox_settings()
    mounted_projects: list[str] = []
    if session.config.repositories:
        mount_paths = calculate_mount_paths(session.config.repositories)
        mounted_projects = [
            f"/projects/{mount_paths.get(repo.id, 'repo')}" for repo in session.config.repositories
        ]
    base_scaffold_prompt = build_scaffold_prompt(
        sandbox_settings.workdir,
        mode=thread.mode,
        phase=thread.phase,
        active_plan_id=session.active_plan_id,
        artifacts_implementation=session.config.artifacts_implementation,
        persona=session.config.persona,
        mounted_projects=mounted_projects,
        todo_implementation=session.config.todo_implementation,
        thread_message_overlap=session.config.thread_message_overlap,
    )
    custom_prompt = (session.config.system_prompt or "").strip()
    if dirs is not None:
        data_dir = dirs.data_dir
        artifacts_dir = dirs.artifacts_dir
        projects_dir = dirs.projects_dir
    else:
        data_dir = ws_mgr.get_session_data_dir(agent.id, session.id)
        artifacts_dir = ws_mgr.get_session_artifacts_dir(agent.id, session.id)
        projects_dir = None

    # Runner & Tools
    runner: SessionAgentRunner | None = None
    if not read_only:
        registry = get_runner_registry()
        runner = registry._runners.get(str(session.id))
        if runner is None and session.config.is_complete():
            try:
                runner = registry.get_runner(session, agent)
            except Exception:
                logger.debug(
                    "Could not instantiate runner for session %s during inspection", session.id
                )

    skills = extract_session_skills(
        agent.id,
        session.id,
        session.config.skills_implementation,
        repositories=session.config.repositories,
        active_skill_names=thread.active_skills if thread else None,
        artifacts_implementation=session.config.artifacts_implementation,
        data_dir=dirs.data_dir if dirs is not None else None,
        projects_dir=dirs.projects_dir if dirs is not None else None,
    )

    if runner is not None:
        base_composite_prompt = runner.build_effective_system_prompt(thread=thread)
    else:
        if projects_dir is None:
            projects_dir = get_external_repo_manager().get_session_projects_dir(
                agent.id, session.id
            )
        discovered_ctx = discover_context_files(
            workspace_data_dir=data_dir,
            repositories=session.config.repositories,
            projects_dir=projects_dir,
            rules_patterns=session.config.rules_patterns,
        )
        skills_doc: SkillsPromptDocument | None = None
        if session.config.skills_implementation == SkillsImplementation.SEAMUS:
            avail = [
                AvailableSkillPromptItem(name=s.name, description=s.description)
                for s in skills
                if s.active
            ]
            active_items = [
                ActiveSkillPromptItem(name=s.name, instructions=s.content)
                for s in skills
                if s.active and s.loaded
            ]
            if avail:
                skills_doc = SkillsPromptDocument(
                    available_skills=avail,
                    active_skills=active_items if active_items else None,
                )
        plan_str: str | None = None
        if session.config.todo_implementation == TodoImplementation.SEAMUS and thread.todos:
            from seamus.harness.todos import render_plan_text

            plan_str = render_plan_text(thread.todos)

        base_composite_prompt = build_effective_system_prompt(
            workdir=sandbox_settings.workdir,
            custom_prompt=custom_prompt or None,
            session_id=str(session.id),
            agent_id=str(agent.id),
            mode=thread.mode,
            phase=thread.phase,
            active_plan_id=session.active_plan_id,
            discovered_context=discovered_ctx,
            skills=skills_doc,
            plan=plan_str,
            artifacts_implementation=session.config.artifacts_implementation,
            persona=session.config.persona,
            mounted_projects=mounted_projects,
            todo_implementation=session.config.todo_implementation,
            thread_message_overlap=session.config.thread_message_overlap,
        )

    middleware_prompt_sections = build_middleware_prompt_sections(
        todo_implementation=session.config.todo_implementation,
        skills_implementation=session.config.skills_implementation,
        skills=skills,
        workdir=sandbox_settings.workdir,
        artifacts_implementation=session.config.artifacts_implementation,
    )

    scaffold_prompt = (
        f"{base_scaffold_prompt}\n\n{middleware_prompt_sections}"
        if middleware_prompt_sections
        else base_scaffold_prompt
    )
    composite_prompt = (
        f"{base_composite_prompt}\n\n{middleware_prompt_sections}"
        if middleware_prompt_sections
        else base_composite_prompt
    )

    prompt_info = PromptInspectInfo(
        composite=composite_prompt,
        scaffold=scaffold_prompt,
        custom=custom_prompt,
    )

    if runner is not None and hasattr(runner, "agent") and hasattr(runner.agent, "graph"):
        tools = extract_tools_from_graph(runner.agent.graph)
    else:
        tools = get_default_tools_inspect_info()

    allowed_harness_tools = resolve_available_harness_tools(
        thread.mode,
        thread.phase,
        has_active_plan=bool(session.active_plan_id),
        artifacts_implementation=session.config.artifacts_implementation,
    )
    tools = [t for t in tools if t.name not in ALL_HARNESS_TOOLS or t.name in allowed_harness_tools]

    if session.config.subagents == SubagentsImplementation.NONE:
        tools = [t for t in tools if t.name != "task"]

    if session.config.todo_implementation == TodoImplementation.NONE:
        tools = [
            t
            for t in tools
            if t.name
            not in (
                "write_todos",
                "create_todo_item",
                "edit_todo_item",
                "delete_todo_item",
            )
        ]
        todos = []
    elif session.config.todo_implementation == TodoImplementation.DEEPAGENTS:
        tools = [
            t
            for t in tools
            if t.name
            not in (
                "create_todo_item",
                "edit_todo_item",
                "delete_todo_item",
            )
        ]
        todos = extract_thread_todos(agent.id, session.id, thread, runner=runner)
    else:  # SEAMUS
        tools = [t for t in tools if t.name != "write_todos"]
        todos = extract_thread_todos(agent.id, session.id, thread, runner=runner)

    if session.config.web_search == WebSearchImplementation.NONE:
        tools = [t for t in tools if t.name not in WEB_SEARCH_TOOL_NAMES]

    disabled_tools = set(session.config.disabled_tools)
    for t in tools:
        t.enabled = t.name not in disabled_tools

    # Message History
    messages, checkpoint_step = extract_thread_messages(
        agent.id, session.id, thread, session=session
    )
    history_info = HistoryInspectInfo(
        message_count=len(messages),
        checkpoint_step=checkpoint_step,
        messages=messages,
    )

    # Workspace Files
    files: list[str] = []
    if data_dir.exists():
        for p in data_dir.rglob("*"):
            if p.is_file() and p.name != ".gitkeep":
                try:
                    files.append(str(p.relative_to(data_dir)))
                except ValueError:
                    files.append(p.name)
    if artifacts_dir.exists():
        for p in artifacts_dir.rglob("*"):
            if p.is_file() and p.name != ".gitkeep":
                try:
                    files.append(f"artifacts/{p.relative_to(artifacts_dir)}")
                except ValueError:
                    files.append(f"artifacts/{p.name}")
    files = sorted(set(files))

    workspace_info = WorkspaceInspectInfo(
        operational_dir=sandbox_settings.workdir,
        files=files,
    )
    plan_document = _read_plan_document(
        data_dir,
        artifacts_dir,
        session.active_plan_id,
        session.config.artifacts_implementation,
        sandbox_settings.workdir,
    )

    mounted_repositories: list[MountedRepoInspectInfo] = []
    if session.config.repositories:
        ws_mgr = get_workspace_manager()
        ext_mgr = get_external_repo_manager()
        mount_paths = calculate_mount_paths(session.config.repositories)
        agent_org = gitea_org or (
            f"archived-agent-{agent.id.hex}" if read_only else f"agent-{agent.id.hex}"
        )
        for repo in session.config.repositories:
            mount_name = mount_paths.get(repo.id, "repo")
            p_id = derive_project_id(repo.url)
            g_name = ext_mgr.get_session_fork_repo_name(repo.url, session.id)
            g_url = (
                f"{ws_mgr.settings.gitea_url.rstrip('/')}/{agent_org}/{g_name}"
                if ws_mgr.settings.enabled
                else None
            )
            repo_cred_info: CredentialInspectInfo | None = None
            repo_cred_id = (repo.credential or "").strip()
            if repo_cred_id:
                from seamus.credentials import get_credential_resolver, get_credential_store

                r_cred_obj = get_credential_store().get(repo_cred_id)
                if read_only:
                    repo_cred_info = CredentialInspectInfo(
                        id=repo_cred_id,
                        type=r_cred_obj.type.value if r_cred_obj is not None else "unknown",
                        status="unknown",
                        reason="Not resolved for archived sessions.",
                    )
                else:
                    r_status, r_reason = get_credential_resolver().check_status_sync(repo_cred_id)
                    repo_cred_info = CredentialInspectInfo(
                        id=repo_cred_id,
                        type=r_cred_obj.type.value if r_cred_obj is not None else "unknown",
                        status=r_status.value,
                        reason=r_reason,
                    )
            mounted_repositories.append(
                MountedRepoInspectInfo(
                    id=repo.id,
                    mount_path=f"/projects/{mount_name}",
                    url=repo.url,
                    branch=repo.branch,
                    project_id=p_id,
                    gitea_repo_name=g_name,
                    gitea_repo_url=g_url,
                    credential=repo_cred_info,
                )
            )

    subagents: list[SubAgentInspectInfo] = []
    if session.config.subagents == SubagentsImplementation.DEEPAGENTS:
        subagents = [
            SubAgentInspectInfo(
                name="general-purpose",
                description=DEFAULT_GENERAL_PURPOSE_DESCRIPTION,
                subagent_type="declarative",
                model=session.config.model_name,
            )
        ]

    steerable_models = [
        SteerableInspectInfo(
            instance_id=instance.instance_id,
            role=instance.role,
            strategy=instance.strategy.value,
            default_response=instance.default_response,
            wait_timeout=instance.wait_timeout,
            pending_count=instance.pending_count,
            known_tools=list(instance.known_tools),
            responses=list(instance.responses),
        )
        for instance in ([] if read_only else get_steerable_registry().list_for_session(session.id))
    ]

    sandbox_warning: str | None = None
    if runner is not None and getattr(runner, "_sandbox_backend", None) is not None:
        sandbox_warning = getattr(runner._sandbox_backend, "native_git_shadow_warning", None)

    if runner is not None:
        health_snapshot = runner.health_supervisor.get_snapshot(is_session_paused=session.paused)
        chat_supervision = _build_chat_supervisor_info(runner)
    else:
        reseed_count = len(
            {
                att.config.inference.resample_k
                for att in session.ordered_attempts()
                if getattr(att.config.inference, "resample_k", 0) > 0
            }
        )
        sup = SessionHealthSupervisor(
            session_id=session.id,
            config=session.config.health,
            resample_k=session.config.inference.resample_k,
            reseed_forks_this_session=reseed_count,
        )
        sup.rehydrate_from_events(
            session.resolve_thread_events(thread.id),
            prior_reseed_count=reseed_count,
        )
        health_snapshot = sup.get_snapshot(is_session_paused=session.paused)
        chat_supervision = None

    attempt_snapshots = [
        AttemptInspectInfo(
            id=att.id,
            index=att.index,
            parent_attempt_id=att.parent_attempt_id,
            status=att.status.value,
            trigger=att.trigger.value if hasattr(att.trigger, "value") else str(att.trigger),
            trigger_reason=att.trigger_reason,
            failure_reason=att.failure_reason,
            tip_commit=att.tip_commit,
            thread_count=len(att.threads),
        )
        for att in session.ordered_attempts()
    ]

    return AgentInspectReport(
        agent_id=agent.id,
        agent_name=agent.name,
        session_id=session.id,
        session_name=session.name,
        head_attempt_id=session.head_attempt_id,
        attempt_count=len(session.attempts),
        attempts=attempt_snapshots,
        thread_id=thread.id,
        thread_name=thread.name,
        status=thread.status,
        git=git_info,
        inference=inference_info,
        prompts=prompt_info,
        tools=tools,
        todos=todos,
        todo_implementation=session.config.todo_implementation,
        skills=skills,
        skills_implementation=session.config.skills_implementation,
        web_search=session.config.web_search,
        artifacts_implementation=session.config.artifacts_implementation,
        subagents=subagents,
        mounted_repositories=mounted_repositories,
        history=history_info,
        workspace=workspace_info,
        plan_document=plan_document,
        steerable_models=steerable_models,
        native_git_shadow_warning=sandbox_warning,
        usage=usage,
        health=health_snapshot,
        chat_supervision=chat_supervision,
        budget=budget,
    )


def build_agent_inspect_report(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str | None = None,
    usage: UsageInspectInfo | None = None,
    budget: BudgetInspectInfo | None = None,
) -> AgentInspectReport:
    """Build a complete AgentInspectReport for live (store-registered) entities."""
    store = get_harness_store()
    agent = store.resolve_agent(agent_identifier)
    session = resolve_session(agent, session_identifier)

    if thread_identifier is not None:
        thread = resolve_thread(session, thread_identifier)
    else:
        thread = session.get_open_thread()

    return build_inspect_report(
        agent=agent, session=session, thread=thread, usage=usage, budget=budget
    )
