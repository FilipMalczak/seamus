"""Pydantic schemas for the Seamus REST API under /api/v-alpha/."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from seamus.config.models import (
    AgentConfig,
    HealthMode,
    InferenceFormat,
    OperationalMode,
    SessionHealthConfig,
)
from seamus.config.settings import SystemSettings
from seamus.credentials.models import RunnabilityStatus
from seamus.domain.entities import (
    AgentStatus,
    AttemptProvenance,
    AttemptStatus,
    AttemptTrigger,
    JsonPrimitive,
    SessionBranchProvenance,
    SessionStatus,
)
from seamus.harness.inspector import (
    AgentInspectReport,
    GitInspectInfo,
    HistoryInspectInfo,
    InferenceInspectInfo,
    MessageHistoryItem,
    PromptInspectInfo,
    SkillInspectInfo,
    SteerableInspectInfo,
    SubAgentInspectInfo,
    ToolInspectInfo,
    UsageBreakdownInfo,
    UsageBucketInfo,
    UsageInspectInfo,
    UsageTotalsInfo,
    WorkspaceInspectInfo,
)
from seamus.harness.steerable import SteerableError, SteerableResponse

__all__ = [
    "AgentCreateRequest",
    "AgentDetailResponse",
    "AgentInspectReport",
    "AgentSummaryResponse",
    "AgentUpdateRequest",
    "AgentOrderRequest",
    "ArchiveSessionDetailResponse",
    "ArchiveWorkspaceState",
    "BranchSessionRequest",
    "CommentInfoSchema",
    "ConfigTemplateResponse",
    "EntityMetadataSchema",
    "EntityMetadataUpdateRequest",
    "GitInspectInfo",
    "HistoryInspectInfo",
    "InferenceInspectInfo",
    "MessageHistoryItem",
    "PromptInspectInfo",
    "SessionCreateRequest",
    "SessionDetailResponse",
    "SessionModeSwitchRequest",
    "SessionMoveRequest",
    "SessionOrderRequest",
    "SessionPauseRequest",
    "SessionSummaryResponse",
    "SessionUpdateRequest",
    "SkillInspectInfo",
    "SteerableError",
    "SteerableInspectInfo",
    "SteerableResponse",
    "SteerableResponseRequest",
    "SteerableStrategyRequest",
    "SubAgentInspectInfo",
    "SystemGiteaInfo",
    "SystemInfoResponse",
    "SystemLogfireInfo",
    "SystemSettingsResponse",
    "SystemVaultInfo",
    "ThreadCommentCreateRequest",
    "ThreadCommentSchema",
    "ThreadCommentUpdateRequest",
    "ThreadCreateRequest",
    "ThreadResponse",
    "ThreadUpdateRequest",
    "ToolInspectInfo",
    "UsageBreakdownInfo",
    "UsageBucketInfo",
    "UsageInspectInfo",
    "UsageTotalsInfo",
    "UserInputRequest",
    "VaultSecretCreateRequest",
    "VaultSecretDetailResponse",
    "VaultSecretItem",
    "VaultSecretListResponse",
    "VaultTokenResponse",
    "WorkspaceInspectInfo",
]


class ConfigTemplateResponse(BaseModel):
    """Response representing the current singleton config template."""

    config: AgentConfig
    is_complete: bool


class SystemSettingsResponse(BaseModel):
    """Response representing the current system-wide settings."""

    settings: SystemSettings


class AgentCreateRequest(BaseModel):
    """Request payload for creating a new agent."""

    name: str | None = None
    config: AgentConfig | None = None


class AgentUpdateRequest(BaseModel):
    """Request payload for updating an agent with the full updated object."""

    name: str | None = None
    config: AgentConfig


class SessionCreateRequest(BaseModel):
    """Request payload for creating a new session under an agent."""

    name: str | None = None
    config: AgentConfig | None = None


class SessionUpdateRequest(BaseModel):
    """Request payload for updating a session with the full updated object."""

    name: str | None = None
    config: AgentConfig


class SessionModeSwitchRequest(BaseModel):
    """Request payload for switching the operational mode of a session."""

    mode: Literal["chat", "plan"]


class SessionPauseRequest(BaseModel):
    """Request payload for toggling or setting session pause state."""

    paused: bool | None = None


class SessionPinRequest(BaseModel):
    """Request payload for setting a session's pinned flag."""

    pinned: bool


