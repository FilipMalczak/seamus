import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { AgentConfig, HealthMode, SessionHealthConfig } from "../../api/types";

interface HealthSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

const DEFAULT_HEALTH: Required<SessionHealthConfig> = {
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

  const ensureHealth = (d: Record<string, any>) => {
    if (!d.health || typeof d.health !== "object") {
      d.health = { ...DEFAULT_HEALTH, ...(initialConfig.health ?? {}) };
    }
  };

  const setHealthField = <K extends keyof SessionHealthConfig>(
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
          ] as Array<[keyof SessionHealthConfig, string]>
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
              ] as Array<[keyof SessionHealthConfig, string, number]>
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
    </div>
  );
}

