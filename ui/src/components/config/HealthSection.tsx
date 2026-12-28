import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type {
  AgentConfig,
  HealthJudgeConfig,
  HealthMode,
  SessionHealthConfig,
} from "../../api/types";
import { InferenceProviderFields } from "./InferenceProviderFields";
import { AUTOCONTINUE_MODEL_PRESETS } from "./presets";

interface HealthSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

const DEFAULT_JUDGE: Required<Omit<HealthJudgeConfig, "provider">> & {
  provider: null;
} = {
  enabled: true,
  provider: null,
  model: "openai/gpt-oss-120b",
  max_judge_interventions_per_session: 3,
  invoke_on_ambiguous_error: true,
  invoke_before_pause: true,
};

const DEFAULT_HEALTH: Required<Omit<SessionHealthConfig, "judge">> = {
  mode: "observe",
  transient_backoff: true,
  auto_continue_empty_turn: true,
  loop_detection: true,
  stagnation_detection: true,
  allow_evidence_notes: true,
  allow_toolkit_swap: true,
  allow_clean_point_reseed: true,
  pause_on_exhausted: true,
  identical_call_threshold: 3,
  identical_call_window: 10,
  identical_output_threshold: 3,
  tool_error_cluster_threshold: 4,
  tool_error_cluster_window: 6,
  same_mistake_threshold: 3,
  workspace_stagnation_turns: 8,
  max_empty_continues: 2,
  max_transient_retries: 2,
  backoff_base_seconds: 1.0,
  max_interventions_per_attempt: 4,
  max_reseed_forks_per_session: 3,
};

