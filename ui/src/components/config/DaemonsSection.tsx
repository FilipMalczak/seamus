import type { AgentConfig } from "../../api/types";
import { InferenceProviderFields } from "./InferenceProviderFields";
import { DAEMON_MODEL_PRESETS } from "./presets";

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

  const daemonPr = draft.daemons?.pr_description ?? initialConfig.daemons?.pr_description;
  const isPrEnabled = daemonPr?.enabled ?? true;
  const prModel = daemonPr?.model ?? "openai/gpt-oss-20b";
  const prProvider = daemonPr?.provider ?? null;
  const hasCustomPrProvider = prProvider !== null && typeof prProvider === "object";

  const ensureDaemonField = (
    d: Record<string, any>,
    daemonKey: "naming" | "pr_description",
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
                    provider: "openrouter",
                    base_url: "https://openrouter.ai/api/v1",
                    credential: "openrouter",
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
          format={namingProvider?.provider ?? namingProvider?.format ?? "openrouter"}
          baseUrl={namingProvider?.base_url ?? ""}
          credential={namingProvider?.credential ?? null}
          labels={{
            format: "Daemon Provider",
            baseUrl: "Daemon Base URL",
            credential: "Daemon API Token Credential",
            clearBtn: "Clear",
            credentialPlaceholder: "-- Inherit from agent --",
          }}
          onChangeFormat={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.provider = val;
              delete d.daemons.naming.provider.format;
            })
          }
          onChangeBaseUrl={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.base_url = val;
            })
          }
          onChangeCredential={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "naming", true);
              d.daemons.naming.provider.credential = val;
            })
          }
        />
      )}

      <div className="config-section-title config-section-divider">
        Pull Request Description Daemon
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">PR Description Daemon Status</label>
          <select
            className="config-select"
            value={isPrEnabled ? "enabled" : "disabled"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureDaemonField(d, "pr_description");
                d.daemons.pr_description.enabled = enabled;
                if (enabled && !d.daemons.pr_description.model) {
                  d.daemons.pr_description.model = "openai/gpt-oss-20b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Draft PR title &amp; description)</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>

        <div className="config-field">
          <div className="config-label-row">
            <label className="config-label">PR Description Model Identifier</label>
            <div className="config-preset-pills">
              {DAEMON_MODEL_PRESETS.map((p) => (
                <button
                  key={`pr-${p}`}
                  type="button"
                  className={`config-preset-pill ${prModel === p ? "active" : ""}`}
                  onClick={() =>
                    updateDraft((d) => {
                      ensureDaemonField(d, "pr_description");
                      d.daemons.pr_description.model = p;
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
            value={prModel}
            placeholder="e.g. openai/gpt-oss-20b"
            onChange={(e) =>
              updateDraft((d) => {
                ensureDaemonField(d, "pr_description");
                d.daemons.pr_description.model = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">
            PR Daemon Inference Provider:{" "}
            <span className="config-label-subtle">
              {hasCustomPrProvider
                ? "Custom provider configured"
                : "Inherits agent-level provider"}
            </span>
          </label>
          {hasCustomPrProvider ? (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  if (d.daemons?.pr_description) {
                    d.daemons.pr_description.provider = null;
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
                  ensureDaemonField(d, "pr_description");
                  d.daemons.pr_description.provider = {
                    provider: "openrouter",
                    base_url: "https://openrouter.ai/api/v1",
                    credential: "openrouter",
                  };
                })
              }
            >
              + Use Custom PR Daemon Provider
            </button>
          )}
        </div>
      </div>

      {hasCustomPrProvider && (
        <InferenceProviderFields
          format={prProvider?.provider ?? prProvider?.format ?? "openrouter"}
          baseUrl={prProvider?.base_url ?? ""}
          credential={prProvider?.credential ?? null}
          labels={{
            format: "PR Daemon Provider",
            baseUrl: "PR Daemon Base URL",
            credential: "PR Daemon API Token Credential",
            clearBtn: "Clear",
            credentialPlaceholder: "-- Inherit from agent --",
          }}
          onChangeFormat={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "pr_description", true);
              d.daemons.pr_description.provider.provider = val;
              delete d.daemons.pr_description.provider.format;
            })
          }
          onChangeBaseUrl={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "pr_description", true);
              d.daemons.pr_description.provider.base_url = val;
            })
          }
          onChangeCredential={(val) =>
            updateDraft((d) => {
              ensureDaemonField(d, "pr_description", true);
              d.daemons.pr_description.provider.credential = val;
            })
          }
        />
      )}
    </div>
  );
}

