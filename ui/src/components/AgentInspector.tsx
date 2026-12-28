import { useEffect, useState, useMemo } from "react";
import {
  AlertCircle,
  BookOpen,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  Container,
  Copy,
  Cpu,
  ExternalLink,
  FileCode,
  FolderGit2,
  FolderOpen,
  Globe,
  HeartPulse,
  Layers,
  ListOrdered,
  ListTodo,
  Loader2,
  MinusCircle,
  Radar,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Terminal,
  Wrench,
  Zap,
} from "lucide-react";
import {
  disableSessionBudget,
  extendSessionBudget,
  getAgentInspection,
  getArchivedInspection,
  resetSessionBudget,
  reseedSession,
  toggleInspectorTool,
  updateSessionHealth,
} from "../api/client";
import type {
  AgentInspectReport,
  AgentStatus,
  BudgetInspectInfo,
  HealthMode,
  SkillInspectInfo,
  ToolInspectInfo,
} from "../api/types";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { ModalityBreakdown } from "./ModalityBreakdown";
import { OciInspector } from "./OciInspector";
import { SteerableInspector } from "./SteerableInspector";
import {
  computeFilteredByModel,
  computeFilteredScopeTotals,
  formatCost,
  formatTokens,
} from "../utils/formatCost";

export type InspectorSubTab =
  | "prompt"
  | "tools"
  | "skills"
  | "planning"
  | "inference"
  | "health"
  | "chat-supervision"
  | "workspace"
  | "oci"
  | "steerable";

interface AgentInspectorProps {
  agentId: string | null;
  sessionId: string | null;
  threadId?: string | null;
  agentName?: string | null;
  sessionName?: string | null;
  requestedSubTab?: InspectorSubTab | null;
  onConsumeRequestedSubTab?: () => void;
  /** Archived sessions read a read-only report from the /archive surface. */
  source?: "live" | "archive";
  readOnly?: boolean;
}

type SubTab = InspectorSubTab;
type PromptLayer = "composite" | "scaffold" | "custom";

