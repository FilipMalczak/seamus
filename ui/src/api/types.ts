export type ReasoningEffort =
  | "default"
  | "none"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh";

export type SteerableConfig = {
  empty_queue_strategy?: SteerableEmptyQueueStrategy;
  default_response?: string;
  wait_timeout?: number;
};

export type ProviderModality = "text" | "image" | "audio" | "video" | "file";

export type ProviderModelModalities = {
  input: ProviderModality[];
  output: ProviderModality[];
  tool_result: ProviderModality[];
};

export type ProviderModelPricing = {
  prompt_per_token?: string | null;
  completion_per_token?: string | null;
  average_per_token?: string | null;
};

export type ProviderModelInfo = {
  name: string;
  pricing?: ProviderModelPricing | null;
  modalities?: ProviderModelModalities;
};

export type ProviderInfo = {
  provider: "openrouter" | "ollama" | "steerable";
  requires_api_key: boolean;
  requires_model_identifier: boolean;
};

export type InferenceConfig = {
  provider: "openrouter" | "ollama" | "steerable";
  format?: "openrouter" | "ollama" | "steerable";
  base_url?: string;
  credential?: string | null;
  reasoning_effort?: ReasoningEffort;
  openrouter_session_tracking?: boolean;
  resample_k?: number;
  steerable?: SteerableConfig;
};

export type CredentialType = "api_token" | "login_password" | "ssh_key";

export type CredentialExposure = "never" | "use-only" | "readable";

export type CredentialStatus =
  | "ok"
  | "missing_credential"
  | "archived_credential"
  | "type_mismatch"
  | "missing_secret"
  | "unreachable_vault";

export type CredentialLeafRedacted =
  | { $literal: true }
  | { $secret: { path: string; field: string } };

export type CredentialLeafInput =
  | { $literal: string }
  | { $secret: { path: string; field: string } };

export interface CredentialItem {
  id: string;
  type: CredentialType;
  description?: string | null;
  exposure: CredentialExposure;
  archived: boolean;
  leaves: Record<string, CredentialLeafRedacted>;
  status: CredentialStatus;
  status_reason?: string | null;
  used_by_count: number;
}

export interface CredentialListResponse {
  credentials: CredentialItem[];
}

export interface CredentialImpactResponse {
  id: string;
  template: boolean;
  agent_ids: string[];
  session_ids: string[];
  total_count: number;
}

export interface RunnabilityStatus {
  ok: boolean;
  reason?: string | null;
  credential_id?: string | null;
  credential_status?: CredentialStatus | null;
}

export type TodoImplementation = "none" | "deepagents" | "seamus";

export type SkillsImplementation = "none" | "deepagents" | "seamus";

export type WebSearchImplementation = "none" | "duckduckgo";

export type ArtifactsImplementation = "none" | "seamus";

export type SubagentsImplementation = "none" | "deepagents";

export type OperationalMode = "chat" | "plan";

export type ExternalRepositoryConfig = {
  id?: string;
  url: string;
  branch?: string;
  credential?: string | null;
  forge_credential?: string | null;
};

export type DaemonNamingConfig = {
  enabled?: boolean;
  provider?: InferenceConfig | null;
  model?: string | null;
};

export type DaemonPrDescriptionConfig = {
  enabled?: boolean;
  provider?: InferenceConfig | null;
  model?: string | null;
};

export type HealthJudgeConfig = {
  enabled?: boolean;
  provider?: InferenceConfig | null;
  model?: string | null;
  max_judge_interventions_per_session?: number;
  invoke_on_ambiguous_error?: boolean;
  invoke_before_pause?: boolean;
};

export type HealthMode = "active" | "observe" | "off";

export type SessionHealthConfig = {
  mode: HealthMode;
  transient_backoff?: boolean;
  auto_continue_empty_turn?: boolean;
  loop_detection?: boolean;
  stagnation_detection?: boolean;
  allow_evidence_notes?: boolean;
  allow_toolkit_swap?: boolean;
  allow_clean_point_reseed?: boolean;
  pause_on_exhausted?: boolean;
  identical_call_threshold?: number;
  identical_call_window?: number;
  identical_output_threshold?: number;
  tool_error_cluster_threshold?: number;
  tool_error_cluster_window?: number;
  same_mistake_threshold?: number;
  workspace_stagnation_turns?: number;
  max_empty_continues?: number;
  max_transient_retries?: number;
  backoff_base_seconds?: number;
  max_interventions_per_attempt?: number;
  max_reseed_forks_per_session?: number;
  judge?: HealthJudgeConfig;
};

