import type {
  AgentConfig,
  AgentDetail,
  AgentInspectReport,
  AgentSummary,
  AgentStatus,
  ArchiveWorkspaceState,
  ArtifactInfo,
  AttemptDetail,
  AttemptSummary,
  BudgetInspectInfo,
  ClickResult,
  ConfigTemplateResponse,
  ConversationMapResponse,
  CreateMountedRepoPrResponse,
  CredentialImpactResponse,
  CredentialItem,
  CredentialListResponse,
  CredentialType,
  EntityMetadataUpdateRequest,
  GeneratePrDescriptionResponse,
  HealthInspectInfo,
  HealthMode,
  MountedRepoPullRequestInfo,
  PaginatedMessagesResponse,
  RetryAttemptRequest,
  RunErrorInfo,
  SessionDetail,
  SessionDiffResponse,
  SessionGitDetailsResponse,
  SessionHealthConfig,
  SteerableEmptyQueueStrategy,
  SteerableInspectInfo,
  SteerableResponse,
  SystemInfoResponse,
  SystemSettings,
  ThreadComment,
  ThreadCommentCreateRequest,
  ThreadCommentUpdateRequest,
  SystemSettingsResponse,
  TerminalCompleteResponse,
  TerminalInfoResponse,
  TerminalStreamEvent,
  TerminalStreamRequest,
  ThreadInfo,
  VaultSecretDetailResponse,
  VaultSecretListResponse,
  VaultTokenResponse,
} from "./types";

const BASE_URL = "/api/v-alpha";

async function handleResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `Request failed with status ${res.status}`;
    try {
      const body = await res.json();
      if (body && body.detail) {
        if (typeof body.detail === "string") {
          detail = body.detail;
        } else if (Array.isArray(body.detail)) {
          detail = body.detail
            .map((err: any) => {
              const loc = Array.isArray(err.loc) ? err.loc.slice(1).join(".") : "";
              const msg = err.msg || JSON.stringify(err);
              return loc ? `${loc}: ${msg}` : msg;
            })
            .join("; ");
        } else {
          detail = JSON.stringify(body.detail);
        }
      }
    } catch {
      // Ignore json parse error
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export async function getConfigTemplate(): Promise<ConfigTemplateResponse> {
  const res = await fetch(`${BASE_URL}/config-template`);
  return handleResponse<ConfigTemplateResponse>(res);
}

export async function getSystemInfo(): Promise<SystemInfoResponse> {
  const res = await fetch(`${BASE_URL}/system/info`);
  return handleResponse<SystemInfoResponse>(res);
}

export async function getSystemSettings(): Promise<SystemSettingsResponse> {
  const res = await fetch(`${BASE_URL}/settings`);
  return handleResponse<SystemSettingsResponse>(res);
}

export async function updateSystemSettings(settings: SystemSettings): Promise<SystemSettingsResponse> {
  const res = await fetch(`${BASE_URL}/settings`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(settings),
  });
  return handleResponse<SystemSettingsResponse>(res);
}

export async function updateConfigTemplate(config: AgentConfig): Promise<ConfigTemplateResponse> {
  const res = await fetch(`${BASE_URL}/config-template`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  return handleResponse<ConfigTemplateResponse>(res);
}

export async function getAgentsTree(): Promise<(AgentSummary & { sessions: SessionDetail[] })[]> {
  const res = await fetch(`${BASE_URL}/tree`);
  return handleResponse<(AgentSummary & { sessions: SessionDetail[] })[]>(res);
}

export async function listAgents(): Promise<AgentSummary[]> {
  const res = await fetch(`${BASE_URL}/agents`);
  return handleResponse<AgentSummary[]>(res);
}

export async function createAgent(payload: {
  name?: string | null;
  config?: AgentConfig | null;
}): Promise<AgentSummary> {
  const res = await fetch(`${BASE_URL}/agents`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<AgentSummary>(res);
}

export async function getAgent(idOrSlug: string): Promise<AgentDetail> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(idOrSlug)}`);
  return handleResponse<AgentDetail>(res);
}

export async function updateAgent(
  idOrSlug: string,
  payload: { name?: string | null; config: AgentConfig }
): Promise<AgentDetail> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(idOrSlug)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<AgentDetail>(res);
}

export async function updateAgentMetadata(
  idOrSlug: string,
  payload: EntityMetadataUpdateRequest
): Promise<AgentDetail> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(idOrSlug)}/metadata`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<AgentDetail>(res);
}


export async function archiveAgent(idOrSlug: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(idOrSlug)}/archive`, {
    method: "POST",
  });
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to archive agent (${res.status}): ${errorText}`);
  }
}

