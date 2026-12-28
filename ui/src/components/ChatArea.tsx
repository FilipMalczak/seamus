import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Ban,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  HeartPulse,
  Loader2,
  Maximize2,
  Minimize2,
  Pause,
  Paperclip,
  Play,
  Sparkles,
  Square,
  Wrench,
} from "lucide-react";
import {
  BUBBLE_SEQUENCE_THRESHOLD,
  SUPERVISORY_MESSAGE_INDICATOR,
  SYNTHETIC_MESSAGE_INDICATOR,
  type AgentStatus,
  type ArtifactInfo,
  type AttemptSummary,
  type ChatMessage,
  type ImageAttachment,
  type AgentConfig,
  type HealthInspectInfo,
  type HealthMode,
  type SessionBranchProvenance,
  type SessionHealthConfig,
  type SessionStatus,
  type ThreadInfo,
  type UsageUpdatedEvent,
} from "../api/types";
import { formatCost } from "../utils/formatCost";
import { ConversationMap } from "./ConversationMap";
import {
  composerDraftKey,
  pruneExpiredDrafts,
  readComposerDraft,
  writeComposerDraft,
} from "../utils/composerDraft";
import { useThreadStream } from "../hooks/useThreadStream";
import {
  createSessionComment,
  createThreadComment,
  deleteSessionComment,
  deleteThreadComment,
  updateSessionComment,
  updateThreadComment,
} from "../api/client";
import { useInteractionNotifications } from "../hooks/useInteractionNotifications";
import { useAutoGrowTextarea } from "../hooks/useAutoGrowTextarea";
import { computeBubbleSequenceIndices, TRAILING_GAP_KEY, computeCompactGaps, extractBubblesFromMessages } from "../utils/sequence";
import {
  AttemptTransitionSeparator,
  BranchProvenanceSeparator,
  CompactStreamSeparator,
  HealthEventCard,
  InferenceStoppedSeparator,
  MessageItem,
  RunErrorCard,
  type BranchHandler,
  type BranchItemType,
} from "./MessageItem";

interface ChatAreaProps {
  agentId: string | null;
  agentName: string | null;
  sessionId: string | null;
  sessionName: string | null;
  sessionMode?: string;
  sessionConfig?: AgentConfig | null;
  imageCapability?: boolean;
  sessionStatus?: SessionStatus;
  sessionPaused?: boolean;
  sessionProvenance?: SessionBranchProvenance | null;
  sessionLineage?: SessionBranchProvenance[];
  sessionAttempts?: AttemptSummary[];
  headAttemptId?: string | null;
  selectedAttemptId?: string | null;
  onSelectAttempt?: (attemptId: string | null) => void;
  onRetryMessage?: (
    targetId: string,
    options?: {
      position?: "before" | "after";
      itemType?: BranchItemType;
      promptToSend?: string;
    }
  ) => void | Promise<void>;
  onAttemptTransition?: (event: any) => void;
  thread: ThreadInfo | null;
  isSessionView?: boolean;
  onSelectThread?: (agentId: string, sessionId: string, threadId: string) => void;
  onStatusChange?: (status: AgentStatus) => void;
  onKillSession?: () => void;
  onTogglePauseSession?: () => void;
  onSessionPausedChange?: (event: any) => void;
  onSwitchMode?: (mode: "chat" | "plan") => Promise<void> | void;
  onThreadTransition?: (
    toThreadId: string,
    mode?: string,
    phase?: string | null
  ) => void;
  onArtifactsSync?: (
    artifacts: ArtifactInfo[],
    submitArtifact: (
      artifact: ArtifactInfo,
      data: Record<string, unknown>
    ) => Promise<void>,
    submittingArtifactId: string | null
  ) => void;
  onBranchMessage?: (
    targetId: string,
    options?: {
      position?: "before" | "after";
      itemType?: BranchItemType;
      promptToSend?: string;
    }
  ) => void | Promise<void>;
  onNavigateToSession?: (sessionId: string, parentAgentId?: string | null) => void;
  onOpenArtifactTab?: (kind: string, name: string) => void;
  onNamed?: (event: any) => void;
  sequenceThreshold?: number;
  apiBatchSize?: number;
  uiBatchSize?: number;
  memoryBatchSize?: number;
  showReasoning?: boolean;
  showToolCalls?: boolean;
  showSubagents?: boolean;
  showHealth?: boolean;
  showDaemons?: boolean;
  compactMode?: boolean;
  sessionHealthConfig?: SessionHealthConfig | null;
  onChangeHealthMode?: (mode: HealthMode) => Promise<void>;
  onReseedSession?: () => Promise<void>;
  onOpenHealthInspector?: () => void;
  focusMode?: boolean;
  threadCostUsd?: number | null;
  sessionCostUsd?: number | null;
  onUsageUpdate?: (event: UsageUpdatedEvent) => void;
  /** Archived sessions render read-only against the /archive API surface. */
  archived?: boolean;
  onRefreshArchive?: () => Promise<void>;
}