export type PlanExecuteSupervisionConfig = {
  enabled?: boolean;
  provider?: InferenceConfig | null;
  model?: string | null;
  interval?: number | null;
};

export type ChatSupervisionConfig = {
  enabled?: boolean;
  provider?: InferenceConfig | null;
  model?: string | null;
  interval?: number | null;
  prep_interval?: number | null;
  max_adjustment_pct?: number;
};

export type DaemonsConfig = {
  naming?: DaemonNamingConfig;
  pr_description?: DaemonPrDescriptionConfig;
};


export type BudgetScope = "agent" | "session" | "thread" | "attempt" | "mode";

export type BudgetTokenKind =
  | "input"
  | "output"
  | "cached_input"
  | "uncached_input"
  | "total";

export type BudgetOnExhausted = "pause" | "grace_then_pause" | "autoresume";

export type BudgetWhenOver = "nothing" | "complain" | "reset";

export type BudgetRule = {
  id: string;
  scope: BudgetScope;
  mode?: string | null;
  usd_limit?: number | string | null;
  token_limit?: number | null;
  token_kind?: BudgetTokenKind;
  thresholds?: number[];
  include_daemons?: boolean;
  follow_forks?: boolean;
};

export type BudgetConfig = {
  rules: BudgetRule[];
  on_exhausted?: BudgetOnExhausted;
  when_over_budget?: BudgetWhenOver;
  grace_inferences?: number;
  complaint_interval_inferences?: number;
};

export type AgentConfig = {
  inference: InferenceConfig;
  model_name: string;
  mode?: OperationalMode | string;
  persona?: string;
  system_prompt?: string | null;
  todo_implementation?: TodoImplementation;
  skills_implementation?: SkillsImplementation;
  web_search?: WebSearchImplementation;
  artifacts_implementation?: ArtifactsImplementation;
  subagents?: SubagentsImplementation;
  thread_message_overlap?: number;
  max_image_attachments?: number;
  max_image_attachment_bytes?: number;
  plan_supervision_interval?: number | null;
  plan_execute_supervision?: PlanExecuteSupervisionConfig;
  chat_supervision?: ChatSupervisionConfig;
  repositories?: ExternalRepositoryConfig[];
  close_prs_on_archive?: boolean;
  sandbox_image?: string | null;
  toolchains?: { java: string; python: string; node: string } | null;
  daemons?: DaemonsConfig;
  health?: SessionHealthConfig;
  budget?: BudgetConfig;
  rules_patterns?: string[];
  disabled_tools?: string[];
};

export type ConfigTemplateResponse = {
  config: AgentConfig;
  is_complete: boolean;
};

export type SystemSettings = {
  skill_directories: string[];
  terminal_session_timeout_seconds?: number;
  enable_delete?: boolean;
  show_tree_costs?: boolean;
  api_batch_size?: number;
  ui_batch_size?: number;
  memory_batch_size?: number;
  recursion_limit?: number;
};

export type SystemSettingsResponse = {
  settings: SystemSettings;
};

export type AgentStatus = "AWAITING_USER" | "AWAITING_LLM" | "EXECUTING_TOOL" | "ERROR";

export type SessionStatus = "ACTIVE" | "KILLED" | "FAILED";

export type AttemptStatus =
  | "ACTIVE"
  | "RETRYING"
  | "FAILED"
  | "SUPERSEDED"
  | "COMPLETED"
  | "ABANDONED";

export type AttemptTrigger = "initial" | "retry" | "reconfigure" | "recovery";

export type AttemptProvenance = {
  parent_attempt_id: string;
  parent_thread_id: string;
  parent_target_id: string;
  parent_slice_index: number;
  position?: "before" | "after";
  item_type?: string | null;
  commit_sha?: string | null;
};

export type AttemptSummary = {
  id: string;
  session_id: string;
  index: number;
  parent_attempt_id?: string | null;
  created_at: string;
  last_touched_at: string;
  status: AttemptStatus;
  trigger: AttemptTrigger;
  trigger_reason?: string | null;
  failure_reason?: string | null;
  provenance?: AttemptProvenance | null;
  tip_commit?: string | null;
  thread_count: number;
  exchange_count: number;
};