export function AgentInspector({
  agentId,
  sessionId,
  threadId,
  agentName,
  sessionName,
  requestedSubTab,
  onConsumeRequestedSubTab,
  source = "live",
  readOnly = false,
}: AgentInspectorProps) {
  const [report, setReport] = useState<AgentInspectReport | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [subTab, setSubTab] = useState<SubTab>("prompt");
  const [promptLayer, setPromptLayer] = useState<PromptLayer>("composite");

  useEffect(() => {
    if (requestedSubTab) {
      setSubTab(requestedSubTab);
      onConsumeRequestedSubTab?.();
    }
  }, [requestedSubTab, onConsumeRequestedSubTab]);
  const [copiedPrompt, setCopiedPrompt] = useState<boolean>(false);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [expandedSkills, setExpandedSkills] = useState<Record<string, boolean>>({});
  const [openPlanningSections, setOpenPlanningSections] = useState<
    Partial<Record<"todos" | "plan", boolean>>
  >({});
  const [togglingTools, setTogglingTools] = useState<Record<string, boolean>>({});
  const [selectedToolCategory, setSelectedToolCategory] = useState<string>("All");
  const [includeDaemons, setIncludeDaemons] = useState<boolean>(true);
  const [includeEstimates, setIncludeEstimates] = useState<boolean>(true);
  const [healthBusy, setHealthBusy] = useState<boolean>(false);
  const [budgetBusy, setBudgetBusy] = useState<boolean>(false);

  const toolCategories = useMemo(() => {
    if (!report?.tools) return [];
    const set = new Set<string>();
    report.tools.forEach((t) => {
      if (t.labels && t.labels.length > 0) {
        t.labels.forEach((l) => set.add(l.title));
      } else if (t.category) {
        set.add(t.category);
      }
    });
    return ["All", ...Array.from(set).sort()];
  }, [report?.tools]);

  const filteredTools = useMemo(() => {
    if (!report?.tools) return [];
    if (selectedToolCategory === "All") return report.tools;
    return report.tools.filter((t) => {
      if (t.labels && t.labels.length > 0) {
        return t.labels.some((l) => l.title === selectedToolCategory);
      }
      return t.category === selectedToolCategory;
    });
  }, [report?.tools, selectedToolCategory]);

  const fetchReport = async (isManualRefresh = false) => {
    if (!agentId || !sessionId) {
      setReport(null);
      return;
    }

    if (isManualRefresh) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);

    try {
      const data =
        source === "archive"
          ? await getArchivedInspection(agentId, sessionId, threadId)
          : await getAgentInspection(agentId, sessionId, threadId);
      setReport(data);
    } catch (err: any) {
      setError(err?.message || "Failed to load agent inspection report");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchReport();
  }, [agentId, sessionId, threadId, source]);

  const toggleToolExpand = (toolName: string) => {
    setExpandedTools((prev) => ({
      ...prev,
      [toolName]: !prev[toolName],
    }));
  };

  const toggleSkillExpand = (skillKey: string) => {
    setExpandedSkills((prev) => ({
      ...prev,
      [skillKey]: !prev[skillKey],
    }));
  };

  const togglePlanningSection = (
    key: "todos" | "plan",
    present: boolean
  ) => {
    // Toggle the effective visibility so the first click always flips what is on screen,
    // even when the section is still showing its default (expanded-when-present) state.
    setOpenPlanningSections((prev) => ({
      ...prev,
      [key]: !(prev[key] ?? present),
    }));
  };

  const handleToggleTool = async (toolName: string, nextEnabled: boolean) => {
    if (!agentId || !sessionId) return;
    setTogglingTools((prev) => ({ ...prev, [toolName]: true }));
    setError(null);
    try {
      const updated = await toggleInspectorTool(agentId, sessionId, toolName, nextEnabled, threadId);
      setReport(updated);
    } catch (err: any) {
      setError(err?.message || `Failed to update tool ${toolName}`);
    } finally {
      setTogglingTools((prev) => ({ ...prev, [toolName]: false }));
    }
  };

  const handleSetHealthMode = async (mode: HealthMode) => {
    if (!agentId || !sessionId) return;
    setHealthBusy(true);
    setError(null);
    try {
      const updated = await updateSessionHealth(agentId, sessionId, { mode });
      setReport((prev) => (prev ? { ...prev, health: updated } : prev));
    } catch (err: any) {
      setError(err?.message || "Failed to update session health mode");
    } finally {
      setHealthBusy(false);
    }
  };

  const handleLiftToolBan = async (toolName: string) => {
    if (!agentId || !sessionId) return;
    setHealthBusy(true);
    setError(null);
    try {
      const updated = await updateSessionHealth(agentId, sessionId, { lift_tool_ban: toolName });
      setReport((prev) => (prev ? { ...prev, health: updated } : prev));
    } catch (err: any) {
      setError(err?.message || `Failed to lift ban on ${toolName}`);
    } finally {
      setHealthBusy(false);
    }
  };

  const handleClearHealthGuidance = async () => {
    if (!agentId || !sessionId) return;
    setHealthBusy(true);
    setError(null);
    try {
      const updated = await updateSessionHealth(agentId, sessionId, { clear_guidance: true });
      setReport((prev) => (prev ? { ...prev, health: updated } : prev));
    } catch (err: any) {
      setError(err?.message || "Failed to clear guidance notes");
    } finally {
      setHealthBusy(false);
    }
  };

  const handleBudgetMutation = async (
    mutate: (agentId: string, sessionId: string) => Promise<BudgetInspectInfo>
  ) => {
    if (!agentId || !sessionId) return;
    setBudgetBusy(true);
    setError(null);
    try {
      const updated = await mutate(agentId, sessionId);
      setReport((prev) => (prev ? { ...prev, budget: updated } : prev));
    } catch (err: any) {
      setError(err?.message || "Failed to update the session budget");
    } finally {
      setBudgetBusy(false);
    }
  };


  const handleManualReseed = async () => {
    if (!agentId || !sessionId) return;
    setHealthBusy(true);
    setError(null);
    try {
      await reseedSession(agentId, sessionId);
      await fetchReport(true);
    } catch (err: any) {
      setError(err?.message || "Failed to trigger clean-point reseed");
    } finally {
      setHealthBusy(false);
    }
  };

  const handleCopyPrompt = async (text: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      setCopiedPrompt(true);
      setTimeout(() => setCopiedPrompt(false), 2000);
    } catch (err) {
      console.error("Failed to copy prompt to clipboard", err);
    }
  };

  const renderStatusPill = (st: AgentStatus) => {
    switch (st) {
      case "AWAITING_USER":
        return (
          <span className="status-pill status-ready">
            <CheckCircle2 className="size-3.5" />
            <span>Ready (Awaiting User)</span>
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

  if (!agentId || !sessionId) {
    return (
      <div className="inspector-empty-state">
        <Bot className="size-12 text-sky-400" />
        <h2>No Active Session Selected</h2>
        <p>Select an agent and session from the sidebar to inspect its prompt, tools, and runtime state.</p>
      </div>
    );
  }

  if (loading && !report) {
    return (
      <div className="inspector-loading-state">
        <Loader2 className="size-8 animate-spin text-sky-400" />
        <p>Inspecting DeepAgent runtime and Git state...</p>
      </div>
    );
  }

  if (error && !report) {
    return (
      <div className="inspector-error-state">
        <AlertCircle className="size-8 text-rose-400" />
        <h3>Failed to Inspect Agent</h3>
        <p>{error}</p>
        <button
          type="button"
          className="btn-secondary btn-sm"
          onClick={() => fetchReport(true)}
        >
          <RefreshCw className="size-3.5" />
          <span>Retry</span>
        </button>
      </div>
    );
  }

  if (!report) return null;

  const planDocument = report.plan_document ?? null;
  const todosPresent = (report.todos?.length ?? 0) > 0;
  const todosOpen = openPlanningSections.todos ?? todosPresent;
  const planOpen = openPlanningSections.plan ?? planDocument !== null;

  const currentPromptText =
    promptLayer === "composite"
      ? report.prompts.composite
      : promptLayer === "scaffold"
      ? report.prompts.scaffold
      : report.prompts.custom || "*(No custom instructions specified)*";

  const isNextTurnTab =
    subTab === "prompt" || subTab === "tools" || subTab === "skills" || subTab === "inference";

  return (
    <div className="inspector-container">
      {/* Inspector Hero Header */}
      <div className="inspector-hero">
        <div className="inspector-hero-left">
          <div className="inspector-title-row">
            <h2 className="inspector-title">DeepAgent Inspector</h2>
            {readOnly ? (
              <span
                className="badge-semi-live"
                title="Archived sessions are frozen; this report is read-only."
              >
                Archived (read-only)
              </span>
            ) : isNextTurnTab ? (
              <span
                className="badge-semi-live badge-next-turn"
                title="This tab reflects the live session configuration and workspace state for the next inference turn."
              >
                Next Turn Config (Live)
              </span>
            ) : (
              <span
                className="badge-semi-live badge-checkpoint-state"
                title="This tab reflects the persisted state from the latest completed inference checkpoint."
              >
                Latest Checkpoint State
              </span>
            )}
            {renderStatusPill(report.status)}
          </div>

          <div className="inspector-meta-row">
            <span className="meta-item" title="Target Entity">
              <Bot className="size-3.5 text-sky-400" />
              <span className="meta-text">
                {report.agent_name || agentName || report.agent_id} /{" "}
                {report.session_name || sessionName || report.session_id}
              </span>
            </span>

            <span className="meta-sep">&bull;</span>

            <span className="meta-item" title="Model">
              <Zap className="size-3.5 text-amber-400" />
              <span className="meta-text">{report.inference.model_name}</span>
            </span>

            <span className="meta-sep">&bull;</span>

            <span className="meta-item" title="Git Branch">
              <FolderGit2 className="size-3.5 text-sky-400" />
              {report.git.gitea_url ? (
                <a
                  href={report.git.gitea_url}
                  target="_blank"
                  rel="noreferrer"
                  className="meta-link"
                  title="View branch on Gitea"
                >
                  <span>{report.git.branch}</span>
                  <ExternalLink className="size-3" />
                </a>
              ) : (
                <span className="meta-text">{report.git.branch}</span>
              )}
            </span>

            {report.git.commit_sha && (
              <>
                <span className="meta-sep">&bull;</span>
                <span
                  className="meta-item chip-commit"
                  title={`Latest Commit: ${report.git.commit_sha} - ${report.git.commit_message || ""}`}
                >
                  <Code2 className="size-3.5 text-emerald-400" />
                  <code>{report.git.commit_sha.slice(0, 7)}</code>
                </span>
              </>
            )}

            <span className="meta-sep">&bull;</span>

            <span
              className="meta-item"
              title={`Web Search: ${report.web_search || "duckduckgo"}`}
            >
              <Globe className="size-3.5 text-emerald-400" />
              <span className="meta-text">Web Search: {report.web_search || "duckduckgo"}</span>
            </span>

            <span className="meta-sep">&bull;</span>

            <span
              className="meta-item"
              title={
                report.subagents && report.subagents.length > 0
                  ? `Subagents: ${report.subagents.map((s) => s.name).join(", ")}`
                  : "Subagents: none"
              }
            >
              <Bot className="size-3.5 text-emerald-400" />
              <span className="meta-text">
                Subagents:{" "}
                {report.subagents && report.subagents.length > 0
                  ? report.subagents.map((s) => s.name).join(", ")
                  : "none"}
              </span>
            </span>
          </div>
        </div>

        <div className="inspector-hero-right">
          <button
            type="button"
            className="btn-secondary btn-sm"
            onClick={() => fetchReport(true)}
            disabled={refreshing}
            title="Refresh inspector report"
          >
            <RefreshCw className={`size-3.5 ${refreshing ? "animate-spin" : ""}`} />
            <span>{refreshing ? "Refreshing..." : "Refresh"}</span>
          </button>
        </div>
      </div>

      {/* Sub-Tabs Bar */}
      <div className="inspector-tabs-bar">
        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "prompt" ? "active" : ""}`}
          onClick={() => setSubTab("prompt")}
        >
          <Layers className="size-4" />
          <span>System Prompt</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "tools" ? "active" : ""}`}
          onClick={() => setSubTab("tools")}
        >
          <Wrench className="size-4" />
          <span>Tools</span>
          <span className="tab-counter">{report.tools.length}</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "skills" ? "active" : ""}`}
          onClick={() => setSubTab("skills")}
        >
          <BookOpen className="size-4" />
          <span>Skills</span>
          <span className="tab-counter">{(report.skills || []).length}</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "planning" ? "active" : ""}`}
          onClick={() => setSubTab("planning")}
        >
          <ListTodo className="size-4" />
          <span>Planning</span>
          <span className="tab-counter">{(report.todos || []).length}</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "inference" ? "active" : ""}`}
          onClick={() => setSubTab("inference")}
        >
          <Cpu className="size-4" />
          <span>Inference & Runtime</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "health" ? "active" : ""}`}
          onClick={() => setSubTab("health")}
        >
          <HeartPulse className="size-4" />
          <span>Health</span>
          {report.health && (
            <span className="tab-counter">
              {report.health.mode === "off" ? "Off" : `${report.health.score}`}
            </span>
          )}
        </button>

        {report.chat_supervision && (
          <button
            type="button"
            className={`inspector-tab-btn ${subTab === "chat-supervision" ? "active" : ""}`}
            onClick={() => setSubTab("chat-supervision")}
          >
            <Radar className="size-4" />
            <span>Chat Supervision</span>
            {report.chat_supervision.status && (
              <span className="tab-counter">{report.chat_supervision.status}</span>
            )}
          </button>
        )}

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "workspace" ? "active" : ""}`}
          onClick={() => setSubTab("workspace")}
        >
          <FolderOpen className="size-4" />
          <span>Workspace Files</span>
          <span className="tab-counter">{report.workspace.files.length}</span>
        </button>

        <button
          type="button"
          className={`inspector-tab-btn ${subTab === "oci" ? "active" : ""}`}
          onClick={() => setSubTab("oci")}
        >
          <Container className="size-4" />
          <span>OCI / Docker</span>
        </button>

        {(report.steerable_models?.length ?? 0) > 0 && (
          <button
            type="button"
            className={`inspector-tab-btn ${subTab === "steerable" ? "active" : ""}`}
            onClick={() => setSubTab("steerable")}
          >
            <ListOrdered className="size-4" />
            <span>Steerable</span>
            <span className="tab-counter">{report.steerable_models?.length ?? 0}</span>
          </button>
        )}
      </div>

      {/* Tab Contents */}
      <div className="inspector-tab-content">
        {/* TAB 1: SYSTEM PROMPT */}
        {subTab === "prompt" && (
          <div className="inspector-prompt-panel">
            <div className="prompt-toolbar">
              <div className="prompt-layer-pills">
                <button
                  type="button"
                  className={`layer-pill ${promptLayer === "composite" ? "active" : ""}`}
                  onClick={() => setPromptLayer("composite")}
                >
                  Composite (Effective Prompt)
                </button>
                <button
                  type="button"
                  className={`layer-pill ${promptLayer === "scaffold" ? "active" : ""}`}
                  onClick={() => setPromptLayer("scaffold")}
                >
                  Scaffold (OpenSandbox)
                </button>
                <button
                  type="button"
                  className={`layer-pill ${promptLayer === "custom" ? "active" : ""}`}
                  onClick={() => setPromptLayer("custom")}
                >
                  Custom Instructions
                </button>
              </div>

              <div className="prompt-actions">
                <span className="prompt-char-count">
                  {currentPromptText.length.toLocaleString()} characters
                </span>
                <button
                  type="button"
                  className="btn-secondary btn-sm"
                  onClick={() => handleCopyPrompt(currentPromptText)}
                >
                  {copiedPrompt ? (
                    <>
                      <Check className="size-3.5 text-emerald-400" />
                      <span>Copied!</span>
                    </>
                  ) : (
                    <>
                      <Copy className="size-3.5" />
                      <span>Copy Prompt</span>
                    </>
                  )}
                </button>
              </div>
            </div>

            <pre className="prompt-content-box">{currentPromptText}</pre>
          </div>
        )}

        {/* TAB 2: AVAILABLE TOOLS */}
        {subTab === "tools" && (
          <div className="inspector-tools-panel">
            <div className="tools-panel-header">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "12px" }}>
                <p className="tools-lead">
                  The agent has access to <strong>{report.tools.length} active tools</strong> registered
                  with the model. Operations targeting the filesystem or shell execute inside the
                  isolated OpenSandbox container.
                </p>
                <span
                  className={`todo-impl-badge ${
                    report.web_search === "none" ? "impl-none" : "impl-seamus"
                  }`}
                  title="Web Search Capability"
                >
                  web: {report.web_search || "duckduckgo"}
                </span>
              </div>
              {report.web_search === "none" && (
                <div className="text-xs text-zinc-500 italic mt-1">
                  Web search tools are disabled (<code>web_search: none</code>).
                </div>
              )}
            </div>

            {toolCategories.length > 2 && (
              <div className="tool-category-filters">
                {toolCategories.map((cat: string) => {
                  const count =
                    cat === "All"
                      ? report.tools.length
                      : report.tools.filter((t) =>
                          t.labels && t.labels.length > 0
                            ? t.labels.some((l) => l.title === cat)
                            : t.category === cat
                        ).length;
                  return (
                    <button
                      key={cat}
                      type="button"
                      className={`category-filter-btn ${selectedToolCategory === cat ? "active" : ""}`}
                      onClick={() => setSelectedToolCategory(cat)}
                    >
                      <span>{cat}</span>
                      <span className="category-count">({count})</span>
                    </button>
                  );
                })}
              </div>
            )}

            <div className="tools-grid">
              {filteredTools.map((tool: ToolInspectInfo) => {
                const isExpanded = !!expandedTools[tool.name];
                const isEnabled = tool.enabled !== false;
                const isToggling = !!togglingTools[tool.name];
                const paramKeys = Object.keys(tool.parameters?.properties || {});
                return (
                  <div
                    key={tool.name}
                    className={`tool-inspect-card ${isEnabled ? "" : "tool-card-disabled"}`}
                  >
                    <div className="tool-card-header">
                      <div className="tool-card-title-group">
                        <input
                          type="checkbox"
                          className="tool-enable-checkbox"
                          checked={isEnabled}
                          disabled={isToggling || readOnly}
                          onChange={() => void handleToggleTool(tool.name, !isEnabled)}
                          aria-label={`Enable ${tool.name}`}
                          title={isEnabled ? "Disable tool for next turn" : "Enable tool for next turn"}
                        />
                        {tool.backend === "web" ? (
                          <Globe className="size-4 text-emerald-400" />
                        ) : (
                          <Terminal className="size-4 text-sky-400" />
                        )}
                        <h4 className="tool-name">{tool.name}</h4>
                        {tool.labels && tool.labels.length > 0 ? (
                          tool.labels.map((lbl) => {
                            const hex = lbl.color.startsWith("#") ? lbl.color : `#${lbl.color}`;
                            return (
                              <span
                                key={lbl.title}
                                className="tool-label-badge"
                                style={{
                                  backgroundColor: `${hex}1a`,
                                  color: hex,
                                  borderColor: `${hex}40`,
                                }}
                              >
                                {lbl.title}
                              </span>
                            );
                          })
                        ) : (
                          <>
                            <span
                              className={`tool-backend-badge ${
                                tool.backend === "opensandbox"
                                  ? "backend-sandbox"
                                  : tool.backend === "web"
                                    ? "backend-web"
                                    : "backend-harness"
                              }`}
                            >
                              {tool.backend === "opensandbox"
                                ? "OpenSandbox"
                                : tool.backend === "web"
                                  ? "Web"
                                  : "Harness"}
                            </span>
                            {tool.category && (
                              <span className="tool-category-badge">
                                {tool.category}
                              </span>
                            )}
                          </>
                        )}
                      </div>

                      <button
                        type="button"
                        className="btn-tool-toggle"
                        onClick={() => toggleToolExpand(tool.name)}
                      >
                        <span>{isExpanded ? "Hide Schema" : "View Schema"}</span>
                        {isExpanded ? (
                          <ChevronDown className="size-3.5" />
                        ) : (
                          <ChevronRight className="size-3.5" />
                        )}
                      </button>
                    </div>

                    <p className="tool-description">{tool.description}</p>

                    {paramKeys.length > 0 && (
                      <div className="tool-params-preview">
                        <span className="param-label">Arguments:</span>
                        <div className="param-pills">
                          {paramKeys.map((k) => {
                            const isReq = (tool.parameters.required as string[] | undefined)?.includes(k);
                            return (
                              <span key={k} className={`param-pill ${isReq ? "req" : ""}`}>
                                {k}
                                {isReq && <span className="req-star">*</span>}
                              </span>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {isExpanded && (
                      <div className="tool-schema-expanded">
                        <div className="schema-title-bar">
                          <span>JSON Parameter Schema</span>
                          <button
                            type="button"
                            className="btn-copy-small"
                            onClick={() =>
                              handleCopyPrompt(JSON.stringify(tool.parameters, null, 2))
                            }
                            title="Copy schema JSON"
                          >
                            <Copy className="size-3" />
                            <span>Copy</span>
                          </button>
                        </div>
                        <pre className="schema-code">
                          <code>{JSON.stringify(tool.parameters, null, 2)}</code>
                        </pre>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* TAB: SKILLS */}
        {subTab === "skills" && (
          <div className="inspector-skills-panel">
            <div className="todos-panel-header">
              <div className="todos-setting-info">
                <span className="text-xs text-neutral-400 font-medium">Skills Implementation:</span>
                <span className={`todo-impl-badge impl-${report.skills_implementation || "seamus"}`}>
                  {report.skills_implementation || "seamus"}
                </span>
              </div>
              {report.skills && report.skills.length > 0 && (
                <span className="text-xs text-neutral-400">
                  {report.skills.filter((s) => s.loaded).length} loaded / {report.skills.filter((s) => s.active).length} active / {report.skills.length} discovered
                </span>
              )}
            </div>

            {!report.skills || report.skills.length === 0 ? (
              <div className="inspector-empty-state">
                <BookOpen className="size-8 text-neutral-500 mb-2" />
                {report.skills_implementation === "none" ? (
                  <>
                    <p>Skills discovery is disabled (<code>skills_implementation: none</code>).</p>
                    <span className="text-xs text-neutral-400">
                      Configure <code>skills_implementation</code> in session settings to enable filesystem skills.
                    </span>
                  </>
                ) : (
                  <>
                    <p>No skills discovered for this session.</p>
                    <span className="text-xs text-neutral-400">
                      Place <code>SKILL.md</code> files under <code>/workspace/skills/&lt;name&gt;/</code>,{" "}
                      <code>/workspace/.skills/&lt;name&gt;/</code>, or configured system skill directories.
                    </span>
                  </>
                )}
              </div>
            ) : (
              <div className="tools-grid">
                {report.skills.map((skill: SkillInspectInfo) => {
                  const skillKey = `${skill.sandbox_path}:${skill.name}`;
                  const isExpanded = !!expandedSkills[skillKey];
                  return (
                    <div
                      key={skillKey}
                      className={`tool-inspect-card ${!skill.active ? "skill-card-shadowed" : ""}`}
                    >
                      <div className="tool-card-header">
                        <div className="tool-card-title-group">
                          <BookOpen className="size-4 text-sky-400" />
                          <h4 className="tool-name">{skill.name}</h4>
                          <span className="tool-backend-badge backend-harness">
                            {skill.origin_layer}
                          </span>
                          <span
                            className={`tool-backend-badge ${
                              skill.active ? "backend-sandbox" : "skill-badge-shadowed"
                            }`}
                          >
                            {skill.active ? "Active" : "Shadowed"}
                          </span>
                          {skill.loaded && (
                            <span className="tool-backend-badge bg-sky-500/20 text-sky-400 border border-sky-500/30">
                              Loaded
                            </span>
                          )}
                        </div>

                        <button
                          type="button"
                          className="btn-tool-toggle"
                          onClick={() => toggleSkillExpand(skillKey)}
                        >
                          <span>{isExpanded ? "Hide Instructions" : "View Instructions"}</span>
                          {isExpanded ? (
                            <ChevronDown className="size-3.5" />
                          ) : (
                            <ChevronRight className="size-3.5" />
                          )}
                        </button>
                      </div>

                      {skill.description && (
                        <p className="tool-description">{skill.description}</p>
                      )}

                      <div className="tool-params-preview">
                        <span className="param-label">Sandbox Path:</span>
                        <code className="param-pill">{skill.sandbox_path}</code>
                        {skill.host_path && (
                          <>
                            <span className="param-label">Host Path:</span>
                            <code className="param-pill">{skill.host_path}</code>
                          </>
                        )}
                        {skill.allowed_tools && skill.allowed_tools.length > 0 && (
                          <>
                            <span className="param-label">Tools:</span>
                            {skill.allowed_tools.map((t) => (
                              <code key={t} className="param-pill">{t}</code>
                            ))}
                          </>
                        )}
                      </div>

                      {isExpanded && (
                        <div className="tool-schema-expanded">
                          <div className="schema-title-bar">
                            <span>SKILL.md Instructions</span>
                            <button
                              type="button"
                              className="btn-copy-small"
                              onClick={() => handleCopyPrompt(skill.content)}
                              title="Copy skill instructions"
                            >
                              <Copy className="size-3" />
                              <span>Copy</span>
                            </button>
                          </div>
                          <div className="skill-markdown-body">
                            <MarkdownRenderer
                              content={skill.content || "*(Empty skill instructions)*"}
                              variant="assistant"
                            />
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* TAB: PLANNING */}
        {subTab === "planning" && (
          <div className="inspector-todos-panel">
            <div className="todos-panel-header">
              <div className="todos-setting-info">
                <span className="text-xs text-neutral-400 font-medium">Planning Implementation:</span>
                <span className={`todo-impl-badge impl-${report.todo_implementation || "none"}`}>
                  {report.todo_implementation || "none"}
                </span>
              </div>
            </div>

            <div className="planning-section">
              <button
                type="button"
                className="planning-section-header"
                aria-expanded={todosOpen}
                onClick={() => togglePlanningSection("todos", todosPresent)}
              >
                <span className="planning-section-title">
                  {todosOpen ? (
                    <ChevronDown className="size-3.5" />
                  ) : (
                    <ChevronRight className="size-3.5" />
                  )}
                  <ListTodo className="size-4 text-sky-400" />
                  <span className="text-xs text-neutral-400 font-medium">Todos</span>
                </span>
                <span className="text-xs text-neutral-400">
                  {report.todos?.length ?? 0} item{(report.todos?.length ?? 0) === 1 ? "" : "s"}
                </span>
              </button>

              {todosOpen && (
                <div className="planning-section-body">
                  {!report.todos || report.todos.length === 0 ? (
                    <div className="inspector-empty-state">
                      <ListTodo className="size-8 text-neutral-500 mb-2" />
                      {report.todo_implementation === "none" ? (
                        <>
                          <p>
                            Task planning is disabled (<code>todo_implementation: none</code>).
                          </p>
                          <span className="text-xs text-neutral-400">
                            Configure <code>todo_implementation</code> in session settings to
                            enable planning tools.
                          </span>
                        </>
                      ) : report.todo_implementation === "deepagents" ? (
                        <>
                          <p>No active plan recorded for this thread yet.</p>
                          <span className="text-xs text-neutral-400">
                            When the agent creates or updates tasks using <code>write_todos</code>,
                            items will appear here.
                          </span>
                        </>
                      ) : (
                        <>
                          <p>No active plan recorded for this thread yet.</p>
                          <span className="text-xs text-neutral-400">
                            When the agent creates or updates plan tasks, items will appear here.
                          </span>
                        </>
                      )}
                    </div>
                  ) : (
                    <div className="todos-list">
                      {report.todos.map((todo, idx) => (
                        <div
                          key={idx}
                          className={`todo-item-card status-${todo.status}`}
                          style={todo.depth ? { marginLeft: `${todo.depth * 16}px` } : undefined}
                        >
                          <div className="todo-item-header">
                            <span className={`todo-status-badge status-${todo.status}`}>
                              {(todo.status === "completed" || todo.status === "done") && (
                                <CheckCircle2 className="size-3.5" />
                              )}
                              {(todo.status === "in_progress" || todo.status === "wip") && (
                                <Loader2 className="size-3.5 animate-spin" />
                              )}
                              {todo.status === "pending" && <AlertCircle className="size-3.5" />}
                              {todo.status === "abandoned" && <MinusCircle className="size-3.5" />}
                              <span>
                                {todo.status === "done"
                                  ? "DONE"
                                  : todo.status === "wip"
                                  ? "WIP"
                                  : todo.status === "pending"
                                  ? "TODO"
                                  : todo.status.toUpperCase()}
                              </span>
                            </span>
                            <div className="flex items-center gap-2">
                              {todo.id && (
                                <span className="font-mono text-[11px] text-neutral-400 bg-neutral-800 px-1.5 py-0.5 rounded border border-neutral-700">
                                  {todo.id}
                                </span>
                              )}
                              <span className="todo-index">{todo.path || `#${idx + 1}`}</span>
                            </div>
                          </div>
                          <div className="todo-content">{todo.content}</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="planning-section">
              <button
                type="button"
                className="planning-section-header"
                aria-expanded={planOpen}
                onClick={() => togglePlanningSection("plan", planDocument !== null)}
              >
                <span className="planning-section-title">
                  {planOpen ? (
                    <ChevronDown className="size-3.5" />
                  ) : (
                    <ChevronRight className="size-3.5" />
                  )}
                  <span className="text-xs text-neutral-400 font-medium">Plan Document</span>
                </span>
                <span className="plan-document-path">
                  {planDocument ? planDocument.path : "No plan document"}
                </span>
              </button>

              {planOpen && (
                <div className="planning-section-body">
                  {planDocument === null ? (
                    <div className="inspector-empty-state">
                      <FileCode className="size-8 text-neutral-500 mb-2" />
                      <p>No plan document exists for this session.</p>
                      <span className="text-xs text-neutral-400">
                        In <code>plan</code> and <code>make</code> modes the agent writes{" "}
                        <code>/workspace/plan.md</code>.
                      </span>
                    </div>
                  ) : planDocument.oversized ? (
                    <div className="plan-oversized-notice">
                      Plan document is too large to display (
                      {((planDocument.size_bytes ?? 0) / 1048576).toFixed(1)} MB). Open it in the
                      terminal to review it.
                    </div>
                  ) : planDocument.format === "markdown" ? (
                    <div className="plan-markdown-body">
                      <MarkdownRenderer content={planDocument.content ?? ""} variant="assistant" />
                    </div>
                  ) : (
                    <pre className="plan-text-body">{planDocument.content ?? ""}</pre>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {/* TAB 3: INFERENCE & RUNTIME */}
        {subTab === "inference" && (
          <div className="inspector-inference-panel">
            <div className="inference-grid">
              <div className="inference-card">
                <div className="card-header">
                  <Zap className="size-4 text-amber-400" />
                  <h4>Language Model</h4>
                </div>
                <div className="card-body">
                  {(report.inference.requires_model_identifier ??
                    (report.inference.provider ?? report.inference.format) !== "steerable") && (
                    <div className="property-row">
                      <span className="prop-name">Model Identifier</span>
                      <span className="prop-val highlight">
                        {report.inference.model_name}
                        {report.inference.model_url && (
                          <a
                            href={report.inference.model_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center ml-1.5 opacity-75 hover:opacity-100"
                            title={`Open ${report.inference.model_name} on provider`}
                            aria-label={`Open ${report.inference.model_name} on provider`}
                          >
                            <ExternalLink className="size-3.5" />
                          </a>
                        )}
                      </span>
                    </div>
                  )}
                  <div className="property-row">
                    <span className="prop-name">Provider</span>
                    <span className="prop-val">
                      {report.inference.provider ?? report.inference.format}
                    </span>
                  </div>
                  <div className="property-row">
                    <span className="prop-name">Modalities</span>
                    <span className="prop-val">
                      <ModalityBreakdown modalities={report.inference.modalities} />
                    </span>
                  </div>
                  <div className="property-row">
                    <span className="prop-name">Credential</span>
                    <span className="prop-val">
                      {report.inference.credential ? (
                        report.inference.credential.status === "ok" ? (
                          <span
                            className="badge-ok"
                            title={report.inference.credential.reason ?? undefined}
                          >
                            <ShieldCheck className="size-3.5 text-emerald-400" />
                            <span>
                              {report.inference.credential.id} ({report.inference.credential.type}, ok)
                            </span>
                          </span>
                        ) : (
                          <span
                            className="badge-warn"
                            title={report.inference.credential.reason ?? undefined}
                          >
                            <AlertCircle className="size-3.5 text-amber-400" />
                            <span>
                              {report.inference.credential.id} ({report.inference.credential.status})
                            </span>
                          </span>
                        )
                      ) : (
                        <span className="badge-warn">
                          <AlertCircle className="size-3.5 text-amber-400" />
                          <span>Not Configured</span>
                        </span>
                      )}
                    </span>
                  </div>
                  {report.native_git_shadow_warning && (
                    <div className="mt-2 p-2 rounded border border-amber-700/60 bg-amber-950/40 text-amber-200 text-xs">
                      {report.native_git_shadow_warning}
                    </div>
                  )}
                </div>
              </div>

              <div className="inference-card">
                <div className="card-header">
                  <FolderGit2 className="size-4 text-sky-400" />
                  <h4>Git & Storage Boundaries</h4>
                </div>
                <div className="card-body">
                  <div className="property-row">
                    <span className="prop-name">Gitea Repository</span>
                    <span className="prop-val">{report.git.repo_name}</span>
                  </div>
                  <div className="property-row">
                    <span className="prop-name">Active Session Branch</span>
                    <span className="prop-val highlight">{report.git.branch}</span>
                  </div>
                  <div className="property-row">
                    <span className="prop-name">Operational Directory</span>
                    <span className="prop-val code-pill">{report.workspace.operational_dir}</span>
                  </div>
                  <div className="property-row">
                    <span className="prop-name">Total Checkpoints</span>
                    <span className="prop-val">{report.history.checkpoint_step}</span>
                  </div>
                </div>
              </div>
            </div>

            {report.usage && (() => {
              const filterOpts = { includeDaemons, includeEstimates };
              const scopes = [
                {
                  label: "Thread",
                  totals: computeFilteredScopeTotals(report.usage.thread, filterOpts),
                },
                {
                  label: "Attempt chain (all attempts)",
                  totals: computeFilteredScopeTotals(report.usage.attempt_chain, filterOpts),
                },
                {
                  label: "Session",
                  totals: computeFilteredScopeTotals(report.usage.session, filterOpts),
                },
                {
                  label: "Daemons (subtotal)",
                  totals: computeFilteredScopeTotals(report.usage.daemons, {
                    includeDaemons: true,
                    includeEstimates,
                  }),
                },
                {
                  label: "Agent (active)",
                  totals: computeFilteredScopeTotals(report.usage.agent, filterOpts),
                },
                {
                  label: "Agent (incl. archived)",
                  totals: computeFilteredScopeTotals(
                    report.usage.agent_including_archived,
                    filterOpts
                  ),
                },
              ];
              const modelRows = computeFilteredByModel(report.usage.by_model, filterOpts);
              return (
                <div className="inference-card inspector-usage-card">
                  <div className="card-header inspector-usage-header">
                    <div className="inspector-usage-title">
                      <Cpu className="size-4 text-emerald-400" />
                      <h4>Usage &amp; Cost ({report.usage.currency || "USD"})</h4>
                    </div>
                    <div className="usage-toggles">
                      <label className="usage-toggle-label">
                        <input
                          type="checkbox"
                          checked={includeDaemons}
                          onChange={(e) => setIncludeDaemons(e.target.checked)}
                        />
                        <span>Include daemons</span>
                      </label>
                      <label className="usage-toggle-label">
                        <input
                          type="checkbox"
                          checked={includeEstimates}
                          onChange={(e) => setIncludeEstimates(e.target.checked)}
                        />
                        <span>Include estimates</span>
                      </label>
                    </div>
                  </div>
                  <div className="card-body">
                    <div className="usage-scope-grid">
                      {scopes.map((s) => (
                        <div key={s.label} className="usage-scope-tile">
                          <div className="usage-scope-label">{s.label}</div>
                          <div className="usage-scope-cost-row">
                            <span className="usage-scope-cost">
                              {formatCost(s.totals.cost_usd)}
                            </span>
                            <span className={`usage-provenance-badge source-${s.totals.provenance}`}>
                              {s.totals.provenance}
                            </span>
                          </div>
                          <div className="usage-scope-tokens">
                            {formatTokens(s.totals.input_tokens)} in /{" "}
                            {formatTokens(s.totals.output_tokens)} out ({s.totals.call_count} calls)
                          </div>
                          {(s.totals.cached_input_tokens > 0 || s.totals.reasoning_tokens > 0) && (
                            <div className="usage-scope-tokens-sub">
                              <span>
                                {formatTokens(s.totals.input_tokens - s.totals.cached_input_tokens)}{" "}
                                noncached
                              </span>
                              {s.totals.cached_input_tokens > 0 && (
                                <span>{formatTokens(s.totals.cached_input_tokens)} cached</span>
                              )}
                              {s.totals.reasoning_tokens > 0 && (
                                <span>{formatTokens(s.totals.reasoning_tokens)} reasoning</span>
                              )}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>

                    {modelRows.length > 0 ? (
                      <div className="usage-model-table-wrap">
                        <table className="usage-model-table">
                          <thead>
                            <tr>
                              <th>Model</th>
                              <th>Role</th>
                              <th>Calls</th>
                              <th>Input</th>
                              <th>Output</th>
                              <th>Cost</th>
                              <th>Source</th>
                            </tr>
                          </thead>
                          <tbody>
                            {modelRows.map((row) => (
                              <tr key={`${row.model}:${row.role}`}>
                                <td className="usage-model-name">{row.model}</td>
                                <td>{row.role}</td>
                                <td>{row.call_count}</td>
                                <td>{formatTokens(row.input_tokens)}</td>
                                <td>{formatTokens(row.output_tokens)}</td>
                                <td>{formatCost(row.cost_usd)}</td>
                                <td>
                                  <span className={`usage-provenance-badge source-${row.provenance}`}>
                                    {row.provenance}
                                  </span>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <div className="usage-empty-hint">
                        No LLM usage recorded for this session yet.
                      </div>
                    )}
                  </div>
                </div>
              );
            })()}

            {report.budget && (
              <div className="inference-card inspector-budget-card" data-testid="inspector-budget-card">
                <div className="card-header inspector-usage-header">
                  <div className="inspector-usage-title">
                    <ShieldCheck className="size-4 text-amber-400" />
                    <h4>
                      Spend Budgets
                      {report.budget.disabled && (
                        <span className="budget-state-pill state-disabled">disabled</span>
                      )}
                      {report.budget.exhausted && (
                        <span className="budget-state-pill state-latched">exhausted</span>
                      )}
                    </h4>
                  </div>
                  <div className="usage-toggles">
                    <button
                      type="button"
                      className="config-clear-btn"
                      disabled={budgetBusy}
                      onClick={() => void handleBudgetMutation(resetSessionBudget)}
                    >
                      Reset
                    </button>
                    <button
                      type="button"
                      className="config-clear-btn"
                      disabled={budgetBusy}
                      onClick={() => void handleBudgetMutation(disableSessionBudget)}
                    >
                      Disable
                    </button>
                  </div>
                </div>
                <div className="card-body inspector-budget-body">
                  {report.budget.rules.length === 0 ? (
                    <div className="usage-empty-hint">No budget rules configured.</div>
                  ) : (
                    <div className="inspector-budget-rules">
                      {report.budget.rules.map((rule) => {
                        const pct = Math.round(Math.max(0, rule.fraction) * 100);
                        return (
                          <div
                            key={rule.rule_id}
                            className={`inspector-budget-rule ${
                              rule.latched ? "rule-latched" : ""
                            }`}
                          >
                            <div className="inspector-budget-rule-head">
                              <span className="inspector-budget-rule-scope">
                                {rule.scope}
                                {rule.mode ? `/${rule.mode}` : ""}
                                <code>{rule.rule_id}</code>
                              </span>
                              <span className="inspector-budget-rule-amounts">
                                {rule.counter.toLocaleString()} / {rule.limit.toLocaleString()}{" "}
                                {rule.unit} ({pct}%)
                              </span>
                            </div>
                            <div className="health-score-bar-track">
                              <div
                                className={`health-score-bar-fill status-${
                                  rule.latched ? "paused" : pct >= 80 ? "degraded" : "healthy"
                                }`}
                                style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
                              />
                            </div>
                            <div className="inspector-budget-rule-meta">
                              <span>
                                thresholds fired:{" "}
                                {rule.thresholds_fired.length > 0
                                  ? rule.thresholds_fired
                                      .map((t) => `${Math.round(t * 100)}%`)
                                      .join(", ")
                                  : "none"}
                              </span>
                              {rule.suspended && <span>suspended</span>}
                              {rule.latched && <span>exhausted</span>}
                              <button
                                type="button"
                                className="config-clear-btn"
                                disabled={budgetBusy}
                                onClick={() =>
                                  void handleBudgetMutation((a, s) =>
                                    extendSessionBudget(a, s, {
                                      rule_id: rule.rule_id,
                                      ...(rule.unit === "usd"
                                        ? { usd_limit: rule.limit * 2 }
                                        : { token_limit: Math.round(rule.limit * 2) }),
                                    })
                                  )
                                }
                              >
                                Extend 2x
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                  <div className="inspector-budget-footer">
                    <span>
                      Total spend ${(report.budget.spend_total_usd ?? 0).toFixed(2)}
                      {report.budget.allowance_offset_usd > 0 &&
                        ` · allowance offset $${report.budget.allowance_offset_usd.toFixed(2)}`}
                    </span>
                    <span>
                      policy: {report.budget.on_exhausted} · when over:{" "}
                      {report.budget.when_over_budget}
                    </span>
                    {report.budget.unavailable_cost_calls > 0 && (
                      <span className="budget-unavailable-hint">
                        {report.budget.unavailable_cost_calls} call(s) without resolvable cost
                      </span>
                    )}
                  </div>
                </div>
              </div>
            )}


            {report.attempts && report.attempts.length > 0 && (
              <div className="inference-card">
                <div className="card-header">
                  <ListOrdered className="size-4 text-emerald-400" />
                  <h4>Execution Attempts ({report.attempt_count ?? report.attempts.length})</h4>
                </div>
                <div className="card-body inspector-attempts-list">
                  {report.attempts.map((att) => {
                    const isHead = report.head_attempt_id === att.id;
                    return (
                      <div
                        key={att.id}
                        className={`inspector-attempt-row status-${att.status.toLowerCase()}`}
                      >
                        <div className="inspector-attempt-header">
                          <span className="inspector-attempt-title">
                            Attempt #{att.index} ({att.trigger})
                            {isHead && <span className="inspector-attempt-head-tag">head</span>}
                          </span>
                          <span className={`inspector-attempt-status status-${att.status.toLowerCase()}`}>
                            {att.status}
                          </span>
                        </div>
                        {att.trigger_reason && (
                          <div className="inspector-attempt-detail">
                            Trigger: {att.trigger_reason}
                          </div>
                        )}
                        {att.failure_reason && (
                          <div className="inspector-attempt-failure">
                            Failure: {att.failure_reason}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {/* TAB: HEALTH */}
        {subTab === "health" && (
          <div className="inspector-health-panel" data-testid="inspector-health-panel">
            {report.health ? (
              <>
                <div className="inference-card">
                  <div className="card-header">
                    <HeartPulse className="size-4 text-emerald-400" />
                    <h4>Session Health &amp; Recovery Mode</h4>
                  </div>
                  <div className="card-body">
                    <div className="health-inspector-score-row">
                      <div className="health-inspector-score-meta">
                        <span className="health-inspector-score-num">{report.health.score}/100</span>
                        <span className={`health-outcome-pill outcome-${report.health.status}`}>
                          {report.health.status}
                        </span>
                      </div>
                      <div
                        className="health-inspector-mode-group"
                        role="group"
                        aria-label="Session Health Mode"
                        hidden={readOnly}
                      >
                        {(
                          [
                            { id: "observe", label: "Observe only" },
                            { id: "active", label: "Active" },
                            { id: "off", label: "Off" },
                          ] as const
                        ).map((opt) => (
                          <button
                            key={opt.id}
                            type="button"
                            className={`layer-pill ${report.health?.mode === opt.id ? "active" : ""}`}
                            disabled={healthBusy}
                            onClick={() => void handleSetHealthMode(opt.id)}
                          >
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="health-score-bar-track">
                      <div
                        className={`health-score-bar-fill status-${report.health.status}`}
                        style={{ width: `${Math.max(0, Math.min(100, report.health.score))}%` }}
                      />
                    </div>
                  </div>
                </div>

                <div className="inference-card">
                  <div className="card-header">
                    <RotateCcw className="size-4 text-sky-400" />
                    <h4>Sampling Seed &amp; Recovery Budgets</h4>
                  </div>
                  <div className="card-body">
                    <div className="health-kv-grid">
                      <div className="health-kv">
                        <span className="health-kv-label">Resample Counter (k)</span>
                        <code>{report.health.resample_k}</code>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">Derived Seed</span>
                        <code>
                          {report.health.effective_seed !== null &&
                          report.health.effective_seed !== undefined
                            ? String(report.health.effective_seed)
                            : "disabled"}
                        </code>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">Provider Seed Support</span>
                        <span>{report.health.seed_supported ? "Supported" : "Unsupported (auto-disabled)"}</span>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">Interventions (Attempt)</span>
                        <span>
                          {report.health.interventions_this_attempt} /{" "}
                          {report.health.max_interventions_per_attempt}
                        </span>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">Reseed Forks (Session)</span>
                        <span>
                          {report.health.reseed_forks_this_session} /{" "}
                          {report.health.max_reseed_forks_per_session}
                        </span>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">Transient Retries (Session)</span>
                        <span>
                          {report.health.transient_retries_this_session ?? 0} /{" "}
                          {report.health.max_transient_retries ?? 2}
                        </span>
                      </div>
                      <div className="health-kv">
                        <span className="health-kv-label">LLM Judge Calls (Session)</span>
                        <span>
                          {report.health.judge_interventions_this_session ?? 0} /{" "}
                          {report.health.max_judge_interventions_per_session ?? 3}
                        </span>
                      </div>
                    </div>
                    {!readOnly && (
                      <div className="mt-3">
                        <button
                          type="button"
                          className="btn-secondary btn-sm"
                          disabled={healthBusy || report.status === "AWAITING_LLM" || report.status === "EXECUTING_TOOL"}
                          onClick={() => void handleManualReseed()}
                        >
                          <RotateCcw className="size-3.5" />
                          <span>Reseed &amp; Retry from Clean Point</span>
                        </button>
                      </div>
                    )}
                  </div>
                </div>

                {(report.health.active_guidance_notes.length > 0 ||
                  report.health.temporary_disabled_tools.length > 0) && (
                  <div className="inference-card">
                    <div className="card-header">
                      <ShieldCheck className="size-4 text-amber-400" />
                      <h4>Active Mid-Flight Interventions</h4>
                    </div>
                    <div className="card-body">
                      {report.health.temporary_disabled_tools.length > 0 && (
                        <div className="mb-3">
                          <div className="health-detail-label mb-1">Temporarily Disabled Tools:</div>
                          <div className="flex flex-wrap gap-2">
                            {report.health.temporary_disabled_tools.map((toolName) => (
                              <span key={toolName} className="health-ban-chip">
                                <code>{toolName}</code>
                                {!readOnly && (
                                  <button
                                    type="button"
                                    className="health-ban-lift-btn"
                                    disabled={healthBusy}
                                    onClick={() => void handleLiftToolBan(toolName)}
                                  >
                                    Lift ban
                                  </button>
                                )}
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                      {report.health.active_guidance_notes.length > 0 && (
                        <div>
                          <div className="flex items-center justify-between mb-1">
                            <span className="health-detail-label">
                              Active health directives:
                            </span>
                            {!readOnly && (
                              <button
                                type="button"
                                className="config-clear-btn"
                                disabled={healthBusy}
                                onClick={() => void handleClearHealthGuidance()}
                              >
                                Clear guidance
                              </button>
                            )}
                          </div>
                          <ul className="health-guidance-list">
                            {report.health.active_guidance_notes.map((note, idx) => (
                              <li key={idx} className="health-guidance-item">
                                {note}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  </div>
                )}

                <div className="inference-card">
                  <div className="card-header">
                    <ListOrdered className="size-4 text-zinc-300" />
                    <h4>Recent Health Triggers &amp; Fixes ({report.health.incidents.length})</h4>
                  </div>
                  <div className="card-body">
                    {report.health.incidents.length === 0 ? (
                      <div className="usage-empty-hint">
                        No health signals or interventions recorded in this attempt yet.
                      </div>
                    ) : (
                      <ul className="health-incident-list">
                        {[...report.health.incidents].reverse().map((inc, idx) => {
                          const evType = String(inc.type || "");
                          const summary = String(inc.summary || evType);
                          const statusTag = String(inc.status || inc.severity || "");
                          return (
                            <li key={String(inc.id || idx)} className="health-incident-row">
                              <span className="health-incident-type">{evType}</span>
                              <span className="health-incident-summary">{summary}</span>
                              {statusTag && (
                                <span className={`health-outcome-pill outcome-${statusTag}`}>
                                  {statusTag}
                                </span>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                </div>
              </>
            ) : (
              <div className="usage-empty-hint">Health report unavailable.</div>
            )}
          </div>
        )}

        {/* TAB: CHAT SUPERVISION */}
        {subTab === "chat-supervision" && report.chat_supervision && (
          <div className="inspector-health-panel" data-testid="inspector-chat-supervision-panel">
            <div className="inference-card">
              <div className="card-header">
                <Radar className="size-4 text-sky-400" />
                <h4>Chat Goal Anchor</h4>
              </div>
              <div className="card-body">
                <pre className="prompt-content-box" data-testid="chat-supervision-prompt">
                  {report.chat_supervision.prompt || "(no supervisor prompt yet)"}
                </pre>
              </div>
            </div>

            <div className="inference-card">
              <div className="card-header">
                <ListTodo className="size-4 text-emerald-400" />
                <h4>Prompt Prep Checkpoint</h4>
              </div>
              <div className="card-body">
                <div className="health-kv-grid">
                  <div className="health-kv">
                    <span className="health-kv-label">Status</span>
                    <code>{report.chat_supervision.status ?? "—"}</code>
                  </div>
                  <div className="health-kv">
                    <span className="health-kv-label">Next Check</span>
                    <code>{report.chat_supervision.next_check ?? "—"}</code>
                  </div>
                  <div className="health-kv">
                    <span className="health-kv-label">Adjustment</span>
                    <code>{report.chat_supervision.adjustment_pct ?? 0}%</code>
                  </div>
                  <div className="health-kv">
                    <span className="health-kv-label">Preparation Inferences</span>
                    <code>{report.chat_supervision.prep_inference_count ?? "—"}</code>
                  </div>
                </div>
                <div className="health-kv-grid">
                  <div className="health-kv">
                    <span className="health-kv-label">Goal Summary</span>
                    <code>{report.chat_supervision.goal_summary || "—"}</code>
                  </div>
                  <div className="health-kv">
                    <span className="health-kv-label">Change Reason</span>
                    <code>{report.chat_supervision.change_reason || "—"}</code>
                  </div>
                </div>
              </div>
            </div>

            <div className="inference-card">
              <div className="card-header">
                <ShieldCheck className="size-4 text-amber-400" />
                <h4>Latest Supervision Checkpoint</h4>
              </div>
              <div className="card-body">
                <div className="health-kv-grid">
                  <div className="health-kv">
                    <span className="health-kv-label">Assessment</span>
                    <code>{report.chat_supervision.assessment ?? "—"}</code>
                  </div>
                  <div className="health-kv">
                    <span className="health-kv-label">Inference Count</span>
                    <code>{report.chat_supervision.inference_count ?? 0}</code>
                  </div>
                </div>
                <div className="health-kv-grid">
                  <div className="health-kv">
                    <span className="health-kv-label">Issue Summary</span>
                    <code>{report.chat_supervision.issue_summary || "—"}</code>
                  </div>
                </div>
                <pre className="prompt-content-box" data-testid="chat-supervision-directive">
                  {report.chat_supervision.last_directive || "(no directive emitted)"}
                </pre>
              </div>
            </div>
          </div>
        )}

        {/* TAB: OCI / DOCKER */}
        {subTab === "oci" && (
          <OciInspector agentId={agentId} sessionId={sessionId} source={source} />
        )}

        {/* TAB: STEERABLE MODELS */}
        {subTab === "steerable" && (
          <SteerableInspector
            agentId={agentId}
            sessionId={sessionId}
            instances={report.steerable_models ?? []}
            onChanged={() => fetchReport(true)}
          />
        )}

        {/* TAB 5: WORKSPACE FILES */}
        {subTab === "workspace" && (
          <div className="inspector-workspace-panel">
            <div className="workspace-panel-header">
              <p>
                Files tracked under <code>{report.workspace.operational_dir}</code> (backed by Git{" "}
                <code>data/</code> on branch <code>{report.git.branch}</code>):
              </p>
            </div>

            {report.workspace.files.length === 0 ? (
              <div className="workspace-empty">
                <FolderOpen className="size-8 text-slate-500" />
                <p>No project files created in {report.workspace.operational_dir} yet.</p>
              </div>
            ) : (
              <ul className="workspace-files-list">
                {report.workspace.files.map((file) => (
                  <li key={file} className="workspace-file-item">
                    <FileCode className="size-4 text-sky-400" />
                    <span className="file-path">{file}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