export async function deleteAgent(idOrSlug: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(idOrSlug)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to delete agent (${res.status}): ${errorText}`);
  }
}

export async function createSession(
  agentId: string,
  payload: { name?: string | null; config?: AgentConfig | null }
): Promise<SessionDetail> {
  const res = await fetch(`${BASE_URL}/agent/${encodeURIComponent(agentId)}/session`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<SessionDetail>(res);
}

export async function getSession(agentId: string, sessionId: string): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}`
  );
  return handleResponse<SessionDetail>(res);
}

export async function updateSession(
  agentId: string,
  sessionId: string,
  payload: { name?: string | null; config: AgentConfig }
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function updateSessionMetadata(
  agentId: string,
  sessionId: string,
  payload: EntityMetadataUpdateRequest
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/metadata`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<SessionDetail>(res);
}


export async function listSessionComments(
  agentId: string,
  sessionId: string,
  attemptId?: string
): Promise<ThreadComment[]> {
  const params = new URLSearchParams();
  if (attemptId) params.set("attempt_id", attemptId);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/comments${qs}`
  );
  return handleResponse<ThreadComment[]>(res);
}


export async function createSessionComment(
  agentId: string,
  sessionId: string,
  payload: ThreadCommentCreateRequest
): Promise<ThreadComment> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/comments`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadComment>(res);
}


export async function updateSessionComment(
  agentId: string,
  sessionId: string,
  commentId: string,
  payload: ThreadCommentUpdateRequest
): Promise<ThreadComment> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/comments/${encodeURIComponent(commentId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadComment>(res);
}


export async function deleteSessionComment(
  agentId: string,
  sessionId: string,
  commentId: string,
  threadId?: string
): Promise<void> {
  const params = new URLSearchParams();
  if (threadId) params.set("thread_id", threadId);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/comments/${encodeURIComponent(commentId)}${qs}`,
    { method: "DELETE" }
  );
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to delete comment (${res.status}): ${errorText}`);
  }
}


export async function killSession(agentId: string, sessionId: string): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/kill`,
    {
      method: "POST",
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function togglePauseSession(
  agentId: string,
  sessionId: string,
  paused?: boolean
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/pause`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(paused !== undefined ? { paused } : {}),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function setSessionPinned(
  agentId: string,
  sessionId: string,
  pinned: boolean
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/pin`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned }),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function archiveSession(agentId: string, sessionId: string): Promise<void> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/archive`,
    {
      method: "POST",
    }
  );
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to archive session (${res.status}): ${errorText}`);
  }
}

export async function moveSession(
  agentId: string,
  sessionId: string,
  targetAgentId: string
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/move`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_agent_id: targetAgentId }),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function reorderAgents(agentIds: string[]): Promise<void> {
  const res = await fetch(`${BASE_URL}/agents/order`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ agent_ids: agentIds }),
  });
  if (!res.ok) {
    let detail = `Request failed with status ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // Response carried no JSON envelope; keep the status-based message.
    }
    throw new Error(detail);
  }
}

export async function reorderSessions(agentId: string, sessionIds: string[]): Promise<void> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/sessions/order`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_ids: sessionIds }),
    }
  );
  if (!res.ok) {
    let detail = `Request failed with status ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // Response carried no JSON envelope; keep the status-based message.
    }
    throw new Error(detail);
  }
}

export async function deleteSession(agentId: string, sessionId: string): Promise<void> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}`,
    {
      method: "DELETE",
    }
  );
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to delete session (${res.status}): ${errorText}`);
  }
}

export async function switchSessionMode(
  agentId: string,
  sessionId: string,
  mode: "chat" | "plan"
): Promise<SessionDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/mode`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export interface BranchSessionOptions {
  position?: "before" | "after";
  itemType?: "user_message" | "system_event" | "bot_message" | "bot_thinking" | "tool_call";
  name?: string | null;
  retryInference?: boolean;
  attemptId?: string;
}

export async function branchSession(
  agentId: string,
  sessionId: string,
  targetId: string,
  optionsOrName?: string | null | BranchSessionOptions,
  retryInference?: boolean
): Promise<SessionDetail> {
  let name: string | null = null;
  let position: "before" | "after" = "after";
  let itemType: string | undefined = undefined;
  let retryInf = retryInference ?? false;
  let attemptId: string | undefined = undefined;

  if (optionsOrName && typeof optionsOrName === "object") {
    name = optionsOrName.name ?? null;
    position = optionsOrName.position ?? "after";
    itemType = optionsOrName.itemType;
    retryInf = optionsOrName.retryInference ?? retryInf;
    attemptId = optionsOrName.attemptId;
  } else if (typeof optionsOrName === "string") {
    name = optionsOrName;
  }

  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/branch`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_id: targetId,
        message_id: targetId,
        position,
        item_type: itemType,
        name,
        retry_inference: retryInf,
        ...(attemptId ? { attempt_id: attemptId } : {}),
      }),
    }
  );
  return handleResponse<SessionDetail>(res);
}