export type AttemptDetail = AttemptSummary & {
  config: AgentConfig;
  active_plan_id?: string | null;
  threads: ThreadInfo[];
};

export type RetryAttemptRequest = {
  target_id?: string | null;
  position?: "before" | "after";
  item_type?:
    | "user_message"
    | "system_event"
    | "bot_message"
    | "bot_thinking"
    | "tool_call"
    | null;
  parent_attempt_id?: string | null;
  reason?: string | null;
};

export type SessionBranchProvenance = {
  parent_session_id: string;
  parent_message_id: string;
  parent_session_name: string | null;
  parent_agent_id?: string | null;
  parent_attempt_id?: string | null;
  branched_at: string;
  branch_position?: "before" | "after";
  item_type?: string | null;
  commit_sha?: string | null;
};

export type JsonPrimitive = string | number | boolean | null;


export type EntityMetadata = {
  notes: string;
  labels: string[];
  properties: Record<string, JsonPrimitive>;
  created_at: string;
  updated_at: string;
};


export type ThreadComment = {
  id: string;
  thread_id: string;
  text: string;
  anchor_seq: number;
  sort_order: number;
  created_at: string;
  updated_at: string;
};


export type CommentInfo = ThreadComment;


export type ThreadInfo = {
  id: string;
  name: string | null;
  created_at: string;
  last_touched_at: string;
  is_open: boolean;
  status: AgentStatus;
  mode?: string;
  phase?: string | null;
  mode_label?: string;
  attempt_count?: number;
  cost_usd?: number | null;
  metadata?: EntityMetadata;
};

export type SessionSummary = {
  id: string;
  agent_id: string;
  name: string | null;
  created_at: string;
  last_touched_at: string;
  config: AgentConfig;
  status: SessionStatus;
  paused?: boolean;
  pinned?: boolean;
  position?: number;
  active_plan_id?: string | null;
  provenance?: SessionBranchProvenance | null;
  lineage?: SessionBranchProvenance[];
  head_attempt_id?: string | null;
  attempt_count?: number;
  attempts?: AttemptSummary[];
  metadata?: EntityMetadata;
};

export type SessionDetail = {
  id: string;
  agent_id: string;
  name: string | null;
  created_at: string;
  last_touched_at: string;
  mode?: OperationalMode;
  config?: AgentConfig | null;
  model_name?: string;
  inference_provider?: InferenceConfig["provider"];
  status: SessionStatus;
  paused?: boolean;
  pinned?: boolean;
  position?: number;
  active_plan_id?: string | null;
  provenance?: SessionBranchProvenance | null;
  lineage?: SessionBranchProvenance[];
  head_attempt_id?: string | null;
  attempt_count?: number;
  attempts?: AttemptSummary[];
  threads: ThreadInfo[];
  runnability?: RunnabilityStatus;
  cost_usd?: number | null;
  archived?: boolean;
  workspace?: ArchiveWorkspaceState;
  metadata?: EntityMetadata;
};

export type ArchiveWorkspaceState = {
  available: boolean;
  materialized?: boolean;
  reason?: string | null;
};

export type AgentSummary = {
  id: string;
  name: string | null;
  created_at: string;
  last_touched_at: string;
  config?: AgentConfig | null;
  cost_usd?: number | null;
  total_cost_usd?: number | null;
  archived?: boolean;
  metadata?: EntityMetadata;
};

export type AgentDetail = {
  id: string;
  name: string | null;
  created_at: string;
  last_touched_at: string;
  config: AgentConfig;
  sessions: SessionSummary[];
  metadata?: EntityMetadata;
};

export type ToolCallStatus = "pending" | "wip" | "paused" | "done" | "error";

export type SubagentRunStatus = "wip" | "done" | "error";

export interface SubagentRun {
  subagentRunId: string;
  name: string;
  description?: string | null;
  parentToolCallId?: string | null;
  parentMessageId?: string | null;
  status: SubagentRunStatus;
  result?: string | null;
  error?: string | null;
  parts: MessagePart[];
}

export type ToolCallRecord = {
  id: string;
  name: string;
  status?: ToolCallStatus;
  args?: Record<string, unknown> | string;
  rawArgs?: string;
  result?: unknown;
  outputProgress?: { stdout: string; stderr: string };
  timestamp?: string;
  groupId?: string;
  subagent?: SubagentRun | null;
};

