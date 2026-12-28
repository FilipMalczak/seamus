import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  clickArtifact,
  getArchivedArtifact,
  getArchivedSessionMessages,
  getArchivedThreadMessages,
  getArtifact,
  getSessionMessages,
  getThreadMessages,
  getThreadStatus,
  listArchivedArtifacts,
  listArtifacts,
  postUserInput,
  submitArtifact,
  subscribeToSessionStream,
  subscribeToThreadStream,
} from "../api/client";
import type {
  AgentStatus,
  ArtifactInfo,
  BudgetInspectInfo,
  ChatMessage,
  HealthEventInfo,
  HealthInspectInfo,
  HiddenContentSummary,
  ImageAttachment,
  MessagePart,
  SubagentRun,
  ToolCallRecord,
  UsageUpdatedEvent,
} from "../api/types";
import { extractBubblesFromMessages } from "../utils/sequence";

const EMPTY_TURN_EXEMPT_TOOLS = new Set<string>([
  "make_questionnaire",
  "make_form",
  "make_plan",
  "make_artifact",
  "wait_for_click",
  "plan",
  "start_executing",
  "resume_discussing",
  "enter_plan_mode",
]);

function findLastIndex<T>(arr: T[], predicate: (val: T) => boolean): number {
  for (let i = arr.length - 1; i >= 0; i--) {
    if (predicate(arr[i])) return i;
  }
  return -1;
}


function eventLane(event: any): string | null {
  if (!event) return null;
  const raw = event.subagentRunId ?? event.subagent_run_id;
  if (raw == null) return null;
  const lane = String(raw).trim();
  return lane || null;
}

function partMatchesCall(part: MessagePart, callId: string): boolean {
  if (part.type !== "tool_call") return false;
  if (part.toolCall.id === callId) return true;
  const sub = part.toolCall.subagent;
  return Boolean(
    sub && sub.parts.some((sp) => sp.type === "tool_call" && sp.toolCall.id === callId)
  );
}

function messageHasCall(m: ChatMessage, callId: string): boolean {
  if ((m.toolCalls || []).some((c) => c.id === callId)) return true;
  return (m.parts || []).some((p) => partMatchesCall(p, callId));
}

function updateLaneRun(
  messages: ChatMessage[],
  runId: string,
  updater: (run: SubagentRun) => SubagentRun
): ChatMessage[] {
  let changed = false;
  const next = messages.map((m) => {
    if (!m.parts) return m;
    let partsChanged = false;
    const parts = m.parts.map((p) => {
      if (p.type !== "tool_call") return p;
      const sub = p.toolCall.subagent;
      if (!sub || sub.subagentRunId !== runId) return p;
      partsChanged = true;
      return { ...p, toolCall: { ...p.toolCall, subagent: updater(sub) } };
    });
    if (!partsChanged) return m;
    changed = true;
    return { ...m, parts };
  });
  return changed ? next : messages;
}

function appendLanePart(
  messages: ChatMessage[],
  runId: string,
  part: MessagePart
): ChatMessage[] {
  return updateLaneRun(messages, runId, (run) => ({ ...run, parts: [...run.parts, part] }));
}

function appendLaneText(
  messages: ChatMessage[],
  runId: string,
  delta: string,
  timestamp: string,
  kind: "text" | "reasoning"
): ChatMessage[] {
  return updateLaneRun(messages, runId, (run) => {
    const parts = [...run.parts];
    const last = parts[parts.length - 1];
    if (last && last.type === kind) {
      parts[parts.length - 1] = { ...last, content: last.content + delta, timestamp } as MessagePart;
      return { ...run, parts };
    }
    const newPart: MessagePart =
      kind === "text"
        ? { type: "text", id: `subagent-text-${parts.length}`, content: delta, timestamp }
        : {
            type: "reasoning",
            id: `subagent-reasoning-${parts.length}`,
            content: delta,
            isStreaming: true,
            timestamp,
          };
    return { ...run, parts: [...parts, newPart] };
  });
}

function closeLaneStreaming(
  messages: ChatMessage[],
  runId: string,
  kind: "text" | "reasoning"
): ChatMessage[] {
  return updateLaneRun(messages, runId, (run) => {
    const parts = [...run.parts];
    for (let i = parts.length - 1; i >= 0; i--) {
      const p = parts[i];
      if (p.type === kind) {
        parts[i] = { ...p, isStreaming: false } as MessagePart;
        break;
      }
    }
    return { ...run, parts };
  });
}

function closeAllLaneRuns(
  messages: ChatMessage[],
  isError: boolean,
  errorMessage?: string
): ChatMessage[] {
  return messages.map((m) => {
    if (!m.parts) return m;
    let changed = false;
    const parts = m.parts.map((p) => {
      if (p.type !== "tool_call" || !p.toolCall.subagent) return p;
      const sub = p.toolCall.subagent;
      if (sub.status !== "wip") return p;
      changed = true;
      return {
        ...p,
        toolCall: {
          ...p.toolCall,
          subagent: {
            ...sub,
            status: isError ? ("error" as const) : ("done" as const),
            error: isError ? errorMessage ?? null : sub.error,
            parts: sub.parts.map((sp) =>
              sp.type === "text" || sp.type === "reasoning"
                ? { ...sp, isStreaming: false }
                : sp
            ),
          },
        },
      };
    });
    return changed ? { ...m, parts } : m;
  });
}

function mapToolRecord(
  messages: ChatMessage[],
  callId: string,
  updater: (call: ToolCallRecord) => ToolCallRecord
): ChatMessage[] {
  if (!callId) return messages;
  let changed = false;
  const next = messages.map((m) => {
    if (!messageHasCall(m, callId)) return m;
    changed = true;
    const toolCalls = (m.toolCalls || []).map((c) => (c.id === callId ? updater(c) : c));
    const parts = (m.parts || []).map((p) => {
      if (p.type !== "tool_call") return p;
      if (p.toolCall.id === callId) {
        return { ...p, toolCall: updater(p.toolCall) };
      }
      const sub = p.toolCall.subagent;
      if (!sub) return p;
      if (!sub.parts.some((sp) => sp.type === "tool_call" && sp.toolCall.id === callId)) {
        return p;
      }
      return {
        ...p,
        toolCall: {
          ...p.toolCall,
          subagent: {
            ...sub,
            parts: sub.parts.map((sp) =>
              sp.type === "tool_call" && sp.toolCall.id === callId
                ? { ...sp, toolCall: updater(sp.toolCall) }
                : sp
            ),
          },
        },
      };
    });
    return { ...m, toolCalls, parts };
  });
  return changed ? next : messages;
}

function getEventTimestamp(event?: any): string {
  if (event) {
    const raw = event.timestamp || event.created_at || event.time;
    if (raw) {
      try {
        const d = new Date(raw);
        if (!isNaN(d.getTime())) {
          return d.toISOString();
        }
      } catch {
        // Fallback to current time
      }
    }
  }
  return new Date().toISOString();
}

function stopStreamingReasoningParts(parts?: MessagePart[], timestamp?: string): MessagePart[] {
  if (!parts || parts.length === 0) return [];
  let changed = false;
  const updated = parts.map((p) => {
    if (p.type === "reasoning" && p.isStreaming) {
      changed = true;
      return { ...p, isStreaming: false, timestamp: timestamp || p.timestamp };
    }
    return p;
  });
  return changed ? updated : parts;
}

export function prependMessages(prev: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  if (!incoming || incoming.length === 0) return prev;
  if (!prev || prev.length === 0) return incoming;

  const prevMap = new Map<string, ChatMessage>();
  for (const m of prev) {
    prevMap.set(m.id, {
      ...m,
      parts: m.parts ? [...m.parts] : undefined,
      toolCalls: m.toolCalls ? [...m.toolCalls] : undefined,
    });
  }

  const result: ChatMessage[] = [];
  for (const inc of incoming) {
    if (prevMap.has(inc.id)) {
      const existing = prevMap.get(inc.id)!;
      const existingPartIds = new Set(existing.parts?.map((p) => p.id) || []);
      const newParts = (inc.parts || []).filter((p) => !existingPartIds.has(p.id));
      existing.parts = [...newParts, ...(existing.parts || [])];

      const existingCallIds = new Set(existing.toolCalls?.map((tc) => tc.id) || []);
      const newCalls = (inc.toolCalls || []).filter((tc) => !existingCallIds.has(tc.id));
      existing.toolCalls = [...newCalls, ...(existing.toolCalls || [])];
    } else {
      result.push(inc);
    }
  }

  for (const m of prev) {
    result.push(prevMap.get(m.id)!);
  }

  return result;
}

export function appendMessages(prev: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  if (!incoming || incoming.length === 0) return prev;
  if (!prev || prev.length === 0) return incoming;

  const incMap = new Map<string, ChatMessage>();
  for (const inc of incoming) {
    incMap.set(inc.id, {
      ...inc,
      parts: inc.parts ? [...inc.parts] : undefined,
      toolCalls: inc.toolCalls ? [...inc.toolCalls] : undefined,
    });
  }

  const result: ChatMessage[] = [];
  const handledIncIds = new Set<string>();

  for (const m of prev) {
    if (incMap.has(m.id)) {
      const inc = incMap.get(m.id)!;
      const existingPartIds = new Set(m.parts?.map((p) => p.id) || []);
      const newParts = (inc.parts || []).filter((p) => !existingPartIds.has(p.id));
      const mergedParts = [...(m.parts || []), ...newParts];

      const existingCallIds = new Set(m.toolCalls?.map((tc) => tc.id) || []);
      const newCalls = (inc.toolCalls || []).filter((tc) => !existingCallIds.has(tc.id));
      const mergedCalls = [...(m.toolCalls || []), ...newCalls];

      result.push({
        ...m,
        parts: mergedParts.length ? mergedParts : m.parts,
        toolCalls: mergedCalls.length ? mergedCalls : m.toolCalls,
      });
      handledIncIds.add(m.id);
    } else {
      result.push(m);
    }
  }

  for (const inc of incoming) {
    if (!handledIncIds.has(inc.id)) {
      result.push(inc);
    }
  }

  return result;
}

export interface StreamErrorDetails {
  message: string;
  errorType?: string;
  traceback?: string;
}

function getToolArg(args: unknown, key: string): string | undefined {
  if (!args || typeof args !== "object") return undefined;
  const val = (args as Record<string, unknown>)[key];
  return typeof val === "string" ? val : undefined;
}