export async function listSessionAttempts(
  agentId: string,
  sessionId: string
): Promise<AttemptSummary[]> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/attempts`
  );
  return handleResponse<AttemptSummary[]>(res);
}

export async function getSessionAttempt(
  agentId: string,
  sessionId: string,
  attemptId: string
): Promise<AttemptDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/attempts/${encodeURIComponent(attemptId)}`
  );
  return handleResponse<AttemptDetail>(res);
}

export async function retrySessionAttempt(
  agentId: string,
  sessionId: string,
  payload: RetryAttemptRequest = {}
): Promise<AttemptDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/attempts/retry`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<AttemptDetail>(res);
}

export async function createThread(
  agentId: string,
  sessionId: string,
  payload: { name?: string | null }
): Promise<ThreadInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadInfo>(res);
}

export async function updateThread(
  agentId: string,
  sessionId: string,
  threadId: string,
  payload: { name?: string | null }
): Promise<ThreadInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadInfo>(res);
}

export async function updateThreadMetadata(
  agentId: string,
  sessionId: string,
  threadId: string,
  payload: EntityMetadataUpdateRequest
): Promise<ThreadInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/metadata`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadInfo>(res);
}


export async function listThreadComments(
  agentId: string,
  sessionId: string,
  threadId: string
): Promise<ThreadComment[]> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/comments`
  );
  return handleResponse<ThreadComment[]>(res);
}


export async function createThreadComment(
  agentId: string,
  sessionId: string,
  threadId: string,
  payload: ThreadCommentCreateRequest
): Promise<ThreadComment> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/comments`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadComment>(res);
}


export async function updateThreadComment(
  agentId: string,
  sessionId: string,
  threadId: string,
  commentId: string,
  payload: ThreadCommentUpdateRequest
): Promise<ThreadComment> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/comments/${encodeURIComponent(commentId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<ThreadComment>(res);
}


export async function deleteThreadComment(
  agentId: string,
  sessionId: string,
  threadId: string,
  commentId: string
): Promise<void> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/comments/${encodeURIComponent(commentId)}`,
    { method: "DELETE" }
  );
  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to delete comment (${res.status}): ${errorText}`);
  }
}


export async function acceptThread(
  agentId: string,
  sessionId: string,
  threadId: string
): Promise<ThreadInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/accept`,
    {
      method: "POST",
    }
  );
  return handleResponse<ThreadInfo>(res);
}

export async function getThreadStatus(
  agentId: string,
  sessionId: string,
  threadId: string
): Promise<{ status: AgentStatus; last_error?: RunErrorInfo | null }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/status`
  );
  return handleResponse<{ status: AgentStatus; last_error?: RunErrorInfo | null }>(res);
}

export async function postUserInput(
  agentId: string,
  sessionId: string,
  message: string,
  messageId?: string
): Promise<{ status: string; thread_id: string; message_id?: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/input`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, message_id: messageId }),
    }
  );
  return handleResponse<{ status: string; thread_id: string; message_id?: string }>(res);
}

export interface GetMessagesOptions {
  limit?: number;
  beforeId?: string;
  afterId?: string;
  aroundId?: string;
  tail?: boolean;
  includeReasoning?: boolean;
  includeToolCalls?: boolean;
  includeHealth?: boolean;
  attemptId?: string;
  focusOnly?: boolean;
}

function buildMessagesQuery(options?: GetMessagesOptions): string {
  const params = new URLSearchParams();
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.beforeId) params.set("before_id", options.beforeId);
  if (options?.afterId) params.set("after_id", options.afterId);
  if (options?.aroundId) params.set("around_id", options.aroundId);
  if (options?.tail !== undefined) params.set("tail", String(options.tail));
  if (options?.includeReasoning === false) params.set("include_reasoning", "false");
  if (options?.includeToolCalls === false) params.set("include_tool_calls", "false");
  if (options?.includeHealth === false) params.set("include_health", "false");
  if (options?.attemptId) params.set("attempt_id", options.attemptId);
  if (options?.focusOnly) params.set("focus_only", "true");
  return params.toString() ? `?${params.toString()}` : "";
}

export async function getSessionMessages(
  agentId: string,
  sessionId: string,
  options?: GetMessagesOptions
): Promise<PaginatedMessagesResponse> {
  const qs = buildMessagesQuery(options);

  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/messages${qs}`
  );
  return handleResponse<PaginatedMessagesResponse>(res);
}

export async function getSessionConversationMap(
  agentId: string,
  sessionId: string,
  options?: { attemptId?: string }
): Promise<ConversationMapResponse> {
  const params = new URLSearchParams();
  if (options?.attemptId) params.set("attempt_id", options.attemptId);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/conversation-map${qs}`
  );
  return handleResponse<ConversationMapResponse>(res);
}

export async function getThreadMessages(
  agentId: string,
  sessionId: string,
  threadId: string,
  options?: GetMessagesOptions
): Promise<PaginatedMessagesResponse> {
  const qs = buildMessagesQuery(options);

  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}/messages${qs}`
  );
  return handleResponse<PaginatedMessagesResponse>(res);
}