export const SYNTHETIC_MESSAGE_INDICATOR = "<SYNTHETIC MESSAGE INDICATOR>";
export const SUPERVISORY_MESSAGE_INDICATOR = "<SUPERVISORY MESSAGE INDICATOR>";

/**
 * Minimum number of consecutive messages/bubbles in a streak required before
 * displaying top-left sequence indices (#1, #2, ...).
 */
export const BUBBLE_SEQUENCE_THRESHOLD = 5;

export interface ManifestButton {
  id: string;
  mode: "set" | "append";
  clicks: number | "*";
  unblocking: boolean;
  closing: boolean;
}

export interface ArtifactManifest {
  name: string;
  exposition: "embedded" | "tabbed";
  blocking: boolean;
  commentable: boolean;
  buttons: ManifestButton[];
  title?: string | null;
}

export interface ArtifactState {
  last_event?: Record<string, unknown> | null;
  dataModel?: Record<string, unknown>;
  clicksLeft: Record<string, number | "*">;
}

export interface ClickResult {
  artifact_id: string;
  button_id: string;
  event?: string;
  timestamp: string | number;
  context?: Record<string, unknown>;
  data?: Record<string, unknown>;
  comments?: Array<Record<string, unknown>>;
  raw_context?: Record<string, unknown>;
}

export interface ArtifactInfo {
  family: string;
  uuid: string;
  title?: string | null;
  manifest: ArtifactManifest;
  body: Array<Record<string, unknown>>;
  state: ArtifactState;
  is_closed: boolean;
  // Transitional backward-compatible fields:
  kind: string;
  name: string;
  card?: Record<string, unknown>;
  data?: Record<string, unknown> | null;
}

export type MessagePart =
  | { type: "reasoning"; id: string; content: string; isStreaming?: boolean; timestamp?: string }
  | { type: "tool_call"; id: string; toolCall: ToolCallRecord; timestamp?: string }
  | { type: "artifact"; id: string; artifact: ArtifactInfo; timestamp?: string }
  | { type: "text"; id: string; content: string; timestamp?: string };

export interface ThreadTransitionInfo {
  threadId: string;
  threadName?: string | null;
  mode?: string;
  phase?: string | null;
  modeLabel?: string;
}

export interface AttemptTransitionInfo {
  fromAttemptId?: string | null;
  fromAttemptIndex?: number | null;
  toAttemptId: string;
  toAttemptIndex: number;
  trigger: AttemptTrigger | string;
  triggerReason?: string | null;
  fromAttemptStatus?: AttemptStatus | string | null;
  failureReason?: string | null;
  failureErrorType?: string | null;
}

export interface RunErrorInfo {
  message: string;
  errorType?: string | null;
  traceback?: string | null;
}

export interface InferenceStoppedInfo {
  reason: "empty_response" | string;
  lastPartKind?: "tool_call" | "reasoning" | "none" | string;
  runId?: string | null;
}

export interface HealthEventInfo {
  eventId: string;
  signalId: string;
  family: string;
  signalKind: string;
  severity: "info" | "warning" | "critical";
  signalSummary: string;
  evidence?: Record<string, unknown>;
  responder?: string | null;
  interventionStatus?: string | null;
  fixSummary?: string | null;
  fixDetails?: Record<string, unknown>;
  score?: number | null;
  mode?: HealthMode | string | null;
}

export interface HealthInspectInfo {
  mode: HealthMode;
  score: number;
  status: "healthy" | "degraded" | "intervening" | "paused" | "observe" | "off";
  resample_k: number;
  effective_seed?: number | null;
  seed_supported: boolean;
  active_guidance_notes: string[];
  temporary_disabled_tools: string[];
  interventions_this_attempt: number;
  max_interventions_per_attempt: number;
  reseed_forks_this_session: number;
  max_reseed_forks_per_session: number;
  transient_retries_this_session?: number;
  max_transient_retries?: number;
  judge_interventions_this_session?: number;
  max_judge_interventions_per_session?: number;
  active_signals_count: number;
  incidents: Array<Record<string, unknown>>;
}

export type HiddenContentPixelKind = "reasoning" | "tool";

