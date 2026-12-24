import { useEffect, useState, type KeyboardEvent, type ReactNode } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Archive,
  Ban,
  Bot,
  Braces,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  Flame,
  GitBranch,
  KeyRound,
  Loader2,
  MessageSquare,
  MoveRight,
  Pause,
  Pencil,
  Pin,
  Plus,
  Settings,
  Sparkles,
  StickyNote,
  Tag,
  Trash2,
  Upload,
  Wrench,
} from "lucide-react";
import { downloadSessionArchive, getAgent, getSession } from "../api/client";
import type {
  AgentConfig,
  AgentStatus,
  EntityMetadata,
  SessionDetail,
  SystemInfoResponse,
} from "../api/types";
import type { FullAgentNode } from "../hooks/useAgentsTree";
import type { MetadataScope } from "./MetadataModal";
import { RowActionGroup } from "./RowActionGroup";
import { formatCost } from "../utils/formatCost";
import {
  readSidebarPreferences,
  writeGroupSessionsByStatus,
  writeHiddenStatusGroups,
} from "../utils/sidebarPreferences";
import {
  TREE_EXPANDED_AGENTS_KEY,
  TREE_EXPANDED_SESSIONS_KEY,
  TREE_EXPANDED_STATUS_GROUPS_KEY,
  readExpansionMap,
  writeExpansionMap,
  toggleExpansion,
  statusGroupExpansionId,
  type ExpansionMap,
} from "../utils/treeExpansion";

export type SidebarMode = "active" | "archived" | "pinned";

export type StatusGroup = "IDLE" | "WORKING" | "FINISHED" | "ERROR";
const STATUS_GROUP_ORDER: StatusGroup[] = ["IDLE", "WORKING", "FINISHED", "ERROR"];

interface SidebarProps {
  style?: React.CSSProperties;
  agents: FullAgentNode[];
  selectedAgentId: string | null;
  selectedSessionId: string | null;
  selectedThreadId: string | null;
  focusMode?: boolean;
  activeStatus?: AgentStatus;
  mode?: SidebarMode;
  onChangeMode?: (mode: SidebarMode) => void;
  systemInfo?: SystemInfoResponse | null;
  onSelectAgent?: (agentId: string) => void;
  onSelectSession?: (agentId: string, sessionId: string) => void;
  onSelectThread: (agentId: string, sessionId: string, threadId: string) => void;
  onCreateAgent: (name?: string | null) => Promise<any>;
  onCreateSession: (agentId: string, name?: string | null) => Promise<any>;
  onUpdateAgentName: (agentId: string, newName: string | null) => Promise<void>;
  onUpdateSessionName: (agentId: string, sessionId: string, newName: string | null) => Promise<void>;
  onUpdateThreadName: (agentId: string, sessionId: string, threadId: string, newName: string | null) => Promise<void>;
  onUpdateAgentConfig?: (agentId: string, config: AgentConfig) => Promise<void>;
  onUpdateSessionConfig?: (agentId: string, sessionId: string, config: AgentConfig) => Promise<void>;
  onEditConfig: (
    title: string,
    config: AgentConfig,
    onSave: (cfg: AgentConfig) => Promise<void>,
    uiScopeKey?: string
  ) => void;
  enableDelete?: boolean;
  showTreeCosts?: boolean;
  readOnly?: boolean;
  onArchiveAgent?: (agentId: string) => Promise<void>;
  onDeleteAgent?: (agentId: string) => Promise<void>;
  onArchiveSession?: (agentId: string, sessionId: string) => Promise<void>;
  onDeleteSession?: (agentId: string, sessionId: string) => Promise<void>;
  onMoveSession?: (
    sourceAgentId: string,
    sessionId: string,
    targetAgentId: string
  ) => Promise<void>;
  onReorderSessions?: (agentId: string, orderedSessionIds: string[]) => Promise<void>;
  onReorderAgents?: (orderedAgentIds: string[]) => Promise<void>;
  onOpenMetadata?: (
    scope: MetadataScope,
    agentId: string,
    sessionId?: string | null,
    threadId?: string | null
  ) => void;
  onOpenImportSession?: (agentId: string) => void;
  onTogglePin?: (agentId: string, sessionId: string, pinned: boolean) => Promise<void>;
}