export interface TranscriptExportOptions {
  preset?: "pr" | "showcase" | "audit" | "minimal";
  include_header?: boolean;
  include_synthetic?: boolean;
  include_supervisory?: boolean;
  include_artifacts?: boolean;
  include_health?: boolean;
  include_errors?: boolean;
  include_inference_stopped?: boolean;
  include_daemons?: boolean;
  include_comments?: boolean;
  include_reasoning?: boolean;
  include_tool_calls?: boolean;
  include_timestamps?: boolean;
  include_hidden_summaries?: boolean;
  include_rewound?: boolean;
  max_message_chars?: number;
}


function buildTranscriptQuery(options?: TranscriptExportOptions): string {
  const params = new URLSearchParams();
  if (!options) return "";
  if (options.preset) params.set("preset", options.preset);
  for (const [key, value] of Object.entries(options)) {
    if (key === "preset" || value === undefined) continue;
    if (typeof value === "boolean") {
      params.set(key, String(value));
    } else if (typeof value === "number") {
      params.set(key, String(value));
    }
  }
  return params.toString() ? `?${params.toString()}` : "";
}


export interface SessionImportResponse {
  session: {
    id: string;
    agent_id: string;
    name: string | null;
    status: string;
    paused: boolean;
  };
  uuid_remapped: boolean;
  past_ids: string[];
  credentials_created: string[];
  credentials_reused: string[];
  warnings: string[];
}

export async function downloadSessionArchive(
  agentId: string,
  sessionId: string,
  options?: { archived?: boolean }
): Promise<{ blob: Blob; filename: string }> {
  const base = options?.archived
    ? archiveBase(agentId, sessionId)
    : `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}`;
  const res = await fetch(`${base}/export`);
  if (!res.ok) {
    let detail = `Export failed: ${res.status}`;
    try {
      const text = await res.text();
      if (text) {
        const parsed = JSON.parse(text);
        detail = typeof parsed?.detail === "string" ? parsed.detail : text;
      }
    } catch {
      // Non-JSON error body
    }
    throw new Error(detail);
  }
  const cd = res.headers.get("Content-Disposition") ?? "";
  const match = cd.match(/filename="?([^"]+)"?/i);
  const filename = match?.[1] ?? `session-${sessionId}.seamus.tar.gz`;
  const blob = await res.blob();
  return { blob, filename };
}

export async function importSessionArchive(
  agentId: string,
  file: File
): Promise<SessionImportResponse> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/sessions/import`,
    {
      method: "POST",
      body: form,
    }
  );
  return handleResponse<SessionImportResponse>(res);
}

/**
 * Fetch the session transcript as Markdown.
 *
 * `handleResponse` parses JSON, so the error path is spelled out here: the
 * backend answers with a Markdown body on success and a JSON `detail` on error.
 */
export async function getSessionTranscript(
  agentId: string,
  sessionId: string,
  options?: TranscriptExportOptions
): Promise<string> {
  const qs = buildTranscriptQuery(options);
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/transcript${qs}`
  );
  if (!res.ok) {
    let detail = `Request failed: ${res.status}`;
    try {
      const text = await res.text();
      if (text) {
        const parsed = JSON.parse(text);
        detail = typeof parsed?.detail === "string" ? parsed.detail : text;
      }
    } catch {
      // Non-JSON error body: keep the status-based message.
    }
    throw new Error(detail);
  }
  return res.text();
}


export function subscribeToThreadStream(
  agentId: string,
  sessionId: string,
  threadId: string,
  onEvent: (event: any) => void,
  onError?: (err: Error) => void,
  replay: boolean = true
): () => void {
  const controller = new AbortController();
  const query = replay ? "" : "?replay=false";
  const url = `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/thread/${encodeURIComponent(threadId)}${query}`;

  (async () => {
    try {
      const res = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: "text/event-stream" },
      });

      if (!res.ok) {
        let detail = "";
        try {
          const errData = await res.json();
          detail = errData?.detail ? `: ${errData.detail}` : "";
        } catch {
          // ignore
        }
        throw new Error(`SSE stream failed with status ${res.status}${detail}`);
      }

      if (!res.body) {
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop() ?? "";

        for (const block of lines) {
          const trimmed = block.trim();
          if (!trimmed) continue;
          for (const line of trimmed.split("\n")) {
            if (line.startsWith("data:")) {
              const jsonStr = line.slice(5).trim();
              if (jsonStr) {
                try {
                  const parsed = JSON.parse(jsonStr);
                  onEvent(parsed);
                } catch {
                  // If raw string event
                  onEvent({ type: "RAW_TEXT", data: jsonStr });
                }
              }
            }
          }
        }
      }
    } catch (err: any) {
      if (!controller.signal.aborted) {
        onError?.(err instanceof Error ? err : new Error(String(err)));
      }
    }
  })();

  return () => {
    controller.abort();
  };
}

