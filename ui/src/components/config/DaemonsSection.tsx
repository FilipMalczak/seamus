import type { AgentConfig } from "../../api/types";
import { InferenceProviderFields } from "./InferenceProviderFields";
import { AUTOCONTINUE_MODEL_PRESETS, DAEMON_MODEL_PRESETS } from "./presets";

interface DaemonsSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

export function DaemonsSection({
  draft,
  initialConfig,
  updateDraft,
}: DaemonsSectionProps) {
  const daemonNaming = draft.daemons?.naming ?? initialConfig.daemons?.naming;
  const isNamingEnabled = daemonNaming?.enabled ?? true;
  const namingModel = daemonNaming?.model ?? "openai/gpt-oss-20b";
  const namingProvider = daemonNaming?.provider ?? null;
  const hasCustomDaemonProvider = namingProvider !== null && typeof namingProvider === "object";

  const daemonAutocontinue =
    draft.daemons?.autocontinue ?? initialConfig.daemons?.autocontinue;
  const isAutocontinueEnabled = daemonAutocontinue?.enabled ?? true;
  const autocontinueModel = daemonAutocontinue?.model ?? "openai/gpt-oss-120b";
  const autocontinueProvider = daemonAutocontinue?.provider ?? null;
  const hasCustomAutocontinueProvider =
    autocontinueProvider !== null && typeof autocontinueProvider === "object";

  const ensureDaemonField = (
    d: Record<string, any>,
    daemonKey: "naming" | "autocontinue",
    withProvider = false
  ) => {
    if (!d.daemons) d.daemons = {};
    if (!d.daemons[daemonKey]) d.daemons[daemonKey] = {};
    if (withProvider && !d.daemons[daemonKey].provider) {
      d.daemons[daemonKey].provider = {};
    }
  };

  return (
    <div className="config-form">
      <div className="config-section-title">Background Daemons (Automated Naming)</div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Naming Daemon Status</label>
          <select
            className="config-select"
            value={isNamingEnabled ? "enabled" : "disabled"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureDaemonField(d, "naming");
                d.daemons.naming.enabled = enabled;
                if (enabled && !d.daemons.naming.model) {
                  d.daemons.naming.model = "openai/gpt-oss-20b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Auto-name threads and sessions)</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>

        <div className="config-field">
          <div className="config-label-row">
            <label className="config-label">Naming Model Identifier</label>
            <div className="config-preset-pills">
              {DAEMON_MODEL_PRESETS.map((p) => (
                <button
                  key={p}
                  type="button"
                  className={`config-preset-pill ${namingModel === p ? "active" : ""}`}
                  onClick={() =>
                    updateDraft((d) => {
                      ensureDaemonField(d, "naming");
                      d.daemons.naming.model = p;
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
            value={namingModel}
            placeholder="e.g. openai/gpt-oss-20b"
            onChange={(e) =>
              updateDraft((d) => {
                ensureDaemonField(d, "naming");
                d.daemons.naming.model = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">
            Daemon Inference Provider:{" "}
            <span className="config-label-subtle">
              {hasCustomDaemonProvider
                ? "Custom provider configured"
                : "Inherits agent-level provider"}
            </span>
          </label>
          {hasCustomDaemonProvider ? (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  if (d.daemons?.naming) {
                    d.daemons.naming.provider = null;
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
                  ensureDaemonField(d, "naming");
                  d.daemons.naming.provider = {
                    format: "openai",
                    base_url: "https://openrouter.ai/api/v1",
                    api_key: "${secret('/api-key/inference/openrouter')}",
                  };
                })
              }
            >
              + Use Custom Daemon Provider
            </button>
          )}
        </div>
        <div className="text-xs text-zinc-400">
          Automated thread naming triggers on 1st, 3rd, 7th, 15th, ... completed exchange.
        </div>
      </div>

      {hasCustomDaemonProvider && (
        <InferenceProviderFields
          format={namingProvider?.format ?? "openai"}
          baseUrl={namingProvider?.base_url ?? ""}
          apiKey={namingProvider?.api_key ?? null}
          labels={{
            format: "Daemon Provider Format",
            baseUrl: "Daemon Base URL",
            apiKey: "Daemon API Key",
            clearBtn: "Clear",
            apiKeyPlaceholder: "Daemon API key or ${secret('/api-key/...')}",
            showTitle: "Show daemon API key",
            hideTitle: "Hide daemon API key",
          }}
          onChangeFormat={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.format = val;
            })
          }
          onChangeBaseUrl={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.base_url = val;
            })
          }
          onChangeApiKey={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.api_key = val;
            })
          }
        />
      )}

      <div className="config-section-divider">
        <div className="config-section-title">Background Daemons (Autocontinue &amp; Retry)</div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Autocontinue Daemon Status</label>
          <select
            className="config-select"
            value={isAutocontinueEnabled ? "enabled" : "disabled"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureDaemonField(d, "autocontinue");
                d.daemons.autocontinue.enabled = enabled;
                if (enabled && !d.daemons.autocontinue.model) {
                  d.daemons.autocontinue.model = "openai/gpt-oss-120b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Auto-evaluate and retry failed sessions)</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>

        <div className="config-field">
          <div className="config-label-row">
            <label className="config-label">Autocontinue Model Identifier</label>
            <div className="config-preset-pills">
              {AUTOCONTINUE_MODEL_PRESETS.map((p) => (
                <button
                  key={p}
                  type="button"
                  className={`config-preset-pill ${autocontinueModel === p ? "active" : ""}`}
                  onClick={() =>
                    updateDraft((d) => {
                      ensureDaemonField(d, "autocontinue");
                      d.daemons.autocontinue.model = p;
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
            value={autocontinueModel}
            placeholder="e.g. openai/gpt-oss-120b"
            onChange={(e) =>
              updateDraft((d) => {
                ensureDaemonField(d, "autocontinue");
                d.daemons.autocontinue.model = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">
            Daemon Inference Provider:{" "}
            <span className="config-label-subtle">
              {hasCustomAutocontinueProvider
                ? "Custom provider configured"
                : "Inherits agent-level provider"}
            </span>
          </label>
          {hasCustomAutocontinueProvider ? (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  if (d.daemons?.autocontinue) {
                    d.daemons.autocontinue.provider = null;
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
                  ensureDaemonField(d, "autocontinue");
                  d.daemons.autocontinue.provider = {
                    format: "openai",
                    base_url: "https://openrouter.ai/api/v1",
                    api_key: null,
                  };
                })
              }
            >
              Override with Custom Provider
            </button>
          )}
        </div>
        <div className="config-hint">
          Autocontinue daemon evaluates unhandled session failures, branch-retrying from the last
          successful bubble.
        </div>
      </div>

      {hasCustomAutocontinueProvider && (
        <InferenceProviderFields
          format={autocontinueProvider?.format ?? "openai"}
          baseUrl={autocontinueProvider?.base_url ?? ""}
          apiKey={autocontinueProvider?.api_key ?? null}
          labels={{
            format: "Provider API Format",
            baseUrl: "Provider Base URL",
            apiKey: "API Key",
            clearBtn: "Clear",
            apiKeyPlaceholder: "Daemon API key or ${secret('/api-key/...')}",
            showTitle: "Show daemon API key",
            hideTitle: "Hide daemon API key",
          }}
          onChangeFormat={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "autocontinue", true);
              d.daemons.autocontinue.provider.format = val;
            })
          }
          onChangeBaseUrl={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "autocontinue", true);
              d.daemons.autocontinue.provider.base_url = val;
            })
          }
          onChangeApiKey={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "autocontinue", true);
              d.daemons.autocontinue.provider.api_key = val;
            })
          }
        />
      )}
    </div>
  );
}