class SessionMoveRequest(BaseModel):
    """Request payload for moving a session to another agent."""

    target_agent_id: UUID


class AgentOrderRequest(BaseModel):
    """Request payload for persisting the active agents' manual order."""

    agent_ids: list[UUID]


class SessionOrderRequest(BaseModel):
    """Request payload for persisting an agent's manual session order."""

    session_ids: list[UUID]


class BranchSessionRequest(BaseModel):
    """Request payload for branching a session from a target conversation item."""

    target_id: str | None = None
    message_id: str | None = None
    position: Literal["before", "after"] = "after"
    item_type: (
        Literal[
            "user_message",
            "system_event",
            "bot_message",
            "bot_thinking",
            "tool_call",
        ]
        | None
    ) = None
    name: str | None = None
    retry_inference: bool = False
    attempt_id: str | None = None

    def get_target_id(self) -> str:
        """Return resolved target ID from target_id or legacy message_id."""
        tid = self.target_id or self.message_id
        if not tid or not tid.strip():
            msg = "Target ID cannot be empty."
            raise ValueError(msg)
        return tid.strip()


class ThreadCreateRequest(BaseModel):
    """Request payload for creating a new thread in a session."""

    name: str | None = None
    retained_skills: list[str] | None = None


class ThreadUpdateRequest(BaseModel):
    """Request payload for updating a thread's metadata."""

    name: str | None = None


class UserInputAttachmentRequest(BaseModel):
    """Metadata for an image attachment in a user input request."""

    filename: str
    content_type: str
    size: int = Field(ge=0)


class UserInputRequest(BaseModel):
    """Request payload for posting user input to a session."""

    message: str | None = None
    text: str | None = None
    message_id: str | None = None
    attachments: list[UserInputAttachmentRequest] = Field(default_factory=list)

    def get_text(self) -> str:
        """Return the user message text from either 'message' or 'text'."""
        val = self.message if self.message is not None else self.text
        if not val or not val.strip():
            msg = "User message text cannot be empty."
            raise ValueError(msg)
        return val.strip()


class EntityMetadataSchema(BaseModel):
    """User-only metadata attached to an agent, session, or thread."""

    model_config = ConfigDict(from_attributes=True)

    notes: str = ""
    labels: list[str] = Field(default_factory=list)
    properties: dict[str, JsonPrimitive] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class EntityMetadataUpdateRequest(BaseModel):
    """Partial update payload for user metadata; only provided fields are replaced."""

    notes: str | None = None
    labels: list[str] | None = None
    properties: dict[str, JsonPrimitive] | None = None