export function subscribeToSessionStream(
  agentId: string,
  sessionId: string,
  onEvent: (event: any) => void,
  onError?: (err: Error) => void,
  replay: boolean = true,
  attemptId?: string
): () => void {
  const controller = new AbortController();
  const params = new URLSearchParams();
  if (!replay) params.set("replay", "false");
  if (attemptId) params.set("attempt_id", attemptId);
  const query = params.toString() ? `?${params.toString()}` : "";
  const url = `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/stream${query}`;

  (async () => {
    try {
      const res = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: "text/event-stream" },
      });

      if (!res.ok) {
        let detail = "";
        try {
          const errData = await res.json();
          detail = errData?.detail ? `: ${errData.detail}` : "";
        } catch {
          // ignore
        }
        throw new Error(`SSE session stream failed with status ${res.status}${detail}`);
      }

      if (!res.body) {
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop() ?? "";

        for (const block of lines) {
          const trimmed = block.trim();
          if (!trimmed) continue;
          for (const line of trimmed.split("\n")) {
            if (line.startsWith("data:")) {
              const jsonStr = line.slice(5).trim();
              if (jsonStr) {
                try {
                  const parsed = JSON.parse(jsonStr);
                  onEvent(parsed);
                } catch {
                  // If raw string event
                  onEvent({ type: "RAW_TEXT", data: jsonStr });
                }
              }
            }
          }
        }
      }
    } catch (err: any) {
      if (!controller.signal.aborted) {
        onError?.(err instanceof Error ? err : new Error(String(err)));
      }
    }
  })();

  return () => {
    controller.abort();
  };
}

export async function getAgentInspection(
  agentId: string,
  sessionId: string,
  threadId?: string | null
): Promise<AgentInspectReport> {
  const url = new URL(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/inspect`,
    window.location.origin
  );
  if (threadId) {
    url.searchParams.set("thread_id", threadId);
  }
  const res = await fetch(url.toString());
  return handleResponse<AgentInspectReport>(res);
}

function steerableBaseUrl(agentId: string, sessionId: string): string {
  return `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(
    sessionId
  )}/steerable`;
}

export async function getSteerableModels(
  agentId: string,
  sessionId: string
): Promise<SteerableInspectInfo[]> {
  const res = await fetch(steerableBaseUrl(agentId, sessionId));
  return handleResponse<SteerableInspectInfo[]>(res);
}

export async function appendSteerableResponses(
  agentId: string,
  sessionId: string,
  instanceId: string,
  responses: SteerableResponse[]
): Promise<SteerableInspectInfo> {
  const res = await fetch(
    `${steerableBaseUrl(agentId, sessionId)}/${encodeURIComponent(instanceId)}/responses`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ responses }),
    }
  );
  return handleResponse<SteerableInspectInfo>(res);
}

export async function replaceSteerableResponses(
  agentId: string,
  sessionId: string,
  instanceId: string,
  responses: SteerableResponse[]
): Promise<SteerableInspectInfo> {
  const res = await fetch(
    `${steerableBaseUrl(agentId, sessionId)}/${encodeURIComponent(instanceId)}/responses`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ responses }),
    }
  );
  return handleResponse<SteerableInspectInfo>(res);
}

export async function clearSteerableResponses(
  agentId: string,
  sessionId: string,
  instanceId: string
): Promise<SteerableInspectInfo> {
  // The API exposes no DELETE routes (INV-007); clearing is a replacement
  // with an empty response list.
  return replaceSteerableResponses(agentId, sessionId, instanceId, []);
}

export async function updateSteerableStrategy(
  agentId: string,
  sessionId: string,
  instanceId: string,
  strategy: SteerableEmptyQueueStrategy,
  defaultResponse?: string,
  waitTimeout?: number
): Promise<SteerableInspectInfo> {
  const res = await fetch(
    `${steerableBaseUrl(agentId, sessionId)}/${encodeURIComponent(instanceId)}/strategy`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        strategy,
        default_response: defaultResponse,
        wait_timeout: waitTimeout,
      }),
    }
  );
  return handleResponse<SteerableInspectInfo>(res);
}

export async function updateSessionHealth(
  agentId: string,
  sessionId: string,
  payload: {
    health?: SessionHealthConfig;
    mode?: HealthMode;
    lift_tool_ban?: string;
    clear_guidance?: boolean;
  }
): Promise<HealthInspectInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/health`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<HealthInspectInfo>(res);
}

export async function reseedSession(
  agentId: string,
  sessionId: string,
  reason?: string
): Promise<AttemptDetail> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/health/reseed`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reason ? { reason } : {}),
    }
  );
  return handleResponse<AttemptDetail>(res);
}

export async function extendSessionBudget(
  agentId: string,
  sessionId: string,
  payload: { rule_id?: string | null; usd_limit?: number | string | null; token_limit?: number | null }
): Promise<BudgetInspectInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/budget/extend`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse<BudgetInspectInfo>(res);
}