export type DaemonMessageInfo = {
  kind: string;
  label: string;
  scope?: "thread" | "session";
  name?: string | null;
  model?: string | null;
  prompt?: string | null;
  reasoning?: string | null;
};

export type EntityMetadataUpdateRequest = {
  notes?: string | null;
  labels?: string[] | null;
  properties?: Record<string, JsonPrimitive> | null;
};


export type ThreadCommentCreateRequest = {
  text: string;
  anchor_seq?: number | null;
  thread_id?: string | null;
  attempt_id?: string | null;
  after_bubble_id?: string | null;
  before_bubble_id?: string | null;
  after_comment_id?: string | null;
  before_comment_id?: string | null;
};


export type ThreadCommentUpdateRequest = {
  text?: string | null;
  anchor_seq?: number | null;
  thread_id?: string | null;
  attempt_id?: string | null;
  after_bubble_id?: string | null;
  before_bubble_id?: string | null;
  after_comment_id?: string | null;
  before_comment_id?: string | null;
};


export type HiddenContentSummary = {
  reasoningCount: number;
  toolCallCount: number;
  pixelKinds: HiddenContentPixelKind[];
};

export type ImageAttachment = {
  filename: string;
  content_type: string;
  file: File;
};

export type ChatImageAttachment = {
  filename: string;
  content_type: string;
  data: string;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  attachments?: ChatImageAttachment[];
  reasoning?: string;
  isReasoning?: boolean;
  toolCalls?: ToolCallRecord[];
  parts?: MessagePart[];
  timestamp: string;
  threadTransition?: ThreadTransitionInfo;
  attemptTransition?: AttemptTransitionInfo | null;
  runError?: RunErrorInfo | null;
  inferenceStopped?: InferenceStoppedInfo | null;
  healthEvent?: HealthEventInfo | null;
  daemon?: DaemonMessageInfo | null;
  comment?: CommentInfo | null;
  /** Per-gap hidden-content summaries keyed by closing text-bubble id. */
  hiddenBefore?: Record<string, HiddenContentSummary> | null;
};

export interface PaginatedMessagesResponse {
  messages: ChatMessage[];
  total_bubbles: number;
  has_more_before: boolean;
  has_more_after: boolean;
  oldest_bubble_id?: string | null;
  newest_bubble_id?: string | null;
  attempt_id?: string | null;
  attempt_index?: number | null;
  trailingHidden?: HiddenContentSummary | null;
}

export type ConversationMapItemKind = "message" | "thread_transition" | "comment" | "anchor";

export interface ConversationMapItem {
  id: string;
  kind: ConversationMapItemKind;
  role?: "user" | "assistant" | null;
  label: string;
  timestamp: string;
  target_bubble_id?: string | null;
  thread_id?: string | null;
  thread_name?: string | null;
  mode_label?: string | null;
}

export interface ConversationMapResponse {
  items: ConversationMapItem[];
  attempt_id?: string | null;
  attempt_index?: number | null;
}

export interface SystemLogfireInfo {
  enabled: boolean;
  service_name: string;
  url: string | null;
}

export interface SystemGiteaInfo {
  enabled: boolean;
  url: string | null;
  owner: string | null;
}

export interface SystemVaultInfo {
  enabled: boolean;
  url: string | null;
  login_url?: string | null;
}

export interface SystemInfoResponse {
  logfire: SystemLogfireInfo;
  gitea: SystemGiteaInfo;
  vault?: SystemVaultInfo;
}

export interface VaultSecretItem {
  path: string;
  keys: string[];
  version?: number | null;
}

export interface VaultSecretListResponse {
  secrets: VaultSecretItem[];
}

export interface VaultSecretDetailResponse {
  path: string;
  keys: string[];
  current_version: number | null;
  versions: number[];
}

export interface VaultTokenResponse {
  token: string | null;
}

export type MountedRepoCommitInfo = {
  sha: string;
  short_sha: string;
  message: string;
  author: string;
  date: string;
  parents?: string[];
  is_merge?: boolean;
  refs?: string[];
  gitea_url?: string | null;
};

export type MountedRepoBranchInfo = {
  name: string;
  short_sha: string;
  is_current: boolean;
};

export type MountedRepoUncommittedFile = {
  path: string;
  status: string;
  staged: boolean;
  unstaged: boolean;
};