class CommentInfoSchema(BaseModel):
    """User comment anchored within a thread's resolved conversation stream."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    thread_id: UUID
    text: str
    anchor_seq: int = 0
    sort_order: int = 0
    created_at: datetime
    updated_at: datetime


ThreadCommentSchema = CommentInfoSchema


class ThreadCommentCreateRequest(BaseModel):
    """Create payload for an inline comment anchored to a bubble, comment, or event index."""

    text: str
    anchor_seq: int | None = Field(default=None, ge=0)
    thread_id: UUID | None = None
    attempt_id: str | None = None
    after_bubble_id: str | None = None
    before_bubble_id: str | None = None
    after_comment_id: str | None = None
    before_comment_id: str | None = None

    @model_validator(mode="after")
    def _validate_text(self) -> "ThreadCommentCreateRequest":
        if not self.text.strip():
            msg = "Comment text cannot be empty."
            raise ValueError(msg)
        return self


class ThreadCommentUpdateRequest(BaseModel):
    """Update payload for an inline comment."""

    text: str | None = None
    anchor_seq: int | None = Field(default=None, ge=0)
    thread_id: UUID | None = None
    attempt_id: str | None = None
    after_bubble_id: str | None = None
    before_bubble_id: str | None = None
    after_comment_id: str | None = None
    before_comment_id: str | None = None

    @model_validator(mode="after")
    def _validate_text(self) -> "ThreadCommentUpdateRequest":
        if self.text is not None and not self.text.strip():
            msg = "Comment text cannot be empty."
            raise ValueError(msg)
        return self


class ThreadResponse(BaseModel):
    """Response model for a thread."""

    id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    is_open: bool
    status: AgentStatus
    mode: str = "chat"
    phase: str | None = None
    mode_label: str = "chat"
    attempt_count: int = 1
    cost_usd: float | None = None
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class RunErrorInfoSchema(BaseModel):
    """Inline execution error diagnostics persisted from RUN_ERROR events."""

    message: str
    errorType: str | None = None
    traceback: str | None = None


class InferenceStoppedInfoSchema(BaseModel):
    """Inline indicator emitted when inference finishes without a trailing text reply."""

    reason: Literal["empty_response"] = "empty_response"
    lastPartKind: Literal["tool_call", "reasoning", "none"] = "none"
    runId: str | None = None


class ThreadStatusResponse(BaseModel):
    """Response model for thread status check."""

    status: AgentStatus
    last_error: RunErrorInfoSchema | None = None


class RetryAttemptRequest(BaseModel):
    """Request payload for manually forking a retry Attempt inside a session."""

    target_id: str | None = None
    position: Literal["before", "after"] = "after"
    item_type: (
        Literal[
            "user_message",
            "system_event",
            "bot_message",
            "bot_thinking",
            "tool_call",
        ]
        | None
    ) = None
    parent_attempt_id: str | None = None
    reason: str | None = None


class AttemptSummaryResponse(BaseModel):
    """Summary response model for an execution Attempt within a session."""

    id: UUID
    session_id: UUID
    index: int
    parent_attempt_id: UUID | None = None
    created_at: datetime
    last_touched_at: datetime
    status: AttemptStatus
    trigger: AttemptTrigger
    trigger_reason: str | None = None
    failure_reason: str | None = None
    provenance: AttemptProvenance | None = None
    tip_commit: str | None = None
    thread_count: int = 1
    exchange_count: int = 0


class AttemptDetailResponse(AttemptSummaryResponse):
    """Detailed response model for an Attempt including config snapshot and threads."""

    config: AgentConfig
    active_plan_id: str | None = None
    threads: list[ThreadResponse]


class SessionSummaryResponse(BaseModel):
    """Summary response model for a session."""

    id: UUID
    agent_id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    config: AgentConfig
    status: SessionStatus = SessionStatus.ACTIVE
    paused: bool = False
    pinned: bool = False
    position: int = 0
    active_plan_id: str | None = None
    provenance: SessionBranchProvenance | None = None
    lineage: list[SessionBranchProvenance] = Field(default_factory=list)
    head_attempt_id: UUID | None = None
    attempt_count: int = 1
    attempts: list[AttemptSummaryResponse] = Field(default_factory=list)
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class SessionDetailResponse(BaseModel):
    """Detailed response model for a session including thread listing."""

    id: UUID
    agent_id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    config: AgentConfig
    status: SessionStatus = SessionStatus.ACTIVE
    paused: bool = False
    position: int = 0
    active_plan_id: str | None = None
    provenance: SessionBranchProvenance | None = None
    lineage: list[SessionBranchProvenance] = Field(default_factory=list)
    past_ids: list[UUID] = Field(default_factory=list)
    head_attempt_id: UUID | None = None
    attempt_count: int = 1
    attempts: list[AttemptSummaryResponse] = Field(default_factory=list)
    threads: list[ThreadResponse]
    runnability: RunnabilityStatus = Field(default_factory=RunnabilityStatus)
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)
    pinned: bool = False


class SessionImportResponse(BaseModel):
    """Response returned after importing a session archive under a target agent."""

    session: SessionSummaryResponse
    uuid_remapped: bool = False
    past_ids: list[UUID] = Field(default_factory=list)
    credentials_created: list[str] = Field(default_factory=list)
    credentials_reused: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ArchiveWorkspaceState(BaseModel):
    """Availability of restored read-only workspace files for an archived session."""

    available: bool = False
    materialized: bool = False
    reason: str | None = None


class ArchiveSessionDetailResponse(SessionDetailResponse):
    """Archived session details; always flagged read-only."""

    archived: bool = True
    workspace: ArchiveWorkspaceState = Field(default_factory=ArchiveWorkspaceState)


class AgentSummaryResponse(BaseModel):
    """Summary response model for an agent."""

    id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    config: AgentConfig
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class AgentDetailResponse(BaseModel):
    """Detailed response model for an agent including its session list."""

    id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    config: AgentConfig
    sessions: list[SessionSummaryResponse]
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class TreeSessionResponse(BaseModel):
    """Lightweight session node for the navigation tree (omits heavy AgentConfig)."""

    id: UUID
    agent_id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    mode: OperationalMode | str = OperationalMode.PLAN
    config: AgentConfig | None = None
    model_name: str | None = None
    inference_provider: InferenceFormat | None = None
    status: SessionStatus = SessionStatus.ACTIVE
    paused: bool = False
    pinned: bool = False
    position: int = 0
    active_plan_id: str | None = None
    provenance: SessionBranchProvenance | None = None
    lineage: list[SessionBranchProvenance] = Field(default_factory=list)
    head_attempt_id: UUID | None = None
    attempt_count: int = 1
    attempts: list[AttemptSummaryResponse] = Field(default_factory=list)
    threads: list[ThreadResponse]
    runnability: RunnabilityStatus = Field(default_factory=RunnabilityStatus)
    cost_usd: float | None = None
    archived: bool = False
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class AgentTreeResponse(BaseModel):
    """Full navigation tree node for an agent including sessions and threads."""

    id: UUID
    name: str | None
    created_at: datetime
    last_touched_at: datetime
    config: AgentConfig | None = None
    sessions: list[TreeSessionResponse]
    cost_usd: float | None = None
    total_cost_usd: float | None = None
    archived: bool = False
    metadata: EntityMetadataSchema = Field(default_factory=EntityMetadataSchema)


class SystemLogfireInfo(BaseModel):
    """Information about Logfire telemetry integration."""

    enabled: bool
    service_name: str
    url: str | None = None


class SystemGiteaInfo(BaseModel):
    """Information about Gitea persistence integration."""

    enabled: bool
    url: str | None = None
    owner: str | None = None


class SystemVaultInfo(BaseModel):
    """Information about OpenBao secrets vault integration."""

    enabled: bool = True
    url: str | None = None
    login_url: str | None = None


class SystemInfoResponse(BaseModel):
    """Information about system integrations and external systems."""

    logfire: SystemLogfireInfo
    gitea: SystemGiteaInfo
    vault: SystemVaultInfo = Field(default_factory=SystemVaultInfo)


class VaultSecretItem(BaseModel):
    """Summary of a secret stored in OpenBao."""

    path: str
    keys: list[str] = Field(default_factory=list)
    version: int | None = None


class VaultSecretListResponse(BaseModel):
    """Response listing all secret paths and their field keys in OpenBao."""

    secrets: list[VaultSecretItem] = Field(default_factory=list)


class VaultSecretCreateRequest(BaseModel):
    """Request payload for creating or updating a secret in OpenBao."""

    path: str
    data: dict[str, str]


class VaultSecretDetailResponse(BaseModel):
    """Detailed metadata response for a secret in OpenBao (without plaintext values)."""

    path: str
    keys: list[str] = Field(default_factory=list)
    current_version: int | None = None
    versions: list[int] = Field(default_factory=list)


class VaultTokenResponse(BaseModel):
    """Response containing the OpenBao login token."""

    token: str | None = None


class MountedRepoCommitInfo(BaseModel):
    """Commit recorded in a mounted external repository since initial mount."""

    sha: str
    short_sha: str
    message: str
    author: str
    date: str
    parents: list[str] = Field(default_factory=list)
    is_merge: bool = False
    refs: list[str] = Field(default_factory=list)
    gitea_url: str | None = None


class MountedRepoBranchInfo(BaseModel):
    """Local branch present in a mounted external repository."""

    name: str
    short_sha: str
    is_current: bool = False


class MountedRepoUncommittedFile(BaseModel):
    """Uncommitted working-tree or staged change in a mounted external repository."""

    path: str
    status: str
    staged: bool = False
    unstaged: bool = False


class MountedRepoDiffInfo(BaseModel):
    """Diff, commits, and branch state for a mounted external repository."""

    attachment_id: str
    mount_name: str
    mount_path: str
    url: str
    configured_branch: str
    current_branch: str
    branch_changed: bool = False
    base_commit: str
    head_commit: str
    commits: list[MountedRepoCommitInfo] = Field(default_factory=list)
    local_branches: list[MountedRepoBranchInfo] = Field(default_factory=list)
    uncommitted_files: list[MountedRepoUncommittedFile] = Field(default_factory=list)
    diff: str = ""
    has_uncommitted_changes: bool = False
    gitea_repo_url: str | None = None
    gitea_semantic_branch_url: str | None = None
    gitea_checkpoint_branch_url: str | None = None
    gitea_compare_url: str | None = None
    has_credential: bool = False


class SessionDiffResponse(BaseModel):
    """Response model containing active Sync PR diff and mounted repo changes for a session."""

    agent_id: UUID
    session_id: UUID
    pr_number: int | None = None
    pr_url: str | None = None
    session_branch_url: str | None = None
    compare_url: str | None = None
    diff: str = ""
    mounted_repos: list[MountedRepoDiffInfo] = Field(default_factory=list)
    available: bool = True
    note: str | None = None


class GitDetailsSandboxBranch(BaseModel):
    """Branch state in the sandbox working copy with divergence against Gitea."""

    name: str
    short_sha: str
    is_current: bool = False
    exists_on_gitea: bool = False
    ahead_of_gitea: int | None = None
    behind_gitea: int | None = None
    upstream_ahead: int | None = None
    upstream_behind: int | None = None
    mirror_ahead: int | None = None
    mirror_behind: int | None = None
    upstream_status: str = "missing"
    mirror_status: str = "missing"
    fork_status: str = "missing"


class GitDetailsGiteaBranch(BaseModel):
    """Branch state on the Gitea session fork with divergence against the sandbox."""

    name: str
    short_sha: str
    is_internal: bool = False
    exists_in_sandbox: bool = False
    ahead_of_sandbox: int | None = None
    behind_sandbox: int | None = None
    upstream_ahead: int | None = None
    upstream_behind: int | None = None
    mirror_ahead: int | None = None
    mirror_behind: int | None = None
    upstream_status: str = "missing"
    mirror_status: str = "missing"
    sandbox_status: str = "missing"


class GitDetailsMatrixEdgeStatus(BaseModel):
    """Synchronization status for one adjacent repository edge in the matrix."""

    ahead: int | None = None
    behind: int | None = None
    can_push: bool = False
    can_pull: bool = False


class GitDetailsMatrixRow(BaseModel):
    """Single branch row in the Upstream <-> Mirror <-> Fork <-> Sandbox matrix."""

    branch: str
    is_initial: bool = False
    is_current: bool = False
    is_internal: bool = False
    in_upstream: bool = False
    in_mirror: bool = False
    in_fork: bool = False
    in_sandbox: bool = False
    upstream_mirror: GitDetailsMatrixEdgeStatus = Field(default_factory=GitDetailsMatrixEdgeStatus)
    mirror_fork: GitDetailsMatrixEdgeStatus = Field(default_factory=GitDetailsMatrixEdgeStatus)
    fork_sandbox: GitDetailsMatrixEdgeStatus = Field(default_factory=GitDetailsMatrixEdgeStatus)


class MountedRepoPullRequestInfo(BaseModel):
    """Tracked Pull Request for a mounted external repository in a session."""

    forge_id: str
    number: int
    url: str
    title: str
    body: str = ""
    head_branch: str
    base_branch: str
    state: str = "open"
    gitea_pr_number: int | None = None
    gitea_pr_url: str | None = None


class GeneratePrDescriptionRequest(BaseModel):
    """Request payload for generating a PR title and description via daemon."""

    from_branch: str | None = None
    to_branch: str | None = None


class GeneratePrDescriptionResponse(BaseModel):
    """Generated PR title and description."""

    title: str
    description: str
    from_branch: str
    to_branch: str


class CreateMountedRepoPrRequest(BaseModel):
    """Request payload for creating a Pull Request on an external forge."""

    from_branch: str | None = None
    to_branch: str | None = None
    title: str
    body: str = ""
    draft: bool = False
    add_session_details: bool = True


class CreateMountedRepoPrResponse(BaseModel):
    """Response payload after creating a Pull Request on an external forge."""

    pr: MountedRepoPullRequestInfo
    gitea_pr_error: str | None = None


class MountedRepoGitDetails(BaseModel):
    """Full Git remote, branch, divergence, and sync metadata for a mounted repository."""

    attachment_id: str
    mount_name: str
    mount_path: str
    url: str
    configured_branch: str
    current_branch: str
    branch_changed: bool = False
    base_commit: str
    head_commit: str
    has_uncommitted_changes: bool = False
    uncommitted_files_count: int = 0
    has_credential: bool = False
    credential_id: str | None = None
    forge_id: str | None = None
    forge_name: str | None = None
    forge_repo_url: str | None = None
    has_forge_credential: bool = False
    forge_credential_id: str | None = None
    open_pr: MountedRepoPullRequestInfo | None = None
    upstream_fetch_error: str | None = None
    gitea_enabled: bool = False
    gitea_repo_url: str | None = None
    gitea_mirror_url: str | None = None
    gitea_semantic_branch_url: str | None = None
    gitea_checkpoint_branch_url: str | None = None
    gitea_compare_url: str | None = None
    sandbox_branches: list[GitDetailsSandboxBranch] = Field(default_factory=list)
    gitea_branches: list[GitDetailsGiteaBranch] = Field(default_factory=list)
    branch_matrix: list[GitDetailsMatrixRow] = Field(default_factory=list)


class SessionGitDetailsResponse(BaseModel):
    """Response model for the session GIT details tab."""

    agent_id: UUID
    session_id: UUID
    repositories: list[MountedRepoGitDetails] = Field(default_factory=list)


class TerminalStreamRequest(BaseModel):
    """Request payload for streaming shell command execution inside the agent sandbox."""

    command: str
    working_directory: str | None = None
    timeout: int | None = Field(default=300, ge=1, le=3600)


class TerminalInfoResponse(BaseModel):
    """Information about the active sandbox terminal environment."""

    agent_id: UUID
    session_id: UUID
    operational_dir: str
    status: str
    terminal_session_timeout_seconds: int = 300


class TerminalCompleteRequest(BaseModel):
    """Request payload for terminal Tab autocomplete."""

    prefix: str = ""
    working_directory: str | None = None


class TerminalCompleteResponse(BaseModel):
    """Response payload for terminal Tab autocomplete."""

    token: str = ""
    common_prefix: str = ""
    candidates: list[str] = Field(default_factory=list)


class InspectorToolToggleRequest(BaseModel):
    """Request payload to enable or disable a tool for a session."""

    tool_name: str = Field(min_length=1)
    enabled: bool


class SteerableResponseRequest(BaseModel):
    """Request payload carrying scripted steerable responses."""

    responses: list[SteerableResponse] = Field(default_factory=list)


class SteerableStrategyRequest(BaseModel):
    """Request payload updating a steerable model's empty-queue strategy."""

    strategy: Literal["error", "wait", "repeat"]
    default_response: str | None = None
    wait_timeout: float | None = Field(default=None, gt=0)