export function HealthSection({
  draft,
  initialConfig,
  updateDraft,
}: HealthSectionProps) {
  const [showAdvanced, setShowAdvanced] = useState(false);

  const health: SessionHealthConfig = {
    ...DEFAULT_HEALTH,
    ...(initialConfig.health ?? {}),
    ...(draft.health ?? {}),
  };

  const judge: HealthJudgeConfig = {
    ...DEFAULT_JUDGE,
    ...(initialConfig.health?.judge ?? {}),
    ...(draft.health?.judge ?? {}),
  };
  const isJudgeEnabled = judge.enabled ?? true;
  const judgeModel = judge.model ?? "openai/gpt-oss-120b";
  const judgeProvider = judge.provider ?? null;
  const hasCustomJudgeProvider = judgeProvider !== null && typeof judgeProvider === "object";

  const ensureHealth = (d: Record<string, any>) => {
    if (!d.health || typeof d.health !== "object") {
      d.health = { ...DEFAULT_HEALTH, ...(initialConfig.health ?? {}) };
    }
  };

  const ensureJudge = (d: Record<string, any>, withProvider = false) => {
    ensureHealth(d);
    if (!d.health.judge || typeof d.health.judge !== "object") {
      d.health.judge = { ...DEFAULT_JUDGE, ...(initialConfig.health?.judge ?? {}) };
    }
    if (withProvider && !d.health.judge.provider) {
      d.health.judge.provider = {};
    }
  };

  const setHealthField = <K extends keyof Omit<SessionHealthConfig, "judge">>(
    key: K,
    value: SessionHealthConfig[K]
  ) => {
    updateDraft((d) => {
      ensureHealth(d);
      d.health[key] = value;
    });
  };

  const mode: HealthMode = (health.mode as HealthMode) || "observe";

  return (
    <div className="config-form">
      <div className="config-field">
        <label className="config-label">Session Health Mode</label>
        <select
          className="config-select"
          value={mode}
          onChange={(e) => setHealthField("mode", e.target.value as HealthMode)}
        >
          <option value="observe">
            Observe only (Default — detect &amp; show triggers in UI, no autonomous edits)
          </option>
          <option value="active">
            Active (Detect triggers and apply recovery ladder automatically)
          </option>
          <option value="off">Off (Disable health detection and recovery completely)</option>
        </select>
        <div className="config-hint">
          Changing health settings does not fork a new execution Attempt.
        </div>
      </div>

      <div className="config-section-title">Detectors &amp; Responders</div>

      <div className="health-toggle-grid">
        {(
          [
            ["loop_detection", "Loop & error cluster detection (F2)"],
            ["stagnation_detection", "Same-mistake & workspace stagnation (F3)"],
            ["auto_continue_empty_turn", "Auto-continue empty terminal turns (F4)"],
            ["transient_backoff", "Transient error exponential backoff (R0)"],
            ["allow_evidence_notes", "Inject corrective guidance notes (R2)"],
            ["allow_toolkit_swap", "Temporarily ban trapping tools (R6)"],
            ["allow_clean_point_reseed", "Clean-point retry + hash-chained reseed (R4/R5)"],
            ["pause_on_exhausted", "Pause & consult human when budget exhausted (R7)"],
          ] as Array<[keyof Omit<SessionHealthConfig, "judge">, string]>
        ).map(([key, label]) => (
          <label key={key} className="health-checkbox-row">
            <input
              type="checkbox"
              checked={Boolean(health[key])}
              disabled={mode === "off"}
              onChange={(e) => setHealthField(key, e.target.checked)}
            />
            <span>{label}</span>
          </label>
        ))}
      </div>

      <div className="health-advanced-section">
        <button
          type="button"
          className="config-clear-btn"
          onClick={() => setShowAdvanced((prev) => !prev)}
        >
          {showAdvanced ? (
            <ChevronDown className="size-3.5 inline mr-1" />
          ) : (
            <ChevronRight className="size-3.5 inline mr-1" />
          )}
          Advanced Thresholds &amp; Budgets
        </button>

        {showAdvanced && (
          <div className="config-form-row health-advanced-grid">
            {(
              [
                ["identical_call_threshold", "Identical Call Threshold", 2],
                ["identical_output_threshold", "Identical Output Threshold", 2],
                ["tool_error_cluster_threshold", "Error Cluster Threshold", 2],
                ["same_mistake_threshold", "Same Mistake Threshold", 2],
                ["workspace_stagnation_turns", "Workspace Stagnation Turns", 2],
                ["max_empty_continues", "Max Empty Auto-Continues", 0],
                ["max_transient_retries", "Max Transient Retries", 0],
                ["max_interventions_per_attempt", "Max Interventions / Attempt", 1],
                ["max_reseed_forks_per_session", "Max Reseed Forks / Session", 0],
              ] as Array<[keyof Omit<SessionHealthConfig, "judge">, string, number]>
            ).map(([key, label, minVal]) => (
              <div key={key} className="config-field">
                <label className="config-label">{label}</label>
                <input
                  type="number"
                  min={minVal}
                  className="config-input"
                  value={Number(health[key] ?? DEFAULT_HEALTH[key])}
                  disabled={mode === "off"}
                  onChange={(e) => {
                    const parsed = parseInt(e.target.value, 10);
                    setHealthField(
                      key,
                      (Number.isNaN(parsed) ? minVal : Math.max(minVal, parsed)) as any
                    );
                  }}
                />
              </div>
            ))}
            <div className="config-field">
              <label className="config-label">Backoff Base (seconds)</label>
              <input
                type="number"
                min={0}
                max={30}
                step={0.25}
                className="config-input"
                value={Number(health.backoff_base_seconds ?? 1.0)}
                disabled={mode === "off"}
                onChange={(e) => {
                  const parsed = parseFloat(e.target.value);
                  setHealthField(
                    "backoff_base_seconds",
                    Number.isNaN(parsed) ? 1.0 : Math.min(30, Math.max(0, parsed))
                  );
                }}
              />
            </div>
          </div>
        )}
      </div>

      <div className="config-section-divider">
        <div className="config-section-title">Final-Fallback LLM Health Judge (Tier N)</div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">LLM Judge Status</label>
          <select
            className="config-select"
            value={isJudgeEnabled ? "enabled" : "disabled"}
            disabled={mode === "off"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureJudge(d);
                d.health.judge.enabled = enabled;
                if (enabled && !d.health.judge.model) {
                  d.health.judge.model = "openai/gpt-oss-120b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Final fallback for ambiguous crashes &amp; pre-pause stalls)</option>
            <option value="disabled">Disabled (Static rules only)</option>
          </select>
        </div>

        <div className="config-field">
          <div className="config-label-row">
            <label className="config-label">Judge Model Identifier</label>
            <div className="config-preset-pills">
              {AUTOCONTINUE_MODEL_PRESETS.map((p) => (
                <button
                  key={p}
                  type="button"
                  disabled={mode === "off"}
                  className={`config-preset-pill ${judgeModel === p ? "active" : ""}`}
                  onClick={() =>
                    updateDraft((d) => {
                      ensureJudge(d);
                      d.health.judge.model = p;
                    })
                  }
                >
                  {p.split("/").pop()}
                </button>
              ))}
            </div>
          </div>
          <input
            type="text"
            className="config-input"
            value={judgeModel}
            disabled={mode === "off"}
            placeholder="e.g. openai/gpt-oss-120b"
            onChange={(e) =>
              updateDraft((d) => {
                ensureJudge(d);
                d.health.judge.model = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-form-row">
        <label className="health-checkbox-row">
          <input
            type="checkbox"
            checked={Boolean(judge.invoke_on_ambiguous_error ?? true)}
            disabled={mode === "off" || !isJudgeEnabled}
            onChange={(e) =>
              updateDraft((d) => {
                ensureJudge(d);
                d.health.judge.invoke_on_ambiguous_error = e.target.checked;
              })
            }
          />
          <span>Invoke on unclassified or exhausted runtime crashes</span>
        </label>
        <label className="health-checkbox-row">
          <input
            type="checkbox"
            checked={Boolean(judge.invoke_before_pause ?? true)}
            disabled={mode === "off" || !isJudgeEnabled}
            onChange={(e) =>
              updateDraft((d) => {
                ensureJudge(d);
                d.health.judge.invoke_before_pause = e.target.checked;
              })
            }
          />
          <span>Invoke before pausing on stubborn stall loops</span>
        </label>
        <div className="config-field">
          <label className="config-label">Max Judge Calls / Session</label>
          <input
            type="number"
            min={0}
            className="config-input"
            value={Number(judge.max_judge_interventions_per_session ?? 3)}
            disabled={mode === "off" || !isJudgeEnabled}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              updateDraft((d) => {
                ensureJudge(d);
                d.health.judge.max_judge_interventions_per_session = Number.isNaN(parsed)
                  ? 0
                  : Math.max(0, parsed);
              });
            }}
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">
            Judge Inference Provider:{" "}
            <span className="config-label-subtle">
              {hasCustomJudgeProvider
                ? "Custom provider configured"
                : "Inherits agent-level provider"}
            </span>
          </label>
          {hasCustomJudgeProvider ? (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  if (d.health?.judge) {
                    d.health.judge.provider = null;
                  }
                })
              }
            >
              Reset to Agent Provider
            </button>
          ) : (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  ensureJudge(d);
                  d.health.judge.provider = {
                    provider: "openrouter",
                    base_url: "https://openrouter.ai/api/v1",
                    credential: null,
                  };
                })
              }
            >
              Override with Custom Provider
            </button>
          )}
        </div>
        <div className="config-hint">
          Structured Tier-N judge runs only after deterministic backoff/ladder steps cannot
          resolve a stall or unclassified crash (permanent errors still fail fast at $0 cost).
        </div>
      </div>

      {hasCustomJudgeProvider && (
        <InferenceProviderFields
          format={judgeProvider?.provider ?? judgeProvider?.format ?? "openrouter"}
          baseUrl={judgeProvider?.base_url ?? ""}
          credential={judgeProvider?.credential ?? null}
          labels={{
            format: "Provider",
            baseUrl: "Provider Base URL",
            credential: "API Token Credential",
            clearBtn: "Clear",
            credentialPlaceholder: "-- Inherit from agent --",
          }}
          onChangeFormat={(val) =>
            updateDraft((d) => {
              ensureJudge(d, true);
              d.health.judge.provider.provider = val;
              delete d.health.judge.provider.format;
            })
          }
          onChangeBaseUrl={(val) =>
            updateDraft((d) => {
              ensureJudge(d, true);
              d.health.judge.provider.base_url = val;
            })
          }
          onChangeCredential={(val) =>
            updateDraft((d) => {
              ensureJudge(d, true);
              d.health.judge.provider.credential = val;
            })
          }
        />
      )}
    </div>
  );
}