export function Sidebar({
  style,
  agents,
  selectedAgentId,
  selectedSessionId,
  selectedThreadId,
  focusMode = false,
  activeStatus,
  mode = "active",
  onChangeMode,
  systemInfo,
  onSelectAgent,
  onSelectSession,
  onSelectThread,
  onCreateAgent,
  onCreateSession,
  onUpdateAgentName,
  onUpdateSessionName,
  onUpdateThreadName,
  onUpdateAgentConfig,
  onUpdateSessionConfig,
  onEditConfig,
  enableDelete,
  showTreeCosts = true,
  readOnly = false,
  onArchiveAgent,
  onDeleteAgent,
  onArchiveSession,
  onDeleteSession,
  onMoveSession,
  onReorderSessions,
  onReorderAgents,
  onOpenMetadata,
  onOpenImportSession,
  onTogglePin,
}: SidebarProps) {
  const expandedAgentsKey =
    mode === "archived" ? `${TREE_EXPANDED_AGENTS_KEY}.archived` : TREE_EXPANDED_AGENTS_KEY;
  const expandedSessionsKey =
    mode === "archived" ? `${TREE_EXPANDED_SESSIONS_KEY}.archived` : TREE_EXPANDED_SESSIONS_KEY;
  const expandedStatusGroupsKey =
    mode === "archived"
      ? `${TREE_EXPANDED_STATUS_GROUPS_KEY}.archived`
      : TREE_EXPANDED_STATUS_GROUPS_KEY;

  const [expandedAgents, setExpandedAgents] = useState<ExpansionMap>(() =>
    readExpansionMap(expandedAgentsKey)
  );
  const [expandedSessions, setExpandedSessions] = useState<ExpansionMap>(() =>
    readExpansionMap(expandedSessionsKey)
  );
  const [expandedStatusGroups, setExpandedStatusGroups] = useState<ExpansionMap>(() =>
    readExpansionMap(expandedStatusGroupsKey)
  );

  // Expansion state is per mode: switching Active/Archived reloads the stored map so the two
  // trees never share collapse state.
  useEffect(() => {
    setExpandedAgents(readExpansionMap(expandedAgentsKey));
    setExpandedSessions(readExpansionMap(expandedSessionsKey));
    setExpandedStatusGroups(readExpansionMap(expandedStatusGroupsKey));
  }, [expandedAgentsKey, expandedSessionsKey, expandedStatusGroupsKey]);

  // Inline editing state
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editingValue, setEditingValue] = useState<string>("");

  // Confirmation dialog state
  interface ConfirmDialogState {
    title: string;
    message: string;
    warning?: string;
    confirmLabel: string;
    isDestructive?: boolean;
    onConfirm: () => Promise<void>;
  }
  const [confirmDialog, setConfirmDialog] = useState<ConfirmDialogState | null>(null);
  const [isActionPending, setIsActionPending] = useState(false);

  // Drag-and-drop ordering / cross-agent move. The payload lives in React state because
  // jsdom (used by the UI tests) has no DataTransfer implementation.
  interface DragPayload {
    agentId: string;
    sessionId: string;
  }
  interface DropTarget {
    agentId: string;
    sessionId?: string;
    edge?: "before" | "after";
  }
  const [draggedSession, setDraggedSession] = useState<DragPayload | null>(null);
  const [draggedAgentId, setDraggedAgentId] = useState<string | null>(null);
  const [agentDropTarget, setAgentDropTarget] = useState<{
    agentId: string;
    edge: "before" | "after";
  } | null>(null);
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null);
  const [moveDialog, setMoveDialog] = useState<{
    agentId: string;
    sessionId: string;
    sessionLabel: string;
  } | null>(null);
  const [isMovePending, setIsMovePending] = useState(false);
  const [moveError, setMoveError] = useState<string | null>(null);
  const [initialSidebarPreferences] = useState(readSidebarPreferences);
  const [groupSessionsByStatus, setGroupSessionsByStatus] = useState(
    initialSidebarPreferences.groupSessionsByStatus
  );
  const [hiddenStatusGroups, setHiddenStatusGroups] = useState<Set<StatusGroup>>(
    () => new Set(initialSidebarPreferences.hiddenStatusGroups)
  );
  const [statusFilterOpen, setStatusFilterOpen] = useState(false);

  useEffect(() => {
    writeGroupSessionsByStatus(groupSessionsByStatus);
  }, [groupSessionsByStatus]);

  useEffect(() => {
    writeHiddenStatusGroups(hiddenStatusGroups);
  }, [hiddenStatusGroups]);

  const dropEdge = (event: React.DragEvent<HTMLDivElement>): "before" | "after" => {
    const rect = event.currentTarget.getBoundingClientRect();
    const midpoint = rect.top + rect.height / 2;
    const pointer = Number(event.clientY ?? 0);
    return pointer >= midpoint ? "after" : "before";
  };

  const handleSessionDrop = async (agentId: string, targetSessionId: string) => {
    const dragged = draggedSession;
    const edge = dropTarget?.edge ?? "after";
    setDraggedSession(null);
    setDropTarget(null);
    if (!dragged || dragged.sessionId === targetSessionId) return;
    if (groupSessionsByStatus && dragged.agentId === agentId) return;

    const agent = agents.find((a) => a.id === agentId);
    if (!agent) return;

    if (dragged.agentId !== agentId) {
      if (!onMoveSession) return;
      try {
        await onMoveSession(dragged.agentId, dragged.sessionId, agentId);
      } catch (err) {
        setMoveError(err instanceof Error ? err.message : String(err));
      }
      return;
    }

    if (!onReorderSessions) return;
    const ids = [...Object.values(agent.sessionsMap || {})]
      .sort(
        (a, b) =>
          (a.position ?? 0) - (b.position ?? 0) ||
          new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
      )
      .map((s) => s.id)
      .filter((id) => id !== dragged.sessionId);
    const targetIndex = ids.indexOf(targetSessionId);
    if (targetIndex < 0) return;
    ids.splice(edge === "after" ? targetIndex + 1 : targetIndex, 0, dragged.sessionId);
    try {
      await onReorderSessions(agentId, ids);
    } catch (err) {
      setMoveError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAgentReorderDrop = async (
    targetAgentId: string,
    edge: "before" | "after"
  ) => {
    const draggedId = draggedAgentId;
    setDraggedAgentId(null);
    setAgentDropTarget(null);
    if (!draggedId || draggedId === targetAgentId || !onReorderAgents) return;
    const ids = agents.map((agent) => agent.id).filter((id) => id !== draggedId);
    const targetIndex = ids.indexOf(targetAgentId);
    if (targetIndex < 0) return;
    ids.splice(edge === "after" ? targetIndex + 1 : targetIndex, 0, draggedId);
    try {
      await onReorderAgents(ids);
    } catch (err) {
      setMoveError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAgentDrop = async (agentId: string) => {
    const dragged = draggedSession;
    setDraggedSession(null);
    setDropTarget(null);
    if (!dragged || dragged.agentId === agentId || !onMoveSession) return;
    try {
      await onMoveSession(dragged.agentId, dragged.sessionId, agentId);
    } catch (err) {
      setMoveError(err instanceof Error ? err.message : String(err));
    }
  };

  const confirmMove = async (targetAgentId: string) => {
    if (!moveDialog || !onMoveSession) return;
    setIsMovePending(true);
    try {
      await onMoveSession(moveDialog.agentId, moveDialog.sessionId, targetAgentId);
      setMoveDialog(null);
    } catch (err) {
      setMoveDialog(null);
      setMoveError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsMovePending(false);
    }
  };

  const renderSessionRow = (
    agent: FullAgentNode,
    session: SessionDetail,
    opts: { heading: React.ReactNode; showAgentChip?: boolean }
  ) => {
        const isSessionExpanded = expandedSessions[session.id] ?? true;
        const isSessionSelected =
          session.id === selectedSessionId && (focusMode || selectedThreadId === null);
        const isSessionParentOfSelectedThread =
          !focusMode && session.id === selectedSessionId && selectedThreadId !== null;
        const threads = session.threads || [];
        const openThread =
          threads.find((t) => t.is_open) || threads[0];
        const sessionStatus: AgentStatus =
          session.id === selectedSessionId && activeStatus
            ? activeStatus
            : openThread?.status || "AWAITING_USER";
        const isEditingSession =
          editingKey === `session:${session.id}`;
        // If name is set and not empty, use it; otherwise display the full UUID
        const sessionDisplay =
          session.name && session.name.trim() !== ""
            ? session.name
            : session.id;


        return (
          <div key={session.id} className="tree-session-group">
            {opts.heading}
            <div
              className={`tree-node tree-session-node ${
                isSessionSelected ? "selected-session" : ""
              } ${isSessionParentOfSelectedThread ? "session-active-parent" : ""} ${
                draggedSession?.sessionId === session.id ? "dragging-session" : ""
              } ${
                dropTarget?.sessionId === session.id
                  ? dropTarget.edge === "before"
                    ? "drop-before"
                    : "drop-after"
                  : ""
              }`}
              draggable={!readOnly && mode !== "pinned"}
              onDragStart={(e) => {
                if (readOnly || mode === "pinned") return;
                setDraggedSession({ agentId: agent.id, sessionId: session.id });
                e.dataTransfer?.setData("text/plain", session.id);
              }}
              onDragEnd={() => {
                setDraggedSession(null);
                setDropTarget(null);
              }}
              onDragOver={(e) => {
                if (readOnly || mode === "pinned" || !draggedSession) return;
                if (groupSessionsByStatus && draggedSession.agentId === agent.id) return;
                e.preventDefault();
                setDropTarget({
                  agentId: agent.id,
                  sessionId: session.id,
                  edge: dropEdge(e),
                });
              }}
              onDrop={(e) => {
                if (readOnly || mode === "pinned") return;
                e.preventDefault();
                void handleSessionDrop(agent.id, session.id);
              }}
              onClick={() => {
                if (!isEditingSession && onSelectSession) {
                  onSelectSession(agent.id, session.id);
                }
              }}
            >
              {!focusMode && (
                <button
                  type="button"
                  className="tree-expand-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleSession(session.id);
                  }}
                >
                  {isSessionExpanded ? (
                    <ChevronDown className="size-3" />
                  ) : (
                    <ChevronRight className="size-3" />
                  )}
                </button>
              )}

              <MessageSquare className="size-3.5 text-indigo-400 node-icon" />
              {opts.showAgentChip && (
                <span
                  className="tree-session-agent-chip"
                  title={`Agent: ${agent.name && agent.name.trim() !== "" ? agent.name : agent.id}`}
                >
                  {agent.name && agent.name.trim() !== "" ? agent.name : agent.id}
                </span>
              )}

              {isEditingSession ? (
                <input
                  type="text"
                  className="inline-edit-input"
                  value={editingValue}
                  onChange={(e) => setEditingValue(e.target.value)}
                  onKeyDown={(e) =>
                    handleKeyDown(e, () =>
                      handleSaveSession(agent.id, session.id)
                    )
                  }
                  onClick={(e) => e.stopPropagation()}
                  autoFocus
                  placeholder={session.id}
                />
              ) : (
                <span className="tree-node-label-group">
                  <span className="node-label" title={`Session: ${sessionDisplay}`}>
                    {sessionDisplay}
                  </span>
                  {renderMetaStack(
                    showTreeCosts && session.cost_usd != null ? (
                      <span
                        className="tree-session-cost"
                        title="Session cost (incl. daemons)"
                      >
                        {formatCost(session.cost_usd)}
                      </span>
                    ) : null,
                    session.metadata
                  )}
                </span>
              )}

              {(session.attempt_count ?? session.attempts?.length ?? 1) > 1 && (
                <span
                  className="session-attempts-badge"
                  title={`${session.attempt_count ?? session.attempts?.length} execution attempts`}
                >
                  {session.attempt_count ?? session.attempts?.length} att
                </span>
              )}

              <span
                className={`session-status-badge status-${session.status === "KILLED" ? "killed" : session.status === "FAILED" ? "failed" : session.paused ? "paused" : sessionStatus.toLowerCase().replace(/_/g, "-")}`}
                title={`Session Status: ${session.status === "KILLED" ? "Killed" : session.status === "FAILED" ? "Failed" : session.paused ? "Paused" : formatStatusLabel(sessionStatus)}`}
              >
                {session.status === "KILLED" ? (
                  <Ban size={13} className="text-zinc-400" />
                ) : session.status === "FAILED" ? (
                  <AlertTriangle size={13} className="text-rose-400" />
                ) : session.paused ? (
                  <Pause size={13} className="text-blue-400" />
                ) : (
                  renderSessionStatusIcon(sessionStatus)
                )}
              </span>


              {!readOnly && onTogglePin && (
                <button
                  type="button"
                  className={`icon-action-btn session-pin-btn${session.pinned ? " pinned" : ""}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    void onTogglePin(agent.id, session.id, !session.pinned);
                  }}
                  title={session.pinned ? "Unpin session" : "Pin session"}
                  aria-label={session.pinned ? "Unpin session" : "Pin session"}
                >
                  <Pin className={session.pinned ? "size-3 bolder" : "size-3"} />
                </button>
              )}

              <div className="node-actions">
                <RowActionGroup
                  actions={
                    <>
                      <button
                        type="button"
                        className="icon-action-btn"
                        data-testid={`session-export-archive-${session.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void downloadSessionArchive(agent.id, session.id, {
                            archived: readOnly,
                          }).then(({ blob, filename }) => {
                            const url = URL.createObjectURL(blob);
                            const link = document.createElement("a");
                            link.href = url;
                            link.download = filename;
                            document.body.appendChild(link);
                            link.click();
                            link.remove();
                            URL.revokeObjectURL(url);
                          }).catch((err) => {
                            console.error("Failed to export session archive", err);
                          });
                        }}
                        title="Export Session Archive"
                        aria-label="Export Session Archive"
                      >
                        <Download className="size-3" />
                      </button>
                      {!readOnly && (
                        <button
                          type="button"
                          className="icon-action-btn"
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenMetadata?.("session", agent.id, session.id);
                          }}
                          title="Session Metadata"
                        >
                          <Tag className="size-3" />
                        </button>
                      )}
                      {!readOnly && !isEditingSession && (
                        <button
                          type="button"
                          className="icon-action-btn"
                          onClick={(e) => {
                            e.stopPropagation();
                            startEditing(
                              `session:${session.id}`,
                              session.name
                            );
                          }}
                          title="Edit Session Name"
                        >
                          <Pencil className="size-3" />
                        </button>
                      )}
                      {!readOnly && (
                        <>
                          <button
                            type="button"
                            className="icon-action-btn"
                            onClick={(e) => {
                              e.stopPropagation();
                              promptArchiveSession(agent.id, session);
                            }}
                            title="Archive Session"
                          >
                            <Archive className="size-3" />
                          </button>
                          {enableDelete && (
                            <button
                              type="button"
                              className="icon-action-btn text-rose-400 hover:text-rose-300"
                              onClick={(e) => {
                                e.stopPropagation();
                                promptDeleteSession(agent.id, session);
                              }}
                              title="Delete Session"
                            >
                              <Trash2 className="size-3" />
                            </button>
                          )}
                          {onMoveSession && agents.length > 1 && mode !== "pinned" && (
                            <button
                              type="button"
                              className="icon-action-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                promptMoveSession(agent.id, session);
                              }}
                              title="Move to agent…"
                            >
                              <MoveRight className="size-3" />
                            </button>
                          )}
                        </>
                      )}
                      <button
                        type="button"
                        className="icon-action-btn"
                        onClick={async (e) => {
                          e.stopPropagation();
                          const cfg =
                            session.config ??
                            (await getSession(agent.id, session.id)).config;
                          if (!cfg) return;
                          onEditConfig(
                            `Session Config (${sessionDisplay})`,
                            cfg,
                            async (updated) => {
                              if (onUpdateSessionConfig) {
                                await onUpdateSessionConfig(
                                  agent.id,
                                  session.id,
                                  updated
                                );
                              }
                            },
                            agent.id
                          );
                        }}
                        title="View / Edit Session Config"
                      >
                        <Settings className="size-3.5" />
                      </button>
                    </>
                  }
                  pinned={
                    !readOnly && isEditingSession ? (
                      <button
                        type="button"
                        className="icon-action-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleSaveSession(agent.id, session.id);
                        }}
                        title="Accept Name"
                      >
                        <Check className="size-3 text-emerald-400" />
                      </button>
                    ) : undefined
                  }
                />
              </div>
            </div>

            {!focusMode && isSessionExpanded && (
              <div className="tree-threads-container">
                {threads.length === 0 ? (
                  <div className="tree-sub-empty">No threads.</div>
                ) : (
                  threads.map((thread) => {
                    const isThreadSelected =
                      thread.id === selectedThreadId;
                    const isEditingThread =
                      editingKey === `thread:${thread.id}`;
                    // If name is set and not empty, use it; otherwise display the full UUID
                    const threadDisplay =
                      thread.name && thread.name.trim() !== ""
                        ? thread.name
                        : thread.id;
                    const modeLabel =
                      thread.mode_label ||
                      (thread.phase
                        ? `${thread.mode || "chat"}/${thread.phase}`
                        : thread.mode || "chat");
                    const isAwaitingUser =
                      thread.is_open &&
                      thread.status === "AWAITING_USER";

                    return (
                      <div
                        key={thread.id}
                        className={`tree-node tree-thread-node ${
                          isThreadSelected
                            ? "selected-thread"
                            : ""
                        }`}
                        onClick={() => {
                          if (!isEditingThread) {
                            onSelectThread(
                              agent.id,
                              session.id,
                              thread.id
                            );
                          }
                        }}
                      >
                        <button
                          type="button"
                          className="thread-left-btn"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!isEditingThread) {
                              onSelectThread(
                                agent.id,
                                session.id,
                                thread.id
                              );
                            }
                          }}
                          title={`Thread: ${threadDisplay} (${
                            thread.is_open ? "Open" : "Closed"
                          })`}
                        >
                          <span
                            className={`thread-dot ${
                              thread.is_open
                                ? "dot-open"
                                : "dot-closed"
                            }`}
                          />
                          <Sparkles className="size-3 text-sky-400 shrink-0" />
                          <span
                            className={`badge-mode badge-mode-${thread.mode || "chat"}`}
                            title={`Thread Mode: ${modeLabel}`}
                          >
                            {modeLabel}
                          </span>
                          {isEditingThread ? (
                            <input
                              type="text"
                              className="inline-edit-input"
                              value={editingValue}
                              onChange={(e) =>
                                setEditingValue(e.target.value)
                              }
                              onKeyDown={(e) =>
                                handleKeyDown(e, () =>
                                  handleSaveThread(
                                    agent.id,
                                    session.id,
                                    thread.id
                                  )
                                )
                              }
                              onClick={(e) => e.stopPropagation()}
                              autoFocus
                              placeholder={thread.id}
                            />
                          ) : (
                            <>
                              <span className="thread-name">{threadDisplay}</span>
                              {renderMetaStack(
                                showTreeCosts && thread.cost_usd != null ? (
                                  <span
                                    className="tree-thread-cost"
                                    title="Thread cost"
                                  >
                                    {formatCost(thread.cost_usd)}
                                  </span>
                                ) : null,
                                thread.metadata
                              )}
                            </>
                          )}
                        </button>

                        <div className="thread-right-actions">
                          {(thread.attempt_count ?? 1) > 1 && (
                            <span
                              className="thread-attempts-badge"
                              title={`${thread.attempt_count} attempts`}
                            >
                              {thread.attempt_count} attempts
                            </span>
                          )}
                          <span
                            className={`badge-status ${
                              thread.is_open
                                ? `badge-open${
                                    isAwaitingUser
                                      ? " badge-open-awaiting"
                                      : ""
                                  }`
                                : "badge-closed"
                            }`}
                          >
                            {thread.is_open ? "Open" : "Closed"}
                          </span>
                          {!readOnly && (
                            <RowActionGroup
                              compact
                              actions={
                                <>
                                  <button
                                    type="button"
                                    className="icon-action-btn"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onOpenMetadata?.(
                                        "thread",
                                        agent.id,
                                        session.id,
                                        thread.id
                                      );
                                    }}
                                    title="Thread Metadata"
                                  >
                                    <Tag className="size-2.5" />
                                  </button>
                                  {!isEditingThread ? (
                                    <button
                                      type="button"
                                      className="icon-action-btn"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        startEditing(
                                          `thread:${thread.id}`,
                                          thread.name
                                        );
                                      }}
                                      title="Edit Thread Name"
                                    >
                                      <Pencil className="size-2.5" />
                                    </button>
                                  ) : undefined}
                                </>
                              }
                              pinned={
                                isEditingThread ? (
                                  <button
                                    type="button"
                                    className="icon-action-btn"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      handleSaveThread(
                                        agent.id,
                                        session.id,
                                        thread.id
                                      );
                                    }}
                                    title="Accept Name"
                                  >
                                    <Check className="size-2.5 text-emerald-400" />
                                  </button>
                                ) : undefined
                              }
                            />
                          )}
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            )}
          </div>
        );
  };

  const promptArchiveAgent = (agent: FullAgentNode) => {
    const agentDisplay = agent.name && agent.name.trim() !== "" ? agent.name : agent.id;
    const hasRunningSession = Object.values(agent.sessionsMap || {}).some((s) =>
      s.threads?.some((t) => t.is_open && t.status !== "AWAITING_USER")
    );
    setConfirmDialog({
      title: "Archive Agent",
      message: `Archive agent "${agentDisplay}"? Its Gitea organization will be renamed to "archived-agent-..." and hidden from the navigation tree.`,
      warning: hasRunningSession
        ? "One or more sessions are currently running and will be terminated before archiving."
        : undefined,
      confirmLabel: "Archive",
      onConfirm: async () => {
        if (onArchiveAgent) await onArchiveAgent(agent.id);
      },
    });
  };

  const promptDeleteAgent = (agent: FullAgentNode) => {
    const agentDisplay = agent.name && agent.name.trim() !== "" ? agent.name : agent.id;
    const hasRunningSession = Object.values(agent.sessionsMap || {}).some((s) =>
      s.threads?.some((t) => t.is_open && t.status !== "AWAITING_USER")
    );
    setConfirmDialog({
      title: "Delete Agent",
      message: `Permanently delete agent "${agentDisplay}"? All repositories in its Gitea organization and local files will be permanently deleted. This cannot be undone.`,
      warning: hasRunningSession
        ? "One or more sessions are currently running and will be terminated."
        : undefined,
      confirmLabel: "Delete Permanently",
      isDestructive: true,
      onConfirm: async () => {
        if (onDeleteAgent) await onDeleteAgent(agent.id);
      },
    });
  };

  const promptArchiveSession = (agentId: string, session: any) => {
    const sessionDisplay =
      session.name && session.name.trim() !== "" ? session.name : session.id;
    const openThread = session.threads?.find((t: any) => t.is_open);
    const isRunning = openThread && openThread.status !== "AWAITING_USER";
    setConfirmDialog({
      title: "Archive Session",
      message: `Archive session "${sessionDisplay}"? Its repository and external mount forks will be archived in Gitea and hidden from the navigation tree.`,
      warning: isRunning
        ? "This session is currently running. Proceeding will terminate the active execution before archiving."
        : undefined,
      confirmLabel: "Archive",
      onConfirm: async () => {
        if (onArchiveSession) await onArchiveSession(agentId, session.id);
      },
    });
  };

  const promptDeleteSession = (agentId: string, session: any) => {
    const sessionDisplay =
      session.name && session.name.trim() !== "" ? session.name : session.id;
    const openThread = session.threads?.find((t: any) => t.is_open);
    const isRunning = openThread && openThread.status !== "AWAITING_USER";
    setConfirmDialog({
      title: "Delete Session",
      message: `Permanently delete session "${sessionDisplay}"? Its repository and external mount forks will be permanently deleted. This cannot be undone.`,
      warning: isRunning
        ? "This session is currently running. Proceeding will terminate the active execution."
        : undefined,
      confirmLabel: "Delete Permanently",
      isDestructive: true,
      onConfirm: async () => {
        if (onDeleteSession) await onDeleteSession(agentId, session.id);
      },
    });
  };

  const promptMoveSession = (agentId: string, session: any) => {
    const sessionDisplay =
      session.name && session.name.trim() !== "" ? session.name : session.id;
    setMoveDialog({ agentId, sessionId: session.id, sessionLabel: sessionDisplay });
  };

  // Close the status-filter menu on outside pointer press or Escape.
  useEffect(() => {
    if (!statusFilterOpen) return;
    const handlePointerDown = (e: MouseEvent) => {
      const root = document.querySelector(".sidebar-status-filter");
      if (root && !root.contains(e.target as Node)) setStatusFilterOpen(false);
    };
    const handleKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") setStatusFilterOpen(false);
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [statusFilterOpen]);

  useEffect(() => {
    writeExpansionMap(expandedAgentsKey, expandedAgents);
  }, [expandedAgents, expandedAgentsKey]);
  useEffect(() => {
    if (!focusMode) writeExpansionMap(expandedSessionsKey, expandedSessions);
  }, [expandedSessions, expandedSessionsKey, focusMode]);

  useEffect(() => {
    writeExpansionMap(expandedStatusGroupsKey, expandedStatusGroups);
  }, [expandedStatusGroups, expandedStatusGroupsKey]);

  const toggleAgent = (agentId: string) => {
    setExpandedAgents((prev) => toggleExpansion(prev, agentId));
  };

  const toggleSession = (sessionId: string) => {
    setExpandedSessions((prev) => toggleExpansion(prev, sessionId));
  };

  const toggleStatusGroup = (agentId: string, group: string) => {
    setExpandedStatusGroups((prev) =>
      toggleExpansion(prev, statusGroupExpansionId(agentId, group))
    );
  };

  const handleCreateAgent = async () => {
    await onCreateAgent(null);
  };

  const handleCreateSession = async (agentId: string) => {
    await onCreateSession(agentId, null);
  };

  const startEditing = (key: string, currentName: string | null) => {
    setEditingKey(key);
    setEditingValue(currentName || "");
  };

  const handleSaveAgent = async (agentId: string) => {
    const trimmed = editingValue.trim();
    await onUpdateAgentName(agentId, trimmed || null);
    setEditingKey(null);
  };

  const handleSaveSession = async (agentId: string, sessionId: string) => {
    const trimmed = editingValue.trim();
    await onUpdateSessionName(agentId, sessionId, trimmed || null);
    setEditingKey(null);
  };

  const handleSaveThread = async (
    agentId: string,
    sessionId: string,
    threadId: string
  ) => {
    const trimmed = editingValue.trim();
    await onUpdateThreadName(agentId, sessionId, threadId, trimmed || null);
    setEditingKey(null);
  };

  const handleKeyDown = (
    e: KeyboardEvent<HTMLInputElement>,
    onSave: () => void
  ) => {
    if (e.key === "Enter") {
      e.stopPropagation();
      e.preventDefault();
      onSave();
    } else if (e.key === "Escape") {
      e.stopPropagation();
      e.preventDefault();
      setEditingKey(null);
    }
  };

  const renderMetaStack = (costNode: ReactNode, metadata?: EntityMetadata | null) => {
    const hasNotes = Boolean(metadata?.notes?.trim());
    const hasProperties = Object.keys(metadata?.properties ?? {}).length > 0;
    const labels = metadata?.labels ?? [];
    const hasMeta = hasNotes || hasProperties || labels.length > 0;
    if (!costNode && !hasMeta) return null;
    return (
      <span className="tree-node-meta-stack">
        {costNode && <span className="tree-node-meta-cost">{costNode}</span>}
        {hasMeta && (
          <span className="tree-node-metadata-row">
            {(hasNotes || hasProperties) && (
              <span className="node-metadata-icons">
                {hasNotes && (
                  <span className="node-metadata-icon" title="Has notes">
                    <StickyNote size={11} className="text-amber-300" />
                  </span>
                )}
                {hasProperties && (
                  <span className="node-metadata-icon" title="Has properties">
                    <Braces size={11} className="text-emerald-300" />
                  </span>
                )}
              </span>
            )}
            {labels.length > 0 && (
              <span className="metadata-tree-labels" title={labels.join(", ")}>
                {labels.map((label) => (
                  <span key={label} className="metadata-label-pill">
                    {label}
                  </span>
                ))}
              </span>
            )}
          </span>
        )}
      </span>
    );
  };


  const renderSessionStatusIcon = (st: AgentStatus) => {
    switch (st) {
      case "AWAITING_USER":
        return <CheckCircle2 size={13} className="status-icon-ready" />;
      case "AWAITING_LLM":
        return <Loader2 size={13} className="status-icon-thinking animate-spin" />;
      case "EXECUTING_TOOL":
        return <Wrench size={13} className="status-icon-tool animate-pulse" />;
      case "ERROR":
        return <AlertCircle size={13} className="status-icon-error" />;
      default:
        return null;
    }
  };

  const formatStatusLabel = (st: AgentStatus) => {
    switch (st) {
      case "AWAITING_USER":
        return "Ready";
      case "AWAITING_LLM":
        return "Thinking...";
      case "EXECUTING_TOOL":
        return "Executing Tool...";
      case "ERROR":
        return "Error";
      default:
        return st;
    }
  };

  const sessionStatusGroup = (session: any): StatusGroup => {
    if (session.status === "KILLED" || session.status === "FAILED") return "FINISHED";
    const openThread =
      session.threads?.find((thread: any) => thread.is_open) || session.threads?.[0];
    const status: AgentStatus =
      session.id === selectedSessionId && activeStatus
        ? activeStatus
        : openThread?.status || "AWAITING_USER";
    if (status === "AWAITING_USER") return "IDLE";
    if (status === "AWAITING_LLM" || status === "EXECUTING_TOOL") return "WORKING";
    return "ERROR";
  };

  // Active agent and session Gitea branch resolution
  const activeAgentId =
    selectedAgentId ||
    (selectedSessionId
      ? agents.find((a) =>
          Boolean(a.sessionsMap && a.sessionsMap[selectedSessionId])
        )?.id
      : null);

  const activeAgentHex = activeAgentId ? activeAgentId.replace(/-/g, "") : "";
  // A session's repos live under its owning agent's org, so archived sessions of a live
  // agent keep the live prefix.
  const activeAgentArchived =
    agents.find((a) => a.id === activeAgentId)?.archived ?? mode === "archived";
  const agentOrgPrefix = activeAgentArchived ? "archived-agent" : "agent";

  const agentBranchUrl =
    systemInfo?.gitea?.enabled && systemInfo.gitea.url && activeAgentId
      ? `${systemInfo.gitea.url}/${agentOrgPrefix}-${activeAgentHex}/agent/src/branch/main`
      : null;

  const sessionBranchUrl =
    systemInfo?.gitea?.enabled &&
    systemInfo.gitea.url &&
    activeAgentId &&
    selectedSessionId
      ? `${systemInfo.gitea.url}/${agentOrgPrefix}-${activeAgentHex}/session-${selectedSessionId}/src/branch/main`
      : null;

  // Pinned mode is a flat cross-agent roster: agent order, then session order,
  // keeping only pinned sessions that pass the status filter.
  const pinnedRowEntries =
    mode === "pinned"
      ? agents.flatMap((agent) =>
          [...Object.values(agent.sessionsMap || {})]
            .sort(
              (a, b) =>
                (a.position ?? 0) - (b.position ?? 0) ||
                new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
            )
            .filter(
              (session) =>
                session.pinned && !hiddenStatusGroups.has(sessionStatusGroup(session))
            )
            .map((session) => ({ agent, session }))
        )
      : [];

  return (
    <aside className="sidebar-container" style={style}>
      <div className="sidebar-header">
        <div className="sidebar-title">
          <span>Agent Tree</span>
          <span className="badge-count">
            {mode === "pinned" ? pinnedRowEntries.length : agents.length}
          </span>
        </div>
        {onChangeMode && (
          <div className="sidebar-mode-toggle" role="tablist" aria-label="Agent tree mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === "pinned"}
              className={mode === "pinned" ? "active" : ""}
              onClick={() => onChangeMode("pinned")}
            >
              Pinned
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === "active"}
              className={mode === "active" ? "active" : ""}
              onClick={() => onChangeMode("active")}
            >
              Active
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === "archived"}
              className={mode === "archived" ? "active" : ""}
              onClick={() => onChangeMode("archived")}
            >
              Archived
            </button>
          </div>
        )}
        <button
          type="button"
          className={`sidebar-group-toggle ${groupSessionsByStatus ? "active" : ""}`}
          aria-pressed={groupSessionsByStatus}
          onClick={() => setGroupSessionsByStatus((grouped) => !grouped)}
          title="Group sessions by status"
        >
          Group by status
        </button>
        <div className="sidebar-status-filter">
          <button
            type="button"
            className={`sidebar-group-toggle ${hiddenStatusGroups.size > 0 ? "active" : ""}`}
            aria-haspopup="menu"
            aria-expanded={statusFilterOpen}
            onClick={() => setStatusFilterOpen((open) => !open)}
            title="Filter sessions by status group"
          >
            Status
          </button>
          {statusFilterOpen && (
            <div className="sidebar-status-filter-menu" role="menu">
              {STATUS_GROUP_ORDER.map((group) => {
                const checked = !hiddenStatusGroups.has(group);
                return (
                  <button
                    key={group}
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={checked}
                    className="sidebar-status-filter-item"
                    onClick={() => {
                      setHiddenStatusGroups((prev) => {
                        const next = new Set(prev);
                        if (checked) {
                          next.add(group);
                        } else {
                          next.delete(group);
                        }
                        return next;
                      });
                    }}
                  >
                    <span className="sidebar-status-filter-box" aria-hidden="true">
                      {checked && <Check size={11} />}
                    </span>
                    {group}
                  </button>
                );
              })}
            </div>
          )}
        </div>
        {!readOnly && (
          <button
            type="button"
            className="btn-create-agent"
            onClick={handleCreateAgent}
            title="Create a new agent"
          >
            <Plus className="size-4" />
            <span>New Agent</span>
          </button>
        )}
      </div>

      {readOnly && (
        <div className="sidebar-readonly-hint" role="note">
          Archived view — read-only. Branching, retrying and messaging are unavailable.
        </div>
      )}

      <div className="sidebar-tree">
        {mode === "pinned" ? (
          pinnedRowEntries.length === 0 ? (
            <div className="tree-empty">
              <p>No pinned sessions yet.</p>
            </div>
          ) : (
            <div className="tree-pinned-list">
              {groupSessionsByStatus
                ? STATUS_GROUP_ORDER.flatMap((group) => {
                    const rows = pinnedRowEntries.filter(
                      (entry) => sessionStatusGroup(entry.session) === group
                    );
                    if (rows.length === 0) return [];
                    const statusGroupId = statusGroupExpansionId("__pinned__", group);
                    const collapsed = expandedStatusGroups[statusGroupId] === false;
                    const heading = (
                      <div
                        className="tree-session-group-heading"
                        role="heading"
                        aria-level={3}
                      >
                        <button
                          type="button"
                          className="tree-group-expand-btn"
                          aria-expanded={!collapsed}
                          title={
                            collapsed
                              ? `Expand ${group} group`
                              : `Collapse ${group} group`
                          }
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleStatusGroup("__pinned__", group);
                          }}
                        >
                          {collapsed ? (
                            <ChevronRight className="size-3" />
                          ) : (
                            <ChevronDown className="size-3" />
                          )}
                          <span>{group}</span>
                        </button>
                      </div>
                    );
                    if (collapsed) {
                      return [
                        <div key={`group:${statusGroupId}`} className="tree-session-group">
                          {heading}
                        </div>,
                      ];
                    }
                    return rows.map(({ agent, session }, rowIndex) =>
                      renderSessionRow(agent, session, {
                        heading: rowIndex === 0 ? heading : null,
                        showAgentChip: true,
                      })
                    );
                  })
                : pinnedRowEntries.map(({ agent, session }) =>
                    renderSessionRow(agent, session, {
                      heading: null,
                      showAgentChip: true,
                    })
                  )}
            </div>
          )
        ) : agents.length === 0 ? (
          <div className="tree-empty">
            {readOnly ? (
              <p>No archived agents or sessions.</p>
            ) : (
              <>
                <p>No agents created yet.</p>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  onClick={handleCreateAgent}
                >
                  <Plus className="size-3.5" />
                  <span>Create First Agent</span>
                </button>
              </>
            )}
          </div>
        ) : (
          agents.map((agent) => {
            const isAgentExpanded = expandedAgents[agent.id] ?? true;
            const sessions = [...Object.values(agent.sessionsMap || {})].sort(
              (a, b) =>
                (a.position ?? 0) - (b.position ?? 0) ||
                new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
            );
            const visibleSessions =
              hiddenStatusGroups.size > 0
                ? sessions.filter((session) => !hiddenStatusGroups.has(sessionStatusGroup(session)))
                : sessions;
            const sessionsToRender = groupSessionsByStatus
              ? STATUS_GROUP_ORDER.flatMap((group) =>
                  visibleSessions.filter((session) => sessionStatusGroup(session) === group)
                )
              : visibleSessions;
            const isAgentSelected = agent.id === selectedAgentId;
            const isEditingAgent = editingKey === `agent:${agent.id}`;
            // If name is set and not empty, use it; otherwise display the full UUID
            const agentDisplay =
              agent.name && agent.name.trim() !== "" ? agent.name : agent.id;

            return (
              <div key={agent.id} className="tree-agent-group">
                <div
                  className={`tree-node tree-agent-node ${isAgentSelected ? "selected-agent" : ""} ${
                    dropTarget?.agentId === agent.id && dropTarget.sessionId === undefined
                      ? "drop-on-agent"
                      : ""
                  } ${agentDropTarget?.agentId === agent.id ? `drop-${agentDropTarget.edge}` : ""}`}
                  aria-label={`Move session to agent ${agentDisplay}`}
                  draggable={!readOnly && Boolean(onReorderAgents)}
                  onDragStart={(e) => {
                    if (e.target !== e.currentTarget || readOnly || !onReorderAgents) return;
                    setDraggedAgentId(agent.id);
                    setDraggedSession(null);
                    e.dataTransfer?.setData("text/plain", `agent:${agent.id}`);
                  }}
                  onDragEnd={() => {
                    setDraggedAgentId(null);
                    setAgentDropTarget(null);
                  }}
                  onDragOver={(e) => {
                    if (readOnly) return;
                    if (draggedAgentId && draggedAgentId !== agent.id) {
                      e.preventDefault();
                      setAgentDropTarget({ agentId: agent.id, edge: dropEdge(e) });
                      return;
                    }
                    if (!draggedSession || draggedSession.agentId === agent.id) return;
                    e.preventDefault();
                    setDropTarget({ agentId: agent.id });
                  }}
                  onDragLeave={() => {
                    setDropTarget(null);
                    setAgentDropTarget(null);
                  }}
                  onDrop={(e) => {
                    if (readOnly) return;
                    e.preventDefault();
                    if (draggedAgentId) {
                      const edge = agentDropTarget?.agentId === agent.id
                        ? agentDropTarget.edge
                        : dropEdge(e);
                      void handleAgentReorderDrop(agent.id, edge);
                    } else void handleAgentDrop(agent.id);
                  }}
                  onClick={() => {
                    if (!isEditingAgent && onSelectAgent) {
                      onSelectAgent(agent.id);
                    }
                  }}
                >
                  <button
                    type="button"
                    className="tree-expand-btn"
                    onClick={(e) => {
                      e.stopPropagation();
                      toggleAgent(agent.id);
                    }}
                    title={isAgentExpanded ? "Collapse" : "Expand"}
                  >
                    {isAgentExpanded ? (
                      <ChevronDown className="size-3.5" />
                    ) : (
                      <ChevronRight className="size-3.5" />
                    )}
                  </button>

                  <img
                    src={agent.avatarUrl || `/api/v-alpha/agent/${agent.id}/avatar.svg`}
                    alt=""
                    className="agent-node-avatar node-icon"
                    onError={(event) => {
                      event.currentTarget.hidden = true;
                    }}
                  />

                  {isEditingAgent ? (
                    <input
                      type="text"
                      className="inline-edit-input"
                      value={editingValue}
                      onChange={(e) => setEditingValue(e.target.value)}
                      onKeyDown={(e) => handleKeyDown(e, () => handleSaveAgent(agent.id))}
                      onClick={(e) => e.stopPropagation()}
                      autoFocus
                      placeholder={agent.id}
                    />
                  ) : (
                    <span className="tree-node-label-group">
                      <span className="node-label" title={`Agent: ${agentDisplay}`}>
                        {agentDisplay}
                      </span>
                      {renderMetaStack(
                        showTreeCosts &&
                          (agent.cost_usd != null || agent.total_cost_usd != null) ? (
                          <span
                            className="tree-agent-cost"
                            title="Active sessions cost (All sessions incl. archived)"
                          >
                            {formatCost(agent.cost_usd ?? 0)} (
                            {formatCost(agent.total_cost_usd ?? agent.cost_usd ?? 0)})
                          </span>
                        ) : null,
                        agent.metadata
                      )}
                    </span>
                  )}

                  <div className="node-actions">
                    {!readOnly && (
                      <button
                        type="button"
                        className="icon-action-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleCreateSession(agent.id);
                        }}
                        title="New Session"
                      >
                        <Plus className="size-3.5" />
                      </button>
                    )}
                    <RowActionGroup
                      actions={
                        <>
                          {!readOnly && onOpenImportSession && (
                            <button
                              type="button"
                              className="icon-action-btn"
                              data-testid={`agent-import-session-${agent.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenImportSession(agent.id);
                              }}
                              title="Import Session Archive"
                              aria-label="Import Session Archive"
                            >
                              <Upload className="size-3" />
                            </button>
                          )}
                          {!readOnly && (
                            <button
                              type="button"
                              className="icon-action-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenMetadata?.("agent", agent.id);
                              }}
                              title="Agent Metadata"
                            >
                              <Tag className="size-3" />
                            </button>
                          )}
                          {!readOnly && !isEditingAgent && (
                            <button
                              type="button"
                              className="icon-action-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                startEditing(`agent:${agent.id}`, agent.name);
                              }}
                              title="Edit Agent Name"
                            >
                              <Pencil className="size-3" />
                            </button>
                          )}
                          {!readOnly && (
                            <>
                              <button
                                type="button"
                                className="icon-action-btn"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  promptArchiveAgent(agent);
                                }}
                                title="Archive Agent"
                              >
                                <Archive className="size-3" />
                              </button>
                              {enableDelete && (
                                <button
                                  type="button"
                                  className="icon-action-btn text-rose-400 hover:text-rose-300"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    promptDeleteAgent(agent);
                                  }}
                                  title="Delete Agent"
                                >
                                  <Trash2 className="size-3" />
                                </button>
                              )}
                            </>
                          )}
                          <button
                            type="button"
                            className="icon-action-btn"
                            onClick={async (e) => {
                              e.stopPropagation();
                              const cfg = agent.config ?? (await getAgent(agent.id)).config;
                              onEditConfig(
                                `Agent Config (${agentDisplay})`,
                                cfg,
                                async (updated) => {
                                  if (onUpdateAgentConfig) {
                                    await onUpdateAgentConfig(agent.id, updated);
                                  }
                                },
                                agent.id
                              );
                            }}
                            title="View / Edit Agent Config"
                          >
                            <Settings className="size-3.5" />
                          </button>
                        </>
                      }
                      pinned={
                        !readOnly && isEditingAgent ? (
                          <button
                            type="button"
                            className="icon-action-btn"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleSaveAgent(agent.id);
                            }}
                            title="Accept Name"
                          >
                            <Check className="size-3 text-emerald-400" />
                          </button>
                        ) : undefined
                      }
                    />
                  </div>
                </div>

                {isAgentExpanded && (
                  <div className="tree-sessions-container">
                    {sessions.length === 0 ? (
                      <div className="tree-sub-empty">
                        <span>No sessions yet.</span>
                        {!readOnly && (
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => handleCreateSession(agent.id)}
                          >
                            + Add session
                          </button>
                        )}
                      </div>
                    ) : (
                      sessionsToRender.map((session, sessionIndex) => {
                        const sessionGroup = sessionStatusGroup(session);
                        const previousGroup = sessionIndex > 0
                          ? sessionStatusGroup(sessionsToRender[sessionIndex - 1])
                          : null;
                        const statusGroupId = statusGroupExpansionId(agent.id, sessionGroup);
                        const isStatusGroupHeading =
                          groupSessionsByStatus && sessionGroup !== previousGroup;
                        const isStatusGroupCollapsed =
                          groupSessionsByStatus && expandedStatusGroups[statusGroupId] === false;
                        const statusGroupHeading = isStatusGroupHeading ? (
                          <div className="tree-session-group-heading" role="heading" aria-level={3}>
                            <button
                              type="button"
                              className="tree-group-expand-btn"
                              aria-expanded={!isStatusGroupCollapsed}
                              title={
                                isStatusGroupCollapsed
                                  ? `Expand ${sessionGroup} group`
                                  : `Collapse ${sessionGroup} group`
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleStatusGroup(agent.id, sessionGroup);
                              }}
                            >
                              {isStatusGroupCollapsed ? (
                                <ChevronRight className="size-3" />
                              ) : (
                                <ChevronDown className="size-3" />
                              )}
                              <span>{sessionGroup}</span>
                            </button>
                          </div>
                        ) : null;
                        // A collapsed group renders as a heading-only wrapper and its later
                        // sessions disappear, so the flat partition order stays untouched.
                        if (isStatusGroupCollapsed) {
                          return isStatusGroupHeading ? (
                            <div key={`group:${statusGroupId}`} className="tree-session-group">
                              {statusGroupHeading}
                            </div>
                          ) : null;
                        }

                        return renderSessionRow(agent, session, {
                          heading: statusGroupHeading,
                        });
                      })
                    )}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {(systemInfo?.logfire?.enabled ||
        systemInfo?.gitea?.enabled ||
        systemInfo?.vault?.enabled) && (
        <div className="sidebar-footer">
          <div className="system-links-row">
            {systemInfo?.logfire?.enabled && (
              <a
                href={
                  systemInfo.logfire.url ||
                  (systemInfo.logfire.service_name
                    ? `https://logfire.pydantic.dev`
                    : "#")
                }
                target="_blank"
                rel="noopener noreferrer"
                className="system-link-icon system-link-logfire"
                title={`Open Logfire Dashboard (${systemInfo.logfire.service_name || "seamus"})`}
                aria-label="Open Logfire Dashboard"
              >
                <Flame size={18} />
              </a>
            )}
            {systemInfo?.vault?.enabled &&
              (systemInfo.vault.login_url || systemInfo.vault.url) && (
                <a
                  href={
                    systemInfo.vault.login_url ||
                    `${systemInfo.vault.url?.replace(/\/$/, "")}/ui/vault/auth?with=token`
                  }
                  target="_blank"
                  rel="noopener noreferrer"
                  className="system-link-icon system-link-vault"
                  title={`Open OpenBao Login via Token (${
                    systemInfo.vault.login_url || systemInfo.vault.url
                  })`}
                  aria-label="Open OpenBao Login via Token"
                >
                  <KeyRound size={18} />
                </a>
              )}
            {systemInfo?.gitea?.enabled && systemInfo.gitea.url && (
              <>
                <a
                  href={systemInfo.gitea.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="system-link-icon system-link-gitea"
                  title={`Open Gitea (${systemInfo.gitea.url})`}
                  aria-label="Open Gitea"
                >
                  <GitBranch size={18} />
                </a>

                {agentBranchUrl ? (
                  <a
                    href={agentBranchUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="system-link-icon system-link-gitea-agent"
                    title={`Open Agent Git Branch (main) on Gitea (${activeAgentId})`}
                    aria-label="Open Agent Git Branch on Gitea"
                  >
                    <span className="composite-icon-wrapper">
                      <Bot size={15} className="composite-base-icon text-sky-400" />
                      <span className="composite-badge">
                        <GitBranch size={8} />
                      </span>
                    </span>
                  </a>
                ) : (
                  <span
                    className="system-link-icon system-link-disabled"
                    title="Select an agent to open its Git branch"
                    aria-label="Agent Git Branch disabled (none selected)"
                  >
                    <span className="composite-icon-wrapper">
                      <Bot size={15} className="composite-base-icon text-sky-400" />
                      <span className="composite-badge">
                        <GitBranch size={8} />
                      </span>
                    </span>
                  </span>
                )}

                {sessionBranchUrl ? (
                  <a
                    href={sessionBranchUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="system-link-icon system-link-gitea-session"
                    title={`Open Session Git Branch on Gitea (${selectedSessionId})`}
                    aria-label="Open Session Git Branch on Gitea"
                  >
                    <span className="composite-icon-wrapper">
                      <MessageSquare size={14} className="composite-base-icon text-indigo-400" />
                      <span className="composite-badge">
                        <GitBranch size={8} />
                      </span>
                    </span>
                  </a>
                ) : (
                  <span
                    className="system-link-icon system-link-disabled"
                    title="Select a session to open its Git branch"
                    aria-label="Session Git Branch disabled (none selected)"
                  >
                    <span className="composite-icon-wrapper">
                      <MessageSquare size={14} className="composite-base-icon text-indigo-400" />
                      <span className="composite-badge">
                        <GitBranch size={8} />
                      </span>
                    </span>
                  </span>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {moveDialog && (
        <div
          className="modal-backdrop"
          style={{ zIndex: 9999 }}
          onClick={() => !isMovePending && setMoveDialog(null)}
        >
          <div
            className="modal-panel"
            style={{ maxWidth: "440px", padding: "16px 20px" }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-header" style={{ marginBottom: "12px", borderBottom: "none" }}>
              <div className="modal-title flex items-center gap-2">
                <MoveRight className="size-5 text-sky-400" />
                <h3 style={{ margin: 0, fontSize: "16px", fontWeight: 600 }}>Move Session</h3>
              </div>
            </div>
            <div className="modal-body" style={{ padding: 0, marginBottom: "16px" }}>
              <p
                style={{
                  margin: 0,
                  fontSize: "13px",
                  color: "var(--text-secondary, #aaa)",
                  lineHeight: 1.5,
                }}
              >
                Move "{moveDialog.sessionLabel}" to another agent. Its workspace, Git history
                and repositories move with it; the session keeps its own history.
              </p>
              <div className="move-agent-list">
                {agents
                  .filter((candidate) => candidate.id !== moveDialog.agentId)
                  .map((candidate) => {
                    const candidateDisplay =
                      candidate.name && candidate.name.trim() !== ""
                        ? candidate.name
                        : candidate.id;
                    return (
                      <button
                        key={candidate.id}
                        type="button"
                        className="btn-secondary btn-sm move-agent-option"
                        disabled={isMovePending}
                        onClick={() => void confirmMove(candidate.id)}
                      >
                        {isMovePending ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <Bot className="size-3.5" />
                        )}
                        <span>Move to {candidateDisplay}</span>
                      </button>
                    );
                  })}
              </div>
            </div>
            <div
              className="modal-footer"
              style={{
                borderTop: "none",
                padding: 0,
                display: "flex",
                justifyContent: "flex-end",
                gap: "8px",
              }}
            >
              <button
                type="button"
                className="btn-secondary btn-sm"
                disabled={isMovePending}
                onClick={() => setMoveDialog(null)}
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {moveError && (
        <div
          className="modal-backdrop"
          style={{ zIndex: 9999 }}
          onClick={() => setMoveError(null)}
        >
          <div
            className="modal-panel"
            style={{ maxWidth: "440px", padding: "16px 20px" }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-header" style={{ marginBottom: "12px", borderBottom: "none" }}>
              <div className="modal-title flex items-center gap-2">
                <AlertCircle className="size-5 text-rose-400" />
                <h3 style={{ margin: 0, fontSize: "16px", fontWeight: 600 }}>
                  Cannot Move Session
                </h3>
              </div>
            </div>
            <div className="modal-body" style={{ padding: 0, marginBottom: "16px" }}>
              <p
                style={{
                  margin: 0,
                  fontSize: "13px",
                  color: "var(--text-secondary, #aaa)",
                  lineHeight: 1.5,
                }}
              >
                {moveError}
              </p>
            </div>
            <div
              className="modal-footer"
              style={{
                borderTop: "none",
                padding: 0,
                display: "flex",
                justifyContent: "flex-end",
                gap: "8px",
              }}
            >
              <button
                type="button"
                className="btn-primary btn-sm"
                onClick={() => setMoveError(null)}
              >
                OK
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmDialog && (
        <div
          className="modal-backdrop"
          style={{ zIndex: 9999 }}
          onClick={() => !isActionPending && setConfirmDialog(null)}
        >
          <div
            className="modal-panel"
            style={{ maxWidth: "440px", padding: "16px 20px" }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-header" style={{ marginBottom: "12px", borderBottom: "none" }}>
              <div className="modal-title flex items-center gap-2">
                <AlertTriangle
                  className={`size-5 ${confirmDialog.isDestructive ? "text-rose-400" : "text-amber-400"}`}
                />
                <h3 style={{ margin: 0, fontSize: "16px", fontWeight: 600 }}>
                  {confirmDialog.title}
                </h3>
              </div>
            </div>
            <div className="modal-body" style={{ padding: 0, marginBottom: "16px" }}>
              <p style={{ margin: 0, fontSize: "13px", color: "var(--text-secondary, #aaa)", lineHeight: 1.5 }}>
                {confirmDialog.message}
              </p>
              {confirmDialog.warning && (
                <div
                  style={{
                    marginTop: "12px",
                    padding: "8px 12px",
                    borderRadius: "6px",
                    background: "rgba(245, 158, 11, 0.1)",
                    border: "1px solid rgba(245, 158, 11, 0.25)",
                    display: "flex",
                    alignItems: "flex-start",
                    gap: "8px",
                    color: "#fbbf24",
                    fontSize: "12px",
                    lineHeight: 1.4,
                  }}
                >
                  <AlertCircle className="size-4 shrink-0 mt-0.5" />
                  <span>{confirmDialog.warning}</span>
                </div>
              )}
            </div>
            <div className="modal-footer" style={{ borderTop: "none", padding: 0, display: "flex", justifyContent: "flex-end", gap: "8px" }}>
              <button
                type="button"
                className="btn-secondary btn-sm"
                disabled={isActionPending}
                onClick={() => setConfirmDialog(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className={`btn-sm ${confirmDialog.isDestructive ? "btn-danger" : "btn-primary"}`}
                style={
                  confirmDialog.isDestructive
                    ? { background: "#dc2626", color: "#fff", borderColor: "#b91c1c" }
                    : undefined
                }
                disabled={isActionPending}
                onClick={async () => {
                  setIsActionPending(true);
                  try {
                    await confirmDialog.onConfirm();
                    setConfirmDialog(null);
                  } finally {
                    setIsActionPending(false);
                  }
                }}
              >
                {isActionPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  confirmDialog.confirmLabel
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}
