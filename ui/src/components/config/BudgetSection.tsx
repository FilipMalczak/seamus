import { useState } from "react";
import { ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";
import type {
  AgentConfig,
  BudgetConfig,
  BudgetOnExhausted,
  BudgetRule,
  BudgetScope,
  BudgetTokenKind,
  BudgetWhenOver,
} from "../../api/types";


interface BudgetSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}


const DEFAULT_BUDGET: BudgetConfig = {
  rules: [],
  on_exhausted: "pause",
  when_over_budget: "nothing",
  grace_inferences: 1,
  complaint_interval_inferences: 10,
};


const SCOPES: BudgetScope[] = ["session", "thread", "attempt", "agent", "mode"];
const TOKEN_KINDS: BudgetTokenKind[] = [
  "total",
  "input",
  "uncached_input",
  "cached_input",
  "output",
];


function newRule(): BudgetRule {
  return {
    id: Math.random().toString(16).slice(2, 10),
    scope: "session",
    usd_limit: 5,
    token_limit: null,
    token_kind: undefined,
    thresholds: [0.8, 0.95],
    include_daemons: true,
    follow_forks: true,
  };
}


export function BudgetSection({ draft, initialConfig, updateDraft }: BudgetSectionProps) {
  const [showAdvanced, setShowAdvanced] = useState(false);

  const budget: BudgetConfig = {
    ...DEFAULT_BUDGET,
    ...(initialConfig.budget ?? {}),
    ...(draft.budget ?? {}),
  };
  const rules: BudgetRule[] = Array.isArray(budget.rules) ? budget.rules : [];

  const ensureBudget = (d: Record<string, any>): BudgetConfig => {
    if (!d.budget || typeof d.budget !== "object") {
      d.budget = { ...DEFAULT_BUDGET, ...(initialConfig.budget ?? {}), rules: [...rules] };
    }
    if (!Array.isArray(d.budget.rules)) {
      d.budget.rules = [...rules];
    }
    return d.budget;
  };

  const updateRule = (index: number, patch: Partial<BudgetRule>) => {
    updateDraft((d) => {
      const b = ensureBudget(d);
      b.rules[index] = { ...b.rules[index], ...patch };
    });
  };

  // Thresholds are edited as free text. Deriving the input value from the parsed numbers
  // would erase a trailing separator on the next keystroke, making "50, 80" impossible to
  // type; the raw string is kept per rule and parsed into `thresholds` as the operator types.
  const [thresholdText, setThresholdText] = useState<Record<string, string>>({});
  const thresholdValue = (rule: BudgetRule): string =>
    thresholdText[rule.id] ??
    (rule.thresholds ?? []).map((t) => Math.round(t * 100)).join(", ");

  const applyThresholdText = (index: number, rule: BudgetRule, raw: string) => {
    setThresholdText((prev) => ({ ...prev, [rule.id]: raw }));
    const parsed = raw
      .split(",")
      .map((part) => parseFloat(part.trim()))
      .filter((value) => !Number.isNaN(value) && value > 0 && value < 100)
      .map((value) => value / 100);
    updateRule(index, { thresholds: parsed });
  };

  const setBudgetField = (patch: Partial<BudgetConfig>) => {
    updateDraft((d) => {
      const b = ensureBudget(d);
      Object.assign(b, patch);
    });
  };

  const addRule = () => {
    updateDraft((d) => {
      const b = ensureBudget(d);
      b.rules.push(newRule());
    });
  };

  const removeRule = (index: number) => {
    updateDraft((d) => {
      const b = ensureBudget(d);
      b.rules.splice(index, 1);
    });
  };

  const setRuleUnit = (index: number, unit: "usd" | "tokens") => {
    if (unit === "usd") {
      updateRule(index, { usd_limit: 5, token_limit: null, token_kind: undefined });
    } else {
      updateRule(index, { usd_limit: null, token_limit: 1_000_000, token_kind: "total" });
    }
  };

  return (
    <div className="config-form">
      <div className="config-field">
        <div className="config-hint">
          A budget rule caps spend within a scope. Spend is measured from persisted usage, so
          at 100% the configured exhaustion policy applies. Budget changes never fork a new
          Attempt.
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">When a budget is exhausted</label>
          <select
            className="config-select"
            value={(budget.on_exhausted as BudgetOnExhausted) ?? "pause"}
            onChange={(e) =>
              setBudgetField({ on_exhausted: e.target.value as BudgetOnExhausted })
            }
          >
            <option value="pause">Pause (latch until the user resumes)</option>
            <option value="grace_then_pause">
              Grace, then pause (allow N more inferences)
            </option>
            <option value="autoresume">Auto-resume (warn only, never pause)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">When spend is over the limit</label>
          <select
            className="config-select"
            value={(budget.when_over_budget as BudgetWhenOver) ?? "nothing"}
            onChange={(e) => setBudgetField({ when_over_budget: e.target.value as BudgetWhenOver })}
          >
            <option value="nothing">Nothing (stay silent)</option>
            <option value="complain">Complain (periodic advisory)</option>
            <option value="reset">Reset the meter on resume</option>
          </select>
        </div>
      </div>

      {budget.on_exhausted === "grace_then_pause" && (
        <div className="config-field">
          <label className="config-label">Grace Inferences</label>
          <input
            type="number"
            min={1}
            className="config-input"
            value={Number(budget.grace_inferences ?? 1)}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              setBudgetField({ grace_inferences: Number.isNaN(parsed) ? 1 : Math.max(1, parsed) });
            }}
          />
          <div className="config-hint">
            Inferences allowed after the limit is crossed before the session pauses.
          </div>
        </div>
      )}

      <div className="config-section-title">Rules</div>

      {rules.length === 0 && (
        <div className="config-hint">
          No budget rules configured — spend is recorded but never enforced.
        </div>
      )}

      {rules.map((rule, index) => {
        const isTokens = rule.token_limit !== undefined && rule.token_limit !== null;
        return (
          <div key={`${rule.id}-${index}`} className="config-form-row budget-rule-row">
            <div className="config-field">
              <label className="config-label">Unit</label>
              <select
                className="config-select"
                value={isTokens ? "tokens" : "usd"}
                onChange={(e) => setRuleUnit(index, e.target.value as "usd" | "tokens")}
              >
                <option value="usd">USD</option>
                <option value="tokens">Tokens</option>
              </select>
            </div>

            <div className="config-field">
              <label className="config-label">Scope</label>
              <select
                className="config-select"
                value={rule.scope}
                onChange={(e) => {
                  const scope = e.target.value as BudgetScope;
                  updateRule(index, {
                    scope,
                    mode: scope === "mode" ? rule.mode ?? "plan" : null,
                  });
                }}
              >
                {SCOPES.map((scope) => (
                  <option key={scope} value={scope}>
                    {scope}
                  </option>
                ))}
              </select>
            </div>

            {rule.scope === "mode" && (
              <div className="config-field">
                <label className="config-label">Mode</label>
                <input
                  type="text"
                  className="config-input"
                  value={rule.mode ?? ""}
                  placeholder="plan / chat"
                  onChange={(e) => updateRule(index, { mode: e.target.value })}
                />
              </div>
            )}

            {isTokens ? (
              <>
                <div className="config-field">
                  <label className="config-label">Token Kind</label>
                  <select
                    className="config-select"
                    value={(rule.token_kind as BudgetTokenKind) ?? "total"}
                    onChange={(e) =>
                      updateRule(index, { token_kind: e.target.value as BudgetTokenKind })
                    }
                  >
                    {TOKEN_KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="config-field">
                  <label className="config-label">Token Limit</label>
                  <input
                    type="number"
                    min={1}
                    className="config-input"
                    value={Number(rule.token_limit ?? 0)}
                    onChange={(e) => {
                      const parsed = parseInt(e.target.value, 10);
                      updateRule(index, {
                        token_limit: Number.isNaN(parsed) ? null : Math.max(1, parsed),
                      });
                    }}
                  />
                </div>
              </>
            ) : (
              <div className="config-field">
                <label className="config-label">USD Limit</label>
                <input
                  type="number"
                  min={0.01}
                  step={0.01}
                  className="config-input"
                  value={Number(rule.usd_limit ?? 0)}
                  onChange={(e) => {
                    const parsed = parseFloat(e.target.value);
                    updateRule(index, { usd_limit: Number.isNaN(parsed) ? null : parsed });
                  }}
                />
              </div>
            )}

            <div className="config-field">
              <label className="config-label">Report At (%) — comma-separated</label>
              <input
                type="text"
                className="config-input"
                value={thresholdValue(rule)}
                placeholder="80, 95"
                onChange={(e) => applyThresholdText(index, rule, e.target.value)}
              />
              <span className="config-hint">
                Comma-separated percentages, e.g. <code>50, 80</code>. Each one sends a single
                advisory the first time spend crosses it.
              </span>
            </div>

            <div className="config-field">
              <label className="health-checkbox-row">
                <input
                  type="checkbox"
                  checked={rule.include_daemons ?? true}
                  onChange={(e) => updateRule(index, { include_daemons: e.target.checked })}
                />
                <span>Include daemons</span>
              </label>
              {rule.scope === "thread" && (
                <label className="health-checkbox-row">
                  <input
                    type="checkbox"
                    checked={rule.follow_forks ?? true}
                    onChange={(e) => updateRule(index, { follow_forks: e.target.checked })}
                  />
                  <span>Follow forks</span>
                </label>
              )}
            </div>

            <div className="config-field">
              <button
                type="button"
                className="config-clear-btn"
                onClick={() => removeRule(index)}
                title="Remove rule"
              >
                <Trash2 className="size-3.5" />
              </button>
            </div>
          </div>
        );
      })}

      <div className="config-field">
        <button type="button" className="config-clear-btn" onClick={addRule}>
          <Plus className="size-3.5 inline mr-1" />
          Add Rule
        </button>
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
          Advisory Cadence
        </button>

        {showAdvanced && (
          <div className="config-field">
            <label className="config-label">Complaint Interval (inferences)</label>
            <input
              type="number"
              min={1}
              className="config-input"
              value={Number(budget.complaint_interval_inferences ?? 10)}
              onChange={(e) => {
                const parsed = parseInt(e.target.value, 10);
                setBudgetField({
                  complaint_interval_inferences: Number.isNaN(parsed) ? 1 : Math.max(1, parsed),
                });
              }}
            />
            <div className="config-hint">
              Applies when the policy is set to complain. Advisories are counted per
              inference, not per clock interval.
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