export type MountedRepoDiffInfo = {
  attachment_id: string;
  mount_name: string;
  mount_path: string;
  url: string;
  configured_branch: string;
  current_branch: string;
  branch_changed: boolean;
  base_commit: string;
  head_commit: string;
  commits: MountedRepoCommitInfo[];
  local_branches?: MountedRepoBranchInfo[];
  uncommitted_files?: MountedRepoUncommittedFile[];
  diff: string;
  has_uncommitted_changes: boolean;
  gitea_repo_url?: string | null;
  gitea_semantic_branch_url?: string | null;
  gitea_checkpoint_branch_url?: string | null;
  gitea_compare_url?: string | null;
  has_credential?: boolean;
};

export type SessionDiffResponse = {
  agent_id: string;
  session_id: string;
  pr_number: number | null;
  pr_url: string | null;
  session_branch_url?: string | null;
  compare_url?: string | null;
  diff: string;
  mounted_repos?: MountedRepoDiffInfo[];
  available?: boolean;
  note?: string | null;
};

export type PeerSyncStatus = "ok" | "needs_sync" | "missing";

export type GitDetailsSandboxBranch = {
  name: string;
  short_sha: string;
  is_current: boolean;
  exists_on_gitea: boolean;
  ahead_of_gitea: number | null;
  behind_gitea: number | null;
  upstream_ahead?: number | null;
  upstream_behind?: number | null;
  mirror_ahead?: number | null;
  mirror_behind?: number | null;
  upstream_status?: PeerSyncStatus;
  mirror_status?: PeerSyncStatus;
  fork_status?: PeerSyncStatus;
};

export type GitDetailsGiteaBranch = {
  name: string;
  short_sha: string;
  is_internal: boolean;
  exists_in_sandbox: boolean;
  ahead_of_sandbox: number | null;
  behind_sandbox: number | null;
  upstream_ahead?: number | null;
  upstream_behind?: number | null;
  mirror_ahead?: number | null;
  mirror_behind?: number | null;
  upstream_status?: PeerSyncStatus;
  mirror_status?: PeerSyncStatus;
  sandbox_status?: PeerSyncStatus;
};

export type GitDetailsMatrixEdge = "upstream_mirror" | "mirror_fork" | "fork_sandbox";

export type GitDetailsMatrixDirection = "push" | "pull";

export type GitDetailsMatrixEdgeStatus = {
  ahead: number | null;
  behind: number | null;
  can_push: boolean;
  can_pull: boolean;
};

export type GitDetailsMatrixRow = {
  branch: string;
  is_initial: boolean;
  is_current: boolean;
  is_internal: boolean;
  in_upstream: boolean;
  in_mirror: boolean;
  in_fork: boolean;
  in_sandbox: boolean;
  upstream_mirror: GitDetailsMatrixEdgeStatus;
  mirror_fork: GitDetailsMatrixEdgeStatus;
  fork_sandbox: GitDetailsMatrixEdgeStatus;
};

export type MountedRepoPullRequestInfo = {
  forge_id: string;
  number: number;
  url: string;
  title: string;
  body: string;
  head_branch: string;
  base_branch: string;
  state: string;
  gitea_pr_number?: number | null;
  gitea_pr_url?: string | null;
};

export type GeneratePrDescriptionResponse = {
  title: string;
  description: string;
  from_branch: string;
  to_branch: string;
};

export type CreateMountedRepoPrResponse = {
  pr: MountedRepoPullRequestInfo;
  gitea_pr_error?: string | null;
};

export type MountedRepoGitDetails = {
  attachment_id: string;
  mount_name: string;
  mount_path: string;
  url: string;
  configured_branch: string;
  current_branch: string;
  branch_changed: boolean;
  base_commit: string;
  head_commit: string;
  has_uncommitted_changes: boolean;
  uncommitted_files_count: number;
  has_credential: boolean;
  credential_id?: string | null;
  forge_id?: string | null;
  forge_name?: string | null;
  forge_repo_url?: string | null;
  has_forge_credential?: boolean;
  forge_credential_id?: string | null;
  open_pr?: MountedRepoPullRequestInfo | null;
  upstream_fetch_error?: string | null;
  gitea_enabled: boolean;
  gitea_repo_url?: string | null;
  gitea_mirror_url?: string | null;
  gitea_semantic_branch_url?: string | null;
  gitea_checkpoint_branch_url?: string | null;
  gitea_compare_url?: string | null;
  sandbox_branches: GitDetailsSandboxBranch[];
  gitea_branches: GitDetailsGiteaBranch[];
  branch_matrix?: GitDetailsMatrixRow[];
};