export function ChatArea({
  agentId,
  agentName,
  sessionId,
  sessionName,
  sessionMode,
  sessionConfig = null,
  imageCapability = false,
  sessionStatus = "ACTIVE",
  sessionPaused = false,
  sessionProvenance,
  sessionLineage,
  sessionAttempts,
  headAttemptId,
  selectedAttemptId = null,
  onSelectAttempt,
  onRetryMessage,
  onAttemptTransition,
  thread,
  isSessionView = false,
  sequenceThreshold = BUBBLE_SEQUENCE_THRESHOLD,
  apiBatchSize = 50,
  uiBatchSize = 200,
  memoryBatchSize = 300,
  onSelectThread,
  onStatusChange,
  onKillSession,
  onTogglePauseSession,
  onSessionPausedChange,
  onSwitchMode,
  onThreadTransition,
  onNamed,
  onArtifactsSync,
  onBranchMessage,
  onNavigateToSession,
  onOpenArtifactTab,
  showReasoning = true,
  showToolCalls = true,
  showSubagents = true,
  showHealth = true,
  showDaemons = true,
  compactMode = false,
  sessionHealthConfig = null,
  onChangeHealthMode,
  onReseedSession,
  onOpenHealthInspector,
  focusMode = false,
  threadCostUsd = null,
  sessionCostUsd = null,
  onUsageUpdate,
  archived = false,
  onRefreshArchive,
}: ChatAreaProps) {
  const draftKey = composerDraftKey({
    sessionId,
    threadId: thread?.id ?? null,
    threadIsOpen: thread?.is_open ?? false,
    isSessionView,
  });
  const [inputText, setInputText] = useState<string>(() => readComposerDraft(draftKey));
  const [stagedImages, setStagedImages] = useState<File[]>([]);
  const imageInputRef = useRef<HTMLInputElement>(null);
  const stagedImagePreviews = useMemo(
    () => stagedImages.map((file) => ({ file, url: URL.createObjectURL(file) })),
    [stagedImages]
  );
  const draftKeyRef = useRef<string | null>(draftKey);
  // Swapping the draft during render (React's adjust-state-on-prop-change
  // pattern) keeps the single ChatArea mount intact, unlike a `key` remount
  // which would discard scroll and stream state.
  if (draftKeyRef.current !== draftKey) {
    draftKeyRef.current = draftKey;
    setInputText(readComposerDraft(draftKey));
  }
  useEffect(() => {
    return () => stagedImagePreviews.forEach(({ url }) => URL.revokeObjectURL(url));
  }, [stagedImagePreviews]);
  useEffect(() => setStagedImages([]), [draftKey]);

  const [composerExpanded, setComposerExpanded] = useState<boolean>(false);
  const [commentDraft, setCommentDraft] = useState<{
    anchor: { afterBubbleId?: string; beforeBubbleId?: string; afterCommentId?: string };
    targetKey: string;
    position: "before" | "after";
    text: string;
    error?: string | null;
  } | null>(null);
  const [commentBusy, setCommentBusy] = useState(false);
  const viewportRef = useRef<HTMLDivElement>(null);
  const viewportEndRef = useRef<HTMLDivElement>(null);
  const { textareaRef } = useAutoGrowTextarea({
    value: inputText,
    expanded: composerExpanded,
  });
  const [isAtBottom, setIsAtBottom] = useState<boolean>(true);
  const isAtBottomRef = useRef<boolean>(true);
  const prevMessagesCountRef = useRef<number>(0);
  const prevLastMessageContentRef = useRef<string>("");
  const [errorExpanded, setErrorExpanded] = useState<boolean>(false);
  const [copiedError, setCopiedError] = useState<boolean>(false);
  const [submittingArtifactId, setSubmittingArtifactId] = useState<string | null>(null);
  const [switchingMode, setSwitchingMode] = useState<boolean>(false);
  const [anchorBubbleId, setAnchorBubbleId] = useState<string | null>(null);
  const anchorBubbleIdRef = useRef<string | null>(null);
  anchorBubbleIdRef.current = anchorBubbleId;
  const pendingScrollAdjustRef = useRef<{ oldScrollTop: number; oldScrollHeight: number } | null>(null);
  const pendingMapTargetRef = useRef<{ id: string; behavior: ScrollBehavior } | null>(null);
  const pendingAnchorRestoreRef = useRef<Array<{ id: string; topOffset: number }> | null>(null);
  const [healthMenuOpen, setHealthMenuOpen] = useState<boolean>(false);
  const [updatingHealthMode, setUpdatingHealthMode] = useState<boolean>(false);
  const prevVisibilityRef = useRef<{
    showReasoning: boolean;
    showToolCalls: boolean;
    showHealth: boolean;
    focusMode: boolean;
  }>({
    showReasoning,
    showToolCalls,
    showHealth,
    focusMode,
  });

  const isViewingHistoricalAttempt = Boolean(
    isSessionView &&
      selectedAttemptId &&
      headAttemptId &&
      selectedAttemptId !== headAttemptId
  );

  const {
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
    submitArtifact,
    hasMoreBefore,
    hasMoreAfter,
    loadingOlder,
    loadingNewer,
    syncingVisibility,
    loadOlderMessages,
    loadNewerMessages,
    loadAroundBubble,
    jumpToLatest,
    syncVisibilityWindow,
    pruneMemory,
    refreshMessages,
    trailingHiddenRef,
  } = useThreadStream(
    agentId,
    sessionId,
    isSessionView ? null : (thread?.id ?? null),
    sessionStatus,
    onThreadTransition,
    onNamed,
    apiBatchSize,
    {
      showReasoning,
      showToolCalls,
      showHealth,
      focusOnly: focusMode,
      attemptId: isSessionView ? selectedAttemptId : null,
      isHistoricalAttempt: isViewingHistoricalAttempt || archived,
      archived,
      onAttemptTransition,
      onSessionPausedChange,
      onUsageUpdate,
    }
  );

  const handleAddComment = useCallback(
    async (anchor: {
      afterBubbleId?: string;
      beforeBubbleId?: string;
      afterCommentId?: string;
      threadId?: string;
      targetKey?: string;
      position?: "before" | "after";
    }) => {
      const targetKey =
        anchor.targetKey ??
        anchor.afterBubbleId ??
        anchor.beforeBubbleId ??
        (anchor.afterCommentId ? `comment-${anchor.afterCommentId}` : "__start__");
      const position: "before" | "after" =
        anchor.position ?? (anchor.beforeBubbleId ? "before" : "after");
      setCommentDraft({
        anchor: {
          afterBubbleId: anchor.afterBubbleId,
          beforeBubbleId: anchor.beforeBubbleId,
          afterCommentId: anchor.afterCommentId,
        },
        targetKey,
        position,
        text: "",
        error: null,
      });
    },
    []
  );

  const submitCommentDraft = useCallback(async () => {
    if (!commentDraft || !commentDraft.text.trim() || !agentId || !sessionId) return;
    if (archived) return;
    setCommentBusy(true);
    setCommentDraft((prev) => (prev ? { ...prev, error: null } : prev));
    try {
      const payload = {
        text: commentDraft.text.trim(),
        ...(commentDraft.anchor.afterBubbleId
          ? { after_bubble_id: commentDraft.anchor.afterBubbleId }
          : {}),
        ...(commentDraft.anchor.beforeBubbleId
          ? { before_bubble_id: commentDraft.anchor.beforeBubbleId }
          : {}),
        ...(commentDraft.anchor.afterCommentId
          ? { after_comment_id: commentDraft.anchor.afterCommentId }
          : {}),
      };
      const hasAnchor = Boolean(
        commentDraft.anchor.afterBubbleId ||
          commentDraft.anchor.beforeBubbleId ||
          commentDraft.anchor.afterCommentId
      );
      if (isSessionView || !thread) {
        await createSessionComment(agentId, sessionId, {
          ...payload,
          ...(selectedAttemptId ? { attempt_id: selectedAttemptId } : {}),
          ...(!hasAnchor && thread?.id ? { thread_id: thread.id } : {}),
        });
      } else {
        await createThreadComment(agentId, sessionId, thread.id, payload);
      }
      const anchorHint =
        commentDraft.anchor.afterBubbleId || commentDraft.anchor.beforeBubbleId || null;
      setCommentDraft(null);
      await refreshMessages(anchorHint);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to save comment";
      setCommentDraft((prev) => (prev ? { ...prev, error: message } : prev));
    } finally {
      setCommentBusy(false);
    }
  }, [archived, commentDraft, agentId, sessionId, isSessionView, thread, selectedAttemptId, refreshMessages]);

  const handleEditComment = useCallback(
    async (commentId: string, text: string) => {
      if (!agentId || !sessionId || archived) return;
      if (isSessionView || !thread) {
        await updateSessionComment(agentId, sessionId, commentId, { text });
      } else {
        await updateThreadComment(agentId, sessionId, thread.id, commentId, { text });
      }
      await refreshMessages(`comment-${commentId}`);
    },
    [agentId, sessionId, archived, isSessionView, thread, refreshMessages]
  );

  const handleDeleteComment = useCallback(
    async (commentId: string) => {
      if (!agentId || !sessionId || archived) return;
      if (isSessionView || !thread) {
        await deleteSessionComment(agentId, sessionId, commentId);
      } else {
        await deleteThreadComment(agentId, sessionId, thread.id, commentId);
      }
      await refreshMessages();
    },
    [agentId, sessionId, archived, isSessionView, thread, refreshMessages]
  );

  const handleSubmitArtifact = useCallback(
    async (artifact: ArtifactInfo, data: Record<string, unknown>) => {
      setSubmittingArtifactId(artifact.name);
      try {
        await submitArtifact(artifact, data);
        await refreshArtifacts();
      } finally {
        setSubmittingArtifactId(null);
      }
    },
    [submitArtifact, refreshArtifacts]
  );

  useEffect(() => {
    onArtifactsSync?.(artifacts, handleSubmitArtifact, submittingArtifactId);
  }, [artifacts, handleSubmitArtifact, submittingArtifactId, onArtifactsSync]);

  useInteractionNotifications({
    status,
    hasOpenBlockingArtifact,
    sessionName,
  });

  const isSessionTerminal = sessionStatus !== "ACTIVE";
  // Archived sessions are frozen: nothing can be sent even when the stored thread is open.
  const isOpen =
    !archived &&
    (thread?.is_open ?? false) &&
    !isSessionTerminal &&
    !isViewingHistoricalAttempt;
  const isBusy = isOpen && status !== "AWAITING_USER" && status !== "ERROR";

  const selectedAttempt = useMemo(
    () =>
      selectedAttemptId
        ? sessionAttempts?.find((a) => a.id === selectedAttemptId) ?? null
        : sessionAttempts?.find((a) => a.id === headAttemptId) ?? null,
    [selectedAttemptId, headAttemptId, sessionAttempts]
  );
  const headAttempt = useMemo(
    () =>
      sessionAttempts?.find((a) => a.id === headAttemptId) ??
      (sessionAttempts && sessionAttempts.length > 0
        ? sessionAttempts[sessionAttempts.length - 1]
        : null),
    [headAttemptId, sessionAttempts]
  );

  const handleBranchItem: BranchHandler = useCallback(
    (targetId, position, itemType, text) => {
      if (!onBranchMessage) return;
      onBranchMessage(targetId, {
        position,
        itemType,
        promptToSend: text,
      });
    },
    [onBranchMessage]
  );

  const handleRetryItem: BranchHandler = useCallback(
    (targetId, position, itemType, text) => {
      if (!onRetryMessage) return;
      onRetryMessage(targetId, {
        position,
        itemType,
        promptToSend: text,
      });
    },
    [onRetryMessage]
  );

  const augmentedProvenanceList = useMemo(() => {
    const list =
      sessionLineage && sessionLineage.length > 0
        ? sessionLineage
        : sessionProvenance
          ? [sessionProvenance]
          : [];
    if (list.length === 0 || messages.length === 0) return list;

    const asstIndices = messages
      .map((m, j) => (m.role === "assistant" ? j : -1))
      .filter((j) => j >= 0);

    return list.map((prov) => {
      const targetId = prov.parent_message_id;
      if (targetId.startsWith("asst-")) {
        const suffix = targetId.slice(5);
        if (/^\d+$/.test(suffix)) {
          const turnIdx = parseInt(suffix, 10);
          if (turnIdx < asstIndices.length) {
            const actualMsg = messages[asstIndices[turnIdx]];
            return {
              ...prov,
              parent_message_id: actualMsg.id,
            };
          }
        }
      }
      return prov;
    });
  }, [sessionLineage, sessionProvenance, messages]);

  const unmatchedProvenance = useMemo(() => {
    if (augmentedProvenanceList.length === 0) return [];
    const allKnownIds = new Set<string>();
    for (const m of messages) {
      allKnownIds.add(m.id);
      if (m.parts) {
        for (const p of m.parts) {
          allKnownIds.add(p.id);
          if (p.type === "tool_call" && p.toolCall?.id) {
            allKnownIds.add(p.toolCall.id);
            allKnownIds.add(`call-${p.toolCall.id}`);
            allKnownIds.add(`group-${p.toolCall.id}`);
          }
        }
      }
      if (m.toolCalls) {
        for (const tc of m.toolCalls) {
          allKnownIds.add(tc.id);
          allKnownIds.add(`call-${tc.id}`);
          allKnownIds.add(`group-${tc.id}`);
        }
      }
    }

    return augmentedProvenanceList.filter((p) => {
      if (allKnownIds.has(p.parent_message_id)) return false;
      for (const kid of allKnownIds) {
        if (
          kid.length > 5 &&
          (kid === p.parent_message_id ||
            p.parent_message_id === `call-${kid}` ||
            kid === `call-${p.parent_message_id}` ||
            p.parent_message_id === `group-${kid}` ||
            kid === `group-${p.parent_message_id}`)
        ) {
          return false;
        }
      }
      return true;
    });
  }, [augmentedProvenanceList, messages]);

  // Extract all bubbles in memory
  const allBubbles = useMemo(
    () => extractBubblesFromMessages(messages, { showReasoning, showToolCalls, showHealth }),
    [messages, showReasoning, showToolCalls, showHealth]
  );

  // Determine active rendered slice of messages (at most uiBatchSize bubbles before & after anchor)
  const renderedMessages = useMemo(() => {
    const visibleBase = messages.filter(
      (m) => (showHealth || !m.healthEvent) && (showDaemons || !m.daemon)
    );
    if (allBubbles.length <= uiBatchSize * 2) {
      return visibleBase;
    }

    let anchorIdx = -1;
    if (anchorBubbleId) {
      anchorIdx = allBubbles.findIndex((b) => b.key === anchorBubbleId);
    }
    if (anchorIdx < 0 || isAtBottomRef.current) {
      anchorIdx = allBubbles.length - 1;
    }

    const startBubbleIdx = Math.max(0, anchorIdx - uiBatchSize);
    const endBubbleIdx = Math.min(allBubbles.length, anchorIdx + uiBatchSize + 1);

    const targetBubbleKeys = new Set(
      allBubbles.slice(startBubbleIdx, endBubbleIdx).map((b) => b.key)
    );

    const result: ChatMessage[] = [];
    for (const m of visibleBase) {
      if (
        m.threadTransition ||
        m.attemptTransition ||
        m.runError ||
        m.inferenceStopped ||
        m.healthEvent
      ) {
        if (targetBubbleKeys.has(m.id)) result.push(m);
      } else if (m.role === "user") {
        if (targetBubbleKeys.has(m.id)) result.push(m);
      } else if (m.parts && m.parts.length > 0) {
        const visibleParts = m.parts.filter((p) => targetBubbleKeys.has(p.id));
        if (visibleParts.length > 0) {
          const visibleCalls = m.toolCalls?.filter(
            (tc) =>
              targetBubbleKeys.has(tc.id) ||
              visibleParts.some(
                (p) => p.type === "tool_call" && p.toolCall?.id === tc.id
              )
          );
          result.push({
            ...m,
            parts: visibleParts,
            toolCalls: visibleCalls,
          });
        }
      } else if (
        targetBubbleKeys.has(m.id) ||
        targetBubbleKeys.has(`${m.id}-text`) ||
        targetBubbleKeys.has(`${m.id}-reasoning`) ||
        m.toolCalls?.some((tc) => targetBubbleKeys.has(tc.id))
      ) {
        result.push(m);
      }
    }
    return result;
  }, [messages, allBubbles, anchorBubbleId, uiBatchSize, showHealth, showDaemons]);

  // Compute 1-based index for each bubble if part of a streak exceeding the threshold
  const focusMessages = useMemo(() => {
    const hiddenPrefixes = [SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR];
    return messages.flatMap((message) => {
      if (message.threadTransition) {
        return [message];
      }
      if (
        message.role === "system" ||
        message.daemon ||
        message.comment ||
        message.attemptTransition ||
        message.runError ||
        message.inferenceStopped ||
        message.healthEvent ||
        hiddenPrefixes.some((prefix) => message.text?.startsWith(prefix))
      ) {
        return [];
      }
      if (message.role !== "user" && message.role !== "assistant") return [];
      if (message.role === "assistant" && message.parts?.some((part) => part.type === "text" && hiddenPrefixes.some((prefix) => part.content.startsWith(prefix)))) return [];
      const textParts = message.parts?.filter((part) => part.type === "text") ?? [];
      const text = message.role === "user"
        ? message.text
        : message.text?.trim()
          ? message.text
          : textParts.map((part) => part.content).join("");
      const visibleParts =
        message.role === "assistant" && message.parts
          ? message.parts.filter(
              (part) =>
                (part.type === "text" && Boolean(part.content.trim())) ||
                (part.type === "artifact" &&
                  part.artifact?.manifest?.exposition !== "tabbed")
            )
          : [];
      const artifactParts = visibleParts.filter((part) => part.type === "artifact");
      if (!text.trim() && artifactParts.length === 0) return [];
      const projectedParts =
        visibleParts.length > 0
          ? visibleParts.some((part) => part.type === "text") || !text.trim()
            ? visibleParts
            : [
                {
                  type: "text" as const,
                  id: `${message.id}-text`,
                  content: text,
                },
                ...artifactParts,
              ]
          : undefined;
      return [{
        ...message,
        role: message.role,
        text,
        parts: projectedParts,
        toolCalls: undefined,
        reasoning: undefined,
        daemon: undefined,
        comment: undefined,
        hiddenBefore: undefined,
        threadTransition: undefined,
        attemptTransition: undefined,
        runError: undefined,
        inferenceStopped: undefined,
        healthEvent: undefined,
      }];
    });
  }, [messages]);

  const sequenceIndices = useMemo(() => {
    return computeBubbleSequenceIndices(messages, sequenceThreshold, {
      showReasoning,
      showToolCalls,
      showHealth,
    });
  }, [messages, sequenceThreshold, showReasoning, showToolCalls, showHealth]);

  // Compact mode: per-gap hidden-content summaries for live (in-memory)
  // messages. Fetched-pruned messages carry backend `hiddenBefore` maps and
  // ignore this; live messages accumulate gaps locally, seeded once with the
  // fetched tail's trailing summary (only when hidden content was omitted).
  const compactModeActive =
    !focusMode && compactMode && (!showReasoning || !showToolCalls);
  const compactGaps = useMemo(
    () =>
      compactModeActive
        ? computeCompactGaps(messages, trailingHiddenRef.current)
        : null,
    [messages, compactModeActive]
  );
  const trailingCompact = compactModeActive
    ? compactGaps?.get(TRAILING_GAP_KEY) ?? null
    : null;

  // Notify parent of active thread status changes
  useEffect(() => {
    onStatusChange?.(status);
  }, [status, onStatusChange]);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = "smooth") => {
    viewportEndRef.current?.scrollIntoView({ behavior });
  }, []);

  const handleScroll = useCallback(() => {
    const el = viewportRef.current;
    if (!el) return;
    // Consider pinned to bottom if within 60px of the bottom edge
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= 60;
    isAtBottomRef.current = atBottom;
    setIsAtBottom(atBottom);

    // Track anchor bubble near center of viewport
    const containerRect = el.getBoundingClientRect();
    const centerY = containerRect.top + containerRect.height / 2;
    const bubbleElements = el.querySelectorAll("[data-bubble-id]");
    let closestId: string | null = null;
    let closestDist = Infinity;

    bubbleElements.forEach((node) => {
      const rect = node.getBoundingClientRect();
      const nodeCenter = rect.top + rect.height / 2;
      const dist = Math.abs(nodeCenter - centerY);
      if (dist < closestDist) {
        closestDist = dist;
        closestId = node.getAttribute("data-bubble-id");
      }
    });

    if (closestId) {
      setAnchorBubbleId(closestId);
      // Prune memory if memoryBatchSize exceeded
      if (allBubbles.length > memoryBatchSize * 2) {
        pruneMemory(closestId, memoryBatchSize);
      }
    }

    // Upward infinite scroll: if scrolled near top and more older messages exist
    if (el.scrollTop < 120 && hasMoreBefore && !loadingOlder) {
      pendingScrollAdjustRef.current = {
        oldScrollTop: el.scrollTop,
        oldScrollHeight: el.scrollHeight,
      };
      void loadOlderMessages();
    }

    // Downward infinite scroll: if scrolled near bottom and more newer messages exist
    if (
      hasMoreAfter &&
      !loadingNewer &&
      el.scrollHeight - el.scrollTop - el.clientHeight < 120
    ) {
      void loadNewerMessages();
    }
  }, [
    hasMoreBefore,
    hasMoreAfter,
    loadingOlder,
    loadingNewer,
    syncingVisibility,
    loadOlderMessages,
    loadNewerMessages,
    allBubbles.length,
    memoryBatchSize,
    pruneMemory,
  ]);

  useLayoutEffect(() => {
    if (!loadingOlder && pendingScrollAdjustRef.current && viewportRef.current) {
      const { oldScrollTop, oldScrollHeight } = pendingScrollAdjustRef.current;
      const newScrollHeight = viewportRef.current.scrollHeight;
      const delta = newScrollHeight - oldScrollHeight;
      if (delta !== 0) {
        viewportRef.current.scrollTop = oldScrollTop + delta;
      }
      pendingScrollAdjustRef.current = null;
    }
    if (!syncingVisibility && pendingAnchorRestoreRef.current && viewportRef.current) {
      const el = viewportRef.current;
      const containerRect = el.getBoundingClientRect();
      const bubbleMap = new Map<string, Element>();
      el.querySelectorAll("[data-bubble-id]").forEach((node) => {
        const bid = node.getAttribute("data-bubble-id");
        if (bid) bubbleMap.set(bid, node);
      });
      for (const candidate of pendingAnchorRestoreRef.current) {
        const node = bubbleMap.get(candidate.id);
        if (node) {
          const newOffset = node.getBoundingClientRect().top - containerRect.top;
          const diff = newOffset - candidate.topOffset;
          if (Math.abs(diff) > 1) {
            el.scrollTop += diff;
          }
          break;
        }
      }
      pendingAnchorRestoreRef.current = null;
    }
    if (pendingMapTargetRef.current && viewportRef.current) {
      const { id, behavior } = pendingMapTargetRef.current;
      const escaped =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(id)
          : id.replace(/"/g, '\\"');
      const targetNode = viewportRef.current.querySelector(`[data-bubble-id="${escaped}"]`);
      if (targetNode) {
        pendingMapTargetRef.current = null;
        if (typeof targetNode.scrollIntoView === "function") {
          targetNode.scrollIntoView({ block: "center", behavior });
        }
      }
    }
  }, [messages, renderedMessages, loadingOlder, syncingVisibility, showReasoning, showToolCalls, showHealth, showDaemons]);

  const navigateToMapBubble = useCallback(
    async (targetBubbleId: string, behavior: ScrollBehavior = "smooth") => {
      const vp = viewportRef.current;
      if (!vp || !targetBubbleId) return;
      isAtBottomRef.current = false;
      setIsAtBottom(false);

      const escaped =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(targetBubbleId)
          : targetBubbleId.replace(/"/g, '\\"');
      const existing = vp.querySelector(`[data-bubble-id="${escaped}"]`);
      if (existing) {
        pendingMapTargetRef.current = null;
        if (typeof existing.scrollIntoView === "function") {
          existing.scrollIntoView({ block: "center", behavior });
        }
        return;
      }

      pendingMapTargetRef.current = { id: targetBubbleId, behavior: "auto" };
      const loaded = await loadAroundBubble(targetBubbleId);
      if (!loaded) {
        pendingMapTargetRef.current = null;
      }
    },
    [loadAroundBubble]
  );

  const showConversationMap = Boolean(focusMode && isSessionView && agentId && sessionId);
  const mapRefreshKey = `${messages.length}:${messages[messages.length - 1]?.id ?? ""}:${status}`;

  // When reasoning/tool/health visibility toggles change, refetch around the current anchor or tail
  useEffect(() => {
    const prev = prevVisibilityRef.current;
    if (
      prev.showReasoning === showReasoning &&
      prev.showToolCalls === showToolCalls &&
      prev.showHealth === showHealth &&
      prev.focusMode === focusMode
    ) {
      return;
    }
    const focusChanged = prev.focusMode !== focusMode;
    prevVisibilityRef.current = { showReasoning, showToolCalls, showHealth, focusMode };
    if (focusChanged) return;

    const el = viewportRef.current;
    if (!isAtBottomRef.current && el) {
      const containerRect = el.getBoundingClientRect();
      const centerY = containerRect.top + containerRect.height / 2;
      const candidates: Array<{ id: string; topOffset: number; dist: number }> = [];
      el.querySelectorAll("[data-bubble-id]").forEach((node) => {
        const bid = node.getAttribute("data-bubble-id");
        if (!bid) return;
        const rect = node.getBoundingClientRect();
        const topOffset = rect.top - containerRect.top;
        const nodeCenter = rect.top + rect.height / 2;
        candidates.push({
          id: bid,
          topOffset,
          dist: Math.abs(nodeCenter - centerY),
        });
      });
      candidates.sort((a, b) => a.dist - b.dist);
      if (candidates.length > 0) {
        pendingAnchorRestoreRef.current = candidates.map(({ id, topOffset }) => ({
          id,
          topOffset,
        }));
      }
    }

    void syncVisibilityWindow({
      anchorBubbleId: anchorBubbleIdRef.current,
      isAtBottom: isAtBottomRef.current,
      showReasoning,
      showToolCalls,
      showHealth,
    });
  }, [showReasoning, showToolCalls, showHealth, focusMode, syncVisibilityWindow]);

  // Auto-scroll to bottom ONLY when new messages or new tokens arrive, AND user was already at bottom
  useEffect(() => {
    const lastMsg = messages[messages.length - 1];
    const lastContent = lastMsg
      ? `${lastMsg.id}:${lastMsg.text || ""}:${lastMsg.parts?.length || 0}`
      : "";

    const hasNewContent =
      messages.length !== prevMessagesCountRef.current ||
      lastContent !== prevLastMessageContentRef.current;

    if (hasNewContent) {
      const wasEmpty = prevMessagesCountRef.current === 0;
      prevMessagesCountRef.current = messages.length;
      prevLastMessageContentRef.current = lastContent;

      if (isAtBottomRef.current) {
        scrollToBottom(wasEmpty ? "auto" : "smooth");
      }
    }
  }, [messages, scrollToBottom]);

  // When active agent, session, or thread changes, reset scroll pin to bottom
  useEffect(() => {
    isAtBottomRef.current = true;
    setIsAtBottom(true);
    setAnchorBubbleId(null);
    prevMessagesCountRef.current = 0;
    prevLastMessageContentRef.current = "";
    scrollToBottom("auto");
  }, [agentId, sessionId, thread?.id, scrollToBottom]);

  // Expired drafts are swept once per page load; App mounts the only ChatArea.
  useEffect(() => {
    pruneExpiredDrafts();
  }, []);

  // Mirrors the composer into per-entity browser storage. Sending clears the
  // field (removing the entry); a failed send restores the text, which writes
  // it back.
  useEffect(() => {
    writeComposerDraft(draftKey, inputText);
  }, [draftKey, inputText]);

  // Another tab editing the same draft space wins. Storage events never fire in
  // the originating tab, and adopting text makes the mirror write a no-op, so
  // the TTL is not extended by remote edits.
  useEffect(() => {
    if (!draftKey) return;
    const onStorage = (event: StorageEvent) => {
      if (event.key !== null && event.key !== draftKey) return;
      setInputText(readComposerDraft(draftKey));
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [draftKey]);

  // Auto-focus the message composer whenever active thread changes, opens, or finishes processing
  useEffect(() => {
    if (isOpen && !isBusy && !sending) {
      const timer = setTimeout(() => {
        textareaRef.current?.focus();
      }, 50);
      return () => clearTimeout(timer);
    }
  }, [thread?.id, isOpen, isBusy, sending]);

  const handleSend = async () => {
    if (
      (!inputText.trim() && stagedImages.length === 0) ||
      isBusy ||
      !isOpen ||
      sending ||
      hasOpenBlockingArtifact
    ) return;
    if (
      inputText.startsWith(SYNTHETIC_MESSAGE_INDICATOR) ||
      inputText.startsWith(SUPERVISORY_MESSAGE_INDICATOR)
    ) {
      alert("Messages starting with a reserved platform indicator cannot be sent directly.");
      return;
    }
    const textToSend = inputText;
    const imagesToSend = stagedImages;
    const attachments: ImageAttachment[] = imagesToSend.map((file) => ({
      filename: file.name,
      content_type: file.type || "application/octet-stream",
      file,
    }));
    setInputText("");
    setStagedImages([]);
    isAtBottomRef.current = true;
    setIsAtBottom(true);
    scrollToBottom("smooth");
    try {
      await sendMessage(textToSend, attachments);
    } catch {
      // Stream error will display in the alert banner
      setInputText(textToSend);
      setStagedImages(imagesToSend);
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const renderStatusBadge = () => {
    if (sessionStatus === "KILLED") {
      return (
        <span className="status-pill status-killed">
          <Ban className="size-3.5 text-zinc-400" />
          <span>Killed</span>
        </span>
      );
    }
    if (sessionStatus === "FAILED") {
      return (
        <span className="status-pill status-failed">
          <AlertTriangle className="size-3.5 text-rose-400" />
          <span>Failed</span>
        </span>
      );
    }
    if (sessionStatus === "ACTIVE" && sessionPaused) {
      return (
        <span className="status-pill status-paused">
          <Pause className={`size-3.5${isBusy ? " animate-pulse" : ""}`} />
          <span>{isBusy ? "Pausing..." : "Paused"}</span>
        </span>
      );
    }
    switch (status) {
      case "AWAITING_USER":
        return (
          <span className="status-pill status-ready">
            <CheckCircle2 className="size-3.5" />
            <span>Ready</span>
          </span>
        );
      case "AWAITING_LLM":
        return (
          <span className="status-pill status-thinking">
            <Loader2 className="size-3.5 animate-spin" />
            <span>Thinking...</span>
          </span>
        );
      case "EXECUTING_TOOL":
        return (
          <span className="status-pill status-tool">
            <Wrench className="size-3.5 animate-pulse" />
            <span>Executing Tool...</span>
          </span>
        );
      case "ERROR":
        return (
          <span className="status-pill status-error">
            <AlertCircle className="size-3.5" />
            <span>Execution Error</span>
          </span>
        );
      default:
        return null;
    }
  };

  if (!thread) {
    return (
      <main className="chat-main chat-empty-main">
        <div className="empty-state">
          <Bot className="size-12 text-sky-400" />
          <h2>{agentId ? "No Active Session Selected" : "Select an Agent or Session"}</h2>
          <p>
            {agentId
              ? "This agent currently has no active sessions. Use the '+ Add session' button in the sidebar to start."
              : "Choose an agent, session, and thread from the sidebar tree to start chatting."}
          </p>
        </div>
      </main>
    );
  }

  const currentThreadMode = (thread.mode || "plan") as "chat" | "plan";
  const activeSessionMode = ((sessionMode || currentThreadMode || "plan") as "chat" | "plan");
  const currentModeLabel =
    thread.mode_label ||
    (thread.phase ? `${currentThreadMode}/${thread.phase}` : currentThreadMode);

  const handleModeClick = async (targetMode: "chat" | "plan") => {
    if (!onSwitchMode || switchingMode || isBusy || sending || isSessionTerminal) {
      return;
    }
    if (activeSessionMode === targetMode && isOpen && currentThreadMode === targetMode) {
      return;
    }
    setSwitchingMode(true);
    try {
      await onSwitchMode(targetMode);
    } finally {
      setSwitchingMode(false);
    }
  };

  const effectiveHealthMode: HealthMode =
    liveHealth?.mode ?? sessionHealthConfig?.mode ?? "observe";
  const effectiveHealthScore: number = liveHealth?.score ?? 100;
  const effectiveHealthStatus: HealthInspectInfo["status"] =
    liveHealth?.status ??
    (effectiveHealthMode === "off"
      ? "off"
      : effectiveHealthMode === "observe"
        ? "observe"
        : "healthy");

  const tightestBudgetRule = (() => {
    if (!liveBudget || liveBudget.disabled || liveBudget.rules.length === 0) return null;
    let tightest = liveBudget.rules[0];
    for (const rule of liveBudget.rules) {
      if (rule.fraction > tightest.fraction) tightest = rule;
    }
    return tightest;
  })();


  const handleSelectHealthMode = async (nextMode: HealthMode) => {
    if (!onChangeHealthMode || updatingHealthMode) return;
    setUpdatingHealthMode(true);
    try {
      await onChangeHealthMode(nextMode);
      setHealthMenuOpen(false);
    } finally {
      setUpdatingHealthMode(false);
    }
  };

  return (
    <main className={`chat-main${focusMode ? " chat-focus-mode" : ""}`}>
      <div className="chat-top-bar">
        <div className="chat-breadcrumbs">
          <span className="crumb-item">
            <span className="crumb-agent">{agentName || agentId || "Agent"}</span>
            <span className="crumb-sep">/</span>
          </span>
          <span className="crumb-item">
            <span className="crumb-session">{sessionName || sessionId || "Session"}</span>
            {(!focusMode || !isSessionView) && <span className="crumb-sep">/</span>}
          </span>
          {isSessionView ? (
            !focusMode && (
              <span className="crumb-item crumb-item-thread crumb-item-session-view">
                <span className="crumb-thread">Session View</span>
                <span className={`thread-mode-badge mode-${currentThreadMode}`}>
                  {currentModeLabel}
                </span>
                <span className={`thread-state-badge ${isOpen ? "state-open" : "state-closed"}`}>
                  {isOpen ? "Active Open Thread" : "Closed Thread"}
                </span>
              </span>
            )
          ) : (
            <span className="crumb-item crumb-item-thread">
              <span className="crumb-thread">
                {thread.name || thread.id}
              </span>
              {!focusMode && (
                <>
                  <span className={`thread-mode-badge mode-${currentThreadMode}`}>
                    {currentModeLabel}
                  </span>
                  <span className={`thread-state-badge ${isOpen ? "state-open" : "state-closed"}`}>
                    {isOpen ? "Active Open Thread" : "Closed Thread"}
                  </span>
                </>
              )}
            </span>
          )}
        </div>

        <div className="chat-top-actions">
          {!focusMode && sessionStatus === "ACTIVE" && onChangeHealthMode && (
            <div className="health-pill-wrapper">
              <button
                type="button"
                className={`chat-health-pill health-status-${effectiveHealthStatus}`}
                data-testid="chat-health-pill"
                onClick={() => setHealthMenuOpen((prev) => !prev)}
                title={`Session Health (${effectiveHealthMode}) — Score ${effectiveHealthScore}/100`}
              >
                <HeartPulse className="size-3" />
                <span>
                  {effectiveHealthMode === "off"
                    ? "Health: Off"
                    : effectiveHealthMode === "observe"
                      ? `Observe · ${effectiveHealthScore}`
                      : `Health · ${effectiveHealthScore}`}
                </span>
              </button>
              {healthMenuOpen && (
                <div className="health-pill-popover" role="menu">
                  <div className="health-popover-title">Session Health Mode</div>
                  {(
                    [
                      { id: "observe", label: "Observe only", desc: "Log triggers, no auto-fix" },
                      { id: "active", label: "Active", desc: "Auto-recover loops & stalls" },
                      { id: "off", label: "Off", desc: "Disable health monitoring" },
                    ] as const
                  ).map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={`health-popover-option ${
                        effectiveHealthMode === opt.id ? "active" : ""
                      }`}
                      disabled={updatingHealthMode}
                      onClick={() => void handleSelectHealthMode(opt.id)}
                    >
                      <span className="health-popover-opt-label">{opt.label}</span>
                      <span className="health-popover-opt-desc">{opt.desc}</span>
                    </button>
                  ))}
                  {onOpenHealthInspector && (
                    <button
                      type="button"
                      className="health-popover-inspector-link"
                      onClick={() => {
                        setHealthMenuOpen(false);
                        onOpenHealthInspector();
                      }}
                    >
                      Open Health Inspector
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
          {tightestBudgetRule && liveBudget && (
            <span
              className={`chat-budget-chip ${
                tightestBudgetRule.latched ? "budget-latched" : ""
              }`}
              data-testid="chat-budget-chip"
              title={`Spend budget (${tightestBudgetRule.scope}${
                tightestBudgetRule.mode ? `/${tightestBudgetRule.mode}` : ""
              }): ${Math.round(tightestBudgetRule.fraction * 100)}% of ${tightestBudgetRule.limit.toLocaleString()} ${
                tightestBudgetRule.unit
              } used — total spend $${(liveBudget.spend_total_usd ?? 0).toFixed(2)}${
                tightestBudgetRule.latched ? " — limit reached, session paused" : ""
              }`}
            >
              {`Budget ${Math.round(tightestBudgetRule.fraction * 100)}%${
                tightestBudgetRule.latched ? " · exhausted" : ""
              }`}
            </span>
          )}
          {(threadCostUsd != null || sessionCostUsd != null) && (
            <span
              className="chat-cost-chip"
              data-testid="chat-cost-chip"
              title={
                isSessionView
                  ? "Session cost (best-effort, incl. daemons)"
                  : "Thread cost / Session cost (best-effort, incl. daemons)"
              }
            >
              {isSessionView
                ? formatCost(sessionCostUsd)
                : `${formatCost(threadCostUsd)} / ${formatCost(sessionCostUsd)}`}
            </span>
          )}
          {sessionStatus === "ACTIVE" && onSwitchMode && (
            <div className="mode-selector-group" role="group" aria-label="Operational Mode">
              <button
                type="button"
                className={`mode-selector-btn ${activeSessionMode === "chat" ? "active" : ""}`}
                onClick={() => handleModeClick("chat")}
                disabled={isBusy || sending || switchingMode}
                title="Switch session to Chat mode (opens a new Chat thread)"
              >
                Chat
              </button>
              <button
                type="button"
                className={`mode-selector-btn mode-plan ${activeSessionMode === "plan" ? "active" : ""}`}
                onClick={() => handleModeClick("plan")}
                disabled={isBusy || sending || switchingMode}
                title="Switch session to Plan mode (opens a new Plan/Discuss thread)"
              >
                {activeSessionMode === "plan" && (thread.mode === "plan" && thread.phase ? thread.phase : "discuss")
                  ? `Plan (${thread.mode === "plan" && thread.phase ? thread.phase : "discuss"})`
                  : "Plan"}
              </button>
            </div>
          )}
          {focusMode ? (
            status === "ERROR" || sessionStatus === "FAILED" ? (
              <span className="focus-activity focus-activity-error" role="img" aria-label={status === "ERROR" ? "Execution error" : "Session ended"}>
                <AlertCircle className="size-4" />
              </span>
            ) : sessionStatus === "KILLED" ? (
              <span className="focus-activity focus-activity-inactive" role="img" aria-label="Session ended">
                <Square className="size-3" />
              </span>
            ) : status === "AWAITING_USER" && !sessionPaused && sessionStatus === "ACTIVE" ? (
              <button type="button" className="focus-activity focus-activity-ready" disabled title="Ready for your input" aria-label="Ready for your input">
                <CheckCircle2 className="size-4" />
              </button>
            ) : sessionPaused && sessionStatus === "ACTIVE" && onTogglePauseSession ? (
              <button
                type="button"
                className="focus-activity focus-activity-resume"
                onClick={onTogglePauseSession}
                title={isBusy ? "Draining active tools before pausing; click to resume" : "Resume paused session"}
                aria-label="Resume session"
              >
                <Play className="size-4" />
              </button>
            ) : isBusy && !sessionPaused && sessionStatus === "ACTIVE" && onTogglePauseSession ? (
              <button type="button" className="focus-activity focus-activity-working" onClick={onTogglePauseSession} title="Pause session" aria-label="Pause session">
                <Pause className="size-4" />
              </button>
            ) : (
              <span className="focus-activity focus-activity-inactive" role="img" aria-label={sessionPaused ? "Session paused" : "Inactive"}>
                {sessionPaused ? <Pause className="size-4" /> : <Square className="size-3" />}
              </span>
            )
          ) : sessionStatus === "ACTIVE" && status !== "ERROR" && onTogglePauseSession && (
            <button
              type="button"
              className={`btn-pause-session${sessionPaused ? " active" : ""}`}
              onClick={onTogglePauseSession}
              aria-pressed={sessionPaused}
              title={
                sessionPaused
                  ? isBusy
                    ? "Draining active tools before pausing; click to resume"
                    : "Resume paused session"
                  : "Pause session after current running tools finish"
              }
            >
              <Pause className={`size-3 ${sessionPaused ? "text-blue-200" : "text-blue-400"}`} />
              <span>{sessionPaused ? (isBusy ? "Pausing..." : "Paused") : "Pause"}</span>
            </button>
          )}
          {!focusMode && sessionStatus === "ACTIVE" && status !== "ERROR" && onKillSession && (
            <button
              type="button"
              className="btn-kill-session"
              onClick={onKillSession}
              title="Kill active session permanently"
            >
              <Square className="size-3 text-rose-400" />
              <span>Kill Session</span>
            </button>
          )}
          {!focusMode && renderStatusBadge()}
        </div>
      </div>

      {!focusMode && isSessionView && sessionAttempts && sessionAttempts.length > 1 && onSelectAttempt && (
        <div className="attempt-strip" role="navigation" aria-label="Execution Attempts">
          <span className="attempt-strip-label">Attempts:</span>
          <div className="attempt-strip-pills">
            {sessionAttempts.map((att) => {
              const isSelected = (selectedAttemptId || headAttemptId) === att.id;
              const isLive = att.id === headAttemptId;
              return (
                <button
                  key={att.id}
                  type="button"
                  className={`attempt-pill status-${att.status.toLowerCase()} ${
                    isSelected ? "active" : ""
                  }`}
                  onClick={() => onSelectAttempt(isLive ? null : att.id)}
                  title={`Attempt #${att.index} (${att.status}, trigger=${att.trigger})${
                    att.failure_reason ? `: ${att.failure_reason}` : ""
                  }`}
                >
                  <span>#{att.index}</span>
                  <span className="attempt-pill-trigger">{att.trigger}</span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {!focusMode && isViewingHistoricalAttempt && selectedAttempt && onSelectAttempt && (
        <div className="historical-attempt-notice">
          <Clock className="size-4 text-amber-400" />
          <span>
            Viewing Attempt #{selectedAttempt.index} ({selectedAttempt.status}) read-only.
          </span>
          <button
            type="button"
            className="separator-link-btn"
            onClick={() => onSelectAttempt(null)}
          >
            Return to live Attempt #{headAttempt?.index ?? "?"}
          </button>
        </div>
      )}

      {!focusMode && sessionStatus === "KILLED" && (
        <div className="terminal-session-notice notice-killed">
          <Ban className="size-4 text-zinc-400" />
          <span>
            This session was manually killed and cannot be continued. You can branch off any completed assistant message above to retry or continue.
          </span>
        </div>
      )}

      {!focusMode && sessionStatus === "FAILED" && (
        <div className="terminal-session-notice notice-failed">
          <AlertTriangle className="size-4 text-rose-400 shrink-0" />
          <div className="terminal-session-notice-body">
            <span>
              This session terminated due to an unrecoverable failure and cannot continue directly. You can retry the session or branch off any completed message above.
            </span>
            {headAttempt?.failure_reason && (
              <span className="terminal-session-failure-detail">
                Failure reason: {headAttempt.failure_reason}
              </span>
            )}
          </div>
        </div>
      )}

      <div className="chat-viewport-row">
        <div
          className="chat-viewport"
          ref={viewportRef}
          onScroll={handleScroll}
        >
        {(focusMode ? focusMessages.length === 0 : messages.length === 0) ? (
          <div className="empty-state">
            {unmatchedProvenance.map((prov, pIdx) => (
              <div key={`unmatched-${prov.parent_session_id}-${pIdx}`} className="chat-initial-provenance">
                <BranchProvenanceSeparator
                  provenance={prov}
                  onNavigateToSession={onNavigateToSession}
                />
              </div>
            ))}
            <div className="empty-icon">
              <Sparkles className="size-8 text-sky-400" />
            </div>
            <h2>Welcome to Seamus DeepAgent</h2>
            <p>
              Start chatting below. Responses stream via Server-Sent Events (SSE) with
              tool execution visibility.
            </p>
            <div className="empty-suggestions">
              <span className="suggestion-label">Try asking:</span>
              <div className="suggestions-list">
                <button
                  type="button"
                  className="suggestion-pill"
                  onClick={() =>
                    setInputText("I need to test and debug custom artifacts. Create one such artifact. It doesn't matter whats inside, just checking that all the mechanics are correct. Use bundled skills to understand how to handle artifacts, especially custom ones. Try the widget-related skill to build an actual showcase of widgets too.")
                  }
                >
                  Showcase custom artifacts &rarr;
                </button>
                <button
                  type="button"
                  className="suggestion-pill"
                  onClick={() =>
                    setInputText("Put the iris dataset in your workspace. Dont use external libraries - either use python to fetch it or write it from memory. Add a simple (no-dependency) python script that performs rudimentary analysis of dataset (counts examples, counts classes, etc; again - no deps). Skip automated verification, verify manually, by running the script and checking the output.")
                  }
                >
                  Fetch iris dataset &rarr;
                </button>
              </div>
            </div>
          </div>
        ) : (
          <>
            {loadingOlder && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: "8px",
                  padding: "8px",
                  color: "var(--text-muted, #a1a1aa)",
                  fontSize: "0.8rem",
                }}
              >
                <Loader2 className="size-3.5 animate-spin" />
                <span>Loading older messages...</span>
              </div>
            )}
            {!loadingOlder && hasMoreBefore && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  padding: "6px",
                }}
              >
                <button
                  type="button"
                  className="separator-link-btn"
                  onClick={() => {
                    const el = viewportRef.current;
                    if (el) {
                      pendingScrollAdjustRef.current = {
                        oldScrollTop: el.scrollTop,
                        oldScrollHeight: el.scrollHeight,
                      };
                    }
                    void loadOlderMessages();
                  }}
                >
                  Load older messages
                </button>
              </div>
            )}
            {(focusMode ? focusMessages : renderedMessages).map((msg, mIdx) => {
              if (
                focusMode &&
                !msg.threadTransition &&
                (msg.role === "system" ||
                  msg.daemon ||
                  msg.comment ||
                  msg.runError ||
                  msg.healthEvent ||
                  msg.inferenceStopped ||
                  msg.attemptTransition)
              ) {
                return null;
              }
              if (msg.attemptTransition) {
                return (
                  <div key={msg.id} data-bubble-id={msg.id}>
                    <AttemptTransitionSeparator
                      transition={msg.attemptTransition}
                      onSelectAttempt={
                        onSelectAttempt ? (attId) => onSelectAttempt(attId) : undefined
                      }
                    />
                  </div>
                );
              }
              if (msg.threadTransition) {
                return (
                  <div key={msg.id} data-bubble-id={msg.id} className="thread-transition-separator">
                    <div className="separator-line" />
                    <div className="separator-content">
                      <Sparkles className="size-3 text-sky-400" />
                      <span className="separator-text">Thread switched to</span>
                      {!focusMode && (
                        onSelectThread && agentId && sessionId ? (
                          <button
                            type="button"
                            className="separator-link-btn"
                            onClick={() =>
                              onSelectThread(
                                agentId,
                                sessionId,
                                msg.threadTransition!.threadId
                              )
                            }
                            title={`Isolate and open thread: ${msg.threadTransition.threadName || msg.threadTransition.threadId}`}
                          >
                            {msg.threadTransition.threadName ||
                              msg.threadTransition.threadId.slice(0, 8)}
                          </button>
                        ) : (
                          <span className="separator-name">
                            {msg.threadTransition.threadName ||
                              msg.threadTransition.threadId.slice(0, 8)}
                          </span>
                        )
                      )}
                      <span
                        className={`badge-mode badge-mode-${msg.threadTransition.mode || "chat"}`}
                        title={`Thread Mode: ${msg.threadTransition.modeLabel || msg.threadTransition.mode}`}
                      >
                        {msg.threadTransition.modeLabel || msg.threadTransition.mode}
                      </span>
                    </div>
                    <div className="separator-line" />
                  </div>
                );
              }
              if (msg.runError) {
                return (
                  <div key={msg.id} data-bubble-id={msg.id}>
                    <RunErrorCard error={msg.runError} timestamp={msg.timestamp} />
                  </div>
                );
              }
              if (msg.inferenceStopped) {
                return (
                  <div key={msg.id} data-bubble-id={msg.id}>
                    <InferenceStoppedSeparator
                      info={msg.inferenceStopped}
                      timestamp={msg.timestamp}
                    />
                  </div>
                );
              }
              if (msg.healthEvent) {
                if (!showHealth) return null;
                return (
                  <div key={msg.id} data-bubble-id={msg.id}>
                    <HealthEventCard
                      info={msg.healthEvent}
                      timestamp={msg.timestamp}
                      isSessionPaused={sessionPaused}
                      onResumeSession={
                        sessionPaused && onTogglePauseSession
                          ? () => void onTogglePauseSession()
                          : undefined
                      }
                      onReseedSession={
                        onReseedSession && !isViewingHistoricalAttempt && sessionStatus === "ACTIVE"
                          ? () => void onReseedSession()
                          : undefined
                      }
                      onTurnOffHealth={
                        onChangeHealthMode
                          ? () => void onChangeHealthMode("off")
                          : undefined
                      }
                      onOpenHealthInspector={onOpenHealthInspector}
                    />
                  </div>
                );
              }

              const isToolsPaused = sessionStatus === "ACTIVE" && sessionPaused && !isBusy;
              if (msg.daemon && !showDaemons) return null;
              const isDraftBefore =
                commentDraft &&
                !archived &&
                commentDraft.targetKey === msg.id &&
                commentDraft.position === "before";
              const isDraftAfter =
                commentDraft &&
                !archived &&
                commentDraft.targetKey === msg.id &&
                commentDraft.position === "after";
              const renderComposer = () =>
                commentDraft && !archived ? (
                  <div className="comment-composer">
                    <textarea
                      className="comment-textarea"
                      placeholder="Write a comment... (Ctrl+Enter to save, Esc to cancel)"
                      autoFocus
                      value={commentDraft.text}
                      onChange={(event) =>
                        setCommentDraft((prev) =>
                          prev ? { ...prev, text: event.target.value } : prev
                        )
                      }
                      onKeyDown={(event) => {
                        if (event.key === "Escape") {
                          event.preventDefault();
                          setCommentDraft(null);
                        } else if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                          event.preventDefault();
                          void submitCommentDraft();
                        }
                      }}
                      rows={2}
                    />
                    {commentDraft.error && (
                      <div className="comment-error">{commentDraft.error}</div>
                    )}
                    <div className="comment-editor-actions">
                      <button
                        type="button"
                        className="comment-save-btn"
                        onClick={submitCommentDraft}
                        disabled={!commentDraft.text.trim() || commentBusy}
                      >
                        Save
                      </button>
                      <button
                        type="button"
                        className="comment-cancel-btn"
                        onClick={() => setCommentDraft(null)}
                        disabled={commentBusy}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : null;
              return (
                <div
                  key={msg.id}
                  data-bubble-id={msg.role === "user" ? msg.id : undefined}
                  className={`message-row-wrapper${msg.role === "user" ? " message-row-wrapper-user" : ""}`}
                >
                  {isDraftBefore && renderComposer()}
                  <MessageItem
                    message={msg}
                    agentAvatarUrl={agentId ? `/api/v-alpha/agent/${agentId}/avatar.svg` : undefined}
                    sequenceIndex={sequenceIndices.get(msg.id)}
                    sequenceIndices={sequenceIndices}
                    onBranch={onBranchMessage ? handleBranchItem : undefined}
                    onRetry={
                      onRetryMessage &&
                      !isViewingHistoricalAttempt &&
                      sessionStatus !== "KILLED" &&
                      !sessionPaused &&
                      !isBusy
                        ? handleRetryItem
                        : undefined
                    }
                    onSubmitArtifact={handleSubmitArtifact}
                    submittingArtifactId={submittingArtifactId}
                    provenanceList={augmentedProvenanceList}
                    onNavigateToSession={onNavigateToSession}
                    sessionArtifacts={artifacts}
                    onOpenArtifactTab={onOpenArtifactTab}
                    showReasoning={showReasoning}
                    showToolCalls={showToolCalls}
                    showSubagents={showSubagents}
                    compactMode={!focusMode && compactMode}
                    compactGaps={compactGaps ?? undefined}
                    isSessionPaused={isToolsPaused}
                    readOnly={archived}
                    onAddComment={handleAddComment}
                    onEditComment={handleEditComment}
                    onDeleteComment={handleDeleteComment}
                  />
                  {!archived && !msg.comment && agentId && sessionId && (
                    <div className="message-comment-actions">
                      {mIdx === 0 && (
                        <button
                          type="button"
                          className="message-comment-before-btn"
                          title="Add comment before first message"
                          onClick={() =>
                            handleAddComment({
                              beforeBubbleId: msg.id,
                              targetKey: msg.id,
                              position: "before",
                            })
                          }
                        >
                          + comment before
                        </button>
                      )}
                      <button
                        type="button"
                        className="message-comment-btn"
                        title="Add comment after this message"
                        onClick={() =>
                          handleAddComment({
                            afterBubbleId: msg.id,
                            targetKey: msg.id,
                            position: "after",
                          })
                        }
                      >
                        + comment
                      </button>
                    </div>
                  )}
                  {isDraftAfter && renderComposer()}
                </div>
              );
            })}
            {loadingNewer && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: "8px",
                  padding: "8px",
                  color: "var(--text-muted, #a1a1aa)",
                  fontSize: "0.8rem",
                }}
              >
                <Loader2 className="size-3.5 animate-spin" />
                <span>Loading newer messages...</span>
              </div>
            )}
          </>
        )}
        {messages.length > 0 &&
          unmatchedProvenance.map((prov, pIdx) => (
            <BranchProvenanceSeparator
              key={`unmatched-${prov.parent_session_id}-${pIdx}`}
              provenance={prov}
              onNavigateToSession={onNavigateToSession}
            />
          ))}
        {trailingCompact && (trailingCompact.reasoningCount > 0 || trailingCompact.toolCount > 0) && (
          <CompactStreamSeparator
            reasoningCount={trailingCompact.reasoningCount}
            toolCount={trailingCompact.toolCount}
            pixels={[...trailingCompact.pixels]}
          />
        )}
        {focusMode && sessionStatus === "ACTIVE" && status !== "ERROR" && (status !== "AWAITING_USER" || sessionPaused) && (
          <div
            className="focus-wip-indicator"
            role="status"
            data-testid="focus-wip-indicator"
          >
            <span className="focus-wip-status-text">
              {sessionPaused ? (isBusy ? "Pausing session" : "Session paused") : "Session working"}
            </span>
            {isBusy && (
              <span className="focus-wip-dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
            )}
            {isBusy && sessionPaused && (
              <>
                <ArrowRight className="focus-wip-arrow" aria-hidden="true" />
                <Pause className="focus-wip-pause" aria-hidden="true" />
              </>
            )}
            {!isBusy && sessionPaused && <Pause className="focus-wip-pause" aria-hidden="true" />}
          </div>
        )}
        <div ref={viewportEndRef} />
        </div>
        {showConversationMap && (
          <ConversationMap
            agentId={agentId}
            sessionId={sessionId}
            attemptId={selectedAttemptId}
            archived={archived}
            refreshKey={mapRefreshKey}
            viewportRef={viewportRef}
            onNavigateToBubble={navigateToMapBubble}
          />
        )}
      </div>

      {(!isAtBottom || hasMoreAfter) && messages.length > 0 && (
        <button
          type="button"
          className="scroll-to-bottom-btn"
          onClick={async () => {
            isAtBottomRef.current = true;
            setIsAtBottom(true);
            await jumpToLatest();
            scrollToBottom("smooth");
          }}
          title="Scroll to bottom"
          aria-label="Scroll to bottom"
        >
          <ArrowDown className="size-3.5" />
          <span>Scroll to bottom</span>
        </button>
      )}

      {streamError && (
        <div className="chat-error-panel">
          <div className="chat-error-header">
            <div className="chat-error-main">
              <AlertCircle className="size-4 shrink-0 text-rose-400" />
              {streamErrorDetails?.errorType && (
                <span className="chat-error-type-badge">
                  {streamErrorDetails.errorType}
                </span>
              )}
              <span className="chat-error-message">{streamError}</span>
            </div>
            <div className="chat-error-actions">
              <button
                type="button"
                className="chat-error-action-btn"
                onClick={() => {
                  const fullDiag = [
                    streamErrorDetails?.errorType
                      ? `[${streamErrorDetails.errorType}] ${streamError}`
                      : streamError,
                    streamErrorDetails?.traceback || "",
                  ]
                    .filter(Boolean)
                    .join("\n\n");
                  navigator.clipboard.writeText(fullDiag).then(() => {
                    setCopiedError(true);
                    setTimeout(() => setCopiedError(false), 1800);
                  });
                }}
                title="Copy full error diagnostics"
              >
                {copiedError ? (
                  <>
                    <Check className="size-3.5 text-emerald-400" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="size-3.5" />
                    <span>Copy</span>
                  </>
                )}
              </button>
              {streamErrorDetails?.traceback && (
                <button
                  type="button"
                  className="chat-error-action-btn"
                  onClick={() => setErrorExpanded((prev) => !prev)}
                  title={errorExpanded ? "Hide traceback" : "Show full stack trace"}
                >
                  {errorExpanded ? (
                    <>
                      <ChevronDown className="size-3.5" />
                      <span>Hide Traceback</span>
                    </>
                  ) : (
                    <>
                      <ChevronRight className="size-3.5" />
                      <span>Traceback</span>
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
          {errorExpanded && streamErrorDetails?.traceback && (
            <pre className="chat-error-traceback">{streamErrorDetails.traceback}</pre>
          )}
        </div>
      )}

      {archived && (
        <div className="closed-thread-notice">
          <Clock className="size-4" />
          <span>
            Archived session — read-only. Branching, retrying and messaging are unavailable.
          </span>
          {onRefreshArchive && (
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={() => {
                void onRefreshArchive();
              }}
            >
              Refresh archived workspace files
            </button>
          )}
        </div>
      )}


      {!archived && !isOpen && !isSessionTerminal && !isViewingHistoricalAttempt && (
        <div className="closed-thread-notice">
          <Clock className="size-4" />
          <span>This thread is closed. New messages cannot be sent to closed threads. Select the active open thread to continue.</span>
        </div>
      )}

      {hasOpenBlockingArtifact && (
        <div className="blocking-artifact-notice">
          <Sparkles className="size-4 text-sky-400" />
          <span>
            An interactive questionnaire requires your response before conversation can continue.
          </span>
        </div>
      )}

      {sessionStatus === "ACTIVE" && sessionPaused && (
        <div className="paused-session-notice">
          <Pause className="size-4 text-blue-400" />
          <span>
            {isBusy
              ? "Pause requested — waiting for active tools to finish before suspending."
              : "Session is paused. You can reconfigure the session, turn off Pause to resume, or send a message to cancel pending tools and resume."}
          </span>
        </div>
      )}

      <div className="composer-container">
        <div className="composer-box">
          {stagedImages.length > 0 && (
            <div className="flex flex-wrap gap-2 px-2 pt-2" aria-label="Staged images">
              {stagedImagePreviews.map(({ file: image, url }, index) => (
                <div key={`${image.name}-${index}`} className="relative">
                  <img
                    src={url}
                    alt={image.name || `Image ${index + 1}`}
                    className="h-16 w-16 rounded object-cover"
                  />
                  <button
                    type="button"
                    className="absolute -right-1 -top-1 rounded-full bg-zinc-800 px-1 text-xs"
                    aria-label={`Remove ${image.name || `image ${index + 1}`}`}
                    onClick={() => setStagedImages((prev) => prev.filter((_, i) => i !== index))}
                  >×</button>
                </div>
              ))}
            </div>
          )}
          <textarea
            ref={textareaRef}
            className="composer-textarea"
            placeholder={
              archived
                ? "Archived session (read-only)."
                : isViewingHistoricalAttempt
                ? "Viewing historical Attempt (read-only). Return to the live Attempt to send messages."
                : sessionStatus === "KILLED"
                  ? "This session was killed. Branch off any message above to continue."
                  : sessionStatus === "FAILED"
                    ? "This session failed. Branch off any message above or retry a turn."
                    : sessionPaused
                      ? isBusy
                        ? "Pausing — waiting for active tools to finish (drafting enabled)..."
                        : "Session is paused — send a message to cancel pending tools and resume..."
                      : !isOpen
                        ? "This thread is closed. Select the active open thread to continue."
                        : hasOpenBlockingArtifact
                          ? "Questionnaire in progress (drafting enabled; submit questionnaire to send)..."
                          : isBusy
                            ? "Agent is busy processing (drafting enabled; please wait to send)..."
                            : "Send a message to Seamus... (Enter to send, Shift+Enter for newline)"
            }
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={!isOpen}
            rows={2}
            autoFocus
          />

          <button
            type="button"
            className="composer-expand-btn"
            onClick={() => setComposerExpanded((prev) => !prev)}
            disabled={!isOpen}
            aria-pressed={composerExpanded}
            title={
              composerExpanded
                ? "Collapse the composer to its normal size"
                : "Expand the composer for a long draft"
            }
          >
            {composerExpanded ? (
              <Minimize2 className="size-4" />
            ) : (
              <Maximize2 className="size-4" />
            )}
          </button>

          {imageCapability && (
            <>
              <input
                ref={imageInputRef}
                type="file"
                accept="image/*"
                multiple
                hidden
                onChange={(event) => {
                  const selected = Array.from(event.currentTarget.files ?? []);
                  const maxImages = sessionConfig?.max_image_attachments ?? 5;
                  const maxBytes = sessionConfig?.max_image_attachment_bytes ?? 20 * 1024 * 1024;
                  const candidate = [...stagedImages, ...selected];
                  if (candidate.length > maxImages) {
                    alert(`You can attach at most ${maxImages} images per message.`);
                  } else if (candidate.reduce((total, file) => total + file.size, 0) > maxBytes) {
                    alert(`Images exceed the ${Math.ceil(maxBytes / (1024 * 1024))} MB total limit.`);
                  } else {
                    setStagedImages(candidate);
                  }
                  event.currentTarget.value = "";
                }}
              />
              <button
                type="button"
                className="composer-expand-btn"
                onClick={() => imageInputRef.current?.click()}
                disabled={!isOpen || isBusy || sending}
                title="Attach images"
                aria-label="Attach images"
              >
                <Paperclip className="size-4" />
              </button>
            </>
          )}

          <button
            type="button"
            className="composer-send-btn"
            onClick={handleSend}
            disabled={(!inputText.trim() && stagedImages.length === 0) || !isOpen || isBusy || sending || hasOpenBlockingArtifact}
            title={
              hasOpenBlockingArtifact
                ? "Questionnaire in progress"
                : isBusy
                  ? "Agent is busy"
                  : sessionPaused
                    ? "Send message (cancels pending tools and resumes session)"
                    : "Send message (Enter)"
            }
          >
            {isOpen && (isBusy || sending) ? (
              <Loader2 className="size-4 animate-spin" />
            ) : (
              <ArrowUp className="size-4" />
            )}
          </button>
        </div>
      </div>
    </main>
  );
}

