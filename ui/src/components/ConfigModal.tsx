import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Code, Save, Sliders, Wand2, X } from "lucide-react";
import type { AgentConfig } from "../api/types";
import { ConfigCard } from "./config/ConfigCard";
import { DaemonsSection } from "./config/DaemonsSection";
import { DisabledToolsCard } from "./config/DisabledToolsCard";
import { EnvironmentContextSection } from "./config/EnvironmentContextSection";
import { HarnessBehaviorSection } from "./config/HarnessBehaviorSection";
import { BudgetSection } from "./config/BudgetSection";
import { HealthSection } from "./config/HealthSection";
import { ModelInferenceSection } from "./config/ModelInferenceSection";
import { SteerableConfigCard } from "./config/SteerableConfigCard";
import { validateConfigDraft } from "./config/validation";

type CardId =
  | "model"
  | "harness"
  | "environment"
  | "daemons"
  | "health"
  | "budget"
  | "disabledTools"
  | "steerable";

const DEFAULT_EXPANDED_CARDS: Record<CardId, boolean> = {
  model: true,
  harness: true,
  environment: false,
  daemons: false,
  health: false,
  budget: false,
  disabledTools: false,
  steerable: false,
};

const STORAGE_KEY_PREFIX = "seamus_config_cards:";

function loadExpandedCards(uiScopeKey: string): Record<CardId, boolean> {
  try {
    const raw = localStorage.getItem(`${STORAGE_KEY_PREFIX}${uiScopeKey}`);
    if (!raw) return { ...DEFAULT_EXPANDED_CARDS };
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_EXPANDED_CARDS };
    const next = { ...DEFAULT_EXPANDED_CARDS };
    for (const key of Object.keys(DEFAULT_EXPANDED_CARDS) as CardId[]) {
      if (typeof parsed[key] === "boolean") {
        next[key] = parsed[key];
      }
    }
    return next;
  } catch {
    return { ...DEFAULT_EXPANDED_CARDS };
  }
}

function saveExpandedCards(uiScopeKey: string, state: Record<CardId, boolean>): void {
  try {
    localStorage.setItem(`${STORAGE_KEY_PREFIX}${uiScopeKey}`, JSON.stringify(state));
  } catch {
    // Ignore storage quota or disabled storage errors
  }
}

interface ConfigModalProps {
  title: string;
  initialConfig: AgentConfig;
  isOpen: boolean;
  uiScopeKey?: string;
  onClose: () => void;
  onSave: (updatedConfig: AgentConfig) => Promise<void>;
  canNavigateToInspector?: boolean;
  onNavigateToInspector?: (subTab: "tools" | "steerable") => void;
}

