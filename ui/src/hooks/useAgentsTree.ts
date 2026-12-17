import { useCallback, useEffect, useRef, useState } from "react";
import {
  acceptThread,
  archiveAgent,
  archiveSession,
  branchSession,
  type BranchSessionOptions,
  createAgent,
  createSession,
  createThread,
  deleteAgent,
  deleteSession,
  getAgent,
  getAgentsTree,
  getArchiveTree,
  getSession,
  killSession,
  moveSession,
  reorderAgents,
  reorderSessions,
  setSessionPinned,
  switchSessionMode,
  togglePauseSession,
  updateAgent,
  updateAgentMetadata,
  updateSession,
  updateSessionMetadata,
  updateThread,
  updateThreadMetadata,
} from "../api/client";
import type {
  AgentConfig,
  AgentSummary,
  EntityMetadataUpdateRequest,
  SessionDetail,
} from "../api/types";

export type AgentsTreeMode = "active" | "archived" | "pinned";

export type FullAgentNode = AgentSummary & {
  avatarUrl: string;
  sessionsMap?: Record<string, SessionDetail>;
  isExpanded?: boolean;
};

function resolveSelectionFromUrl(
  fullList: FullAgentNode[],
  search: string
): {
  agentId: string | null;
  sessionId: string | null;
  threadId: string | null;
} {
  if (fullList.length === 0) {
    return { agentId: null, sessionId: null, threadId: null };
  }
  const params = new URLSearchParams(search);
  const agentParam = params.get("agent");
  const sessionParam = params.get("session");
  const threadParam = params.get("thread");

  const targetAgent =
    (agentParam
      ? fullList.find((a) => a.id === agentParam || a.name === agentParam)
      : undefined) || fullList[0];

  const sessions = Object.values(targetAgent.sessionsMap || {});
  if (sessions.length === 0) {
    return { agentId: targetAgent.id, sessionId: null, threadId: null };
  }

  const sortedSessions = [...sessions].sort(
    (a, b) =>
      new Date(b.last_touched_at || b.created_at).getTime() -
      new Date(a.last_touched_at || a.created_at).getTime()
  );

  const targetSession = sessionParam
    ? sessions.find((s) => s.id === sessionParam || s.name === sessionParam) || sortedSessions[0]
    : sortedSessions[0];

  const targetThread = threadParam
    ? targetSession?.threads.find(
        (t) => t.id === threadParam || t.name === threadParam
      )
    : undefined;

  return {
    agentId: targetAgent.id,
    sessionId: targetSession ? targetSession.id : null,
    threadId: targetThread ? targetThread.id : null,
  };
}