export type SessionGitDetailsResponse = {
  agent_id: string;
  session_id: string;
  repositories: MountedRepoGitDetails[];
};

export interface ToolLabelInfo {
  title: string;
  color: string;
}

export interface ToolInspectInfo {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  backend: string;
  category?: string;
  labels?: ToolLabelInfo[];
  enabled?: boolean;
}

export interface SubAgentInspectInfo {
  name: string;
  description: string;
  subagent_type?: string | null;
  model?: string | null;
}

export interface GitInspectInfo {
  branch: string;
  commit_sha: string | null;
  commit_message: string | null;
  commit_time: string | null;
  repo_name: string;
  gitea_url: string | null;
}

export interface CredentialInspectInfo {
  id: string;
  type: string;
  status: string;
  reason?: string | null;
}

export interface InferenceInspectInfo {
  model_name: string;
  model_url?: string | null;
  provider?: string;
  format: string;
  base_url?: string;
  requires_model_identifier?: boolean;
  credential?: CredentialInspectInfo | null;
  modalities?: ProviderModelModalities;
}

export interface PromptInspectInfo {
  composite: string;
  scaffold: string;
  custom: string;
}

export interface MessageHistoryItem {
  id: string | null;
  role: string;
  content: string | null;
  reasoning?: string | null;
  tool_calls?: Array<Record<string, unknown>> | null;
  tool_call_id?: string | null;
}

export interface HistoryInspectInfo {
  message_count: number;
  checkpoint_step: number;
  messages: MessageHistoryItem[];
}

export interface WorkspaceInspectInfo {
  operational_dir: string;
  files: string[];
}

export interface PlanDocumentInspectInfo {
  path: string;
  format: "markdown" | "text";
  content: string | null;
  oversized: boolean;
  size_bytes?: number | null;
}

export interface TodoInspectItem {
  id?: string | null;
  content: string;
  status: string;
  parent_id?: string | null;
  path?: string | null;
  depth?: number;
}

export interface SkillInspectInfo {
  name: string;
  description: string;
  origin_layer: string;
  sandbox_path: string;
  host_path?: string | null;
  content: string;
  active: boolean;
  loaded?: boolean;
  allowed_tools?: string[];
}

export interface MountedRepoInspectInfo {
  id: string;
  mount_path: string;
  url: string;
  branch: string;
  project_id?: string;
  gitea_repo_name?: string | null;
  gitea_repo_url?: string | null;
  credential?: CredentialInspectInfo | null;
}

export type SteerableEmptyQueueStrategy = "error" | "wait" | "repeat";

export interface SteerableToolCall {
  name: string;
  args: Record<string, unknown>;
}

export interface SteerableError {
  error_type: string;
  message: string;
  status_code?: number | null;
}

export interface SteerableResponse {
  text?: string | null;
  reasoning?: string | null;
  tool_calls?: SteerableToolCall[];
  error?: SteerableError | null;
  /** Scripted token usage; non-zero values make budget rules exercisable. */
  input_tokens?: number;
  output_tokens?: number;
  cached_input_tokens?: number;
}

export interface SteerableInspectInfo {
  instance_id: string;
  role: string;
  strategy: SteerableEmptyQueueStrategy;
  default_response: string;
  wait_timeout: number;
  pending_count: number;
  known_tools?: string[];
  responses?: SteerableResponse[];
}

export interface AttemptInspectInfo {
  id: string;
  index: number;
  parent_attempt_id?: string | null;
  status: string;
  trigger: string;
  trigger_reason?: string | null;
  failure_reason?: string | null;
  tip_commit?: string | null;
  thread_count: number;
}

export interface UsageBucketInfo {
  role: string;
  cost_source: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  cost_usd: number | null;
  call_count: number;
}

export interface UsageTotalsInfo {
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  cost_usd: number | null;
  call_count: number;
  cost_sources: string[];
  buckets: UsageBucketInfo[];
}

export interface UsageBreakdownInfo {
  model: string;
  role: string;
  cost_source: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  cost_usd: number | null;
  call_count: number;
}