export async function resetSessionBudget(
  agentId: string,
  sessionId: string
): Promise<BudgetInspectInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/budget/reset`,
    { method: "POST" }
  );
  return handleResponse<BudgetInspectInfo>(res);
}


export async function disableSessionBudget(
  agentId: string,
  sessionId: string
): Promise<BudgetInspectInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/budget/disable`,
    { method: "POST" }
  );
  return handleResponse<BudgetInspectInfo>(res);
}


export async function getSessionDiff(
  agentId: string,
  sessionId: string
): Promise<SessionDiffResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/diff`
  );
  return handleResponse<SessionDiffResponse>(res);
}

export async function listArtifacts(
  agentId: string,
  sessionId: string
): Promise<ArtifactInfo[]> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/artifact`
  );
  return handleResponse<ArtifactInfo[]>(res);
}

export async function getArtifact(
  agentId: string,
  sessionId: string,
  kind: string,
  name: string
): Promise<ArtifactInfo> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/artifact/${encodeURIComponent(kind)}/${encodeURIComponent(name)}`
  );
  return handleResponse<ArtifactInfo>(res);
}

export async function submitArtifact(
  agentId: string,
  sessionId: string,
  kind: string,
  name: string,
  data: Record<string, unknown>
): Promise<{ status: string; artifact_id: string; tool_call_id: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/artifact/${encodeURIComponent(kind)}/${encodeURIComponent(name)}/submit`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data }),
    }
  );
  return handleResponse<{ status: string; artifact_id: string; tool_call_id: string }>(res);
}

export async function clickArtifact(
  agentId: string,
  sessionId: string,
  family: string,
  uuid: string,
  buttonId: string,
  payload: {
    event?: string;
    timestamp?: string;
    context?: Record<string, unknown>;
    data?: Record<string, unknown>;
    comments?: Array<Record<string, unknown>>;
  } = {}
): Promise<ClickResult> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/artifact/${encodeURIComponent(family)}/${encodeURIComponent(uuid)}/click`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        button_id: buttonId,
        event: payload.event || buttonId,
        timestamp: payload.timestamp || new Date().toISOString(),
        context: payload.context || {},
        data: payload.data || {},
        comments: payload.comments || [],
      }),
    }
  );
  return handleResponse<ClickResult>(res);
}

export async function listVaultSecrets(): Promise<VaultSecretListResponse> {
  const res = await fetch(`${BASE_URL}/vault/secrets`);
  return handleResponse<VaultSecretListResponse>(res);
}

export async function createOrUpdateVaultSecret(
  path: string,
  data: Record<string, string>
): Promise<VaultSecretDetailResponse> {
  const res = await fetch(`${BASE_URL}/vault/secrets`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, data }),
  });
  return handleResponse<VaultSecretDetailResponse>(res);
}

export async function getVaultToken(): Promise<VaultTokenResponse> {
  const res = await fetch(`${BASE_URL}/vault/token`);
  return handleResponse<VaultTokenResponse>(res);
}

export async function getTerminalInfo(
  agentId: string,
  sessionId: string
): Promise<TerminalInfoResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/terminal/info`
  );
  return handleResponse<TerminalInfoResponse>(res);
}

