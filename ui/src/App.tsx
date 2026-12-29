import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Eye,
  FileText,
  GitBranch,
  GitPullRequest,
  MessageSquare,
  Terminal as TerminalIcon,
  X,
  SquareChevronRight,
  SquareChevronLeft
} from "lucide-react";
import {
  getConfigTemplate,
  listProviderModels,
  getSystemInfo,
  getSystemSettings,
  refreshArchivedWorkspace,
  reseedSession,
  retrySessionAttempt,
  updateConfigTemplate,
  updateSessionHealth,
  updateSystemSettings,
} from "./api/client";
import type {
  AgentConfig,
  AgentStatus,
  ArtifactInfo,
  EntityMetadataUpdateRequest,
  HealthMode,
  SystemInfoResponse,
  SystemSettings,
  UsageUpdatedEvent,
  ProviderModelInfo,
} from "./api/types";
import { ArtifactRenderer } from "./components/ArtifactRenderer";
import { AgentInspector, type InspectorSubTab } from "./components/AgentInspector";
import { ChangesViewer } from "./components/ChangesViewer";
import { ChatArea } from "./components/ChatArea";
import {
  imageCapabilityModelName,
  supportsImageInput,
} from "./utils/modelCapabilities";
import { ChatStreamToggles } from "./components/ChatStreamToggles";
import { ConfigModal } from "./components/ConfigModal";
import { GitDetailsView } from "./components/GitDetailsView";
import { Header } from "./components/Header";
import { MetadataModal, type MetadataScope } from "./components/MetadataModal";
import { ImportSessionModal } from "./components/ImportSessionModal";
import { SettingsModal } from "./components/SettingsModal";
import { Sidebar, type SidebarMode } from "./components/Sidebar";
import { TerminalView } from "./components/TerminalView";
import { useAgentsTree } from "./hooks/useAgentsTree";
import { useResizablePanel } from "./hooks/useResizablePanel";
import { readBooleanStorage, writeBooleanStorage } from "./utils/booleanStorage";
import "./App.css";

const DEFAULT_SIDEBAR_RATIO = 1 / 3;
const SHOW_REASONING_STORAGE_KEY = "seamus.chat.showReasoning";
const SHOW_TOOL_CALLS_STORAGE_KEY = "seamus.chat.showToolCalls";
const SHOW_HEALTH_STORAGE_KEY = "seamus.chat.showHealth";
const SHOW_SUBAGENTS_STORAGE_KEY = "seamus.chat.showSubagents";
const SHOW_DAEMONS_STORAGE_KEY = "seamus.chat.showDaemons";
const COMPACT_MODE_STORAGE_KEY = "seamus.chat.compactMode";
const FOCUS_MODE_STORAGE_KEY = "seamus.chat.focusMode";
const FOCUS_PANEL_OPEN_STORAGE_KEY = "seamus.chat.focusPanelOpen";
const FOCUS_PANEL_WIDTH_STORAGE_KEY = "seamus.chat.focusPanelWidth";
const DETAILS_LABEL_MIN_WIDTH_PX = 180;

/**
 * Tabs that remain meaningful for archived entities. Terminal and GIT details are live-only
 * surfaces, so archived mode redirects them to Chat.
 */
function isTabAllowedInArchive(tab: string): boolean {
  return tab === "chat" || tab === "inspector" || tab === "changes" || tab.startsWith("artifact:");
}

function parseTabFromSearch(search: string): string {
  const params = new URLSearchParams(search);
  const tab = params.get("tab");
  if (
    tab === "inspector" ||
    tab === "changes" ||
    tab === "git-details" ||
    tab === "terminal" ||
    tab === "chat" ||
    (tab && tab.startsWith("artifact:"))
  ) {
    return tab;
  }
  return "chat";
}