export function useAgentsTree(mode: AgentsTreeMode = "active") {
  const [agents, setAgents] = useState<FullAgentNode[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);

  const selectedAgentIdRef = useRef<string | null>(null);
  const selectedSessionIdRef = useRef<string | null>(null);
  selectedAgentIdRef.current = selectedAgentId;
  selectedSessionIdRef.current = selectedSessionId;

  const refreshTree = useCallback(async () => {
    try {
      setError(null);
      const tree = mode === "archived" ? await getArchiveTree() : await getAgentsTree();
      const fullList: FullAgentNode[] = tree.map((a) => {
        const sessionsMap: Record<string, SessionDetail> = {};
        for (const s of a.sessions) {
          sessionsMap[s.id] = s;
        }
        return {
          id: a.id,
          avatarUrl: `/api/v-alpha/agent/${a.id}/avatar.svg`,
          name: a.name,
          created_at: a.created_at,
          last_touched_at: a.last_touched_at,
          config: a.config,
          cost_usd: a.cost_usd ?? null,
          total_cost_usd: a.total_cost_usd ?? null,
          archived: a.archived ?? false,
          sessionsMap,
          isExpanded: true,
        };
      });

      setAgents((prev) => {
        const expandedById = new Map(prev.map((node) => [node.id, node.isExpanded]));
        return fullList.map((node) => ({
          ...node,
          isExpanded: expandedById.get(node.id) ?? true,
        }));
      });

      const curAgentId = selectedAgentIdRef.current;
      const curSessionId = selectedSessionIdRef.current;

      if (fullList.length === 0) {
        setSelectedAgentId(null);
        setSelectedSessionId(null);
        setSelectedThreadId(null);
      } else if (!curAgentId || !fullList.some((a) => a.id === curAgentId)) {
        const resolved = resolveSelectionFromUrl(
          fullList,
          typeof window !== "undefined" ? window.location.search : ""
        );
        setSelectedAgentId(resolved.agentId);
        setSelectedSessionId(resolved.sessionId);
        setSelectedThreadId(resolved.threadId);
      } else {
        const currentAgent = fullList.find((a) => a.id === curAgentId);
        const sessions = Object.values(currentAgent?.sessionsMap || {});
        if (sessions.length === 0) {
          setSelectedSessionId(null);
          setSelectedThreadId(null);
        } else if (curSessionId && !sessions.some((s) => s.id === curSessionId)) {
          setSelectedSessionId(sessions[0].id);
          const openThread =
            sessions[0].threads?.find((t) => t.is_open) || sessions[0].threads?.[0];
          setSelectedThreadId(openThread ? openThread.id : null);
        }
      }
    } catch (err: any) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [mode]);

  useEffect(() => {
    refreshTree();
  }, [refreshTree]);

  // Synchronize entity selection when user navigates browser Back/Forward
  useEffect(() => {
    const handlePopState = () => {
      if (agents.length === 0) return;
      const resolved = resolveSelectionFromUrl(agents, window.location.search);
      if (resolved.agentId) setSelectedAgentId(resolved.agentId);
      if (resolved.sessionId) setSelectedSessionId(resolved.sessionId);
      if (resolved.threadId) setSelectedThreadId(resolved.threadId);
    };
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, [agents]);

  const selectThread = useCallback(
    (agentId: string, sessionId: string, threadId: string) => {
      setSelectedAgentId(agentId);
      setSelectedSessionId(sessionId);
      setSelectedThreadId(threadId);
    },
    []
  );

  const selectSession = useCallback(
    (agentId: string, sessionId: string) => {
      setSelectedAgentId(agentId);
      setSelectedSessionId(sessionId);
      setSelectedThreadId(null);
    },
    []
  );

  const selectAgent = useCallback(
    (agentId: string) => {
      setSelectedAgentId(agentId);
      const targetAgent = agents.find((a) => a.id === agentId);
      const sessions = Object.values(targetAgent?.sessionsMap || {});
      if (sessions.length > 0) {
        const sortedSessions = [...sessions].sort(
          (a, b) =>
            new Date(b.last_touched_at || b.created_at).getTime() -
            new Date(a.last_touched_at || a.created_at).getTime()
        );
        setSelectedSessionId(sortedSessions[0].id);
      } else {
        setSelectedSessionId(null);
      }
      setSelectedThreadId(null);
    },
    [agents]
  );

  const handleCreateAgent = useCallback(
    async (name?: string | null) => {
      const created = await createAgent({ name: name || null });
      await refreshTree();
      // The backend creates a default session & thread for the new agent.
      // Auto-select session view immediately so user can type right away.
      try {
        const detail = await getAgent(created.id);
        setSelectedAgentId(created.id);
        if (detail.sessions && detail.sessions.length > 0) {
          const defSession = detail.sessions[0];
          setSelectedSessionId(defSession.id);
          setSelectedThreadId(null);
        }
      } catch {
        setSelectedAgentId(created.id);
      }
      return created;
    },
    [refreshTree]
  );

  const handleCreateSession = useCallback(
    async (agentId: string, name?: string | null) => {
      const created = await createSession(agentId, { name: name || null });
      await refreshTree();
      setSelectedAgentId(agentId);
      setSelectedSessionId(created.id);
      setSelectedThreadId(null);
      return created;
    },
    [refreshTree]
  );

  const handleCreateThread = useCallback(
    async (agentId: string, sessionId: string, name?: string | null) => {
      const created = await createThread(agentId, sessionId, { name: name || null });
      await refreshTree();
      setSelectedAgentId(agentId);
      setSelectedSessionId(sessionId);
      setSelectedThreadId(created.id);
      return created;
    },
    [refreshTree]
  );

  const handleAcceptThread = useCallback(
    async (agentId: string, sessionId: string, threadId: string) => {
      const newThread = await acceptThread(agentId, sessionId, threadId);
      await refreshTree();
      setSelectedAgentId(agentId);
      setSelectedSessionId(sessionId);
      setSelectedThreadId(newThread.id);
      return newThread;
    },
    [refreshTree]
  );

  const handleUpdateAgentName = useCallback(
    async (agentId: string, newName: string | null) => {
      const agent = agents.find((a) => a.id === agentId);
      if (!agent) return;
      const cfg = agent.config ?? (await getAgent(agentId)).config;
      await updateAgent(agentId, { name: newName || null, config: cfg });
      await refreshTree();
    },
    [agents, refreshTree]
  );

  const handleUpdateSessionName = useCallback(
    async (agentId: string, sessionId: string, newName: string | null) => {
      const agent = agents.find((a) => a.id === agentId);
      const session = agent?.sessionsMap?.[sessionId];
      if (!session) return;
      const cfg = session.config ?? (await getSession(agentId, sessionId)).config;
      if (!cfg) return;
      await updateSession(agentId, sessionId, {
        name: newName || null,
        config: cfg,
      });
      await refreshTree();
    },
    [agents, refreshTree]
  );

  const handleUpdateThreadName = useCallback(
    async (agentId: string, sessionId: string, threadId: string, newName: string | null) => {
      await updateThread(agentId, sessionId, threadId, { name: newName || null });
      await refreshTree();
    },
    [refreshTree]
  );

  const handleUpdateAgentConfig = useCallback(
    async (agentId: string, newConfig: AgentConfig) => {
      const agent = agents.find((a) => a.id === agentId);
      if (!agent) return;
      await updateAgent(agentId, { name: agent.name, config: newConfig });
      await refreshTree();
    },
    [agents, refreshTree]
  );

  const handleUpdateSessionConfig = useCallback(
    async (agentId: string, sessionId: string, newConfig: AgentConfig) => {
      const agent = agents.find((a) => a.id === agentId);
      const session = agent?.sessionsMap?.[sessionId];
      if (!session) return;
      await updateSession(agentId, sessionId, {
        name: session.name,
        config: newConfig,
      });
      await refreshTree();
    },
    [agents, refreshTree]
  );

  const handleUpdateAgentMetadata = useCallback(
    async (agentId: string, payload: EntityMetadataUpdateRequest) => {
      await updateAgentMetadata(agentId, payload);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleUpdateSessionMetadata = useCallback(
    async (agentId: string, sessionId: string, payload: EntityMetadataUpdateRequest) => {
      await updateSessionMetadata(agentId, sessionId, payload);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleUpdateThreadMetadata = useCallback(
    async (agentId: string, sessionId: string, threadId: string, payload: EntityMetadataUpdateRequest) => {
      await updateThreadMetadata(agentId, sessionId, threadId, payload);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleKillSession = useCallback(
    async (agentId: string, sessionId: string) => {
      await killSession(agentId, sessionId);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleTogglePauseSession = useCallback(
    async (agentId: string, sessionId: string, paused?: boolean) => {
      await togglePauseSession(agentId, sessionId, paused);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleSetSessionPinned = useCallback(
    async (agentId: string, sessionId: string, pinned: boolean) => {
      await setSessionPinned(agentId, sessionId, pinned);
      await refreshTree();
    },
    [refreshTree]
  );

  const handleArchiveAgent = useCallback(
    async (agentId: string) => {
      await archiveAgent(agentId);
      await refreshTree();
      setSelectedAgentId((prev) => (prev === agentId ? null : prev));
      setSelectedSessionId(null);
      setSelectedThreadId(null);
    },
    [refreshTree]
  );

  const handleDeleteAgent = useCallback(
    async (agentId: string) => {
      await deleteAgent(agentId);
      await refreshTree();
      setSelectedAgentId((prev) => (prev === agentId ? null : prev));
      setSelectedSessionId(null);
      setSelectedThreadId(null);
    },
    [refreshTree]
  );

  const handleArchiveSession = useCallback(
    async (agentId: string, sessionId: string) => {
      await archiveSession(agentId, sessionId);
      await refreshTree();
      setSelectedSessionId((prev) => (prev === sessionId ? null : prev));
      setSelectedThreadId(null);
    },
    [refreshTree]
  );

  const handleMoveSession = useCallback(
    async (agentId: string, sessionId: string, targetAgentId: string) => {
      try {
        await moveSession(agentId, sessionId, targetAgentId);
      } catch (err) {
        // A refused move leaves the tree untouched server-side; resync to stay truthful.
        await refreshTree();
        throw err;
      }
      await refreshTree();
      setSelectedAgentId(targetAgentId);
      setSelectedSessionId(sessionId);
      setSelectedThreadId(null);
    },
    [refreshTree]
  );

  const handleReorderSessions = useCallback(
    async (agentId: string, orderedSessionIds: string[]) => {
      const previous = agents;
      setAgents((prev) =>
        prev.map((agent) => {
          if (agent.id !== agentId || !agent.sessionsMap) return agent;
          const reordered: Record<string, SessionDetail> = {};
          orderedSessionIds.forEach((id, index) => {
            const session = agent.sessionsMap?.[id];
            if (session) reordered[id] = { ...session, position: index };
          });
          for (const [id, session] of Object.entries(agent.sessionsMap)) {
            if (!(id in reordered)) reordered[id] = session;
          }
          return { ...agent, sessionsMap: reordered };
        })
      );
      try {
        await reorderSessions(agentId, orderedSessionIds);
      } catch (err) {
        setAgents(previous);
        await refreshTree();
        throw err;
      }
    },
    [agents, refreshTree]
  );

  const handleReorderAgents = useCallback(
    async (orderedAgentIds: string[]) => {
      const previous = agents;
      setAgents((current) => {
        const byId = new Map(current.map((agent) => [agent.id, agent]));
        return orderedAgentIds
          .map((id) => byId.get(id))
          .filter((agent): agent is FullAgentNode => agent !== undefined);
      });
      try {
        await reorderAgents(orderedAgentIds);
      } catch (err) {
        setAgents(previous);
        await refreshTree();
        throw err;
      }
    },
    [agents, refreshTree]
  );

  const handleDeleteSession = useCallback(
    async (agentId: string, sessionId: string) => {
      await deleteSession(agentId, sessionId);
      await refreshTree();
      setSelectedSessionId((prev) => (prev === sessionId ? null : prev));
      setSelectedThreadId(null);
    },
    [refreshTree]
  );

  const handleSwitchSessionMode = useCallback(
    async (agentId: string, sessionId: string, mode: "chat" | "plan") => {
      const updatedSession = await switchSessionMode(agentId, sessionId, mode);
      await refreshTree();
      setSelectedAgentId(agentId);
      setSelectedSessionId(sessionId);
      if (selectedThreadId) {
        const openThread =
          updatedSession.threads.find((t) => t.is_open) ||
          updatedSession.threads[updatedSession.threads.length - 1];
        if (openThread) {
          setSelectedThreadId(openThread.id);
        }
      }
      return updatedSession;
    },
    [refreshTree, selectedThreadId]
  );

  const handleBranchSession = useCallback(
    async (
      agentId: string,
      sessionId: string,
      targetId: string,
      optionsOrName?: string | null | BranchSessionOptions,
      retryInference?: boolean
    ) => {
      const newSession = await branchSession(
        agentId,
        sessionId,
        targetId,
        optionsOrName,
        retryInference
      );
      await refreshTree();
      setSelectedAgentId(agentId);
      setSelectedSessionId(newSession.id);
      const openThread = newSession.threads.find((t) => t.is_open) || newSession.threads[0];
      if (openThread) {
        setSelectedThreadId(openThread.id);
      }
      return newSession;
    },
    [refreshTree]
  );

  // Helper getters
  const activeAgent = agents.find((a) => a.id === selectedAgentId);
  const activeSession = activeAgent?.sessionsMap?.[selectedSessionId ?? ""];
  const openThread =
    activeSession?.threads.find((t) => t.is_open) ||
    (activeSession?.threads && activeSession.threads.length > 0
      ? activeSession.threads[activeSession.threads.length - 1]
      : undefined);
  const activeThread = selectedThreadId
    ? activeSession?.threads.find((t) => t.id === selectedThreadId) || openThread
    : openThread;

  return {
    agents,
    loading,
    error,
    selectedAgentId,
    selectedSessionId,
    selectedThreadId,
    activeAgent,
    activeSession,
    activeThread,
    selectAgent,
    selectSession,
    selectThread,
    createAgent: handleCreateAgent,
    createSession: handleCreateSession,
    createThread: handleCreateThread,
    killSession: handleKillSession,
    togglePauseSession: handleTogglePauseSession,
    setSessionPinned: handleSetSessionPinned,
    archiveAgent: handleArchiveAgent,
    deleteAgent: handleDeleteAgent,
    archiveSession: handleArchiveSession,
    deleteSession: handleDeleteSession,
    moveSession: handleMoveSession,
    reorderSessions: handleReorderSessions,
    reorderAgents: handleReorderAgents,
    switchSessionMode: handleSwitchSessionMode,
    branchSession: handleBranchSession,
    acceptThread: handleAcceptThread,
    updateAgentName: handleUpdateAgentName,
    updateSessionName: handleUpdateSessionName,
    updateThreadName: handleUpdateThreadName,
    updateAgentConfig: handleUpdateAgentConfig,
    updateSessionConfig: handleUpdateSessionConfig,
    updateAgentMetadata: handleUpdateAgentMetadata,
    updateSessionMetadata: handleUpdateSessionMetadata,
    updateThreadMetadata: handleUpdateThreadMetadata,
    refreshTree,
  };
}