export function ConfigModal({
  title,
  initialConfig,
  isOpen,
  uiScopeKey = "template",
  onClose,
  onSave,
  canNavigateToInspector = false,
  onNavigateToInspector,
}: ConfigModalProps) {
  const [mode, setMode] = useState<"form" | "json">("form");
  const [jsonText, setJsonText] = useState<string>("");
  const [expandedCards, setExpandedCards] = useState<Record<CardId, boolean>>(() =>
    loadExpandedCards(uiScopeKey)
  );
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);

  const cardRefs = useRef<Partial<Record<CardId, HTMLElement | null>>>({});

  useEffect(() => {
    if (isOpen) {
      setJsonText(JSON.stringify(initialConfig, null, 2));
      setExpandedCards(loadExpandedCards(uiScopeKey));
      setError(null);
      setSuccess(false);
    }
  }, [isOpen, initialConfig, uiScopeKey]);

  const parsedDraft = useMemo<Record<string, any> | null>(() => {
    try {
      const obj = JSON.parse(jsonText);
      return obj && typeof obj === "object" ? obj : null;
    } catch {
      return null;
    }
  }, [jsonText]);

  if (!isOpen) return null;

  const updateDraft = (updater: (draft: Record<string, any>) => void) => {
    const base = parsedDraft
      ? JSON.parse(JSON.stringify(parsedDraft))
      : JSON.parse(JSON.stringify(initialConfig));
    if (!base.inference || typeof base.inference !== "object") {
      base.inference = {
        provider: "openrouter",
        credential: "openrouter",
      };
    }
    updater(base);
    setJsonText(JSON.stringify(base, null, 2));
    setError(null);
  };

  const handleModeSwitch = (targetMode: "form" | "json") => {
    if (targetMode === "form" && !parsedDraft) {
      setError("Fix JSON syntax errors before switching to Form view.");
      return;
    }
    setError(null);
    setMode(targetMode);
  };

  const handleFormat = () => {
    try {
      const parsed = JSON.parse(jsonText);
      setJsonText(JSON.stringify(parsed, null, 2));
      setError(null);
    } catch (err: any) {
      setError(`Cannot format: ${err.message}`);
    }
  };

  const handleSave = async () => {
    setError(null);
    let parsed: any;
    try {
      parsed = JSON.parse(jsonText);
    } catch (err: any) {
      setError(`Invalid JSON syntax: ${err.message}`);
      return;
    }

    const validationError = validateConfigDraft(parsed);
    if (validationError) {
      setError(validationError);
      return;
    }

    setSaving(true);
    try {
      await onSave(parsed as AgentConfig);
      setSuccess(true);
      setTimeout(() => {
        onClose();
      }, 700);
    } catch (err: any) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const updateExpandedCards = (
    updater: (prev: Record<CardId, boolean>) => Record<CardId, boolean>
  ) => {
    setExpandedCards((prev) => {
      const next = updater(prev);
      saveExpandedCards(uiScopeKey, next);
      return next;
    });
  };

  const toggleCard = (id: CardId) => {
    updateExpandedCards((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const jumpToCard = (id: CardId) => {
    updateExpandedCards((prev) => ({ ...prev, [id]: true }));
    cardRefs.current[id]?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  };

  const setAllCards = (expanded: boolean) => {
    updateExpandedCards(() => ({
      model: expanded,
      harness: expanded,
      environment: expanded,
      daemons: expanded,
      health: expanded,
      budget: expanded,
      disabledTools: expanded,
      steerable: expanded,
    }));
  };

  const draft = parsedDraft ?? initialConfig;
  const currentModel = draft.model_name ?? initialConfig.model_name ?? "";
  const currentFormat =
    draft.inference?.provider ??
    draft.inference?.format ??
    initialConfig.inference?.provider ??
    initialConfig.inference?.format ??
    "openrouter";
  const currentMode = draft.mode ?? initialConfig.mode ?? "plan";
  const repoCount = Array.isArray(draft.repositories) ? draft.repositories.length : 0;
  const rulesCount = Array.isArray(draft.rules_patterns) ? draft.rules_patterns.length : 0;
  const namingEnabled = (draft.daemons?.naming ?? initialConfig.daemons?.naming)?.enabled ?? true;
  const prDescEnabled =
    (draft.daemons?.pr_description ?? initialConfig.daemons?.pr_description)?.enabled ?? true;
  const healthMode = (draft.health ?? initialConfig.health)?.mode ?? "observe";
  const judgeEnabled =
    (draft.health?.judge ?? initialConfig.health?.judge)?.enabled ?? true;
  const budgetRules: unknown[] = Array.isArray(
    (draft.budget ?? initialConfig.budget)?.rules
  )
    ? ((draft.budget ?? initialConfig.budget)?.rules as unknown[])
    : [];
  const budgetOnExhausted =
    (draft.budget ?? initialConfig.budget)?.on_exhausted ?? "pause";
  const disabledTools: string[] = Array.isArray(draft.disabled_tools)
    ? draft.disabled_tools
    : Array.isArray(initialConfig.disabled_tools)
      ? initialConfig.disabled_tools
      : [];
  const showSteerableCard =
    currentFormat === "steerable" || Boolean(draft.inference?.steerable);

  const overviewItems: Array<{
    id: CardId;
    label: string;
    summary: string;
    readOnly?: boolean;
  }> = [
    {
      id: "model",
      label: "Model & Inference",
      summary: `${currentFormat} · ${currentModel || "unset"}`,
    },
    {
      id: "harness",
      label: "Harness & Behavior",
      summary: `mode: ${currentMode}`,
    },
    {
      id: "environment",
      label: "Environment & Context",
      summary: `${repoCount} repos · ${rulesCount} rules`,
    },
    {
      id: "daemons",
      label: "Background Daemons",
      summary: `Naming ${namingEnabled ? "on" : "off"} · PR ${prDescEnabled ? "on" : "off"}`,
    },
    {
      id: "health",
      label: "Session Health",
      summary: `${healthMode} · judge ${judgeEnabled ? "on" : "off"}`,
    },
    {
      id: "budget",
      label: "Spend Budgets",
      summary:
        budgetRules.length > 0
          ? `${budgetRules.length} rule${budgetRules.length === 1 ? "" : "s"} · ${budgetOnExhausted}`
          : "none",
    },
    {
      id: "disabledTools",
      label: "Disabled Tools",
      summary: disabledTools.length > 0 ? `${disabledTools.length} disabled` : "none",
      readOnly: true,
    },
    ...(showSteerableCard
      ? [
          {
            id: "steerable" as const,
            label: "Steerable Model",
            summary: draft.inference?.steerable?.empty_queue_strategy ?? "wait",
            readOnly: true,
          },
        ]
      : []),
  ];

  return (
    <div className="modal-backdrop">
      <div className="modal-panel">
        <div className="modal-header">
          <div className="modal-title">
            {mode === "form" ? (
              <Sliders className="size-5 text-sky-400" />
            ) : (
              <Code className="size-5 text-sky-400" />
            )}
            <h3>{title}</h3>
          </div>
          <div className="config-mode-tabs">
            <button
              type="button"
              className={`config-mode-tab ${mode === "form" ? "active" : ""}`}
              onClick={() => handleModeSwitch("form")}
            >
              <Sliders className="size-3.5" />
              <span>Form</span>
            </button>
            <button
              type="button"
              className={`config-mode-tab ${mode === "json" ? "active" : ""}`}
              onClick={() => handleModeSwitch("json")}
            >
              <Code className="size-3.5" />
              <span>Raw JSON</span>
            </button>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} title="Close">
            <X className="size-5" />
          </button>
        </div>

        <div className="modal-body">
          {mode === "form" && parsedDraft ? (
            <div className="config-cards-layout">
              <nav className="config-overview" aria-label="Configuration sections overview">
                <div className="config-overview-header">
                  <span className="config-overview-title">Sections</span>
                  <div className="config-overview-controls">
                    <button
                      type="button"
                      className="config-overview-action"
                      onClick={() => setAllCards(true)}
                    >
                      Expand all
                    </button>
                    <button
                      type="button"
                      className="config-overview-action"
                      onClick={() => setAllCards(false)}
                    >
                      Collapse all
                    </button>
                  </div>
                </div>
                <div className="config-overview-pills">
                  {overviewItems.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={`config-overview-pill ${
                        expandedCards[item.id] ? "expanded" : ""
                      } ${item.readOnly ? "readonly" : ""}`}
                      onClick={() => jumpToCard(item.id)}
                    >
                      <span className="config-overview-pill-label">{item.label}</span>
                      <span className="config-overview-pill-summary">{item.summary}</span>
                    </button>
                  ))}
                </div>
              </nav>

              <div className="config-cards-stack">
                <ConfigCard
                  id="model"
                  title="Model & Inference"
                  summary={
                    currentFormat === "steerable"
                      ? currentFormat
                      : `${currentFormat} · ${currentModel || "unset"}`
                  }
                  isExpanded={expandedCards.model}
                  onToggle={() => toggleCard("model")}
                  cardRef={(el) => {
                    cardRefs.current.model = el;
                  }}
                >
                  <ModelInferenceSection
                    draft={parsedDraft}
                    initialConfig={initialConfig}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>

                <ConfigCard
                  id="harness"
                  title="Harness & Behavior"
                  summary={`mode: ${currentMode}`}
                  isExpanded={expandedCards.harness}
                  onToggle={() => toggleCard("harness")}
                  cardRef={(el) => {
                    cardRefs.current.harness = el;
                  }}
                >
                  <HarnessBehaviorSection
                    draft={parsedDraft}
                    initialConfig={initialConfig}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>

                <ConfigCard
                  id="environment"
                  title="Environment & Context"
                  summary={`${repoCount} repos · ${rulesCount} rules`}
                  isExpanded={expandedCards.environment}
                  onToggle={() => toggleCard("environment")}
                  cardRef={(el) => {
                    cardRefs.current.environment = el;
                  }}
                >
                  <EnvironmentContextSection
                    draft={parsedDraft}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>

                <ConfigCard
                  id="daemons"
                  title="Background Daemons"
                  summary={`Naming ${namingEnabled ? "on" : "off"} · PR ${prDescEnabled ? "on" : "off"}`}
                  isExpanded={expandedCards.daemons}
                  onToggle={() => toggleCard("daemons")}
                  cardRef={(el) => {
                    cardRefs.current.daemons = el;
                  }}
                >
                  <DaemonsSection
                    draft={parsedDraft}
                    initialConfig={initialConfig}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>

                <ConfigCard
                  id="health"
                  title="Session Health & Recovery"
                  summary={`${healthMode} · judge ${judgeEnabled ? "on" : "off"}`}
                  isExpanded={expandedCards.health}
                  onToggle={() => toggleCard("health")}
                  cardRef={(el) => {
                    cardRefs.current.health = el;
                  }}
                >
                  <HealthSection
                    draft={parsedDraft}
                    initialConfig={initialConfig}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>

                <ConfigCard
                  id="budget"
                  title="Spend Budgets"
                  summary={
                    budgetRules.length > 0
                      ? `${budgetRules.length} rule${budgetRules.length === 1 ? "" : "s"} · ${budgetOnExhausted}`
                      : "No rules configured"
                  }
                  isExpanded={expandedCards.budget}
                  onToggle={() => toggleCard("budget")}
                  cardRef={(el) => {
                    cardRefs.current.budget = el;
                  }}
                >
                  <BudgetSection
                    draft={parsedDraft}
                    initialConfig={initialConfig}
                    updateDraft={updateDraft}
                  />
                </ConfigCard>


                <ConfigCard
                  id="disabledTools"
                  title="Disabled Tools"
                  summary={
                    disabledTools.length > 0
                      ? `${disabledTools.length} disabled`
                      : "All enabled"
                  }
                  readOnly
                  isExpanded={expandedCards.disabledTools}
                  onToggle={() => toggleCard("disabledTools")}
                  cardRef={(el) => {
                    cardRefs.current.disabledTools = el;
                  }}
                >
                  <DisabledToolsCard
                    disabledTools={disabledTools}
                    canNavigateToInspector={canNavigateToInspector}
                    onNavigateToInspector={
                      onNavigateToInspector
                        ? () => onNavigateToInspector("tools")
                        : undefined
                    }
                  />
                </ConfigCard>

                {showSteerableCard && (
                  <ConfigCard
                    id="steerable"
                    title="Steerable Model Settings"
                    summary={
                      parsedDraft.inference?.steerable?.empty_queue_strategy ?? "wait"
                    }
                    readOnly
                    isExpanded={expandedCards.steerable}
                    onToggle={() => toggleCard("steerable")}
                    cardRef={(el) => {
                      cardRefs.current.steerable = el;
                    }}
                  >
                    <SteerableConfigCard
                      steerable={parsedDraft.inference?.steerable}
                      canNavigateToInspector={canNavigateToInspector}
                      onNavigateToInspector={
                        onNavigateToInspector
                          ? () => onNavigateToInspector("steerable")
                          : undefined
                      }
                    />
                  </ConfigCard>
                )}
              </div>
            </div>
          ) : (
            <>
              <p className="modal-description">
                Edit the raw JSON configuration below. Fields such as <code>credential</code> can be
                set to <code>null</code> to clear or delete their values.
              </p>

              <div className="editor-wrapper">
                <textarea
                  className="json-textarea"
                  value={jsonText}
                  onChange={(e) => {
                    setJsonText(e.target.value);
                    setError(null);
                  }}
                  spellCheck={false}
                  rows={14}
                />
              </div>
            </>
          )}

          {error && <div className="alert-error">{error}</div>}
          {success && (
            <div className="alert-success">
              <Check className="size-4" />
              <span>Configuration saved successfully!</span>
            </div>
          )}
        </div>

        <div className="modal-footer">
          {mode === "json" ? (
            <button
              type="button"
              className="btn-secondary"
              onClick={handleFormat}
              title="Format and indent JSON"
            >
              <Wand2 className="size-4" />
              <span>Format JSON</span>
            </button>
          ) : (
            <div />
          )}

          <div className="footer-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={saving}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={handleSave}
              disabled={saving}
            >
              <Save className="size-4" />
              <span>{saving ? "Saving..." : "Save Configuration"}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
