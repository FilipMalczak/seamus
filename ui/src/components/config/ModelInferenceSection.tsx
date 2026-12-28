import type { AgentConfig } from "../../api/types";
import { InferenceProviderFields } from "./InferenceProviderFields";
import { MODEL_PRESETS } from "./presets";

interface ModelInferenceSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

export function ModelInferenceSection({
  draft,
  initialConfig,
  updateDraft,
}: ModelInferenceSectionProps) {
  const currentModel = draft.model_name ?? initialConfig.model_name ?? "";
  const currentFormat =
    draft.inference?.provider ??
    draft.inference?.format ??
    initialConfig.inference?.provider ??
    initialConfig.inference?.format ??
    "openrouter";
  const currentBaseUrl =
    draft.inference?.base_url ?? initialConfig.inference?.base_url ?? "";
  const currentCredential =
    draft.inference?.credential !== undefined
      ? draft.inference.credential
      : initialConfig.inference?.credential ?? null;
  const currentReasoningEffort =
    draft.inference?.reasoning_effort ??
    initialConfig.inference?.reasoning_effort ??
    "default";
  const currentSessionTracking =
    draft.inference?.openrouter_session_tracking ??
    initialConfig.inference?.openrouter_session_tracking ??
    true;
  const isPresetModel = MODEL_PRESETS.includes(currentModel);

  return (
    <div className="config-form">
      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Model Preset / Catalog</label>
          <select
            className="config-select"
            value={isPresetModel ? currentModel : "__custom__"}
            onChange={(e) => {
              const val = e.target.value;
              if (val !== "__custom__") {
                updateDraft((d) => {
                  d.model_name = val;
                });
              }
            }}
          >
            {MODEL_PRESETS.map((preset) => (
              <option key={preset} value={preset}>
                {preset}
              </option>
            ))}
            <option value="__custom__">Custom model identifier...</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Model Identifier</label>
          <input
            type="text"
            className="config-input"
            value={currentModel}
            placeholder="e.g. openai/gpt-oss-120b"
            onChange={(e) =>
              updateDraft((d) => {
                d.model_name = e.target.value;
              })
            }
          />
        </div>

        <div className="config-field">
          <label className="config-label">Reasoning Effort</label>
          <select
            className="config-select"
            value={currentReasoningEffort}
            onChange={(e) =>
              updateDraft((d) => {
                d.inference.reasoning_effort = e.target.value;
              })
            }
          >
            <option value="default">Default (Provider Decides)</option>
            <option value="none">none (Reasoning Disabled)</option>
            <option value="minimal">minimal</option>
            <option value="low">low</option>
            <option value="medium">medium</option>
            <option value="high">high</option>
            <option value="xhigh">xhigh</option>
          </select>
        </div>
      </div>

      <InferenceProviderFields
        format={currentFormat}
        baseUrl={currentBaseUrl}
        credential={currentCredential}
        sessionTracking={currentSessionTracking}
        onChangeFormat={(val) =>
          updateDraft((d) => {
            if (!d.inference) d.inference = {};
            d.inference.provider = val;
            delete d.inference.format;
          })
        }
        onChangeBaseUrl={(val) =>
          updateDraft((d) => {
            if (!d.inference) d.inference = {};
            d.inference.base_url = val;
          })
        }
        onChangeCredential={(val) =>
          updateDraft((d) => {
            if (!d.inference) d.inference = {};
            d.inference.credential = val;
          })
        }
        onChangeSessionTracking={(val) =>
          updateDraft((d) => {
            if (!d.inference) d.inference = {};
            d.inference.openrouter_session_tracking = val;
          })
        }
      />
    </div>
  );
}