export function App() {
  const [configTemplate, setConfigTemplate] = useState<AgentConfig | null>(null);
  const [activeStatus, setActiveStatus] = useState<AgentStatus>("AWAITING_USER");
  const [systemInfo, setSystemInfo] = useState<SystemInfoResponse | null>(null);
  const [activeMainTab, setActiveMainTab] = useState<string>(() =>
    typeof window !== "undefined" ? parseTabFromSearch(window.location.search) : "chat"
  );
  const [focusMode, setFocusMode] = useState<boolean>(() =>
    readBooleanStorage(FOCUS_MODE_STORAGE_KEY, false)
  );
  const [focusPanelOpen, setFocusPanelOpen] = useState<boolean>(() =>
    readBooleanStorage(FOCUS_PANEL_OPEN_STORAGE_KEY, true)
  );
  const toggleFocusPanel = useCallback(() =>
    setFocusPanelOpen((open) => {
      const next = !open;
      writeBooleanStorage(FOCUS_PANEL_OPEN_STORAGE_KEY, next);
      return next;
    }), []);
  const {
    width: focusPanelWidth,
    isResizing: isFocusPanelResizing,
    startResize: startFocusPanelResize,
    resetWidth: resetFocusPanelWidth,
  } = useResizablePanel({
    storageKey: FOCUS_PANEL_WIDTH_STORAGE_KEY,
    defaultWidth: 300,
    minWidth: 160,
    maxWidth: 720,
    enabled: focusPanelOpen,
  });
  const toggleFocusMode = useCallback(() =>
    setFocusMode((enabled) => {
      const next = !enabled;
      writeBooleanStorage(FOCUS_MODE_STORAGE_KEY, next);
      return next;
    }), []);
  const [sidebarMode, setSidebarMode] = useState<SidebarMode>(() => {
    if (typeof window === "undefined") return "active";
    const params = new URLSearchParams(window.location.search);
    if (params.get("archive") === "1") return "archived";
    if (params.get("pinned") === "1") return "pinned";
    return "active";
  });
  const archiveMode = sidebarMode === "archived";
  const [showReasoning, setShowReasoning] = useState<boolean>(() =>
    readBooleanStorage(SHOW_REASONING_STORAGE_KEY, true)
  );
  const [showToolCalls, setShowToolCalls] = useState<boolean>(() =>
    readBooleanStorage(SHOW_TOOL_CALLS_STORAGE_KEY, true)
  );
  const [showHealth, setShowHealth] = useState<boolean>(() =>
    readBooleanStorage(SHOW_HEALTH_STORAGE_KEY, true)
  );
  const [showSubagents, setShowSubagents] = useState<boolean>(() =>
    readBooleanStorage(SHOW_SUBAGENTS_STORAGE_KEY, true)
  );
  const [showDaemons, setShowDaemons] = useState<boolean>(() =>
    readBooleanStorage(SHOW_DAEMONS_STORAGE_KEY, true)
  );
  const [compactMode, setCompactMode] = useState<boolean>(() =>
    readBooleanStorage(COMPACT_MODE_STORAGE_KEY, false)
  );

  const applyShowReasoning = useCallback((next: boolean) => {
    writeBooleanStorage(SHOW_REASONING_STORAGE_KEY, next);
    setShowReasoning(next);
  }, []);

  const applyShowToolCalls = useCallback((next: boolean) => {
    writeBooleanStorage(SHOW_TOOL_CALLS_STORAGE_KEY, next);
    setShowToolCalls(next);
  }, []);

  const applyShowHealth = useCallback((next: boolean) => {
    writeBooleanStorage(SHOW_HEALTH_STORAGE_KEY, next);
    setShowHealth(next);
  }, []);

  const applyShowSubagents = useCallback((next: boolean) => {
    writeBooleanStorage(SHOW_SUBAGENTS_STORAGE_KEY, next);
    setShowSubagents(next);
  }, []);

  const applyShowDaemons = useCallback((next: boolean) => {
    writeBooleanStorage(SHOW_DAEMONS_STORAGE_KEY, next);
    setShowDaemons(next);
  }, []);

  const applyCompactMode = useCallback((next: boolean) => {
    writeBooleanStorage(COMPACT_MODE_STORAGE_KEY, next);
    setCompactMode(next);
  }, []);
  const [sessionArtifacts, setSessionArtifacts] = useState<ArtifactInfo[]>([]);
  const [submittingArtifactId, setSubmittingArtifactId] = useState<string | null>(null);
  const [dismissedArtifactTabs, setDismissedArtifactTabs] = useState<Set<string>>(() => new Set());
  const [reopenedClosedTabs, setReopenedClosedTabs] = useState<Set<string>>(() => new Set());
  const submitArtifactRef = useRef<
    ((artifact: ArtifactInfo, data: Record<string, unknown>) => Promise<void>) | null
  >(null);

  const handleArtifactsSync = useCallback(
    (
      artifacts: ArtifactInfo[],
      submitFn: (artifact: ArtifactInfo, data: Record<string, unknown>) => Promise<void>,
      submittingId: string | null
    ) => {
      setSessionArtifacts(artifacts);
      submitArtifactRef.current = submitFn;
      setSubmittingArtifactId(submittingId);
    },
    []
  );

  const openTabbedArtifacts = useMemo(
    () =>
      sessionArtifacts.filter((a) => {
        if (a.manifest?.exposition !== "tabbed") return false;
        const tabKey = `artifact:${a.kind}:${a.name}`;
        if (a.is_closed) {
          return reopenedClosedTabs.has(tabKey);
        }
        if (a.manifest?.blocking) return true;
        return !dismissedArtifactTabs.has(tabKey);
      }),
    [sessionArtifacts, dismissedArtifactTabs, reopenedClosedTabs]
  );

  const handleCloseArtifactTab = useCallback(
    (tabKey: string) => {
      setDismissedArtifactTabs((prev) => {
        const next = new Set(prev);
        next.add(tabKey);
        return next;
      });
      setReopenedClosedTabs((prev) => {
        if (!prev.has(tabKey)) return prev;
        const next = new Set(prev);
        next.delete(tabKey);
        return next;
      });
      if (activeMainTab === tabKey) {
        setActiveMainTab("chat");
      }
    },
    [activeMainTab]
  );

  const handleOpenArtifactTab = useCallback((kind: string, name: string) => {
    const tabKey = `artifact:${kind}:${name}`;
    setDismissedArtifactTabs((prev) => {
      if (!prev.has(tabKey)) return prev;
      const next = new Set(prev);
      next.delete(tabKey);
      return next;
    });
    setReopenedClosedTabs((prev) => {
      if (prev.has(tabKey)) return prev;
      const next = new Set(prev);
      next.add(tabKey);
      return next;
    });
    setActiveMainTab(tabKey);
  }, []);

  useEffect(() => {
    if (activeMainTab.startsWith("artifact:")) {
      const stillOpen = openTabbedArtifacts.some(
        (a) => `artifact:${a.kind}:${a.name}` === activeMainTab
      );
      if (!stillOpen) {
        setActiveMainTab("chat");
      }
    }
  }, [activeMainTab, openTabbedArtifacts]);

  // Modal state
  const [isModalOpen, setIsModalOpen] = useState<boolean>(false);
  const [modalUiScopeKey, setModalUiScopeKey] = useState<string>("template");
  const [requestedInspectorSubTab, setRequestedInspectorSubTab] =
    useState<InspectorSubTab | null>(null);
  const [modalTitle, setModalTitle] = useState<string>("Config Template");
  const [modalConfig, setModalConfig] = useState<AgentConfig>({
    inference: {
      provider: "openrouter",
      credential: "openrouter",
    },
    model_name: "openai/gpt-oss-120b",
    daemons: {
      naming: {
        enabled: true,
        model: "openai/gpt-oss-20b",
      },
    },
  });
  const [modalSaveFn, setModalSaveFn] = useState<(cfg: AgentConfig) => Promise<void>>(
    () => async () => {}
  );

  // Settings modal state
  const [systemSettings, setSystemSettings] = useState<SystemSettings>({
    skill_directories: ["~/.seamus/skills", "~/.skills"],
    recursion_limit: 5000,
  });
  const [isSettingsModalOpen, setIsSettingsModalOpen] = useState<boolean>(false);

  // Metadata editor state. The target is resolved at render time from the live tree so a
  // refresh never leaves the modal pointing at a stale copy.
  const [metadataTarget, setMetadataTarget] = useState<{
    scope: MetadataScope;
    agentId: string;
    sessionId?: string | null;
    threadId?: string | null;
    title: string;
  } | null>(null);

  // Split pane state (default 1:2 tree-to-chat split)
  const [sidebarRatio, setSidebarRatio] = useState<number>(() => {
    try {
      const saved = localStorage.getItem("seamus_sidebar_ratio");
      if (saved) {
        const parsed = parseFloat(saved);
        if (!isNaN(parsed) && parsed >= 0.15 && parsed <= 0.85) {
          return parsed;
        }
      }
    } catch {}
    return DEFAULT_SIDEBAR_RATIO;
  });
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const appBodyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    try {
      localStorage.setItem("seamus_sidebar_ratio", sidebarRatio.toString());
    } catch {}
  }, [sidebarRatio]);

  useEffect(() => {
    if (!isDragging) return;

    const handleMouseMove = (e: MouseEvent) => {
      if (!appBodyRef.current) return;
      const rect = appBodyRef.current.getBoundingClientRect();
      const minSidebarPx = 280;
      const minMainPx = 300;

      const rawRatio = (e.clientX - rect.left) / rect.width;
      const minRatio = minSidebarPx / rect.width;
      const maxRatio = (rect.width - minMainPx) / rect.width;

      const clampedRatio = Math.max(minRatio, Math.min(maxRatio, rawRatio));
      setSidebarRatio(clampedRatio);
    };

    const handleMouseUp = () => {
      setIsDragging(false);
    };

    window.addEventListener("mousemove", handleMouseMove);
    window.addEventListener("mouseup", handleMouseUp);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    return () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, [isDragging]);

  const {
    agents,
    selectedAgentId,
    selectedSessionId,
    selectedThreadId,
    activeAgent,
    activeSession,
    activeThread,
    selectAgent,
    selectSession,
    selectThread,
    createAgent,
    createSession,
    killSession,
    togglePauseSession,
    archiveAgent,
    deleteAgent,
    archiveSession,
    deleteSession,
    switchSessionMode,
    branchSession,
    acceptThread,
    updateAgentName,
    updateSessionName,
    updateThreadName,
    updateAgentConfig,
    updateSessionConfig,
    moveSession,
    reorderSessions,
    reorderAgents,
    updateAgentMetadata,
    updateSessionMetadata,
    updateThreadMetadata,
    setSessionPinned,
    refreshTree,
  } = useAgentsTree(sidebarMode);

  const [importSessionAgentId, setImportSessionAgentId] = useState<string | null>(null);
  const [imageCapability, setImageCapability] = useState(false);

  useEffect(() => {
    let current = true;
    setImageCapability(false);
    const provider =
      activeSession?.config?.inference?.provider ?? activeSession?.inference_provider;
    const configuredModelName =
      activeSession?.config?.model_name ?? activeSession?.model_name;
    const modelName = provider
      ? imageCapabilityModelName(provider, configuredModelName)
      : null;
    if (!provider || !modelName || archiveMode) return () => { current = false; };
    void listProviderModels(provider)
      .then((models: ProviderModelInfo[]) => {
        if (current) {
          setImageCapability(supportsImageInput(provider, modelName, models));
        }
      })
      .catch(() => {
        if (current) setImageCapability(false);
      });
    return () => { current = false; };
  }, [
    activeSession?.id,
    activeSession?.config?.inference?.provider,
    activeSession?.config?.model_name,
    activeSession?.inference_provider,
    activeSession?.model_name,
    archiveMode,
  ]);

  const [liveCostDeltas, setLiveCostDeltas] = useState<{
    agents: Record<string, number>;
    sessions: Record<string, number>;
    threads: Record<string, number>;
  }>({ agents: {}, sessions: {}, threads: {} });

  useEffect(() => {
    setLiveCostDeltas({ agents: {}, sessions: {}, threads: {} });
  }, [agents]);

  const handleUsageUpdate = useCallback((ev: UsageUpdatedEvent) => {
    if (typeof ev.delta_cost_usd !== "number" || !Number.isFinite(ev.delta_cost_usd)) {
      return;
    }
    const delta = ev.delta_cost_usd;
    setLiveCostDeltas((prev) => ({
      agents: {
        ...prev.agents,
        [ev.agent_id]: (prev.agents[ev.agent_id] ?? 0) + delta,
      },
      sessions: {
        ...prev.sessions,
        [ev.session_id]: (prev.sessions[ev.session_id] ?? 0) + delta,
      },
      threads: ev.thread_id
        ? {
            ...prev.threads,
            [ev.thread_id]: (prev.threads[ev.thread_id] ?? 0) + delta,
          }
        : prev.threads,
    }));
  }, []);

  const agentsWithLiveCosts = useMemo(
    () =>
      agents.map((a) => {
        const agentDelta = liveCostDeltas.agents[a.id];
        let nextSessionsMap = a.sessionsMap;

        if (a.sessionsMap) {
          const baseSessionsMap = a.sessionsMap;
          let clonedSessionsMap: typeof baseSessionsMap | null = null;
          for (const [sessionId, session] of Object.entries(baseSessionsMap)) {
            const sessionDelta = liveCostDeltas.sessions[sessionId];
            let nextThreads = session.threads;
            if (session.threads) {
              for (let i = 0; i < session.threads.length; i += 1) {
                const thread = session.threads[i];
                const threadDelta = liveCostDeltas.threads[thread.id];
                if (threadDelta !== undefined) {
                  if (nextThreads === session.threads) {
                    nextThreads = [...session.threads];
                  }
                  nextThreads[i] = {
                    ...thread,
                    cost_usd: (thread.cost_usd ?? 0) + threadDelta,
                  };
                }
              }
            }

            if (sessionDelta !== undefined || nextThreads !== session.threads) {
              if (!clonedSessionsMap) {
                clonedSessionsMap = { ...baseSessionsMap };
              }
              clonedSessionsMap[sessionId] = {
                ...session,
                ...(sessionDelta !== undefined
                  ? { cost_usd: (session.cost_usd ?? 0) + sessionDelta }
                  : {}),
                threads: nextThreads,
              };
            }
          }
          if (clonedSessionsMap) {
            nextSessionsMap = clonedSessionsMap;
          }
        }

        if (agentDelta === undefined && nextSessionsMap === a.sessionsMap) {
          return a;
        }

        return {
          ...a,
          ...(agentDelta !== undefined
            ? {
                cost_usd: (a.cost_usd ?? 0) + agentDelta,
                total_cost_usd: (a.total_cost_usd ?? a.cost_usd ?? 0) + agentDelta,
              }
            : {}),
          sessionsMap: nextSessionsMap,
        };
      }),
    [agents, liveCostDeltas]
  );

  const activeSessionCostUsd = useMemo(() => {
    if (!selectedSessionId) return null;
    const base = activeSession?.cost_usd ?? null;
    const delta = liveCostDeltas.sessions[selectedSessionId];
    if (base == null && delta === undefined) return null;
    return (base ?? 0) + (delta ?? 0);
  }, [activeSession?.cost_usd, liveCostDeltas.sessions, selectedSessionId]);

  const activeThreadCostUsd = useMemo(() => {
    if (!activeThread?.id) return null;
    const base = activeThread.cost_usd ?? null;
    const delta = liveCostDeltas.threads[activeThread.id];
    if (base == null && delta === undefined) return null;
    return (base ?? 0) + (delta ?? 0);
  }, [activeThread?.id, activeThread?.cost_usd, liveCostDeltas.threads]);

  const loadTemplate = async () => {
    try {
      const res = await getConfigTemplate();
      setConfigTemplate(res.config);
    } catch (err) {
      console.warn("Failed to load config template:", err);
    }
  };

  const loadSystem = async () => {
    try {
      const res = await getSystemInfo();
      setSystemInfo(res);
    } catch (err) {
      console.warn("Failed to load system info:", err);
    }
  };

  const loadSettings = async () => {
    try {
      const res = await getSystemSettings();
      setSystemSettings(res.settings);
    } catch (err) {
      console.warn("Failed to load system settings:", err);
    }
  };

  useEffect(() => {
    loadTemplate();
    loadSystem();
    loadSettings();
  }, []);

  // Synchronize activeMainTab and the sidebar mode when the user navigates Back/Forward
  useEffect(() => {
    const handlePopState = () => {
      const params = new URLSearchParams(window.location.search);
      setActiveMainTab(parseTabFromSearch(window.location.search));
      setSidebarMode(
        params.get("archive") === "1"
          ? "archived"
          : params.get("pinned") === "1"
            ? "pinned"
            : "active"
      );
    };
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, []);

  // Archived entities expose no terminal or GIT-details surface; leave the user on Chat.
  useEffect(() => {
    if (archiveMode && !isTabAllowedInArchive(activeMainTab)) {
      setActiveMainTab("chat");
    }
  }, [archiveMode, activeMainTab]);

  const handleChangeSidebarMode = useCallback((next: SidebarMode) => {
    setSidebarMode(next);
    setActiveMainTab("chat");
    setSelectedAttemptId(null);
  }, []);

  const [selectedAttemptId, setSelectedAttemptId] = useState<string | null>(null);
  useEffect(() => {
    setSelectedAttemptId(null);
  }, [selectedSessionId]);

  // Synchronize URL query parameters (?agent=...&session=...&thread=...&tab=...)
  const hasHydratedUrlRef = useRef<boolean>(false);
  useEffect(() => {
    if (!selectedAgentId) return;
    const params = new URLSearchParams();
    params.set("agent", activeAgent?.name || selectedAgentId);
    if (selectedSessionId) {
      params.set("session", activeSession?.name || selectedSessionId);
    }
    if (selectedThreadId) {
      params.set("thread", activeThread?.name || selectedThreadId);
    }
    params.set("tab", activeMainTab);
    if (sidebarMode === "archived") {
      params.set("archive", "1");
    } else if (sidebarMode === "pinned") {
      params.set("pinned", "1");
    }

    const nextSearch = `?${params.toString()}`;
    if (window.location.search !== nextSearch) {
      const nextUrl = `${window.location.pathname}${nextSearch}${window.location.hash}`;
      if (!hasHydratedUrlRef.current) {
        window.history.replaceState(null, "", nextUrl);
      } else {
        window.history.pushState(null, "", nextUrl);
      }
    }
    hasHydratedUrlRef.current = true;
  }, [
    selectedAgentId,
    selectedSessionId,
    selectedThreadId,
    activeAgent?.name,
    activeSession?.name,
    activeThread?.name,
    activeMainTab,
    sidebarMode,
  ]);

  // Refresh sidebar tree when an active turn completes or errors, and poll while busy
  const prevStatusRef = useRef<AgentStatus>(activeStatus);
  useEffect(() => {
    const prev = prevStatusRef.current;
    prevStatusRef.current = activeStatus;
    if (
      prev !== activeStatus &&
      (activeStatus === "AWAITING_USER" || activeStatus === "ERROR")
    ) {
      void refreshTree();
    }
  }, [activeStatus, refreshTree]);

  useEffect(() => {
    const isTurnActive =
      activeStatus === "AWAITING_LLM" || activeStatus === "EXECUTING_TOOL";
    if (!isTurnActive) return;
    const interval = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void refreshTree();
    }, 4000);
    return () => window.clearInterval(interval);
  }, [activeStatus, refreshTree]);

  const handleOpenSystemSettings = () => {
    setIsSettingsModalOpen(true);
  };

  const handleSaveSystemSettings = async (updated: SystemSettings) => {
    const res = await updateSystemSettings(updated);
    setSystemSettings(res.settings);
  };

  const handleOpenGlobalConfig = () => {
    setModalTitle("Edit Global Config Template");
    setModalUiScopeKey("template");
    setModalConfig(
      configTemplate || {
        inference: {
          provider: "openrouter",
          credential: "openrouter",
        },
        model_name: "openai/gpt-oss-120b",
        daemons: {
          naming: {
            enabled: true,
            model: "openai/gpt-oss-20b",
          },
        },
      }
    );
    setModalSaveFn(() => async (updated: AgentConfig) => {
      const saved = await updateConfigTemplate(updated);
      setConfigTemplate(saved.config);
      await refreshTree();
    });
    setIsModalOpen(true);
  };

  const handleEditEntityConfig = (
    title: string,
    config: AgentConfig,
    saveFn: (cfg: AgentConfig) => Promise<void>,
    uiScopeKey = "template"
  ) => {
    setModalTitle(title);
    setModalUiScopeKey(uiScopeKey);
    setModalConfig(config);
    setModalSaveFn(() => async (updated: AgentConfig) => {
      await saveFn(updated);
      await refreshTree();
    });
    setIsModalOpen(true);
  };

  const handleOpenMetadata = (
    scope: MetadataScope,
    agentId: string,
    sessionId?: string | null,
    threadId?: string | null
  ) => {
    const agent = agents.find((item) => item.id === agentId);
    const session = sessionId ? agent?.sessionsMap?.[sessionId] : undefined;
    const thread = threadId ? session?.threads?.find((item) => item.id === threadId) : undefined;
    const display =
      (scope === "agent" ? agent?.name : scope === "session" ? session?.name : thread?.name) ||
      (scope === "agent" ? agentId : scope === "session" ? sessionId : threadId) ||
      "";
    const label =
      scope === "agent" ? "Agent" : scope === "session" ? "Session" : "Thread";
    setMetadataTarget({ scope, agentId, sessionId, threadId, title: `${label} Metadata (${display})` });
  };

  const metadataSource = useMemo(() => {
    if (!metadataTarget) return null;
    const agent = agents.find((item) => item.id === metadataTarget.agentId);
    if (!agent) return null;
    if (metadataTarget.scope === "agent") return agent.metadata ?? null;
    const session = metadataTarget.sessionId
      ? agent.sessionsMap?.[metadataTarget.sessionId]
      : undefined;
    if (!session) return null;
    if (metadataTarget.scope === "session") return session.metadata ?? null;
    return session.threads?.find((item) => item.id === metadataTarget.threadId)?.metadata ?? null;
  }, [agents, metadataTarget]);

  const handleSaveMetadata = async (payload: EntityMetadataUpdateRequest) => {
    if (!metadataTarget) return;
    if (metadataTarget.scope === "agent") {
      await updateAgentMetadata(metadataTarget.agentId, payload);
    } else if (metadataTarget.scope === "session" && metadataTarget.sessionId) {
      await updateSessionMetadata(metadataTarget.agentId, metadataTarget.sessionId, payload);
    } else if (metadataTarget.scope === "thread" && metadataTarget.sessionId && metadataTarget.threadId) {
      await updateThreadMetadata(
        metadataTarget.agentId,
        metadataTarget.sessionId,
        metadataTarget.threadId,
        payload
      );
    }
  };

  const handleNavigateToSession = (
    targetSessionId: string,
    parentAgentId?: string | null
  ) => {
    const targetAgentId = parentAgentId ?? selectedAgentId;
    if (!targetAgentId) return;
    selectSession(targetAgentId, targetSessionId);
  };

  return (
    <div className="app-layout">
      <Header
        configTemplate={configTemplate}
        onOpenConfigTemplate={handleOpenGlobalConfig}
        onOpenSystemSettings={handleOpenSystemSettings}
        focusMode={focusMode}
        onToggleFocusMode={toggleFocusMode}
      />

      <div className="app-body" ref={appBodyRef}>
        <Sidebar
          style={{ width: `${sidebarRatio * 100}%` }}
          agents={agentsWithLiveCosts}
          selectedAgentId={selectedAgentId}
          selectedSessionId={selectedSessionId}
          selectedThreadId={selectedThreadId}
          focusMode={focusMode}
          activeStatus={activeStatus}
          systemInfo={systemInfo}
          onSelectAgent={selectAgent}
          onSelectSession={selectSession}
          onSelectThread={selectThread}
          onCreateAgent={createAgent}
          onCreateSession={createSession}
          onUpdateAgentName={updateAgentName}
          onUpdateSessionName={updateSessionName}
          onUpdateThreadName={updateThreadName}
          onUpdateAgentConfig={updateAgentConfig}
          onUpdateSessionConfig={updateSessionConfig}
          onEditConfig={handleEditEntityConfig}
          enableDelete={Boolean(systemSettings?.enable_delete)}
          showTreeCosts={systemSettings?.show_tree_costs ?? true}
          onArchiveAgent={archiveAgent}
          onDeleteAgent={deleteAgent}
          onArchiveSession={archiveSession}
          onDeleteSession={deleteSession}
          mode={sidebarMode}
          onChangeMode={handleChangeSidebarMode}
          readOnly={archiveMode}
          onTogglePin={setSessionPinned}
          onMoveSession={moveSession}
          onReorderSessions={reorderSessions}
          onReorderAgents={reorderAgents}
          onOpenMetadata={handleOpenMetadata}
          onOpenImportSession={(agentId) => setImportSessionAgentId(agentId)}
        />

        <div
          className={`split-resizer ${isDragging ? "dragging" : ""}`}
          onMouseDown={(e) => {
            e.preventDefault();
            setIsDragging(true);
          }}
          onDoubleClick={() => setSidebarRatio(DEFAULT_SIDEBAR_RATIO)}
          role="separator"
          aria-orientation="vertical"
          aria-valuenow={Math.round(sidebarRatio * 100)}
          title="Drag to resize (Double-click to reset 1:2)"
        />

        <div className={`main-panel${focusMode ? " focus-mode" : ""}`}>
          <div className="main-panel-tabs">
            <button
              type="button"
              className={`main-tab ${activeMainTab === "chat" ? "active" : ""}`}
              onClick={() => setActiveMainTab("chat")}
            >
              <MessageSquare className="size-4" />
              <span>Chat</span>
            </button>
            <button
              type="button"
              className={`main-tab ${activeMainTab === "inspector" ? "active" : ""}`}
              onClick={() => setActiveMainTab("inspector")}
            >
              <Eye className="size-4" />
              <span>Inspector</span>
              {selectedSessionId && (
                <span className="main-tab-badge">
                  {archiveMode ? "Archived" : "Semi-Live"}
                </span>
              )}
            </button>
            <button
              type="button"
              className={`main-tab ${activeMainTab === "changes" ? "active" : ""}`}
              onClick={() => setActiveMainTab("changes")}
            >
              <GitPullRequest className="size-4" />
              <span>Changes</span>
            </button>
            {!archiveMode && (
              <button
                type="button"
                className={`main-tab ${activeMainTab === "git-details" ? "active" : ""}`}
                onClick={() => setActiveMainTab("git-details")}
              >
                <GitBranch className="size-4" />
                <span>GIT details</span>
              </button>
            )}
            {!archiveMode && (
              <button
                type="button"
                className={`main-tab ${activeMainTab === "terminal" ? "active" : ""}`}
                onClick={() => setActiveMainTab("terminal")}
              >
                <TerminalIcon className="size-4" />
                <span>Terminal</span>
                {selectedSessionId && <span className="main-tab-badge">Live</span>}
              </button>
            )}
            {openTabbedArtifacts.map((art) => {
              const tabKey = `artifact:${art.kind}:${art.name}`;
              const tabTitle =
                art.title ||
                art.manifest?.title ||
                (art.kind === "plans"
                  ? "Plan"
                  : art.kind === "forms"
                    ? "Form"
                    : art.name);
              return (
                <button
                  key={tabKey}
                  type="button"
                  className={`main-tab main-tab-artifact ${
                    activeMainTab === tabKey ? "active" : ""
                  }`}
                  onClick={() => setActiveMainTab(tabKey)}
                >
                  <FileText className="size-4" />
                  <span>{tabTitle}</span>
                  <span className="main-tab-badge">
                    {art.kind === "plans" ? "Plan" : "Form"}
                    {art.is_closed ? " (Read-only)" : ""}
                  </span>
                  {!art.manifest?.blocking && (
                    <span
                      role="button"
                      tabIndex={0}
                      className="main-tab-close"
                      title="Close artifact tab"
                      aria-label={`Close ${tabTitle} tab`}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleCloseArtifactTab(tabKey);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          e.stopPropagation();
                          handleCloseArtifactTab(tabKey);
                        }
                      }}
                    >
                      <X className="size-3" />
                    </span>
                  )}
                </button>
              );
            })}
            <div className="main-panel-tab-toggles">
              <ChatStreamToggles
                showReasoning={showReasoning}
                showToolCalls={showToolCalls}
                compact={compactMode}
                showHealth={showHealth}
                showSubagents={showSubagents}
                showDaemons={showDaemons}
                onToggleReasoning={applyShowReasoning}
                onToggleTools={applyShowToolCalls}
                onToggleCompact={applyCompactMode}
                onToggleHealth={applyShowHealth}
                onToggleSubagents={applyShowSubagents}
                onToggleDaemons={applyShowDaemons}
              />
            </div>
          </div>

          <div className="main-panel-content">
            <div
              className={focusMode ? "focused-chat-layout" : "chat-main-content"}
              style={{
                display: focusMode || activeMainTab === "chat" ? "flex" : "none",
                height: "100%",
                width: "100%",
                flexDirection: focusMode ? "row" : "column",
              }}
            >
              <div className="focused-chat-main">
                {!archiveMode && activeSession?.runnability && !activeSession.runnability.ok && (
                  <div
                    role="alert"
                    className="mx-3 mt-2 px-3 py-2 rounded border border-amber-700/60 bg-amber-950/40 text-amber-200 text-xs flex items-center justify-between gap-3"
                  >
                    <span>
                      <strong>Session blocked:</strong>{" "}
                      {activeSession.runnability.reason ||
                        `Credential "${activeSession.runnability.credential_id ?? "unknown"}" is invalid (${activeSession.runnability.credential_status ?? "error"}).`}
                    </span>
                    <button
                      type="button"
                      className="btn-secondary text-xs px-2 py-1 shrink-0"
                      onClick={() => setIsSettingsModalOpen(true)}
                    >
                      Open Settings
                    </button>
                  </div>
                )}
                <ChatArea
                focusMode={focusMode}
                agentId={selectedAgentId}
                agentName={activeAgent?.name || null}
                sessionId={selectedSessionId}
                sessionName={activeSession?.name || null}
                sessionMode={activeSession?.config?.mode ?? activeSession?.mode}
                sessionConfig={activeSession?.config ?? null}
                imageCapability={imageCapability}
                sessionStatus={activeSession?.status || "ACTIVE"}
                sessionPaused={Boolean(activeSession?.paused)}
                sessionProvenance={activeSession?.provenance || null}
                sessionLineage={activeSession?.lineage}
                sessionAttempts={activeSession?.attempts}
                headAttemptId={activeSession?.head_attempt_id || null}
                selectedAttemptId={selectedAttemptId}
                onSelectAttempt={setSelectedAttemptId}
                onAttemptTransition={async () => {
                  if (archiveMode) return;
                  await refreshTree();
                }}
                onRetryMessage={archiveMode ? undefined : async (
                  targetId: string,
                  options?: {
                    position?: "before" | "after";
                    itemType?: "user_message" | "system_event" | "bot_message" | "bot_thinking" | "tool_call";
                    promptToSend?: string;
                  }
                ) => {
                  if (!selectedAgentId || !selectedSessionId) return;
                  const attempt = await retrySessionAttempt(
                    selectedAgentId,
                    selectedSessionId,
                    {
                      target_id: targetId,
                      position: options?.position ?? "after",
                      item_type: options?.itemType,
                      parent_attempt_id: selectedAttemptId ?? undefined,
                    }
                  );
                  setSelectedAttemptId(null);
                  if (selectedThreadId !== null) {
                    const openThread =
                      attempt.threads.find((t) => t.is_open) || attempt.threads[0];
                    if (openThread) {
                      selectThread(selectedAgentId, selectedSessionId, openThread.id);
                    }
                  }
                  await refreshTree();
                }}
                thread={activeThread || null}
                isSessionView={selectedThreadId === null}
                apiBatchSize={systemSettings?.api_batch_size}
                uiBatchSize={systemSettings?.ui_batch_size}
                memoryBatchSize={systemSettings?.memory_batch_size}
                showReasoning={showReasoning && !compactMode}
                showToolCalls={showToolCalls && !compactMode}
                showSubagents={showSubagents}
                showHealth={showHealth}
                showDaemons={showDaemons}
                compactMode={compactMode}
                sessionHealthConfig={activeSession?.config?.health ?? null}
                onChangeHealthMode={archiveMode ? undefined : async (nextMode: HealthMode) => {
                  if (!selectedAgentId || !selectedSessionId) return;
                  await updateSessionHealth(selectedAgentId, selectedSessionId, {
                    mode: nextMode,
                  });
                  await refreshTree();
                }}
                onReseedSession={archiveMode ? undefined : async () => {
                  if (!selectedAgentId || !selectedSessionId) return;
                  const attempt = await reseedSession(selectedAgentId, selectedSessionId);
                  setSelectedAttemptId(null);
                  if (selectedThreadId !== null) {
                    const openThread =
                      attempt.threads.find((t) => t.is_open) || attempt.threads[0];
                    if (openThread) {
                      selectThread(selectedAgentId, selectedSessionId, openThread.id);
                    }
                  }
                  await refreshTree();
                }}
                onOpenHealthInspector={() => {
                  setRequestedInspectorSubTab("health");
                  setActiveMainTab("inspector");
                }}
                threadCostUsd={activeThreadCostUsd}
                sessionCostUsd={activeSessionCostUsd}
                onUsageUpdate={handleUsageUpdate}
                onSelectThread={selectThread}
                onStatusChange={setActiveStatus}
                onOpenArtifactTab={handleOpenArtifactTab}
                onKillSession={archiveMode ? undefined : async () => {
                  if (selectedAgentId && selectedSessionId) {
                    await killSession(selectedAgentId, selectedSessionId);
                  }
                }}
                onTogglePauseSession={archiveMode ? undefined : async () => {
                  if (selectedAgentId && selectedSessionId) {
                    await togglePauseSession(selectedAgentId, selectedSessionId);
                  }
                }}
                onSessionPausedChange={() => {
                  if (archiveMode) return;
                  refreshTree();
                }}
                onSwitchMode={archiveMode ? undefined : async (mode) => {
                  if (selectedAgentId && selectedSessionId) {
                    const updated = await switchSessionMode(
                      selectedAgentId,
                      selectedSessionId,
                      mode
                    );
                    await refreshTree();
                    if (selectedThreadId) {
                      const openThread = Object.values(updated.threads || {}).find(
                        (t: any) => t.is_open
                      );
                      if (openThread) {
                        selectThread(selectedAgentId, selectedSessionId, openThread.id);
                      }
                    }
                  }
                }}
                onThreadTransition={async (toThreadId) => {
                  if (archiveMode) return;
                  await refreshTree();
                  if (selectedAgentId && selectedSessionId && toThreadId && selectedThreadId) {
                    selectThread(selectedAgentId, selectedSessionId, toThreadId);
                  }
                }}
                archived={archiveMode}
                onRefreshArchive={async () => {
                  if (!selectedAgentId || !selectedSessionId) return;
                  await refreshArchivedWorkspace(selectedAgentId, selectedSessionId);
                  await refreshTree();
                }}
                onNamed={async () => {
                  if (archiveMode) return;
                  await refreshTree();
                }}
                onArtifactsSync={archiveMode ? undefined : handleArtifactsSync}
                onBranchMessage={archiveMode ? undefined : async (
                  targetId: string,
                  options?: {
                    position?: "before" | "after";
                    itemType?: "user_message" | "system_event" | "bot_message" | "bot_thinking" | "tool_call";
                    promptToSend?: string;
                  }
                ) => {
                  if (!selectedAgentId || !selectedSessionId) return;
                  const newSession = await branchSession(
                    selectedAgentId,
                    selectedSessionId,
                    targetId,
                    {
                      position: options?.position ?? "after",
                      itemType: options?.itemType,
                      attemptId: selectedAttemptId ?? undefined,
                    }
                  );
                  await refreshTree();
                  selectSession(selectedAgentId, newSession.id);
                  const openThread =
                    newSession.threads.find((t) => t.is_open) || newSession.threads[0];
                  if (openThread) {
                    selectThread(selectedAgentId, newSession.id, openThread.id);
                  }
                }}
                  onNavigateToSession={handleNavigateToSession}
                />
              </div>
              {focusMode && (
                <aside
                  className={`focus-side-panel${focusPanelOpen ? " is-open" : " is-closed"}`}
                  style={focusPanelOpen ? { flexBasis: `${focusPanelWidth}px` } : undefined}
                >
                  {focusPanelOpen && (
                    <div
                      className={`panel-resize-handle${isFocusPanelResizing ? " is-resizing" : ""}`}
                      role="separator"
                      aria-orientation="vertical"
                      aria-label="Resize side panel"
                      title="Drag to resize (Double-click to reset)"
                      onMouseDown={startFocusPanelResize}
                      onDoubleClick={resetFocusPanelWidth}
                    />
                  )}
                  <button
                    type="button"
                    className="btn-secondary focus-side-panel-toggle"
                    title={focusPanelOpen ? "Hide side panel" : "Show side panel"}
                    aria-label={focusPanelOpen ? "Hide side panel" : "Show side panel"}
                    aria-expanded={focusPanelOpen}
                    onClick={toggleFocusPanel}
                  >
                    {focusPanelOpen ? (
                      <>
                        <SquareChevronRight aria-hidden="true" />
                        {focusPanelWidth >= DETAILS_LABEL_MIN_WIDTH_PX && (
                          <span className="panel-toggle-label">DETAILS</span>
                        )}
                      </>
                    ) : (
                      <SquareChevronLeft aria-hidden="true" />
                    )}
                  </button>
                  {focusPanelOpen && (
                    <div className="focus-side-panel-content">Under construction</div>
                  )}
                </aside>
              )}
            </div>

            {activeMainTab === "inspector" && (
              <AgentInspector
                agentId={selectedAgentId}
                sessionId={selectedSessionId}
                threadId={selectedThreadId}
                agentName={activeAgent?.name || null}
                sessionName={activeSession?.name || null}
                requestedSubTab={requestedInspectorSubTab}
                onConsumeRequestedSubTab={() => setRequestedInspectorSubTab(null)}
                source={archiveMode ? "archive" : "live"}
                readOnly={archiveMode}
              />
            )}

            {activeMainTab === "changes" && (
              <ChangesViewer
                agentId={selectedAgentId}
                agentName={activeAgent?.name || null}
                sessionId={selectedSessionId}
                sessionName={activeSession?.name || null}
                thread={activeThread || null}
                agentStatus={activeStatus}
                source={archiveMode ? "archive" : "live"}
                readOnly={archiveMode}
                onAcceptThread={archiveMode ? undefined : async () => {
                  if (selectedAgentId && selectedSessionId && activeThread) {
                    const newThread = await acceptThread(selectedAgentId, selectedSessionId, activeThread.id);
                    if (selectedThreadId && newThread?.id) {
                      selectThread(selectedAgentId, selectedSessionId, newThread.id);
                    }
                    setActiveMainTab("chat");
                  }
                }}
              />
            )}

            {!archiveMode && activeMainTab === "git-details" && (
              <GitDetailsView
                agentId={selectedAgentId}
                sessionId={selectedSessionId}
              />
            )}

            <div
              style={{
                display: !archiveMode && activeMainTab === "terminal" ? "flex" : "none",
                height: "100%",
                width: "100%",
                flexDirection: "column",
              }}
            >
              <TerminalView
                agentId={selectedAgentId}
                sessionId={selectedSessionId}
                sessionName={activeSession?.name || null}
                isActive={activeMainTab === "terminal"}
              />
            </div>

            {openTabbedArtifacts.map((art) => {
              const tabKey = `artifact:${art.kind}:${art.name}`;
              if (activeMainTab !== tabKey) return null;
              return (
                <div key={tabKey} className="artifact-tab-panel">
                  <div className="artifact-tab-container">
                    <ArtifactRenderer
                      artifact={art}
                      readOnly={archiveMode || Boolean(art.is_closed)}
                      isSubmitting={submittingArtifactId === art.name}
                      onSubmit={
                        archiveMode
                          ? undefined
                          : async (data) => {
                              if (submitArtifactRef.current) {
                                await submitArtifactRef.current(art, data);
                                await refreshTree();
                              }
                            }
                      }
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      <ConfigModal
        isOpen={isModalOpen}
        title={modalTitle}
        initialConfig={modalConfig}
        uiScopeKey={modalUiScopeKey}
        onClose={() => setIsModalOpen(false)}
        onSave={modalSaveFn}
        canNavigateToInspector={Boolean(selectedAgentId && selectedSessionId)}
        onNavigateToInspector={(subTab) => {
          setIsModalOpen(false);
          setRequestedInspectorSubTab(subTab);
          setActiveMainTab("inspector");
        }}
      />

      <MetadataModal
        isOpen={Boolean(metadataTarget)}
        title={metadataTarget?.title ?? "Metadata"}
        scope={metadataTarget?.scope ?? "agent"}
        metadata={metadataSource}
        readOnly={archiveMode}
        onClose={() => setMetadataTarget(null)}
        onSave={handleSaveMetadata}
      />

      <SettingsModal
        isOpen={isSettingsModalOpen}
        initialSettings={systemSettings}
        onClose={() => setIsSettingsModalOpen(false)}
        onSave={handleSaveSystemSettings}
      />

      <ImportSessionModal
        key={importSessionAgentId ?? "closed"}
        isOpen={Boolean(importSessionAgentId)}
        agents={agents}
        initialAgentId={importSessionAgentId}
        onClose={() => setImportSessionAgentId(null)}
        onImported={async (res, targetAgentId) => {
          await refreshTree();
          selectSession(targetAgentId, res.session.id);
        }}
      />
    </div>
  );
}

export default App;