class SubagentRunSchema(BaseModel):
    """Attributed subagent run nested inside its parent ``task`` tool call."""

    subagentRunId: str
    name: str
    description: str | None = None
    parentToolCallId: str | None = None
    parentMessageId: str | None = None
    status: Literal["wip", "done", "error"] = "wip"
    result: str | None = None
    error: str | None = None
    parts: list["MessagePartSchema"] = Field(default_factory=list)


class ToolCallRecordSchema(BaseModel):
    """Normalized tool call record matching UI expectations."""

    id: str
    name: str
    status: Literal["pending", "wip", "done", "error"] = "pending"
    rawArgs: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    result: Any | None = None
    timestamp: str | None = None
    groupId: str | None = None
    subagent: SubagentRunSchema | None = None


class MessagePartSchema(BaseModel):
    """Granular part within a ChatMessage (text, reasoning, tool_call, artifact)."""

    type: Literal["text", "reasoning", "tool_call", "artifact"]
    id: str
    content: str | None = None
    isStreaming: bool | None = None
    timestamp: str | None = None
    toolCall: ToolCallRecordSchema | None = None
    artifact: dict[str, Any] | None = None


SubagentRunSchema.model_rebuild()
ToolCallRecordSchema.model_rebuild()
MessagePartSchema.model_rebuild()