export function useThreadStream(
  agentId: string | null,
  sessionId: string | null,
  threadId: string | null,
  sessionStatus?: string,
  onThreadTransition?: (toThreadId: string, mode?: string, phase?: string | null) => void,
  onNamed?: (event: any) => void,
  apiBatchSize: number = 50,
  visibility?: {
    showReasoning?: boolean;
    showToolCalls?: boolean;
    showHealth?: boolean;
    attemptId?: string | null;
    isHistoricalAttempt?: boolean;
    archived?: boolean;
    focusOnly?: boolean;
    onAttemptTransition?: (event: any) => void;
    onSessionPausedChange?: (event: any) => void;
    onUsageUpdate?: (event: UsageUpdatedEvent) => void;
    onHealthUpdate?: (health: HealthInspectInfo) => void;
  }
) {
  const attemptId = visibility?.attemptId ?? null;
  const isHistoricalAttempt = Boolean(visibility?.isHistoricalAttempt);
  // Archived sessions read from the read-only /archive surface and never write.
  const archived = Boolean(visibility?.archived);
  const focusOnlyRef = useRef<boolean>(Boolean(visibility?.focusOnly));
  focusOnlyRef.current = Boolean(visibility?.focusOnly);

  // Archived sessions read artifacts from the restored read-only clone instead of the live store.
  const readArtifact = (kind: string, name: string) =>
    archived && agentId && sessionId
      ? getArchivedArtifact(agentId, sessionId, kind, name)
      : getArtifact(agentId as string, sessionId as string, kind, name);
  const onAttemptTransition = visibility?.onAttemptTransition;
  const onSessionPausedChange = visibility?.onSessionPausedChange;
  const onUsageUpdate = visibility?.onUsageUpdate;
  const onHealthUpdate = visibility?.onHealthUpdate;
  const showReasoningRef = useRef<boolean>(visibility?.showReasoning ?? true);
  showReasoningRef.current = visibility?.showReasoning ?? true;
  const showToolCallsRef = useRef<boolean>(visibility?.showToolCalls ?? true);
  showToolCallsRef.current = visibility?.showToolCalls ?? true;
  const showHealthRef = useRef<boolean>(visibility?.showHealth ?? true);
  showHealthRef.current = visibility?.showHealth ?? true;
  const hasOmittedReasoningRef = useRef<boolean>(false);
  const hasOmittedToolCallsRef = useRef<boolean>(false);
  const hasOmittedHealthRef = useRef<boolean>(false);
  const visibilityReqIdRef = useRef<number>(0);
  const [syncingVisibility, setSyncingVisibility] = useState<boolean>(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [hasMoreBefore, setHasMoreBefore] = useState<boolean>(false);
  const [hasMoreAfter, setHasMoreAfter] = useState<boolean>(false);
  const [oldestBubbleId, setOldestBubbleId] = useState<string | null>(null);
  const [newestBubbleId, setNewestBubbleId] = useState<string | null>(null);
  const [totalBubbles, setTotalBubbles] = useState<number>(0);
  const [loadingOlder, setLoadingOlder] = useState<boolean>(false);
  const [loadingNewer, setLoadingNewer] = useState<boolean>(false);

  const hasMoreBeforeRef = useRef<boolean>(false);
  hasMoreBeforeRef.current = hasMoreBefore;
  const hasMoreAfterRef = useRef<boolean>(false);
  hasMoreAfterRef.current = hasMoreAfter;
  // Hidden content trailing the last fetched text bubble; used by the UI to
  // seed the first locally-computed gap when hidden parts are omitted from
  // the fetched region. Pruned payloads mark their messages with
  // `hiddenBefore != null`, so a null ref means the fetched tail is complete.
  const trailingHiddenRef = useRef<HiddenContentSummary | null>(null);
  const oldestBubbleIdRef = useRef<string | null>(null);
  oldestBubbleIdRef.current = oldestBubbleId;
  const newestBubbleIdRef = useRef<string | null>(null);
  newestBubbleIdRef.current = newestBubbleId;
  const loadingOlderRef = useRef<boolean>(false);
  const loadingNewerRef = useRef<boolean>(false);

  const [status, setStatus] = useState<AgentStatus>("AWAITING_USER");
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamErrorDetails, setStreamErrorDetails] = useState<StreamErrorDetails | null>(
    null
  );
  const [sending, setSending] = useState<boolean>(false);
  const [artifacts, setArtifacts] = useState<ArtifactInfo[]>([]);
  const [liveHealth, setLiveHealth] = useState<HealthInspectInfo | null>(null);
  const [liveBudget, setLiveBudget] = useState<BudgetInspectInfo | null>(null);

  const onThreadTransitionRef = useRef(onThreadTransition);
  onThreadTransitionRef.current = onThreadTransition;
  const onAttemptTransitionRef = useRef(onAttemptTransition);
  onAttemptTransitionRef.current = onAttemptTransition;
  const onSessionPausedChangeRef = useRef(onSessionPausedChange);
  onSessionPausedChangeRef.current = onSessionPausedChange;
  const onUsageUpdateRef = useRef(onUsageUpdate);
  onUsageUpdateRef.current = onUsageUpdate;
  const onHealthUpdateRef = useRef(onHealthUpdate);
  onHealthUpdateRef.current = onHealthUpdate;
  const onNamedRef = useRef(onNamed);
  onNamedRef.current = onNamed;

  // Keep ref of messages for mutable updates during streaming chunks
  const messagesRef = useRef<ChatMessage[]>([]);
  messagesRef.current = messages;

  const statusRef = useRef<AgentStatus>("AWAITING_USER");
  const pendingArtifactsRef = useRef<Map<string, ArtifactInfo>>(new Map());
  const artifactsRef = useRef<ArtifactInfo[]>([]);
  artifactsRef.current = artifacts;
  const runActiveRef = useRef<boolean>(false);
  const sawTextInRunRef = useRef<boolean>(false);
  const lastNonTextKindRef = useRef<"tool_call" | "reasoning" | "none">("none");
  const lastToolNameRef = useRef<string | null>(null);
  const sawArtifactInRunRef = useRef<boolean>(false);
  const hadErrorInRunRef = useRef<boolean>(false);
  const currentRunIdRef = useRef<string | null>(null);
  const currentTextMsgRoleRef = useRef<"user" | "assistant">("assistant");

  const attachArtifactToMessages = useCallback((art: ArtifactInfo) => {
    if (art.manifest?.exposition === "tabbed") {
      return;
    }
    const artId = art.uuid || art.name;
    setMessages((prev) => {
      const artPart: MessagePart = {
        type: "artifact",
        id: `artifact-${artId}`,
        artifact: art,
      };

      // 1. If artifact is already in a message, update it in place
      const msgWithArtIdx = findLastIndex(prev, (m) =>
        Boolean(
          m.parts?.some(
            (p) =>
              p.type === "artifact" &&
              (p.artifact?.uuid === artId ||
                p.artifact?.name === artId ||
                p.id === `artifact-${artId}`)
          )
        )
      );
      if (msgWithArtIdx >= 0) {
        const target = prev[msgWithArtIdx];
        const updatedParts = (target.parts || []).map((p) =>
          p.type === "artifact" &&
          (p.artifact?.uuid === artId ||
            p.artifact?.name === artId ||
            p.id === `artifact-${artId}`)
            ? artPart
            : p
        );
        const copy = [...prev];
        copy[msgWithArtIdx] = { ...target, parts: updatedParts };
        return copy;
      }

      // 2. Find the assistant message with the tool call that created this artifact
      const toolCallMsgIdx = findLastIndex(
        prev,
        (m) =>
          m.role === "assistant" &&
          Boolean(
            m.toolCalls?.some(
              (c) =>
                (c.name === "make_questionnaire" ||
                  c.name === "make_form" ||
                  c.name === "make_artifact") &&
                (c.result === artId ||
                  String(c.result).includes(artId) ||
                  getToolArg(c.args, "id") === artId ||
                  getToolArg(c.args, "artifact_id") === artId)
            )
          )
      );

      // 3. Fallback: find any assistant message waiting for this artifact, or with artifact tool calls
      const fallbackMsgIdx = findLastIndex(
        prev,
        (m) =>
          m.role === "assistant" &&
          Boolean(
            m.toolCalls?.some(
              (c) =>
                (c.name === "wait_for_click" &&
                  (getToolArg(c.args, "artifact_id") === artId || !getToolArg(c.args, "artifact_id"))) ||
                c.name === "make_questionnaire" ||
                c.name === "make_form" ||
                c.name === "make_artifact"
            )
          )
      );

      const targetIdx = toolCallMsgIdx >= 0 ? toolCallMsgIdx : fallbackMsgIdx;

      // If messages haven't loaded yet, do NOT create a fake message at the top!
      if (targetIdx < 0 || !prev[targetIdx] || prev[targetIdx].role !== "assistant") {
        return prev;
      }

      const target = prev[targetIdx];
      const parts = target.parts || [];
      // Insert right after make_questionnaire if present
      const tcPartIdx = parts.findIndex(
        (p) =>
          p.type === "tool_call" &&
          (p.toolCall?.name === "make_questionnaire" ||
            p.toolCall?.name === "make_form" ||
            p.toolCall?.name === "make_artifact") &&
          (p.toolCall?.result === artId ||
            String(p.toolCall?.result).includes(artId) ||
            getToolArg(p.toolCall?.args, "id") === artId ||
            getToolArg(p.toolCall?.args, "artifact_id") === artId)
      );

      const newParts = [...parts];
      if (tcPartIdx >= 0) {
        newParts.splice(tcPartIdx + 1, 0, artPart);
      } else {
        newParts.push(artPart);
      }

      const copy = [...prev];
      copy[targetIdx] = { ...target, parts: newParts };
      return copy;
    });
  }, []);

  const flushPendingArtifacts = useCallback(() => {
    if (pendingArtifactsRef.current.size === 0) return;
    const pending = Array.from(pendingArtifactsRef.current.values());
    pendingArtifactsRef.current.clear();
    for (const art of pending) {
      attachArtifactToMessages(art);
    }
  }, [attachArtifactToMessages]);

  useEffect(() => {
    statusRef.current = status;
    if (status === "AWAITING_USER") {
      flushPendingArtifacts();
    }
  }, [status, flushPendingArtifacts]);

  const refreshArtifacts = useCallback(async () => {
    if (!agentId || !sessionId) return [];
    try {
      const list = archived
        ? await listArchivedArtifacts(agentId, sessionId)
        : await listArtifacts(agentId, sessionId);
      setArtifacts(list);
      for (const art of list) {
        if (art.manifest?.exposition !== "tabbed") {
          attachArtifactToMessages(art);
        }
      }
      return list;
    } catch {
      return [];
    }
  }, [agentId, sessionId, archived, attachArtifactToMessages]);

  useEffect(() => {
    if (!agentId || !sessionId) {
      setArtifacts([]);
      return;
    }
    refreshArtifacts();
  }, [agentId, sessionId, threadId, refreshArtifacts]);

  // Reconcile persisted message artifact stubs once session artifacts are loaded:
  // drop tabbed artifacts (rendered via tabs/anchor chips) and hydrate embedded stubs.
  useEffect(() => {
    if (artifacts.length === 0) return;
    const byKey = new Map<string, ArtifactInfo>();
    for (const art of artifacts) {
      if (art.uuid) byKey.set(art.uuid, art);
      if (art.name) byKey.set(art.name, art);
    }

    setMessages((prev) => {
      let changed = false;
      const next = prev.map((m) => {
        if (!m.parts || m.parts.length === 0) return m;
        let partsChanged = false;
        const nextParts: MessagePart[] = [];
        for (const p of m.parts) {
          if (p.type !== "artifact") {
            nextParts.push(p);
            continue;
          }
          const matched =
            (p.artifact?.uuid ? byKey.get(p.artifact.uuid) : undefined) ??
            (p.artifact?.name ? byKey.get(p.artifact.name) : undefined);
          if (!matched) {
            nextParts.push(p);
            continue;
          }
          if (matched.manifest?.exposition === "tabbed") {
            partsChanged = true;
            continue;
          }
          const hasBody =
            Boolean(p.artifact?.body?.length) ||
            Boolean((p.artifact?.card as any)?.components?.length);
          const matchedHasBody =
            Boolean(matched.body?.length) ||
            Boolean((matched.card as any)?.components?.length);
          if (!hasBody && matchedHasBody) {
            partsChanged = true;
            nextParts.push({ ...p, artifact: matched });
          } else {
            nextParts.push(p);
          }
        }
        if (!partsChanged) return m;
        changed = true;
        return { ...m, parts: nextParts };
      });
      return changed ? next : prev;
    });

    // Also attach embedded artifacts that have no stub yet (e.g. if refreshArtifacts
    // finished before fetchInitial populated messages, or if ARTIFACT_CREATED was absent).
    if (messages.length > 0) {
      for (const art of artifacts) {
        if (art.manifest?.exposition === "tabbed") continue;
        const artId = art.uuid || art.name;
        const alreadyAttached = messages.some((m) =>
          m.parts?.some(
            (p) =>
              p.type === "artifact" &&
              (p.artifact?.uuid === artId ||
                p.artifact?.name === artId ||
                p.id === `artifact-${artId}`)
          )
        );
        if (!alreadyAttached) {
          attachArtifactToMessages(art);
        }
      }
    }
  }, [artifacts, messages, attachArtifactToMessages]);

  // Poll status occasionally or fetch initial status
  useEffect(() => {
    // Archived sessions are frozen; their stored status is authoritative, so no polling.
    if (!agentId || !sessionId || !threadId || archived) return;

    let mounted = true;
    getThreadStatus(agentId, sessionId, threadId)
      .then((res) => {
        if (mounted) setStatus(res.status);
      })
      .catch(() => {});

    return () => {
      mounted = false;
    };
  }, [agentId, sessionId, threadId]);

  // Synchronize terminal session states
  useEffect(() => {
    if (sessionStatus && sessionStatus !== "ACTIVE") {
      setStatus((prev) =>
        prev === "AWAITING_LLM" || prev === "EXECUTING_TOOL" ? "ERROR" : prev
      );
      setMessages((prev) =>
        prev.map((m) => {
          if (m.role !== "assistant") return m;
          return {
            ...m,
            isReasoning: false,
            parts: stopStreamingReasoningParts(m.parts),
          };
        })
      );
    }
  }, [sessionStatus]);

  // History fetches are independent of the shared SSE connection so presentation mode changes
  // can reload cursors without interrupting live updates.
  useEffect(() => {
    if (!agentId || !sessionId) {
      setMessages([]);
      return;
    }

    setMessages([]);
    setHasMoreBefore(false);
    hasMoreBeforeRef.current = false;
    setHasMoreAfter(false);
    hasMoreAfterRef.current = false;
    setOldestBubbleId(null);
    oldestBubbleIdRef.current = null;
    setNewestBubbleId(null);
    newestBubbleIdRef.current = null;
    setTotalBubbles(0);
    trailingHiddenRef.current = null;
    hasOmittedReasoningRef.current = false;
    hasOmittedToolCallsRef.current = false;
    hasOmittedHealthRef.current = false;

    let active = true;
    const fetchInitial = async () => {
      try {
        const queryOpts = {
          tail: true,
          limit: apiBatchSize,
          includeReasoning: showReasoningRef.current,
          includeToolCalls: showToolCallsRef.current,
          includeHealth: showHealthRef.current,
          focusOnly: focusOnlyRef.current,
          ...(attemptId && !threadId ? { attemptId } : {}),
        };
        const res = threadId
          ? archived
            ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
            : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
          : archived
            ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
            : await getSessionMessages(agentId, sessionId, queryOpts);
        if (!active) return;
        hasOmittedReasoningRef.current = !queryOpts.includeReasoning;
        hasOmittedToolCallsRef.current = !queryOpts.includeToolCalls;
        hasOmittedHealthRef.current = !queryOpts.includeHealth;
        setMessages((prev) => {
          const resIds = new Set((res.messages || []).map((m) => m.id));
          const newLive = prev.filter((m) => !resIds.has(m.id));
          return [...(res.messages || []), ...newLive];
        });
        setHasMoreBefore(Boolean(res.has_more_before));
        hasMoreBeforeRef.current = Boolean(res.has_more_before);
        setHasMoreAfter(Boolean(res.has_more_after));
        hasMoreAfterRef.current = Boolean(res.has_more_after);
        setOldestBubbleId(res.oldest_bubble_id || null);
        oldestBubbleIdRef.current = res.oldest_bubble_id || null;
        setNewestBubbleId(res.newest_bubble_id || null);
        newestBubbleIdRef.current = res.newest_bubble_id || null;
        setTotalBubbles(res.total_bubbles || 0);
        trailingHiddenRef.current =
          (!queryOpts.includeReasoning || !queryOpts.includeToolCalls) &&
          res.has_more_after
            ? null
            : (res.trailingHidden ?? null);
      } catch (err: any) {
        if (!active) return;
        console.error("Failed to fetch initial messages:", err);
      }
    };
    void fetchInitial();
    return () => {
      active = false;
    };
  }, [agentId, sessionId, threadId, apiBatchSize, attemptId, archived, visibility?.focusOnly]);

  // Connect to SSE stream
  useEffect(() => {
    if (!agentId || !sessionId) {
      return;
    }

    setLiveHealth(null);
    runActiveRef.current = false;
    sawTextInRunRef.current = false;
    lastNonTextKindRef.current = "none";
    lastToolNameRef.current = null;
    sawArtifactInRunRef.current = false;
    hadErrorInRunRef.current = false;
    currentRunIdRef.current = null;
    currentTextMsgRoleRef.current = "assistant";
    setStreamError(null);
    setStreamErrorDetails(null);

    let activeToolGroupId: string | null = null;
    const onEventHandler = (event: any) => {
      const type = event.type || event.event;
      if (type === "STEP_STARTED") {
        if (!eventLane(event)) activeToolGroupId = null;
      }

      if (type === "SUBAGENT_STARTED") {
        const runId = event.subagentRunId || event.subagent_run_id || "";
        const parentCallId =
          event.parentToolCallId || event.parent_tool_call_id || runId;
        const runName = event.name || "subagent";
        const runDescription = event.description ?? null;
        const runTime = getEventTimestamp(event);
        if (runId) {
          setMessages((prev) => {
            const alreadyPresent = prev.some(
              (m) =>
                Boolean(m.toolCalls?.some((c) => c.subagent?.subagentRunId === runId)) ||
                Boolean(
                  (m.parts || []).some(
                    (p) =>
                      p.type === "tool_call" && p.toolCall.subagent?.subagentRunId === runId
                  )
                )
            );
            if (alreadyPresent) return prev;

            const newRun: SubagentRun = {
              subagentRunId: runId,
              name: runName,
              description: runDescription,
              parentToolCallId: parentCallId,
              parentMessageId: event.parentMessageId || event.parent_message_id || null,
              status: "wip",
              result: null,
              error: null,
              parts: [],
            };

            // Lane start may precede the parent's TOOL_CALL_START: pre-create the `task` record.
            const existingIdx = findLastIndex(prev, (m) =>
              Boolean(
                m.toolCalls?.some((c) => c.id === parentCallId) ||
                  (m.parts || []).some(
                    (p) => p.type === "tool_call" && p.toolCall.id === parentCallId
                  )
              )
            );
            if (existingIdx >= 0) {
              const target = prev[existingIdx];
              const copy = [...prev];
              copy[existingIdx] = {
                ...target,
                toolCalls: (target.toolCalls || []).map((c) =>
                  c.id === parentCallId ? { ...c, subagent: newRun } : c
                ),
                parts: (target.parts || []).map((p) =>
                  p.type === "tool_call" && p.toolCall.id === parentCallId
                    ? { ...p, toolCall: { ...p.toolCall, subagent: newRun } }
                    : p
                ),
              };
              return copy;
            }

            const parentCall: ToolCallRecord = {
              id: parentCallId,
              name: "task",
              status: "pending",
              rawArgs: "",
              args: {},
              timestamp: runTime,
              groupId: activeToolGroupId || parentCallId,
              subagent: newRun,
            };
            const parentPart: MessagePart = {
              type: "tool_call",
              id: parentCallId,
              toolCall: parentCall,
              timestamp: runTime,
            };
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  isReasoning: false,
                  toolCalls: [...(last.toolCalls || []), parentCall],
                  parts: [...stopStreamingReasoningParts(last.parts, runTime), parentPart],
                },
              ];
            }
            return [
              ...prev,
              {
                id: `asst-${Date.now()}`,
                role: "assistant",
                text: "",
                toolCalls: [parentCall],
                parts: [parentPart],
                timestamp: runTime,
              },
            ];
          });
        }
      } else if (type === "SUBAGENT_FINISHED" || type === "SUBAGENT_ERROR") {
        const runId = event.subagentRunId || event.subagent_run_id || "";
        if (runId) {
          const isError = type === "SUBAGENT_ERROR";
          const runResult = isError
            ? null
            : typeof event.result === "string"
              ? event.result
              : event.result != null
                ? JSON.stringify(event.result)
                : null;
          const runError = isError ? event.message || "Subagent run failed." : null;
          setMessages((prev) =>
            updateLaneRun(prev, runId, (run) => ({
              ...run,
              status: isError ? "error" : "done",
              result: runResult,
              error: runError,
              parts: run.parts.map((p) =>
                p.type === "text" || p.type === "reasoning" ? { ...p, isStreaming: false } : p
              ),
            }))
          );
        }
      }

        if (type === "ARTIFACT_CREATED") {
          sawArtifactInRunRef.current = true;
          const artId = event.artifact_id || event.artifactId;
          const kind = event.kind || "questionnaires";
          if (artId && agentId && sessionId) {
            readArtifact(kind, artId)
              .then((art) => {
                setArtifacts((prev) => {
                  const idx = prev.findIndex((a) => (a.uuid === artId || a.name === artId));
                  if (idx >= 0) {
                    const next = [...prev];
                    next[idx] = art;
                    return next;
                  }
                  return [...prev, art];
                });

                if (art.manifest?.exposition !== "tabbed") {
                  attachArtifactToMessages(art);
                }
              })
              .catch(() => {});
          }
        } else if (type === "ARTIFACT_UPDATED") {
          sawArtifactInRunRef.current = true;
          const artId = event.artifact_id || event.artifactId || event.name;
          const kind = event.kind || "plans";
          if (artId && agentId && sessionId) {
            readArtifact(kind, artId)
              .then((art) => {
                setArtifacts((prev) => {
                  const idx = prev.findIndex((a) => a.kind === kind && a.name === artId);
                  if (idx >= 0) {
                    const next = [...prev];
                    next[idx] = art;
                    return next;
                  }
                  return [...prev, art];
                });
                setMessages((prev) =>
                  prev.map((m) => {
                    if (!m.parts) return m;
                    const updatedParts = m.parts.map((p) =>
                      p.type === "artifact" &&
                      (p.artifact.name === artId || p.id === `artifact-${artId}`)
                        ? { ...p, artifact: art }
                        : p
                    );
                    return { ...m, parts: updatedParts };
                  })
                );
              })
              .catch(() => {});
          }
        } else if (type === "ARTIFACT_CLOSED") {
          const artId = event.artifact_id || event.artifactId || event.name;
          const kind = event.kind || "plans";
          if (artId && agentId && sessionId) {
            setArtifacts((prev) =>
              prev.map((a) =>
                a.kind === kind && a.name === artId ? { ...a, is_closed: true } : a
              )
            );
            readArtifact(kind, artId)
              .then((art) => {
                setArtifacts((prev) =>
                  prev.map((a) => (a.kind === kind && a.name === artId ? art : a))
                );
              })
              .catch(() => {});
          }
        } else if (type === "ARTIFACT_SUBMITTED") {
          const artId = event.artifact_id || event.artifactId || event.name;
          const kind = event.kind || "questionnaires";
          if (artId && agentId && sessionId) {
            readArtifact(kind, artId)
              .then((art) => {
                setArtifacts((prev) =>
                  prev.map((a) => (a.kind === kind && a.name === artId ? art : a))
                );
                setMessages((prev) =>
                  prev.map((m) => {
                    if (!m.parts) return m;
                    const updatedParts = m.parts.map((p) =>
                      p.type === "artifact" &&
                      (p.artifact.name === artId || p.id === `artifact-${artId}`)
                        ? { ...p, artifact: art }
                        : p
                    );
                    return { ...m, parts: updatedParts };
                  })
                );
              })
              .catch(() => {});
          }
        } else if (type === "ATTEMPT_TRANSITION") {
          runActiveRef.current = false;
          const toAttemptId = String(
            event.to_attempt_id || event.toAttemptId || event.attempt_id || ""
          );
          if (toAttemptId) {
            setMessages((prev) => {
              const alreadyPresent = prev.some(
                (m) => m.attemptTransition?.toAttemptId === toAttemptId
              );
              if (alreadyPresent) return prev;
              return [
                ...prev,
                {
                  id: `attempt-transition-${toAttemptId}`,
                  role: "system",
                  text: "",
                  timestamp: getEventTimestamp(event),
                  attemptTransition: {
                    fromAttemptId: event.from_attempt_id || event.fromAttemptId || null,
                    fromAttemptIndex:
                      event.from_attempt_index ?? event.fromAttemptIndex ?? null,
                    toAttemptId,
                    toAttemptIndex: Number(event.to_attempt_index ?? event.toAttemptIndex ?? 1),
                    trigger: String(event.trigger || "retry"),
                    triggerReason: event.trigger_reason || event.triggerReason || null,
                    fromAttemptStatus:
                      event.from_attempt_status || event.fromAttemptStatus || null,
                    failureReason: event.failure_reason || event.failureReason || null,
                    failureErrorType:
                      event.failure_error_type || event.failureErrorType || null,
                  },
                },
              ];
            });
            onAttemptTransitionRef.current?.(event);
          }
        } else if (type === "THREAD_TRANSITION") {
          runActiveRef.current = false;
          const toThreadId =
            event.to_thread_id ||
            event.toThreadId ||
            event.thread_id ||
            event.threadId;
          if (toThreadId) {
            setMessages((prev) => {
              const alreadyPresent = prev.some(
                (m) => m.threadTransition?.threadId === toThreadId
              );
              if (alreadyPresent) return prev;
              const trimmed =
                prev.length > 0 && prev[prev.length - 1].inferenceStopped
                  ? prev.slice(0, -1)
                  : prev;
              return [
                ...trimmed,
                {
                  id: `transition-${toThreadId}`,
                  role: "system",
                  text: "",
                  timestamp: getEventTimestamp(event),
                  threadTransition: {
                    threadId: toThreadId,
                    threadName: event.thread_name || event.name || null,
                    mode: event.mode,
                    phase: event.phase,
                    modeLabel:
                      event.mode_label ||
                      (event.phase ? `${event.mode}/${event.phase}` : event.mode),
                  },
                },
              ];
            });
            onThreadTransitionRef.current?.(toThreadId, event.mode, event.phase);
          }
        } else if (type === "THREAD_NAMED" || type === "SESSION_NAMED") {
          onNamedRef.current?.(event);
        } else if (type === "USAGE_UPDATED") {
          onUsageUpdateRef.current?.(event as UsageUpdatedEvent);
        } else if (type === "HEALTH_UPDATED") {
          if (event.health) {
            setLiveHealth(event.health as HealthInspectInfo);
            onHealthUpdateRef.current?.(event.health as HealthInspectInfo);
          }
        } else if (type === "BUDGET_UPDATED") {
          if (event.budget) {
            setLiveBudget(event.budget as BudgetInspectInfo);
          }
        } else if (type === "HEALTH_SIGNAL") {
          const signalId = String(
            event.signal_id || event.signalId || event.id || `sig-${Date.now()}`
          );
          const evId = String(event.id || `health-${signalId}`);
          const rawSev = String(event.severity || "warning").toLowerCase();
          const severity: "info" | "warning" | "critical" =
            rawSev === "critical" ? "critical" : rawSev === "info" ? "info" : "warning";
          const healthInfo: HealthEventInfo = {
            eventId: evId,
            signalId,
            family: String(event.family || "model_loop"),
            signalKind: String(event.kind || "unknown"),
            severity,
            signalSummary: String(event.summary || "Session health signal triggered."),
            evidence:
              event.evidence && typeof event.evidence === "object" ? event.evidence : {},
            score: typeof event.score === "number" ? event.score : null,
            mode: event.mode ?? null,
          };
          const eventTime = getEventTimestamp(event);
          setMessages((prev) => {
            if (prev.some((m) => m.id === evId || m.healthEvent?.signalId === signalId)) {
              return prev;
            }
            return [
              ...prev,
              {
                id: evId,
                role: "system",
                text: "",
                timestamp: eventTime,
                healthEvent: healthInfo,
              },
            ];
          });
        } else if (type === "HEALTH_INTERVENTION") {
          const signalId = String(event.signal_id || event.signalId || "");
          const intervId = String(
            event.intervention_id || event.id || `int-${Date.now()}`
          );
          const responder = event.responder ? String(event.responder) : null;
          const interventionStatus = event.status ? String(event.status) : null;
          const fixSummary = event.summary ? String(event.summary) : null;
          const fixDetails =
            event.details && typeof event.details === "object" ? event.details : {};
          const scoreVal = typeof event.score === "number" ? event.score : null;
          const modeVal = event.mode ?? null;
          const eventTime = getEventTimestamp(event);
          setMessages((prev) => {
            const idx = signalId
              ? findLastIndex(prev, (m) => m.healthEvent?.signalId === signalId)
              : -1;
            if (idx >= 0) {
              const next = [...prev];
              const target = next[idx];
              if (target.healthEvent) {
                next[idx] = {
                  ...target,
                  timestamp: eventTime,
                  healthEvent: {
                    ...target.healthEvent,
                    responder: responder || target.healthEvent.responder,
                    interventionStatus:
                      interventionStatus || target.healthEvent.interventionStatus,
                    fixSummary: fixSummary || target.healthEvent.fixSummary,
                    fixDetails: {
                      ...(target.healthEvent.fixDetails || {}),
                      ...fixDetails,
                    },
                    score: scoreVal !== null ? scoreVal : target.healthEvent.score,
                    mode: modeVal ?? target.healthEvent.mode,
                  },
                };
              }
              return next;
            }
            const evId = String(event.id || `health-int-${intervId}`);
            if (prev.some((m) => m.id === evId)) return prev;
            return [
              ...prev,
              {
                id: evId,
                role: "system",
                text: "",
                timestamp: eventTime,
                healthEvent: {
                  eventId: evId,
                  signalId: signalId || intervId,
                  family: "infra_transient",
                  signalKind: "intervention",
                  severity: "info",
                  signalSummary: fixSummary || "Health intervention recorded.",
                  responder,
                  interventionStatus,
                  fixSummary,
                  fixDetails,
                  score: scoreVal,
                  mode: modeVal,
                },
              },
            ];
          });
        } else if (type === "SESSION_PAUSED") {
          if (event.paused && !event.draining) {
            runActiveRef.current = false;
          }
          onSessionPausedChangeRef.current?.(event);
        } else if (type === "STATUS_CHANGED") {
          const nextStatus = event.status as AgentStatus;
          if (nextStatus) {
            statusRef.current = nextStatus;
            setStatus(nextStatus);
            if (nextStatus === "AWAITING_USER") {
              flushPendingArtifacts();
            }
          }
        } else if (type === "RUN_STARTED") {
          runActiveRef.current = true;
          sawTextInRunRef.current = false;
          lastNonTextKindRef.current = "none";
          lastToolNameRef.current = null;
          sawArtifactInRunRef.current = false;
          hadErrorInRunRef.current = false;
          currentRunIdRef.current = event.run_id || event.runId || null;
          currentTextMsgRoleRef.current = "assistant";
          statusRef.current = "AWAITING_LLM";
          setStatus("AWAITING_LLM");
        } else if (type === "RUN_FINISHED") {
          const shouldEmitStopped =
            runActiveRef.current &&
            !hadErrorInRunRef.current &&
            !sawTextInRunRef.current &&
            !sawArtifactInRunRef.current &&
            !EMPTY_TURN_EXEMPT_TOOLS.has(lastToolNameRef.current || "");
          const stopRunId = currentRunIdRef.current;
          const stopLastKind = lastNonTextKindRef.current;
          runActiveRef.current = false;
          setMessages((prev) => closeAllLaneRuns(prev, false));
          statusRef.current = "AWAITING_USER";
          setStatus("AWAITING_USER");
          flushPendingArtifacts();
          if (shouldEmitStopped) {
            const stopId = stopRunId
              ? `inference-stopped-${stopRunId}`
              : `inference-stopped-live-${Date.now()}`;
            const eventTime = getEventTimestamp(event);
            setMessages((prev) => {
              if (
                prev.some(
                  (m) =>
                    m.id === stopId ||
                    (stopRunId && m.inferenceStopped?.runId === stopRunId)
                ) ||
                (prev.length > 0 && Boolean(prev[prev.length - 1].inferenceStopped))
              ) {
                return prev;
              }
              return [
                ...prev,
                {
                  id: stopId,
                  role: "system",
                  text: "",
                  timestamp: eventTime,
                  inferenceStopped: {
                    reason: "empty_response",
                    lastPartKind: stopLastKind,
                    runId: stopRunId,
                  },
                },
              ];
            });
          }
        } else if (type === "RUN_ERROR") {
          hadErrorInRunRef.current = true;
          runActiveRef.current = false;
          statusRef.current = "ERROR";
          setStatus("ERROR");
          flushPendingArtifacts();
          const errMsg = event.message || "Execution encountered an error.";
          const errType = event.error_type || event.errorType || null;
          const errTraceback = event.traceback || null;
          const errTime = getEventTimestamp(event);
          const errId = event.id || `run-error-live-${Date.now()}`;
          setMessages((prev) => {
            const updated = closeAllLaneRuns(prev, true, errMsg).map((m) => {
              if (m.role !== "assistant") return m;
              const stoppedParts = stopStreamingReasoningParts(m.parts);
              const updatedCalls = (m.toolCalls || []).map((c) =>
                c.status === "wip" || c.status === "pending"
                  ? {
                      ...c,
                      status: "error" as const,
                      result: c.result || "Execution interrupted or errored.",
                    }
                  : c
              );
              const finalParts = (stoppedParts || []).map((p) => {
                if (p.type !== "tool_call") return p;
                if (
                  p.toolCall.status === "wip" ||
                  p.toolCall.status === "pending"
                ) {
                  return {
                    ...p,
                    toolCall: {
                      ...p.toolCall,
                      status: "error" as const,
                      result:
                        p.toolCall.result || "Execution interrupted or errored.",
                    },
                  };
                }
                return p;
              });
              return {
                ...m,
                isReasoning: false,
                toolCalls: updatedCalls.length > 0 ? updatedCalls : m.toolCalls,
                parts: finalParts.length > 0 ? finalParts : m.parts,
              };
            });
            const lastMsg = updated[updated.length - 1];
            const isDuplicate = Boolean(
              lastMsg?.runError &&
                lastMsg.runError.message === errMsg &&
                (lastMsg.runError.errorType || null) === errType
            );
            if (isDuplicate) {
              return updated;
            }
            return [
              ...updated,
              {
                id: errId,
                role: "system",
                text: "",
                timestamp: errTime,
                runError: {
                  message: errMsg,
                  errorType: errType,
                  traceback: errTraceback,
                },
              },
            ];
          });
        } else if (type === "TOOL_CALL_START") {
          const lane = eventLane(event);
          const laneEventTime = getEventTimestamp(event);
          const laneCallId = event.tool_call_id || event.toolCallId || "tool-call";
          const laneCallName = event.tool_call_name || event.toolCallName || "tool";
          if (lane) {
            setMessages((prev) =>
              appendLanePart(prev, lane, {
                type: "tool_call",
                id: laneCallId,
                toolCall: {
                  id: laneCallId,
                  name: laneCallName,
                  status: "pending",
                  rawArgs: "",
                  args: {},
                  timestamp: laneEventTime,
                  groupId: laneCallId,
                },
                timestamp: laneEventTime,
              })
            );
            return;
          }
          setStatus("EXECUTING_TOOL");
          const eventTime = laneEventTime;
          const callId = laneCallId;
          const callName = laneCallName;
          sawTextInRunRef.current = false;
          lastNonTextKindRef.current = "tool_call";
          lastToolNameRef.current = callName;
          sawArtifactInRunRef.current = false;
          if (!activeToolGroupId) {
            activeToolGroupId = callId;
          }
          const currentGroupId: string = activeToolGroupId || callId;

          setMessages((prev) => {
            const newCall: ToolCallRecord = {
              id: callId,
              name: callName,
              status: "pending",
              rawArgs: "",
              args: {},
              timestamp: eventTime,
              groupId: currentGroupId,
            };
            const toolPart: MessagePart = {
              type: "tool_call",
              id: callId,
              toolCall: newCall,
              timestamp: eventTime,
            };

            const msgIdx = findLastIndex(prev, (m) =>
              Boolean(m.toolCalls?.some((c) => c.id === callId))
            );

            if (msgIdx >= 0) {
              const target = prev[msgIdx];
              const updatedCalls = (target.toolCalls || []).map((c) =>
                c.id === callId
                  ? {
                      ...c,
                      name: callName || c.name,
                      status: "pending" as const,
                      timestamp: eventTime,
                    }
                  : c
              );
              const updatedParts = (target.parts || []).map((p) =>
                p.type === "tool_call" && p.toolCall.id === callId
                  ? {
                      ...p,
                      timestamp: eventTime,
                      toolCall: {
                        ...p.toolCall,
                        name: callName || p.toolCall.name,
                        status: "pending" as const,
                        timestamp: eventTime,
                      },
                    }
                  : p
              );
              const copy = [...prev];
              copy[msgIdx] = {
                ...target,
                toolCalls: updatedCalls,
                parts: updatedParts,
              };
              return copy;
            }

            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              // Auto-collapse any active reasoning bubble because a new tool bubble started emitting!
              const stoppedParts = stopStreamingReasoningParts(last.parts, eventTime);
              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  isReasoning: false,
                  toolCalls: [...(last.toolCalls || []), newCall],
                  parts: [...stoppedParts, toolPart],
                },
              ];
            } else {
              const asstId =
                event.parent_message_id ||
                event.parentMessageId ||
                event.message_id ||
                event.messageId ||
                `asst-${Date.now()}`;
              return [
                ...prev,
                {
                  id: asstId,
                  role: "assistant",
                  text: "",
                  toolCalls: [newCall],
                  parts: [toolPart],
                  timestamp: eventTime,
                },
              ];
            }
          });
        } else if (
          type === "TOOL_CALL_ARGS" ||
          type === "TOOL_CALL_CHUNK"
        ) {
          const lane = eventLane(event);
          if (lane) {
            const laneTime = getEventTimestamp(event);
            const laneCallId = event.tool_call_id || event.toolCallId || "tool-call";
            const laneDelta =
              event.delta || (typeof event.args === "string" ? event.args : "") || "";
            const laneExplicit =
              typeof event.args === "object" && event.args !== null ? event.args : null;
            setMessages((prev) =>
              mapToolRecord(prev, laneCallId, (call) => {
                const rawArgs = (call.rawArgs || "") + laneDelta;
                let parsedArgs = call.args;
                if (laneExplicit) {
                  parsedArgs = {
                    ...(typeof parsedArgs === "object" && parsedArgs !== null ? parsedArgs : {}),
                    ...laneExplicit,
                  };
                } else if (rawArgs) {
                  try {
                    parsedArgs = JSON.parse(rawArgs);
                  } catch {
                    // Partial JSON chunk, keep accumulating
                  }
                }
                return {
                  ...call,
                  rawArgs,
                  args: parsedArgs,
                  status: call.status === "done" ? "done" : "wip",
                  timestamp: laneTime,
                };
              })
            );
            return;
          }
          setStatus("EXECUTING_TOOL");
          const eventTime = getEventTimestamp(event);
          const callId = event.tool_call_id || event.toolCallId || "tool-call";
          const delta =
            event.delta || (typeof event.args === "string" ? event.args : "") || "";
          const explicitArgs =
            typeof event.args === "object" && event.args !== null ? event.args : null;
          const callName = event.tool_call_name || event.toolCallName;

          setMessages((prev) => {
            let msgIdx = findLastIndex(prev, (m) =>
              Boolean(m.toolCalls?.some((c) => c.id === callId))
            );
            if (msgIdx < 0 && prev.length > 0 && prev[prev.length - 1].role === "assistant") {
              msgIdx = prev.length - 1;
            }
            if (msgIdx < 0) return prev;

            const target = prev[msgIdx];
            const existingCalls = target.toolCalls || [];
            const callIdx = existingCalls.findIndex((c) => c.id === callId);

            let updatedCall: ToolCallRecord;
            let updatedCalls: ToolCallRecord[];

            if (callIdx >= 0) {
              const existing = existingCalls[callIdx];
              const accumulatedRaw = (existing.rawArgs || "") + delta;
              let parsed = existing.args;
              if (explicitArgs) {
                parsed = {
                  ...(typeof parsed === "object" && parsed !== null ? parsed : {}),
                  ...explicitArgs,
                };
              } else if (accumulatedRaw) {
                try {
                  parsed = JSON.parse(accumulatedRaw);
                } catch {
                  // Partial JSON chunk, keep accumulating
                }
              }

              updatedCall = {
                ...existing,
                name: callName || existing.name,
                rawArgs: accumulatedRaw,
                args: parsed,
                status:
                  existing.status === "wip" || existing.status === "done"
                    ? existing.status
                    : "pending",
                timestamp: eventTime,
              };
              updatedCalls = [...existingCalls];
              updatedCalls[callIdx] = updatedCall;
            } else {
              let parsed: any = explicitArgs || {};
              if (delta) {
                try {
                  parsed = JSON.parse(delta);
                } catch {
                  // Partial JSON
                }
              }
              updatedCall = {
                id: callId,
                name: callName || "tool",
                rawArgs: delta,
                args: parsed,
                status: "pending",
                timestamp: eventTime,
              };
              updatedCalls = [...existingCalls, updatedCall];
            }

            // Sync into chronological parts
            const currentParts = target.parts || [];
            const partIdx = currentParts.findIndex(
              (p) => p.type === "tool_call" && p.toolCall.id === callId
            );
            let updatedParts: MessagePart[];
            if (partIdx >= 0) {
              updatedParts = [...currentParts];
              updatedParts[partIdx] = {
                type: "tool_call",
                id: callId,
                toolCall: updatedCall,
                timestamp: eventTime,
              };
            } else {
              updatedParts = [
                ...currentParts,
                { type: "tool_call", id: callId, toolCall: updatedCall, timestamp: eventTime },
              ];
            }

            const copy = [...prev];
            copy[msgIdx] = {
              ...target,
              toolCalls: updatedCalls,
              parts: updatedParts,
            };
            return copy;
          });
        } else if (type === "TOOL_CALL_END") {
          const lane = eventLane(event);
          if (lane) {
            const laneTime = getEventTimestamp(event);
            const laneCallId = event.tool_call_id || event.toolCallId;
            if (laneCallId) {
              setMessages((prev) =>
                mapToolRecord(prev, laneCallId, (call) => {
                  let parsed = call.args;
                  if ((!parsed || Object.keys(parsed).length === 0) && call.rawArgs) {
                    try {
                      parsed = JSON.parse(call.rawArgs);
                    } catch {
                      // Not valid JSON
                    }
                  }
                  return {
                    ...call,
                    args: parsed,
                    status: call.status === "done" ? "done" : "wip",
                    timestamp: laneTime,
                  };
                })
              );
            }
            return;
          }
          setStatus("EXECUTING_TOOL");
          const eventTime = getEventTimestamp(event);
          const callId = event.tool_call_id || event.toolCallId;

          setMessages((prev) => {
            const msgIdx = findLastIndex(prev, (m) =>
              Boolean(m.toolCalls?.some((c) => !callId || c.id === callId))
            );
            if (msgIdx < 0) return prev;

            const target = prev[msgIdx];
            const updatedCalls = (target.toolCalls || []).map((c) => {
              if (callId && c.id !== callId) return c;
              let parsed = c.args;
              if ((!parsed || Object.keys(parsed).length === 0) && c.rawArgs) {
                try {
                  parsed = JSON.parse(c.rawArgs);
                } catch {
                  // Not valid JSON
                }
              }
              return {
                ...c,
                args: parsed,
                status: c.status === "done" ? ("done" as const) : ("wip" as const),
                timestamp: eventTime,
              };
            });

            const updatedParts = (target.parts || []).map((p) => {
              if (p.type !== "tool_call") return p;
              if (callId && p.toolCall.id !== callId) return p;
              const matched = updatedCalls.find((c) => c.id === p.toolCall.id);
              return matched
                ? { ...p, toolCall: matched, timestamp: eventTime }
                : {
                    ...p,
                    timestamp: eventTime,
                    toolCall: {
                      ...p.toolCall,
                      status: p.toolCall.status === "done" ? ("done" as const) : ("wip" as const),
                      timestamp: eventTime,
                    },
                  };
            });

            const copy = [...prev];
            copy[msgIdx] = {
              ...target,
              toolCalls: updatedCalls,
              parts: updatedParts,
            };
            return copy;
          });
        } else if (
          type === "CUSTOM" &&
          (event.name || event.custom_event_name) === "SeamusToolOutputChunk"
        ) {
          const payload = event.value || event.data || {};
          const callId = payload.tool_call_id || payload.toolCallId;
          const stream = payload.stream;
          const text = payload.text;
          if (callId && (stream === "stdout" || stream === "stderr") && typeof text === "string") {
            setMessages((prev) =>
              mapToolRecord(prev, callId, (call) => ({
                ...call,
                outputProgress: {
                  stdout: (call.outputProgress?.stdout || "") + (stream === "stdout" ? text : ""),
                  stderr: (call.outputProgress?.stderr || "") + (stream === "stderr" ? text : ""),
                },
              }))
            );
          }
        } else if (
          type === "CUSTOM" &&
          (event.name || event.custom_event_name) === "SeamusEarlyToolResult"
        ) {
          const payload = event.value || event.data || {};
          const callId = payload.tool_call_id || payload.toolCallId;
          if (callId) {
            const eventTime = getEventTimestamp(event);
            const result = payload.result;
            const isError = Boolean(payload.is_error || payload.isError);
            setMessages((prev) =>
              mapToolRecord(prev, callId, (call) => ({
                ...call,
                result,
                outputProgress: undefined,
                status: isError ? "error" : "done",
                timestamp: eventTime,
              }))
            );
          }
        } else if (type === "TOOL_CALL_RESULT") {
          const lane = eventLane(event);
          if (lane) {
            const laneTime = getEventTimestamp(event);
            const laneCallId = event.tool_call_id || event.toolCallId;
            const laneResult = event.content ?? event.result ?? event.output;
            const laneIsError = Boolean(
              event.is_error || event.isError || event.status === "error"
            );
            if (laneCallId) {
              setMessages((prev) =>
                mapToolRecord(prev, laneCallId, (call) => ({
                  ...call,
                  result: laneResult,
                  outputProgress: undefined,
                  status: laneIsError ? "error" : "done",
                  timestamp: laneTime,
                }))
              );
            }
            return;
          }
          activeToolGroupId = null;
          sawTextInRunRef.current = false;
          lastNonTextKindRef.current = "tool_call";
          setStatus("AWAITING_LLM");
          const eventTime = getEventTimestamp(event);
          const callId = event.tool_call_id || event.toolCallId;
          const result = event.content ?? event.result ?? event.output;
          const isError = Boolean(
            event.is_error || event.isError || event.status === "error"
          );

          setMessages((prev) => {
            let msgIdx = findLastIndex(prev, (m) =>
              Boolean(m.toolCalls?.some((c) => !callId || c.id === callId))
            );
            if (msgIdx < 0 && prev.length > 0 && prev[prev.length - 1].role === "assistant") {
              msgIdx = prev.length - 1;
            }
            if (msgIdx < 0) return prev;

            const target = prev[msgIdx];
            const updatedCalls = (target.toolCalls || []).map((c) =>
              !callId || c.id === callId
                ? {
                    ...c,
                    result,
                    outputProgress: undefined,
                    status: isError ? ("error" as const) : ("done" as const),
                    timestamp: eventTime,
                  }
                : c
            );

            const updatedParts = (target.parts || []).map((p) => {
              if (p.type !== "tool_call") return p;
              if (callId && p.toolCall.id !== callId) return p;
              const matched = updatedCalls.find((c) => c.id === p.toolCall.id);
              return matched
                ? { ...p, toolCall: matched, timestamp: eventTime }
                : {
                    ...p,
                    timestamp: eventTime,
                    toolCall: {
                      ...p.toolCall,
                      result,
                      outputProgress: undefined,
                      status: isError ? ("error" as const) : ("done" as const),
                      timestamp: eventTime,
                    },
                  };
            });

            const copy = [...prev];
            copy[msgIdx] = {
              ...target,
              toolCalls: updatedCalls,
              parts: updatedParts,
            };
            return copy;
          });
        } else if (
          type === "REASONING_START" ||
          type === "REASONING_MESSAGE_START"
        ) {
          const lane = eventLane(event);
          if (lane) {
            const laneTime = getEventTimestamp(event);
            const laneMsgId = event.message_id || event.messageId || `reasoning-${Date.now()}`;
            setMessages((prev) =>
              appendLanePart(prev, lane, {
                type: "reasoning",
                id: laneMsgId,
                content: "",
                isStreaming: true,
                timestamp: laneTime,
              })
            );
            return;
          }
          activeToolGroupId = null;
          setStatus("AWAITING_LLM");
          const eventTime = getEventTimestamp(event);
          const msgId = event.message_id || event.messageId || `reasoning-${Date.now()}`;

          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              const currentParts = last.parts || [];
              const lastPart = currentParts[currentParts.length - 1];
              let updatedParts = currentParts;
              if (lastPart && lastPart.type === "reasoning" && lastPart.isStreaming) {
                // Already streaming this reasoning part
              } else {
                updatedParts = [
                  ...stopStreamingReasoningParts(currentParts, eventTime),
                  { type: "reasoning", id: msgId, content: "", isStreaming: true, timestamp: eventTime },
                ];
              }
              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  isReasoning: true,
                  parts: updatedParts,
                },
              ];
            } else {
              const asstId =
                event.message_id ||
                event.messageId ||
                `asst-${Date.now()}`;
              return [
                ...prev,
                {
                  id: asstId,
                  role: "assistant",
                  text: "",
                  reasoning: "",
                  isReasoning: true,
                  parts: [{ type: "reasoning", id: msgId, content: "", isStreaming: true, timestamp: eventTime }],
                  timestamp: eventTime,
                },
              ];
            }
          });
        } else if (
          type === "REASONING_MESSAGE_CONTENT" ||
          type === "REASONING_MESSAGE_CHUNK"
        ) {
          const lane = eventLane(event);
          const laneDelta = event.delta || event.content || event.text || "";
          if (lane) {
            if (!laneDelta) return;
            const laneTime = getEventTimestamp(event);
            setMessages((prev) =>
              appendLaneText(prev, lane, laneDelta, laneTime, "reasoning")
            );
            return;
          }
          setStatus("AWAITING_LLM");
          const eventTime = getEventTimestamp(event);
          const msgId = event.message_id || event.messageId;
          const delta = event.delta || event.content || event.text || "";
          if (!delta) return;
          if (String(delta).trim()) {
            sawTextInRunRef.current = false;
            if (lastNonTextKindRef.current !== "tool_call") {
              lastNonTextKindRef.current = "reasoning";
            }
          }

          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              const currentReasoning = last.reasoning || "";
              const currentParts = last.parts || [];
              const lastPart = currentParts[currentParts.length - 1];
              let updatedParts: MessagePart[];

              if (lastPart && lastPart.type === "reasoning" && lastPart.isStreaming) {
                updatedParts = [
                  ...currentParts.slice(0, -1),
                  { ...lastPart, content: lastPart.content + delta, isStreaming: true, timestamp: eventTime },
                ];
              } else {
                updatedParts = [
                  ...stopStreamingReasoningParts(currentParts, eventTime),
                  {
                    type: "reasoning",
                    id: msgId || `reasoning-${Date.now()}`,
                    content: delta,
                    isStreaming: true,
                    timestamp: eventTime,
                  },
                ];
              }

              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  reasoning: currentReasoning + delta,
                  isReasoning: true,
                  parts: updatedParts,
                },
              ];
            } else {
              const newMsgId = msgId || `reasoning-${Date.now()}`;
              const asstId =
                event.message_id ||
                event.messageId ||
                `asst-${Date.now()}`;
              return [
                ...prev,
                {
                  id: asstId,
                  role: "assistant",
                  text: "",
                  reasoning: delta,
                  isReasoning: true,
                  parts: [
                    { type: "reasoning", id: newMsgId, content: delta, isStreaming: true, timestamp: eventTime },
                  ],
                  timestamp: eventTime,
                },
              ];
            }
          });
        } else if (
          type === "REASONING_MESSAGE_END" ||
          type === "REASONING_END"
        ) {
          const lane = eventLane(event);
          if (lane) {
            setMessages((prev) => closeLaneStreaming(prev, lane, "reasoning"));
            return;
          }
          const eventTime = getEventTimestamp(event);
          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  isReasoning: false,
                  parts: stopStreamingReasoningParts(last.parts, eventTime),
                },
              ];
            }
            return prev;
          });
        } else if (type === "TEXT_MESSAGE_START") {
          const daemon = event.metadata?.daemon;
          if (daemon) {
            const eventTime = getEventTimestamp(event);
            const msgId = event.message_id || event.messageId || `daemon-${Date.now()}`;
            setMessages((prev) => {
              if (prev.some((m) => m.id === msgId)) return prev;
              return [
                ...prev,
                {
                  id: msgId,
                  role: "system",
                  text: "",
                  daemon,
                  timestamp: eventTime,
                },
              ];
            });
            return;
          }
          const lane = eventLane(event);
          if (lane) {
            const laneTime = getEventTimestamp(event);
            const laneMsgId = event.message_id || event.messageId || `msg-${Date.now()}`;
            setMessages((prev) =>
              appendLanePart(prev, lane, {
                type: "text",
                id: laneMsgId,
                content: "",
                timestamp: laneTime,
              })
            );
            return;
          }
          activeToolGroupId = null;
          const eventTime = getEventTimestamp(event);
          const msgId = event.message_id || event.messageId || `msg-${Date.now()}`;
          const role = event.role === "user" ? "user" : "assistant";
          currentTextMsgRoleRef.current = role;
          if (role === "assistant") {
            setStatus("AWAITING_LLM");
          }

          setMessages((prev) => {
            const existingIdx = prev.findIndex((m) => m.id === msgId);
            if (existingIdx >= 0) {
              return prev;
            }
            const last = prev[prev.length - 1];
            if (role === "assistant" && last && last.role === "assistant") {
              // Another bubble started emitting (text)! Auto-collapse any active reasoning bubble
              const stoppedParts = stopStreamingReasoningParts(last.parts, eventTime);
              const textPart: MessagePart = {
                type: "text",
                id: msgId,
                content: "",
                timestamp: eventTime,
              };
              const updatedId =
                !last.id || last.id.startsWith("asst-") ? msgId : last.id;
              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  id: updatedId,
                  isReasoning: false,
                  parts: [...stoppedParts, textPart],
                },
              ];
            }
            return [
              ...prev,
              {
                id: msgId,
                role,
                text: "",
                parts:
                  role === "assistant"
                    ? [{ type: "text", id: msgId, content: "", timestamp: eventTime }]
                    : undefined,
                timestamp: eventTime,
              },
            ];
          });
        } else if (
          type === "TEXT_MESSAGE_CHUNK" ||
          type === "TEXT_MESSAGE_CONTENT"
        ) {
          const daemon = event.metadata?.daemon;
          const daemonDelta = event.delta || event.content || event.text || "";
          if (daemon) {
            if (!daemonDelta) return;
            const eventTime = getEventTimestamp(event);
            const msgId = event.message_id || event.messageId || `daemon-${Date.now()}`;
            setMessages((prev) => {
              const idx = prev.findIndex((m) => m.id === msgId);
              if (idx >= 0) {
                const copy = [...prev];
                copy[idx] = { ...prev[idx], text: (prev[idx].text || "") + daemonDelta };
                return copy;
              }
              return [
                ...prev,
                {
                  id: msgId,
                  role: "system",
                  text: daemonDelta,
                  daemon,
                  timestamp: eventTime,
                },
              ];
            });
            return;
          }
          const lane = eventLane(event);
          const laneText = event.delta || event.content || event.text || "";
          if (lane) {
            if (!laneText) return;
            const laneTime = getEventTimestamp(event);
            setMessages((prev) => appendLaneText(prev, lane, laneText, laneTime, "text"));
            return;
          }
          const eventTime = getEventTimestamp(event);
          const msgId = event.message_id || event.messageId;
          const delta = event.delta || event.content || event.text || "";
          if (
            String(delta).trim() &&
            event.role !== "user" &&
            currentTextMsgRoleRef.current !== "user"
          ) {
            sawTextInRunRef.current = true;
          }

          setMessages((prev) => {
            // If msgId matches an existing message, update it
            if (msgId) {
              const idx = prev.findIndex((m) => m.id === msgId);
              if (idx >= 0) {
                const target = prev[idx];
                // If this is an optimistic user message that already has the exact text, don't duplicate
                if (target.role === "user" && target.text === delta) {
                  return prev;
                }
                const currentParts = target.parts || [];
                const stopped = stopStreamingReasoningParts(currentParts, eventTime);
                const lastPart = stopped[stopped.length - 1];
                let updatedParts: MessagePart[];
                if (lastPart && lastPart.type === "text") {
                  updatedParts = [
                    ...stopped.slice(0, -1),
                    { ...lastPart, content: lastPart.content + delta, timestamp: eventTime },
                  ];
                } else {
                  updatedParts = [
                    ...stopped,
                    { type: "text", id: msgId, content: delta, timestamp: eventTime },
                  ];
                }

                const updated = {
                  ...target,
                  text: target.text ? target.text + delta : delta,
                  parts: updatedParts,
                  isReasoning: false,
                };
                const copy = [...prev];
                copy[idx] = updated;
                return copy;
              }
            }

            // Fallback: append to last assistant message if one exists
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant") {
              const currentParts = last.parts || [];
              const stopped = stopStreamingReasoningParts(currentParts, eventTime);
              const lastPart = stopped[stopped.length - 1];
              let updatedParts: MessagePart[];
              if (lastPart && lastPart.type === "text") {
                updatedParts = [
                  ...stopped.slice(0, -1),
                  { ...lastPart, content: lastPart.content + delta, timestamp: eventTime },
                ];
              } else {
                updatedParts = [
                  ...stopped,
                  {
                    type: "text",
                    id: msgId || `text-${Date.now()}`,
                    content: delta,
                    timestamp: eventTime,
                  },
                ];
              }

              return [
                ...prev.slice(0, -1),
                {
                  ...last,
                  text: last.text + delta,
                  parts: updatedParts,
                  isReasoning: false,
                },
              ];
            } else {
              setStatus("AWAITING_LLM");
              const newMsgId = msgId || `msg-${Date.now()}`;
              return [
                ...prev,
                {
                  id: newMsgId,
                  role: "assistant",
                  text: delta,
                  parts: [{ type: "text", id: newMsgId, content: delta, timestamp: eventTime }],
                  timestamp: eventTime,
                },
              ];
            }
          });
        } else if (type === "TEXT_MESSAGE_END") {
          if (event.metadata?.daemon) {
            // A daemon answer is never an assistant part: closing it must not
            // touch the trailing assistant bubble.
            return;
          }
          const lane = eventLane(event);
          if (lane) {
            setMessages((prev) => closeLaneStreaming(prev, lane, "text"));
            return;
          }
          const eventTime = getEventTimestamp(event);
          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.role === "assistant" && last.parts && last.parts.length > 0) {
              const lastPart = last.parts[last.parts.length - 1];
              if (lastPart && lastPart.type === "text") {
                const updatedParts = [
                  ...last.parts.slice(0, -1),
                  { ...lastPart, timestamp: eventTime },
                ];
                return [
                  ...prev.slice(0, -1),
                  { ...last, parts: updatedParts },
                ];
              }
            }
            return prev;
          });
        } else if (type === "USER_MESSAGE") {
          activeToolGroupId = null;
          // Replayed user message
          const eventTime = getEventTimestamp(event);
          const text =
            (typeof event.content === "string" ? event.content : event.content?.[0]?.text) ||
            event.text ||
            "";
          const msgId = event.id || `user-${Date.now()}`;
          setMessages((prev) => {
            const existing = prev.find((m) => m.id === msgId);
            if (existing) {
              return prev.map((message) =>
                message.id === msgId
                  ? { ...message, attachments: event.attachments || message.attachments }
                  : message
              );
            }
            return [
              ...prev,
              {
                id: msgId,
                role: "user",
                text,
                attachments: event.attachments || [],
                timestamp: eventTime,
              },
            ];
          });
        } else if (type === "MESSAGES_SNAPSHOT") {
          const snapshotMsgs = event.messages || [];
          if (!Array.isArray(snapshotMsgs) || snapshotMsgs.length === 0) return;

          const toolResults = new Map<string, unknown>();
          for (const m of snapshotMsgs) {
            const role = m.role || m.type;
            const callRef = m.toolCallId || m.tool_call_id;
            if (role === "tool" && callRef) {
              toolResults.set(callRef, m.content);
            }
          }

          setMessages((prev) => {
            if (prev.length === 0) {
              const rebuilt: ChatMessage[] = [];
              for (const m of snapshotMsgs) {
                const role = m.role || m.type;
                const msgTime = m.timestamp || m.created_at || new Date().toISOString();
                if (role === "user") {
                  const text =
                    typeof m.content === "string"
                      ? m.content
                      : m.content?.[0]?.text || "";
                  rebuilt.push({
                    id: m.id || `user-${rebuilt.length}`,
                    role: "user",
                    text,
                    timestamp: msgTime,
                  });
                } else if (role === "assistant") {
                  const text = typeof m.content === "string" ? m.content : "";
                  const rawCalls = m.toolCalls || m.tool_calls || [];
                  const toolCalls: ToolCallRecord[] = rawCalls.map((tc: any) => {
                    const id = tc.id;
                    const name = tc.function?.name || tc.name || "tool";
                    const tcTime = tc.timestamp || tc.created_at || msgTime;
                    const rawArgs =
                      tc.function?.arguments ||
                      (typeof tc.args === "string"
                        ? tc.args
                        : JSON.stringify(tc.args || {}));
                    let parsedArgs: any = undefined;
                    try {
                      parsedArgs = JSON.parse(rawArgs);
                    } catch {
                      parsedArgs = rawArgs;
                    }
                    const res = toolResults.get(id);
                    const isTerminal = Boolean(sessionStatus && sessionStatus !== "ACTIVE");
                    const toolStatus =
                      res !== undefined
                        ? ("done" as const)
                        : isTerminal
                          ? ("error" as const)
                          : ("wip" as const);
                    return {
                      id,
                      name,
                      status: toolStatus,
                      rawArgs,
                      args: parsedArgs,
                      result: res !== undefined ? res : isTerminal ? "Execution interrupted." : undefined,
                      timestamp: tcTime,
                    };
                  });

                  // Build chronological parts
                  const parts: MessagePart[] = [];
                  const reasoningText = m.reasoning || m.reasoning_content;
                  if (reasoningText) {
                    parts.push({
                      type: "reasoning",
                      id: `reasoning-${m.id || rebuilt.length}`,
                      content: reasoningText,
                      isStreaming: false,
                      timestamp: m.reasoning_timestamp || msgTime,
                    });
                  }
                  for (const tc of toolCalls) {
                    parts.push({
                      type: "tool_call",
                      id: tc.id,
                      toolCall: tc,
                      timestamp: tc.timestamp || msgTime,
                    });

                    // Insert matching artifact immediately following its creation tool call
                    const matchedArt = artifactsRef.current.find(
                      (a) =>
                        a.manifest?.exposition !== "tabbed" &&
                        (a.uuid === tc.result ||
                          a.name === tc.result ||
                          String(tc.result).includes(a.uuid) ||
                          a.uuid === getToolArg(tc.args, "artifact_id") ||
                          a.name === getToolArg(tc.args, "artifact_id") ||
                          a.uuid === getToolArg(tc.args, "id") ||
                          a.name === getToolArg(tc.args, "id"))
                    );
                    if (matchedArt) {
                      const matchedId = matchedArt.uuid || matchedArt.name;
                      parts.push({
                        type: "artifact",
                        id: `artifact-${matchedId}`,
                        artifact: matchedArt,
                      });
                    }
                  }
                  if (text) {
                    parts.push({
                      type: "text",
                      id: `text-${m.id || rebuilt.length}`,
                      content: text,
                      timestamp: msgTime,
                    });
                  }

                  rebuilt.push({
                    id: m.id || `asst-${rebuilt.length}`,
                    role: "assistant",
                    text,
                    reasoning: reasoningText || undefined,
                    isReasoning: false,
                    toolCalls: toolCalls.length > 0 ? toolCalls : undefined,
                    parts: parts.length > 0 ? parts : undefined,
                    timestamp: msgTime,
                  });
                }
              }

              return rebuilt;
            }

            const isTerminal = Boolean(sessionStatus && sessionStatus !== "ACTIVE");
            return prev.map((msg) => {
              if (msg.role !== "assistant") return msg;
              const updatedCalls = (msg.toolCalls || []).map((c) => {
                const snapRes = toolResults.get(c.id);
                if (snapRes !== undefined) {
                  return {
                    ...c,
                    result: c.result !== undefined ? c.result : snapRes,
                    status: "done" as const,
                  };
                }
                if (isTerminal && (c.status === "wip" || c.status === "pending")) {
                  return {
                    ...c,
                    result: c.result || "Execution interrupted.",
                    status: "error" as const,
                  };
                }
                return c;
              });

              const updatedParts = (msg.parts || []).map((p) => {
                if (p.type === "reasoning") {
                  return { ...p, isStreaming: false };
                }
                if (p.type === "tool_call") {
                  const snapRes = toolResults.get(p.toolCall.id);
                  if (snapRes !== undefined) {
                    return {
                      ...p,
                      toolCall: {
                        ...p.toolCall,
                        result:
                          p.toolCall.result !== undefined ? p.toolCall.result : snapRes,
                        status: "done" as const,
                      },
                    };
                  }
                  if (isTerminal && (p.toolCall.status === "wip" || p.toolCall.status === "pending")) {
                    return {
                      ...p,
                      toolCall: {
                        ...p.toolCall,
                        result: p.toolCall.result || "Execution interrupted.",
                        status: "error" as const,
                      },
                    };
                  }
                }
                return p;
              });

              return {
                ...msg,
                isReasoning: false,
                toolCalls: updatedCalls,
                parts: updatedParts,
              };
            });
          });
        }
      };

    const onErrorHandler = (err: any) => {
      setStreamError(err.message);
      setStreamErrorDetails({
        message: err.message,
        errorType: "StreamConnectionError",
      });
    };

    if (isHistoricalAttempt || archived) {
      return;
    }

    const unsubscribe = threadId
      ? subscribeToThreadStream(agentId, sessionId, threadId, onEventHandler, onErrorHandler, false)
      : subscribeToSessionStream(
          agentId,
          sessionId,
          onEventHandler,
          onErrorHandler,
          false,
          attemptId || undefined
        );

    return () => {
      unsubscribe();
    };
  }, [agentId, sessionId, threadId, apiBatchSize, attemptId, isHistoricalAttempt]);

  const loadOlderMessages = useCallback(async () => {
    if (
      !agentId ||
      !sessionId ||
      loadingOlderRef.current ||
      !hasMoreBeforeRef.current ||
      !oldestBubbleIdRef.current
    ) {
      return 0;
    }
    loadingOlderRef.current = true;
    setLoadingOlder(true);
    try {
      const queryOpts = {
        beforeId: oldestBubbleIdRef.current,
        limit: apiBatchSize,
        includeReasoning: showReasoningRef.current,
        includeToolCalls: showToolCallsRef.current,
        includeHealth: showHealthRef.current,
        focusOnly: focusOnlyRef.current,
        ...(attemptId && !threadId ? { attemptId } : {}),
      };
      const res = threadId
        ? archived
          ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
          : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
        : archived
          ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
          : await getSessionMessages(agentId, sessionId, queryOpts);

      if (!queryOpts.includeReasoning) {
        hasOmittedReasoningRef.current = true;
      }
      if (!queryOpts.includeToolCalls) {
        hasOmittedToolCallsRef.current = true;
      }
      if (!queryOpts.includeHealth) {
        hasOmittedHealthRef.current = true;
      }
      if (res.messages && res.messages.length > 0) {
        setMessages((prev) => prependMessages(prev, res.messages));
      }
      setHasMoreBefore(Boolean(res.has_more_before));
      hasMoreBeforeRef.current = Boolean(res.has_more_before);
      setOldestBubbleId(res.oldest_bubble_id || null);
      oldestBubbleIdRef.current = res.oldest_bubble_id || null;
      return res.messages ? res.messages.length : 0;
    } catch (err) {
      console.error("Failed to load older messages:", err);
      return 0;
    } finally {
      loadingOlderRef.current = false;
      setLoadingOlder(false);
    }
  }, [agentId, sessionId, threadId, apiBatchSize]);

  const loadNewerMessages = useCallback(async () => {
    if (
      !agentId ||
      !sessionId ||
      loadingNewerRef.current ||
      !hasMoreAfterRef.current ||
      !newestBubbleIdRef.current
    ) {
      return 0;
    }
    loadingNewerRef.current = true;
    setLoadingNewer(true);
    try {
      const queryOpts = {
        afterId: newestBubbleIdRef.current,
        limit: apiBatchSize,
        includeReasoning: showReasoningRef.current,
        includeToolCalls: showToolCallsRef.current,
        includeHealth: showHealthRef.current,
        focusOnly: focusOnlyRef.current,
        ...(attemptId && !threadId ? { attemptId } : {}),
      };
      const res = threadId
        ? archived
          ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
          : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
        : archived
          ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
          : await getSessionMessages(agentId, sessionId, queryOpts);

      if (!queryOpts.includeReasoning) {
        hasOmittedReasoningRef.current = true;
      }
      if (!queryOpts.includeToolCalls) {
        hasOmittedToolCallsRef.current = true;
      }
      if (!queryOpts.includeHealth) {
        hasOmittedHealthRef.current = true;
      }
      if (res.messages && res.messages.length > 0) {
        setMessages((prev) => appendMessages(prev, res.messages));
      }
      setHasMoreAfter(Boolean(res.has_more_after));
      hasMoreAfterRef.current = Boolean(res.has_more_after);
      setNewestBubbleId(res.newest_bubble_id || null);
      newestBubbleIdRef.current = res.newest_bubble_id || null;
      if (!res.has_more_after) {
        // Reached the true tail; the boundary seed becomes authoritative.
        trailingHiddenRef.current =
          !queryOpts.includeReasoning || !queryOpts.includeToolCalls
            ? (res.trailingHidden ?? null)
            : null;
      }
      return res.messages ? res.messages.length : 0;
    } catch (err) {
      console.error("Failed to load newer messages:", err);
      return 0;
    } finally {
      loadingNewerRef.current = false;
      setLoadingNewer(false);
    }
  }, [agentId, sessionId, threadId, apiBatchSize]);

  const loadAroundBubble = useCallback(
    async (bubbleId: string): Promise<boolean> => {
      if (!agentId || !sessionId || !bubbleId) return false;
      try {
        const queryOpts = {
          aroundId: bubbleId,
          limit: apiBatchSize,
          includeReasoning: showReasoningRef.current,
          includeToolCalls: showToolCallsRef.current,
          includeHealth: showHealthRef.current,
          focusOnly: focusOnlyRef.current,
          ...(attemptId && !threadId ? { attemptId } : {}),
        };
        const res = threadId
          ? archived
            ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
            : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
          : archived
            ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
            : await getSessionMessages(agentId, sessionId, queryOpts);

        hasOmittedReasoningRef.current = !queryOpts.includeReasoning;
        hasOmittedToolCallsRef.current = !queryOpts.includeToolCalls;
        hasOmittedHealthRef.current = !queryOpts.includeHealth;
        setMessages(res.messages || []);
        setHasMoreBefore(Boolean(res.has_more_before));
        hasMoreBeforeRef.current = Boolean(res.has_more_before);
        setHasMoreAfter(Boolean(res.has_more_after));
        hasMoreAfterRef.current = Boolean(res.has_more_after);
        setOldestBubbleId(res.oldest_bubble_id || null);
        oldestBubbleIdRef.current = res.oldest_bubble_id || null;
        setNewestBubbleId(res.newest_bubble_id || null);
        newestBubbleIdRef.current = res.newest_bubble_id || null;
        if (typeof res.total_bubbles === "number") {
          setTotalBubbles(res.total_bubbles);
        }
        trailingHiddenRef.current =
          (!queryOpts.includeReasoning || !queryOpts.includeToolCalls) && res.has_more_after
            ? null
            : (res.trailingHidden ?? null);
        return true;
      } catch (err) {
        console.error("Failed to load messages around bubble:", err);
        return false;
      }
    },
    [agentId, sessionId, threadId, apiBatchSize, attemptId, archived]
  );

  const jumpToLatest = useCallback(async () => {
    if (!agentId || !sessionId) return;
    try {
      const queryOpts = {
        tail: true,
        limit: apiBatchSize,
        includeReasoning: showReasoningRef.current,
        includeToolCalls: showToolCallsRef.current,
        includeHealth: showHealthRef.current,
        focusOnly: focusOnlyRef.current,
        ...(attemptId && !threadId ? { attemptId } : {}),
      };
      const res = threadId
        ? archived
          ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
          : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
        : archived
          ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
          : await getSessionMessages(agentId, sessionId, queryOpts);

      hasOmittedReasoningRef.current = !queryOpts.includeReasoning;
      hasOmittedToolCallsRef.current = !queryOpts.includeToolCalls;
      hasOmittedHealthRef.current = !queryOpts.includeHealth;
      setMessages(res.messages || []);
      setHasMoreBefore(Boolean(res.has_more_before));
      hasMoreBeforeRef.current = Boolean(res.has_more_before);
      setHasMoreAfter(false);
      hasMoreAfterRef.current = false;
      setOldestBubbleId(res.oldest_bubble_id || null);
      oldestBubbleIdRef.current = res.oldest_bubble_id || null;
      setNewestBubbleId(res.newest_bubble_id || null);
      newestBubbleIdRef.current = res.newest_bubble_id || null;
      trailingHiddenRef.current =
        (!queryOpts.includeReasoning || !queryOpts.includeToolCalls) &&
        res.has_more_after
          ? null
          : (res.trailingHidden ?? null);
    } catch (err) {
      console.error("Failed to jump to latest messages:", err);
    }
  }, [agentId, sessionId, threadId, apiBatchSize, attemptId, archived]);

  const refreshMessages = useCallback(
    async (anchorBubbleId?: string | null) => {
      if (!agentId || !sessionId) return;
      try {
        const useWindow =
          hasMoreAfterRef.current &&
          Boolean(anchorBubbleId || newestBubbleIdRef.current || oldestBubbleIdRef.current);
        const targetAround =
          anchorBubbleId || newestBubbleIdRef.current || oldestBubbleIdRef.current || undefined;
        const queryOpts = {
          ...(useWindow && targetAround ? { aroundId: targetAround } : { tail: true }),
          limit: apiBatchSize,
          includeReasoning: showReasoningRef.current,
          includeToolCalls: showToolCallsRef.current,
          includeHealth: showHealthRef.current,
          focusOnly: focusOnlyRef.current,
          ...(attemptId && !threadId ? { attemptId } : {}),
        };
        const res = threadId
          ? archived
            ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
            : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
          : archived
            ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
            : await getSessionMessages(agentId, sessionId, queryOpts);

        hasOmittedReasoningRef.current = !queryOpts.includeReasoning;
        hasOmittedToolCallsRef.current = !queryOpts.includeToolCalls;
        hasOmittedHealthRef.current = !queryOpts.includeHealth;
        setMessages(res.messages || []);
        setHasMoreBefore(Boolean(res.has_more_before));
        hasMoreBeforeRef.current = Boolean(res.has_more_before);
        setHasMoreAfter(Boolean(res.has_more_after));
        hasMoreAfterRef.current = Boolean(res.has_more_after);
        setOldestBubbleId(res.oldest_bubble_id || null);
        oldestBubbleIdRef.current = res.oldest_bubble_id || null;
        setNewestBubbleId(res.newest_bubble_id || null);
        newestBubbleIdRef.current = res.newest_bubble_id || null;
        if (typeof res.total_bubbles === "number") {
          setTotalBubbles(res.total_bubbles);
        }
        trailingHiddenRef.current =
          (!queryOpts.includeReasoning || !queryOpts.includeToolCalls) && res.has_more_after
            ? null
            : (res.trailingHidden ?? null);
      } catch (err) {
        console.error("Failed to refresh messages:", err);
      }
    },
    [agentId, sessionId, threadId, apiBatchSize, attemptId, archived]
  );

  const syncVisibilityWindow = useCallback(
    async ({
      anchorBubbleId,
      isAtBottom,
      showReasoning,
      showToolCalls,
      showHealth = true,
    }: {
      anchorBubbleId: string | null;
      isAtBottom: boolean;
      showReasoning: boolean;
      showToolCalls: boolean;
      showHealth?: boolean;
    }) => {
      showReasoningRef.current = showReasoning;
      showToolCallsRef.current = showToolCalls;
      showHealthRef.current = showHealth;
      if (!agentId || !sessionId) return;

      const needsReasoningUpfetch = showReasoning && hasOmittedReasoningRef.current;
      const needsToolCallsUpfetch = showToolCalls && hasOmittedToolCallsRef.current;
      const needsHealthUpfetch = showHealth && hasOmittedHealthRef.current;
      if (!needsReasoningUpfetch && !needsToolCallsUpfetch && !needsHealthUpfetch) {
        if (!focusOnlyRef.current) return;
      }

      const reqId = ++visibilityReqIdRef.current;
      setSyncingVisibility(true);
      const useTail = isAtBottom || !anchorBubbleId;
      const queryOpts = useTail
        ? {
            tail: true,
            limit: apiBatchSize,
            includeReasoning: showReasoning,
            includeToolCalls: showToolCalls,
            includeHealth: showHealth,
            focusOnly: focusOnlyRef.current,
            ...(attemptId && !threadId ? { attemptId } : {}),
          }
        : {
            aroundId: anchorBubbleId,
            limit: apiBatchSize,
            includeReasoning: showReasoning,
            includeToolCalls: showToolCalls,
            includeHealth: showHealth,
            focusOnly: focusOnlyRef.current,
            ...(attemptId && !threadId ? { attemptId } : {}),
          };

      try {
        const res = threadId
          ? archived
            ? await getArchivedThreadMessages(agentId, sessionId, threadId, queryOpts)
            : await getThreadMessages(agentId, sessionId, threadId, queryOpts)
          : archived
            ? await getArchivedSessionMessages(agentId, sessionId, queryOpts)
            : await getSessionMessages(agentId, sessionId, queryOpts);
        if (reqId !== visibilityReqIdRef.current) return;

        hasOmittedReasoningRef.current = !showReasoning;
        hasOmittedToolCallsRef.current = !showToolCalls;
        hasOmittedHealthRef.current = !showHealth;
        if (typeof res.total_bubbles === "number") setTotalBubbles(res.total_bubbles);
        if (useTail && !res.has_more_after) {
          setMessages((prev) => {
            const resIds = new Set((res.messages || []).map((m) => m.id));
            const newLive = prev.filter((m) => !resIds.has(m.id));
            return [...(res.messages || []), ...newLive];
          });
        } else {
          setMessages(res.messages || []);
        }
        setHasMoreBefore(Boolean(res.has_more_before));
        hasMoreBeforeRef.current = Boolean(res.has_more_before);
        setHasMoreAfter(Boolean(res.has_more_after));
        hasMoreAfterRef.current = Boolean(res.has_more_after);
        setOldestBubbleId(res.oldest_bubble_id || null);
        oldestBubbleIdRef.current = res.oldest_bubble_id || null;
        setNewestBubbleId(res.newest_bubble_id || null);
        newestBubbleIdRef.current = res.newest_bubble_id || null;
        setTotalBubbles(res.total_bubbles || 0);
        trailingHiddenRef.current =
          (!showReasoning || !showToolCalls) && res.has_more_after
            ? null
            : (res.trailingHidden ?? null);
      } catch (err) {
        console.error("Failed to sync messages after visibility toggle:", err);
      } finally {
        if (reqId === visibilityReqIdRef.current) {
          setSyncingVisibility(false);
        }
      }
    },
    [agentId, sessionId, threadId, apiBatchSize, archived]
  );

  const pruneMemory = useCallback(
    (anchorBubbleId: string, memoryLimit: number) => {
      setMessages((prev) => {
        if (prev.length === 0) return prev;
        const bubbles = extractBubblesFromMessages(prev);
        if (bubbles.length <= memoryLimit * 2) return prev;

        const anchorIdx = bubbles.findIndex((b) => b.key === anchorBubbleId);
        if (anchorIdx < 0) return prev;

        const keepStartBubble = Math.max(0, anchorIdx - memoryLimit);
        const keepEndBubble = Math.min(bubbles.length, anchorIdx + memoryLimit + 1);

        const keepBubbles = new Set(
          bubbles.slice(keepStartBubble, keepEndBubble).map((b) => b.key)
        );

        const pruned: ChatMessage[] = [];
        for (const m of prev) {
          if (
            m.threadTransition ||
            m.attemptTransition ||
            m.runError ||
            m.inferenceStopped ||
            m.healthEvent
          ) {
            if (keepBubbles.has(m.id)) pruned.push(m);
          } else if (m.role === "user") {
            if (keepBubbles.has(m.id)) pruned.push(m);
          } else if (m.parts && m.parts.length > 0) {
            const keptParts = m.parts.filter((p) => keepBubbles.has(p.id));
            if (keptParts.length > 0) {
              const keptCalls = m.toolCalls?.filter(
                (tc) =>
                  keepBubbles.has(tc.id) ||
                  keptParts.some(
                    (p) => p.type === "tool_call" && p.toolCall?.id === tc.id
                  )
              );
              pruned.push({
                ...m,
                parts: keptParts,
                toolCalls: keptCalls,
              });
            }
          } else if (keepBubbles.has(m.id)) {
            pruned.push(m);
          }
        }

        if (keepStartBubble > 0) {
          setHasMoreBefore(true);
          hasMoreBeforeRef.current = true;
          const newOldest = bubbles[keepStartBubble]?.key;
          if (newOldest) {
            setOldestBubbleId(newOldest);
            oldestBubbleIdRef.current = newOldest;
          }
        }
        if (keepEndBubble < bubbles.length) {
          setHasMoreAfter(true);
          hasMoreAfterRef.current = true;
          const newNewest = bubbles[keepEndBubble - 1]?.key;
          if (newNewest) {
            setNewestBubbleId(newNewest);
            newestBubbleIdRef.current = newNewest;
          }
          // The kept region no longer reaches the conversation tail; boundary
          // gap computation must not use a stale trailing seed.
          trailingHiddenRef.current = null;
        }

        return pruned;
      });
    },
    []
  );

  const sendMessage = useCallback(
    async (text: string, attachments: ImageAttachment[] = []) => {
      if (archived) return;
      if (!agentId || !sessionId || (!text.trim() && attachments.length === 0)) return;

      if (status !== "AWAITING_USER") {
        throw new Error(
          `Cannot send message: agent is currently busy (status: ${status}).`
        );
      }

      setSending(true);
      setStreamError(null);
      setStreamErrorDetails(null);

      const userMsgId = `user-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      try {
        const attachmentData = await Promise.all(
          attachments.map(
            ({ file }) =>
              new Promise<string>((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => {
                  const result = String(reader.result ?? "");
                  resolve(result.slice(result.indexOf(",") + 1));
                };
                reader.onerror = () => reject(reader.error ?? new Error("Could not read image."));
                reader.readAsDataURL(file);
              })
          )
        );

        // Optimistically append user message to chat UI with deterministic messageId
        const userMsg: ChatMessage = {
          id: userMsgId,
          role: "user",
          text: text.trim(),
          attachments: attachments.map((attachment, index) => ({
            filename: attachment.filename,
            content_type: attachment.content_type || "application/octet-stream",
            data: attachmentData[index],
          })),
          timestamp: new Date().toISOString(),
        };
        setMessages((prev) => [...prev, userMsg]);
        setStatus("AWAITING_LLM");

        await postUserInput(agentId, sessionId, text.trim(), userMsgId, attachments);
      } catch (err: unknown) {
        setStatus("AWAITING_USER");
        setMessages((prev) => prev.filter((message) => message.id !== userMsgId));
        const errMsg = err instanceof Error ? err.message : String(err);
        setStreamError(errMsg);
        setStreamErrorDetails({
          message: errMsg,
          errorType: "DispatchError",
        });
        throw err;
      } finally {
        setSending(false);
      }
    },
    [agentId, sessionId, status]
  );

  const hasOpenBlockingArtifact = useMemo(() => {
    return artifacts.some(
      (a) => !a.is_closed && Boolean(a.manifest?.blocking)
    );
  }, [artifacts]);

  const submitArtifactHandler = useCallback(
    async (artifact: ArtifactInfo, data: Record<string, unknown>) => {
      // Archived sessions must never persist artifact state.
      if (archived) return;
      if (!agentId || !sessionId) return;
      const {
        button_id,
        buttonId,
        action,
        event,
        timestamp,
        context,
        data: inputData,
        comments,
        ...rest
      } = data;
      const effectiveButtonId =
        (button_id as string) ||
        (buttonId as string) ||
        (action as string) ||
        "submit-btn";
      const family = artifact.family || artifact.kind;
      const uuid = artifact.uuid || artifact.name;

      try {
        await clickArtifact(agentId, sessionId, family, uuid, effectiveButtonId, {
          event: (event as string) || (action as string) || effectiveButtonId,
          timestamp: (timestamp as string) || new Date().toISOString(),
          context: (context as Record<string, unknown>) || rest,
          data: (inputData as Record<string, unknown>) || {},
          comments: (comments as Array<Record<string, unknown>>) || [],
        });
      } catch (err) {
        console.warn("clickArtifact failed, attempting fallback to submitArtifact:", err);
        if (archived) return;
        await submitArtifact(agentId, sessionId, family, uuid, rest);
      }

      try {
        const updated = await readArtifact(family, uuid);
        setArtifacts((prev) =>
          prev.map((a) =>
            (a.family === family && a.uuid === uuid) || (a.kind === family && a.name === uuid)
              ? updated
              : a
          )
        );
        setMessages((prev) =>
          prev.map((m) => {
            if (!m.parts) return m;
            const updatedParts = m.parts.map((p) =>
              p.type === "artifact" &&
              (p.artifact.uuid === uuid || p.artifact.name === uuid)
                ? { ...p, artifact: updated }
                : p
            );
            return { ...m, parts: updatedParts };
          })
        );
      } catch (err) {
        console.error("Failed to refresh artifact after interaction:", err);
      }
    },
    [agentId, sessionId]
  );

  return {
    messages,
    status,
    streamError,
    streamErrorDetails,
    sending,
    sendMessage,
    artifacts,
    liveHealth,
    liveBudget,
    hasOpenBlockingArtifact,
    refreshArtifacts,
    submitArtifact: submitArtifactHandler,
    hasMoreBefore,
    hasMoreAfter,
    loadingOlder,
    loadingNewer,
    syncingVisibility,
    totalBubbles,
    loadOlderMessages,
    loadNewerMessages,
    loadAroundBubble,
    jumpToLatest,
    syncVisibilityWindow,
    pruneMemory,
    refreshMessages,
    trailingHiddenRef,
  };
}

