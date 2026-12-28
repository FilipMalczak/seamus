import type {
  AgentConfig,
  ArtifactsImplementation,
  ChatSupervisionConfig,
  PlanExecuteSupervisionConfig,
  SkillsImplementation,
  SubagentsImplementation,
  TodoImplementation,
  WebSearchImplementation,
} from "../../api/types";
import { InferenceProviderFields } from "./InferenceProviderFields";
import { DAEMON_MODEL_PRESETS } from "./presets";

interface HarnessBehaviorSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

export function HarnessBehaviorSection({
  draft,
  initialConfig,
  updateDraft,
}: HarnessBehaviorSectionProps) {
  const currentTodoImpl: TodoImplementation =
    draft.todo_implementation ?? initialConfig.todo_implementation ?? "deepagents";
  const currentSkillsImpl: SkillsImplementation =
    draft.skills_implementation ?? initialConfig.skills_implementation ?? "seamus";
  const currentOperationalMode = draft.mode ?? initialConfig.mode ?? "plan";
  const currentPersona = draft.persona ?? initialConfig.persona ?? "coder";
  const currentWebSearch: WebSearchImplementation =
    draft.web_search ?? initialConfig.web_search ?? "duckduckgo";
  const currentArtifactsImpl: ArtifactsImplementation =
    draft.artifacts_implementation ?? initialConfig.artifacts_implementation ?? "seamus";
  const currentSubagents: SubagentsImplementation =
    draft.subagents ?? initialConfig.subagents ?? "deepagents";
  const currentOverlap =
    draft.thread_message_overlap ?? initialConfig.thread_message_overlap ?? 5;
  const currentMaxImageAttachments =
    draft.max_image_attachments ?? initialConfig.max_image_attachments ?? 5;
  const currentMaxImageAttachmentBytes =
    draft.max_image_attachment_bytes ??
    initialConfig.max_image_attachment_bytes ??
    20 * 1024 * 1024;
  const currentPlanSupervisionInterval =
    draft.plan_supervision_interval !== undefined
      ? draft.plan_supervision_interval
      : initialConfig.plan_supervision_interval !== undefined
        ? initialConfig.plan_supervision_interval
        : 10;
  const execSup: PlanExecuteSupervisionConfig =
    draft.plan_execute_supervision ?? initialConfig.plan_execute_supervision ?? {};
  const isExecSupEnabled = execSup.enabled ?? true;
  const execSupModel = execSup.model ?? "openai/gpt-oss-120b";
  const execSupInterval = execSup.interval ?? null;
  const execSupProvider = execSup.provider ?? null;
  const hasCustomExecSupProvider = execSupProvider !== null && typeof execSupProvider === "object";

  const ensureExecSup = (d: Record<string, any>, withProvider = false) => {
    if (!d.plan_execute_supervision || typeof d.plan_execute_supervision !== "object") {
      d.plan_execute_supervision = {
        enabled: isExecSupEnabled,
        model: execSupModel,
        interval: execSupInterval,
        provider: execSupProvider,
      };
    }
    if (withProvider && !d.plan_execute_supervision.provider) {
      d.plan_execute_supervision.provider = {};
    }
  };
  const chatSup: ChatSupervisionConfig =
    draft.chat_supervision ?? initialConfig.chat_supervision ?? {};
  const isChatSupEnabled = chatSup.enabled ?? true;
  const chatSupModel = chatSup.model ?? "openai/gpt-oss-120b";
  const chatSupInterval = chatSup.interval ?? 10;
  const chatSupPrepInterval = chatSup.prep_interval ?? 10;
  const chatSupMaxPct = chatSup.max_adjustment_pct ?? 10;
  const chatSupProvider = chatSup.provider ?? null;
  const hasCustomChatSupProvider = chatSupProvider !== null && typeof chatSupProvider === "object";

  const ensureChatSup = (d: Record<string, any>, withProvider = false) => {
    if (!d.chat_supervision || typeof d.chat_supervision !== "object") {
      d.chat_supervision = {
        enabled: isChatSupEnabled,
        model: chatSupModel,
        interval: chatSupInterval,
        prep_interval: chatSupPrepInterval,
        max_adjustment_pct: chatSupMaxPct,
        provider: chatSupProvider,
      };
    }
    if (withProvider && !d.chat_supervision.provider) {
      d.chat_supervision.provider = {};
    }
  };
  const currentSystemPrompt =
    draft.system_prompt !== undefined
      ? draft.system_prompt
      : initialConfig.system_prompt ?? null;

  return (
    <div className="config-form">
      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Default Operational Mode</label>
          <select
            className="config-select"
            value={currentOperationalMode}
            onChange={(e) =>
              updateDraft((d) => {
                d.mode = e.target.value;
              })
            }
          >
            <option value="plan">plan (3-phase Discuss &gt; Make &gt; Execute workflow)</option>
            <option value="chat">chat (Direct conversational/coding mode)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Agent Persona</label>
          <input
            type="text"
            className="config-input"
            value={currentPersona}
            placeholder="coder"
            onChange={(e) =>
              updateDraft((d) => {
                d.persona = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Todo Implementation</label>
          <select
            className="config-select"
            value={currentTodoImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.todo_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (Native LMXML)</option>
            <option value="deepagents">deepagents (TodoListMiddleware)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Skills Implementation</label>
          <select
            className="config-select"
            value={currentSkillsImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.skills_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (Native LMXML with load/unload)</option>
            <option value="deepagents">deepagents (SkillsMiddleware)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Artifacts Support</label>
          <select
            className="config-select"
            value={currentArtifactsImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.artifacts_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (A2UI &amp; interactive artifacts enabled)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Subagents</label>
          <select
            className="config-select"
            value={currentSubagents}
            onChange={(e) =>
              updateDraft((d) => {
                d.subagents = e.target.value;
              })
            }
          >
            <option value="deepagents">deepagents (task tool with general-purpose agent)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Web Search</label>
          <select
            className="config-select"
            value={currentWebSearch}
            onChange={(e) =>
              updateDraft((d) => {
                d.web_search = e.target.value;
              })
            }
          >
            <option value="duckduckgo">duckduckgo (DuckDuckGo Search & Extraction)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Thread Message Overlap</label>
          <input
            type="number"
            min={0}
            className="config-input"
            value={currentOverlap}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              updateDraft((d) => {
                d.thread_message_overlap = Number.isNaN(parsed) ? 0 : Math.max(0, parsed);
              });
            }}
          />
        </div>

        <div className="config-field">
          <label className="config-label">Plan Supervision Interval (inferences)</label>
          <input
            type="number"
            min={1}
            className="config-input"
            placeholder="Disabled (blank)"
            value={currentPlanSupervisionInterval ?? ""}
            onChange={(e) => {
              const raw = e.target.value.trim();
              if (raw === "") {
                updateDraft((d) => {
                  d.plan_supervision_interval = null;
                });
                return;
              }
              const parsed = parseInt(raw, 10);
              updateDraft((d) => {
                d.plan_supervision_interval = Number.isNaN(parsed) ? null : Math.max(1, parsed);
              });
            }}
          />
        </div>
      </div>

      <div className="config-section-title">Image Attachments</div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Maximum Images per Message</label>
          <input
            type="number"
            min={0}
            className="config-input"
            value={currentMaxImageAttachments}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              updateDraft((d) => {
                d.max_image_attachments = Number.isNaN(parsed) ? 0 : Math.max(0, parsed);
              });
            }}
          />
        </div>

        <div className="config-field">
          <label className="config-label">Maximum Total Image Size (MB)</label>
          <input
            type="number"
            min={0}
            step={0.1}
            className="config-input"
            value={currentMaxImageAttachmentBytes / (1024 * 1024)}
            onChange={(e) => {
              const parsed = parseFloat(e.target.value);
              updateDraft((d) => {
                d.max_image_attachment_bytes = Number.isNaN(parsed)
                  ? 0
                  : Math.round(Math.max(0, parsed) * 1024 * 1024);
              });
            }}
          />
        </div>
      </div>

      <div className="config-section-title">Plan Execute Supervision (Dynamic)</div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Execute Supervision Status</label>
          <select
            className="config-select"
            value={isExecSupEnabled ? "enabled" : "disabled"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureExecSup(d);
                d.plan_execute_supervision.enabled = enabled;
                if (enabled && !d.plan_execute_supervision.model) {
                  d.plan_execute_supervision.model = "openai/gpt-oss-120b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Plan-aware dynamic checkpoints)</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Execute Supervision Interval Override</label>
          <input
            type="number"
            min={1}
            className="config-input"
            placeholder="Inherit Plan Supervision Interval"
            value={execSupInterval ?? ""}
            onChange={(e) => {
              const raw = e.target.value.trim();
              if (raw === "") {
                updateDraft((d) => {
                  ensureExecSup(d);
                  d.plan_execute_supervision.interval = null;
                });
                return;
              }
              const parsed = parseInt(raw, 10);
              updateDraft((d) => {
                ensureExecSup(d);
                d.plan_execute_supervision.interval = Number.isNaN(parsed)
                  ? null
                  : Math.max(1, parsed);
              });
            }}
          />
        </div>
      </div>

      {isExecSupEnabled && (
        <>
          <div className="config-field">
            <div className="config-label-row">
              <label className="config-label">Execute Supervisor Model Identifier</label>
              <div className="config-preset-pills">
                {DAEMON_MODEL_PRESETS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    className={`config-preset-pill ${execSupModel === p ? "active" : ""}`}
                    onClick={() =>
                      updateDraft((d) => {
                        ensureExecSup(d);
                        d.plan_execute_supervision.model = p;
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
              value={execSupModel}
              placeholder="e.g. openai/gpt-oss-120b"
              onChange={(e) =>
                updateDraft((d) => {
                  ensureExecSup(d);
                  d.plan_execute_supervision.model = e.target.value;
                })
              }
            />
          </div>

          <div className="config-field">
            <div className="config-label-row">
              <label className="config-label">
                Execute Supervisor Provider:{" "}
                <span className="config-label-subtle">
                  {hasCustomExecSupProvider
                    ? "Custom provider configured"
                    : "Inherits agent-level provider"}
                </span>
              </label>
              {hasCustomExecSupProvider ? (
                <button
                  type="button"
                  className="config-clear-btn"
                  onClick={() =>
                    updateDraft((d) => {
                      ensureExecSup(d);
                      d.plan_execute_supervision.provider = null;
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
                      ensureExecSup(d, true);
                      d.plan_execute_supervision.provider = {
                        provider: "openrouter",
                        credential: "openrouter",
                      };
                    })
                  }
                >
                  + Use Custom Provider
                </button>
              )}
            </div>
          </div>

          {hasCustomExecSupProvider && (
            <InferenceProviderFields
              format={execSupProvider?.provider ?? execSupProvider?.format ?? "openrouter"}
              credential={execSupProvider?.credential ?? null}
              labels={{
                format: "Execute Supervisor Provider",
                credential: "Execute Supervisor Credential",
                clearBtn: "Clear",
                credentialPlaceholder: "-- Inherit from agent --",
              }}
              onChangeFormat={(fmt) =>
                updateDraft((d) => {
                  ensureExecSup(d, true);
                  d.plan_execute_supervision.provider.provider = fmt;
                  delete d.plan_execute_supervision.provider.format;
                  delete d.plan_execute_supervision.provider.base_url;
                })
              }
              onChangeCredential={(cred) =>
                updateDraft((d) => {
                  ensureExecSup(d, true);
                  d.plan_execute_supervision.provider.credential = cred;
                })
              }
            />
          )}
        </>
      )}

      <div className="config-section-title">Chat Supervision (Dynamic)</div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Chat Supervision Status</label>
          <select
            className="config-select"
            value={isChatSupEnabled ? "enabled" : "disabled"}
            onChange={(e) => {
              const enabled = e.target.value === "enabled";
              updateDraft((d) => {
                ensureChatSup(d);
                d.chat_supervision.enabled = enabled;
                if (enabled && !d.chat_supervision.model) {
                  d.chat_supervision.model = "openai/gpt-oss-120b";
                }
              });
            }}
          >
            <option value="enabled">Enabled (Goal-anchored chat checkpoints)</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Supervisor Base Interval (inferences)</label>
          <input
            type="number"
            min={1}
            className="config-input"
            value={chatSupInterval ?? ""}
            onChange={(e) => {
              const parsed = parseInt(e.target.value.trim(), 10);
              updateDraft((d) => {
                ensureChatSup(d);
                d.chat_supervision.interval = Number.isNaN(parsed) ? null : Math.max(1, parsed);
              });
            }}
          />
        </div>
      </div>

      {isChatSupEnabled && (
        <>
          <div className="config-form-row">
            <div className="config-field">
              <label className="config-label">Prompt Prep Interval (inferences)</label>
              <input
                type="number"
                min={1}
                className="config-input"
                value={chatSupPrepInterval ?? ""}
                onChange={(e) => {
                  const parsed = parseInt(e.target.value.trim(), 10);
                  updateDraft((d) => {
                    ensureChatSup(d);
                    d.chat_supervision.prep_interval = Number.isNaN(parsed)
                      ? null
                      : Math.max(1, parsed);
                  });
                }}
              />
            </div>

            <div className="config-field">
              <label className="config-label">Max Cadence Adjustment (%)</label>
              <input
                type="number"
                min={0}
                max={50}
                className="config-input"
                value={chatSupMaxPct}
                onChange={(e) => {
                  const parsed = parseInt(e.target.value.trim(), 10);
                  updateDraft((d) => {
                    ensureChatSup(d);
                    d.chat_supervision.max_adjustment_pct = Number.isNaN(parsed)
                      ? 0
                      : Math.min(50, Math.max(0, parsed));
                  });
                }}
              />
            </div>
          </div>

          <div className="config-field">
            <div className="config-label-row">
              <label className="config-label">Chat Supervisor Model Identifier</label>
              <div className="config-preset-pills">
                {DAEMON_MODEL_PRESETS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    className={`config-preset-pill ${chatSupModel === p ? "active" : ""}`}
                    onClick={() =>
                      updateDraft((d) => {
                        ensureChatSup(d);
                        d.chat_supervision.model = p;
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
              value={chatSupModel}
              placeholder="e.g. openai/gpt-oss-120b"
              onChange={(e) =>
                updateDraft((d) => {
                  ensureChatSup(d);
                  d.chat_supervision.model = e.target.value;
                })
              }
            />
          </div>

          <div className="config-field">
            <div className="config-label-row">
              <label className="config-label">
                Chat Supervisor Provider:{" "}
                <span className="config-label-subtle">
                  {hasCustomChatSupProvider
                    ? "Custom provider configured"
                    : "Inherits agent-level provider"}
                </span>
              </label>
              {hasCustomChatSupProvider ? (
                <button
                  type="button"
                  className="config-clear-btn"
                  onClick={() =>
                    updateDraft((d) => {
                      ensureChatSup(d);
                      d.chat_supervision.provider = null;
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
                      ensureChatSup(d, true);
                      d.chat_supervision.provider = {
                        provider: "openrouter",
                        credential: "openrouter",
                      };
                    })
                  }
                >
                  + Use Custom Provider
                </button>
              )}
            </div>
          </div>

          {hasCustomChatSupProvider && (
            <InferenceProviderFields
              format={chatSupProvider?.provider ?? chatSupProvider?.format ?? "openrouter"}
              credential={chatSupProvider?.credential ?? null}
              labels={{
                format: "Chat Supervisor Provider",
                credential: "Chat Supervisor Credential",
                clearBtn: "Clear",
                credentialPlaceholder: "-- Inherit from agent --",
              }}
              onChangeFormat={(fmt) =>
                updateDraft((d) => {
                  ensureChatSup(d, true);
                  d.chat_supervision.provider.provider = fmt;
                  delete d.chat_supervision.provider.format;
                  delete d.chat_supervision.provider.base_url;
                })
              }
              onChangeCredential={(cred) =>
                updateDraft((d) => {
                  ensureChatSup(d, true);
                  d.chat_supervision.provider.credential = cred;
                })
              }
            />
          )}
        </>
      )}

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">Custom System Prompt</label>
          {currentSystemPrompt !== null && (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  d.system_prompt = null;
                })
              }
            >
              Clear (set null)
            </button>
          )}
        </div>
        <textarea
          className="config-textarea"
          rows={4}
          value={currentSystemPrompt ?? ""}
          placeholder="Optional custom instructions injected into <custom_instructions>..."
          onChange={(e) => {
            const val = e.target.value;
            updateDraft((d) => {
              d.system_prompt = val === "" ? null : val;
            });
          }}
        />
      </div>
    </div>
  );
}