class HiddenContentSummarySchema(BaseModel):
    """Hidden-content summary for one gap between visible text bubbles.

    Counts only items the bubble extractor would have rendered (empty
    non-streaming reasoning is never counted); ``pixelKinds`` preserves stream
    order so the UI can draw the colored trace.
    """

    reasoningCount: int = 0
    toolCallCount: int = 0
    pixelKinds: list[Literal["reasoning", "tool"]] = Field(default_factory=list)


class ThreadTransitionInfoSchema(BaseModel):
    """Metadata for thread transitions in unified session views."""

    threadId: str
    threadName: str | None = None
    mode: str | None = None
    phase: str | None = None
    modeLabel: str | None = None


class AttemptTransitionInfoSchema(BaseModel):
    """Metadata for inline attempt fork markers in unified session views (F3)."""

    fromAttemptId: str | None = None
    fromAttemptIndex: int | None = None
    toAttemptId: str
    toAttemptIndex: int
    trigger: str
    triggerReason: str | None = None
    fromAttemptStatus: str | None = None
    failureReason: str | None = None
    failureErrorType: str | None = None


class HealthEventInfoSchema(BaseModel):
    """Paired Trigger -> Fix health event metadata rendered inline in chat."""

    eventId: str
    signalId: str
    family: str
    signalKind: str
    severity: Literal["info", "warning", "critical"] = "warning"
    signalSummary: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    responder: str | None = None
    interventionStatus: str | None = None
    fixSummary: str | None = None
    fixDetails: dict[str, Any] = Field(default_factory=dict)
    score: int | None = None
    mode: str | None = None