export async function completeTerminalInput(
  agentId: string,
  sessionId: string,
  prefix: string,
  workingDirectory?: string
): Promise<TerminalCompleteResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/terminal/complete`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prefix,
        working_directory: workingDirectory,
      }),
    }
  );
  return handleResponse<TerminalCompleteResponse>(res);
}

export async function toggleInspectorTool(
  agentId: string,
  sessionId: string,
  toolName: string,
  enabled: boolean,
  threadId?: string | null
): Promise<AgentInspectReport> {
  const query = threadId ? `?thread_id=${encodeURIComponent(threadId)}` : "";
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/inspector/tools${query}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tool_name: toolName,
        enabled,
      }),
    }
  );
  return handleResponse<AgentInspectReport>(res);
}

export function streamTerminalCommand(
  agentId: string,
  sessionId: string,
  request: TerminalStreamRequest,
  onEvent: (event: TerminalStreamEvent) => void,
  onError?: (err: Error) => void
): () => void {
  const controller = new AbortController();
  const url = `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/terminal/stream`;

  (async () => {
    try {
      const res = await fetch(url, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(request),
      });

      if (!res.ok) {
        throw new Error(`Terminal stream failed with status ${res.status}`);
      }

      if (!res.body) {
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith("data:")) continue;
          const dataStr = trimmed.slice(5).trim();
          if (!dataStr) continue;

          try {
            const event: TerminalStreamEvent = JSON.parse(dataStr);
            onEvent(event);
          } catch (e) {
            console.warn("Failed to parse terminal stream event:", dataStr, e);
          }
        }
      }

      if (buffer.trim().startsWith("data:")) {
        try {
          const dataStr = buffer.trim().slice(5).trim();
          if (dataStr) {
            const event: TerminalStreamEvent = JSON.parse(dataStr);
            onEvent(event);
          }
        } catch (e) {
          console.warn("Failed to parse final terminal stream event:", buffer, e);
        }
      }
    } catch (err: any) {
      if (err.name !== "AbortError" && onError) {
        onError(err);
      }
    }
  })();

  return () => {
    controller.abort();
  };
}

export async function listCredentials(options?: {
  includeArchived?: boolean;
  type?: CredentialType;
}): Promise<CredentialListResponse> {
  const params = new URLSearchParams();
  if (options?.includeArchived) {
    params.set("include_archived", "true");
  }
  if (options?.type) {
    params.set("type", options.type);
  }
  const qs = params.toString();
  const res = await fetch(`${BASE_URL}/credentials${qs ? `?${qs}` : ""}`);
  return handleResponse<CredentialListResponse>(res);
}

export async function upsertCredential(
  payload: Record<string, unknown>
): Promise<CredentialItem> {
  const res = await fetch(`${BASE_URL}/credentials`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleResponse<CredentialItem>(res);
}

export async function getCredentialImpact(
  credId: string
): Promise<CredentialImpactResponse> {
  const res = await fetch(`${BASE_URL}/credentials/${encodeURIComponent(credId)}/impact`);
  return handleResponse<CredentialImpactResponse>(res);
}

export async function testCredential(credId: string): Promise<CredentialItem> {
  const res = await fetch(`${BASE_URL}/credentials/${encodeURIComponent(credId)}/test`, {
    method: "POST",
  });
  return handleResponse<CredentialItem>(res);
}

export async function archiveCredential(credId: string): Promise<CredentialItem> {
  const res = await fetch(`${BASE_URL}/credentials/${encodeURIComponent(credId)}/archive`, {
    method: "POST",
  });
  return handleResponse<CredentialItem>(res);
}

export async function listMountedRepoBranches(
  agentId: string,
  sessionId: string,
  repoId: string
): Promise<{
  repo_id: string;
  mount_name: string;
  branches: string[];
  has_credential: boolean;
}> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/branches`
  );
  return handleResponse(res);
}

export async function pushMountedRepoUpstream(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: { branches: string[]; all: boolean; tags: boolean }
): Promise<{ status: string; repo_id: string; output: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/push`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}

export async function getSessionGitDetails(
  agentId: string,
  sessionId: string
): Promise<SessionGitDetailsResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/git-details`
  );
  return handleResponse<SessionGitDetailsResponse>(res);
}

export async function fetchMountedRepoUpstream(
  agentId: string,
  sessionId: string,
  repoId: string
): Promise<{ status: string; repo_id: string; output: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/fetch`,
    { method: "POST" }
  );
  return handleResponse(res);
}

export async function commitMountedRepoAll(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: { message: string }
): Promise<{ status: string; repo_id: string; output: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/commit`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}


export async function pushMountedRepoToGitea(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: { branches: string[]; all: boolean; tags: boolean }
): Promise<{ status: string; repo_id: string; output: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/gitea/push`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}

export async function pullMountedRepoFromGitea(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: { branch?: string } = {}
): Promise<{ status: string; repo_id: string; output: string }> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/gitea/pull`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}

export async function syncMountedRepoMatrix(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: {
    edge: "upstream_mirror" | "mirror_fork" | "fork_sandbox";
    direction: "push" | "pull";
    branch: string;
    force?: boolean;
  }
): Promise<{
  status: string;
  repo_id: string;
  edge: string;
  direction: string;
  branch: string;
  output: string;
}> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/matrix/sync`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}

export async function getMountedRepoPr(
  agentId: string,
  sessionId: string,
  repoId: string,
  refresh = false
): Promise<MountedRepoPullRequestInfo | null> {
  const qs = refresh ? "?refresh=true" : "";
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/pr${qs}`
  );
  return handleResponse(res);
}