export interface UsageInspectInfo {
  currency: string;
  thread: UsageTotalsInfo;
  attempt: UsageTotalsInfo;
  attempt_chain: UsageTotalsInfo;
  session: UsageTotalsInfo;
  session_excluding_daemons: UsageTotalsInfo;
  daemons: UsageTotalsInfo;
  agent: UsageTotalsInfo;
  agent_including_archived: UsageTotalsInfo;
  by_model: UsageBreakdownInfo[];
}

export interface UsageUpdatedEvent {
  type: "USAGE_UPDATED";
  agent_id: string;
  session_id: string;
  attempt_id?: string | null;
  thread_id?: string | null;
  role: "agent" | "daemon";
  daemon_kind?: "naming" | "pr_description" | "autocontinue" | "health_judge" | "plan_execute_supervisor"
    | "chat_prompt_prep" | "chat_supervisor" | null;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  delta_cost_usd?: number | null;
  cost_source: "provider" | "estimated" | "unavailable";
}

export interface BudgetRuleInspectInfo {
  rule_id: string;
  scope: string;
  mode?: string | null;
  unit: string;
  limit: number;
  counter: number;
  fraction: number;
  thresholds_fired: number[];
  latched: boolean;
  suspended: boolean;
}

export interface BudgetInspectInfo {
  rules: BudgetRuleInspectInfo[];
  spend_total_usd?: number | null;
  allowance_offset_usd: number;
  exhausted: boolean;
  disabled: boolean;
  unavailable_cost_calls: number;
  on_exhausted: string;
  when_over_budget: string;
}

export interface ChatSupervisorInspectInfo {
  prompt?: string | null;
  status?: string | null;
  goal_summary?: string;
  change_reason?: string;
  next_check?: string | null;
  adjustment_pct?: number;
  last_directive?: string | null;
  assessment?: string | null;
  issue_summary?: string;
  inference_count?: number;
  prep_inference_count?: number | null;
}

export interface AgentInspectReport {
  agent_id: string;
  agent_name: string | null;
  session_id: string;
  session_name: string | null;
  head_attempt_id?: string | null;
  attempt_count?: number;
  attempts?: AttemptInspectInfo[];
  thread_id: string;
  thread_name: string | null;
  status: AgentStatus;
  git: GitInspectInfo;
  inference: InferenceInspectInfo;
  prompts: PromptInspectInfo;
  tools: ToolInspectInfo[];
  todos?: TodoInspectItem[];
  todo_implementation?: TodoImplementation;
  skills?: SkillInspectInfo[];
  skills_implementation?: SkillsImplementation;
  web_search?: WebSearchImplementation;
  artifacts_implementation?: ArtifactsImplementation;
  subagents: SubAgentInspectInfo[];
  mounted_repositories?: MountedRepoInspectInfo[];
  history: HistoryInspectInfo;
  workspace: WorkspaceInspectInfo;
  plan_document?: PlanDocumentInspectInfo | null;
  steerable_models?: SteerableInspectInfo[];
  native_git_shadow_warning?: string | null;
  usage?: UsageInspectInfo | null;
  health?: HealthInspectInfo | null;
  budget?: BudgetInspectInfo | null;
  chat_supervision?: ChatSupervisorInspectInfo | null;
}

export interface TerminalStreamRequest {
  command: string;
  working_directory?: string | null;
  timeout?: number | null;
}

export type TerminalStreamEvent =
  | { type: "stdout"; data: string }
  | { type: "stderr"; data: string }
  | { type: "exit"; exit_code: number; working_directory: string }
  | { type: "error"; message: string };

export interface TerminalInfoResponse {
  agent_id: string;
  session_id: string;
  operational_dir: string;
  status: string;
  terminal_session_timeout_seconds?: number;
}

export interface TerminalCompleteResponse {
  token: string;
  common_prefix: string;
  candidates: string[];
}

export interface OciImageInfo {
  id: string;
  repository: string;
  tag: string;
  size: string;
  created_since: string;
}

export interface OciContainerInfo {
  id: string;
  name: string;
  image: string;
  state: string;
  status: string;
  ports: string;
  created_at: string;
  command: string;
}

export interface OciInspectReport {
  dind_available: boolean;
  sidecar_name: string;
  sidecar_running: boolean;
  has_persisted_state: boolean;
  persisted_bytes: number | null;
  images: OciImageInfo[];
  containers: OciContainerInfo[];
  error: string | null;
}