class DaemonMessageInfoSchema(BaseModel):
    """Origin metadata for a background daemon's model answer surfaced in chat."""

    kind: str
    label: str
    scope: Literal["thread", "session"] = "thread"
    name: str | None = None
    model: str | None = None
    prompt: str | None = None
    reasoning: str | None = None


class SessionHealthUpdateRequest(BaseModel):
    """Payload to update session health configuration or clear runtime overrides without forking."""

    health: SessionHealthConfig | None = None
    mode: HealthMode | None = None
    lift_tool_ban: str | None = None
    clear_guidance: bool = False


class SessionReseedRequest(BaseModel):
    """Optional reason for operator-initiated clean-point reseed retry."""

    reason: str | None = None


class BudgetExtendRequest(BaseModel):
    """Raise one rule's limit, or every rule of the matching unit when ``rule_id`` is omitted."""

    rule_id: str | None = None
    usd_limit: Decimal | None = None
    token_limit: int | None = None


class ChatImageAttachmentSchema(BaseModel):
    """Original image payload attached to a user message."""

    filename: str
    content_type: str
    data: str


class ChatMessageResponse(BaseModel):
    """Single conversational turn or delimiter containing one or more visual bubbles."""

    id: str
    role: Literal["user", "assistant", "system"]
    text: str = ""
    attachments: list[ChatImageAttachmentSchema] = Field(default_factory=list)
    reasoning: str | None = None
    isReasoning: bool | None = None
    toolCalls: list[ToolCallRecordSchema] | None = None
    parts: list[MessagePartSchema] | None = None
    timestamp: str
    threadTransition: ThreadTransitionInfoSchema | None = None
    attemptTransition: AttemptTransitionInfoSchema | None = None
    runError: RunErrorInfoSchema | None = None
    inferenceStopped: InferenceStoppedInfoSchema | None = None
    healthEvent: HealthEventInfoSchema | None = None
    daemon: DaemonMessageInfoSchema | None = None
    comment: CommentInfoSchema | None = None
    hiddenBefore: dict[str, HiddenContentSummarySchema] | None = None


class PaginatedMessagesResponse(BaseModel):
    """Paginated slice of conversation messages and bubble navigation metadata."""

    messages: list[ChatMessageResponse] = Field(default_factory=list)
    total_bubbles: int = 0
    has_more_before: bool = False
    has_more_after: bool = False
    oldest_bubble_id: str | None = None
    newest_bubble_id: str | None = None
    attempt_id: UUID | None = None
    attempt_index: int | None = None
    trailingHidden: HiddenContentSummarySchema | None = None


ConversationMapItemKind = Literal["message", "thread_transition", "comment", "anchor"]


class ConversationMapItemSchema(BaseModel):
    """Lightweight editorial projection entry for the focused session conversation map."""

    id: str
    kind: ConversationMapItemKind
    role: Literal["user", "assistant"] | None = None
    label: str = ""
    timestamp: str
    target_bubble_id: str | None = None
    thread_id: str | None = None
    thread_name: str | None = None
    mode_label: str | None = None


class ConversationMapResponse(BaseModel):
    """Session-wide editorial conversation map for focused session view."""

    items: list[ConversationMapItemSchema] = Field(default_factory=list)
    attempt_id: UUID | None = None
    attempt_index: int | None = None