export async function generateMountedRepoPrDescription(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: { from_branch?: string; to_branch?: string }
): Promise<GeneratePrDescriptionResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/pr/generate-description`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}

export async function createMountedRepoPr(
  agentId: string,
  sessionId: string,
  repoId: string,
  payload: {
    from_branch?: string;
    to_branch?: string;
    title: string;
    body?: string;
    draft?: boolean;
    add_session_details?: boolean;
  }
): Promise<CreateMountedRepoPrResponse> {
  const res = await fetch(
    `${BASE_URL}/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(sessionId)}/repositories/${encodeURIComponent(repoId)}/pr`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return handleResponse(res);
}



/**
 * Read-only archive surface.
 *
 * Archived entities are rebuilt from SQL per request and are never registered in the live
 * harness store, so these calls deliberately mirror the live routes without sharing them.
 */
function archiveBase(agentId: string, sessionId: string): string {
  return `${BASE_URL}/archive/agent/${encodeURIComponent(agentId)}/session/${encodeURIComponent(
    sessionId
  )}`;
}

export async function getArchiveTree(): Promise<(AgentSummary & { sessions: SessionDetail[] })[]> {
  const res = await fetch(`${BASE_URL}/archive/tree`);
  return handleResponse<(AgentSummary & { sessions: SessionDetail[] })[]>(res);
}

export async function getArchivedSession(
  agentId: string,
  sessionId: string
): Promise<SessionDetail> {
  const res = await fetch(archiveBase(agentId, sessionId));
  return handleResponse<SessionDetail>(res);
}

export async function listArchivedAttempts(
  agentId: string,
  sessionId: string
): Promise<AttemptSummary[]> {
  const res = await fetch(`${archiveBase(agentId, sessionId)}/attempts`);
  return handleResponse<AttemptSummary[]>(res);
}

export async function getArchivedAttempt(
  agentId: string,
  sessionId: string,
  attemptId: string
): Promise<AttemptDetail> {
  const res = await fetch(
    `${archiveBase(agentId, sessionId)}/attempts/${encodeURIComponent(attemptId)}`
  );
  return handleResponse<AttemptDetail>(res);
}

export async function getArchivedSessionMessages(
  agentId: string,
  sessionId: string,
  options?: GetMessagesOptions
): Promise<PaginatedMessagesResponse> {
  const qs = buildMessagesQuery(options);
  const res = await fetch(`${archiveBase(agentId, sessionId)}/messages${qs}`);
  return handleResponse<PaginatedMessagesResponse>(res);
}

export async function getArchivedSessionConversationMap(
  agentId: string,
  sessionId: string,
  options?: { attemptId?: string }
): Promise<ConversationMapResponse> {
  const params = new URLSearchParams();
  if (options?.attemptId) params.set("attempt_id", options.attemptId);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(`${archiveBase(agentId, sessionId)}/conversation-map${qs}`);
  return handleResponse<ConversationMapResponse>(res);
}

export async function getArchivedThreadMessages(
  agentId: string,
  sessionId: string,
  threadId: string,
  options?: GetMessagesOptions
): Promise<PaginatedMessagesResponse> {
  const qs = buildMessagesQuery(options);
  const res = await fetch(
    `${archiveBase(agentId, sessionId)}/thread/${encodeURIComponent(threadId)}/messages${qs}`
  );
  return handleResponse<PaginatedMessagesResponse>(res);
}

export async function getArchivedTranscript(
  agentId: string,
  sessionId: string,
  options?: TranscriptExportOptions
): Promise<string> {
  const qs = buildTranscriptQuery(options);
  const res = await fetch(`${archiveBase(agentId, sessionId)}/transcript${qs}`);
  if (!res.ok) {
    let detail = `Request failed: ${res.status}`;
    try {
      const text = await res.text();
      if (text) {
        const parsed = JSON.parse(text);
        detail = typeof parsed?.detail === "string" ? parsed.detail : text;
      }
    } catch {
      // Non-JSON error body: keep the status-based message.
    }
    throw new Error(detail);
  }
  return res.text();
}

export async function getArchivedInspection(
  agentId: string,
  sessionId: string,
  threadId?: string | null
): Promise<AgentInspectReport> {
  const params = new URLSearchParams();
  if (threadId) params.set("thread_id", threadId);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await fetch(`${archiveBase(agentId, sessionId)}/inspect${qs}`);
  return handleResponse<AgentInspectReport>(res);
}

export async function getArchivedSessionDiff(
  agentId: string,
  sessionId: string
): Promise<SessionDiffResponse> {
  const res = await fetch(`${archiveBase(agentId, sessionId)}/diff`);
  return handleResponse<SessionDiffResponse>(res);
}

export async function listArchivedArtifacts(
  agentId: string,
  sessionId: string
): Promise<ArtifactInfo[]> {
  const res = await fetch(`${archiveBase(agentId, sessionId)}/artifact`);
  return handleResponse<ArtifactInfo[]>(res);
}

export async function getArchivedArtifact(
  agentId: string,
  sessionId: string,
  kind: string,
  name: string
): Promise<ArtifactInfo> {
  const res = await fetch(
    `${archiveBase(agentId, sessionId)}/artifact/${encodeURIComponent(kind)}/${encodeURIComponent(
      name
    )}`
  );
  return handleResponse<ArtifactInfo>(res);
}

export async function refreshArchivedWorkspace(
  agentId: string,
  sessionId: string
): Promise<ArchiveWorkspaceState> {
  const res = await fetch(`${archiveBase(agentId, sessionId)}/refresh`, { method: "POST" });
  return handleResponse<ArchiveWorkspaceState>(res);
}
