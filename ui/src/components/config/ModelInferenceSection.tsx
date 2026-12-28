import { useEffect, useState } from "react";
import { getProviderInfo, listProviderModels } from "../../api/client";
import type { AgentConfig, ProviderModelInfo, ProviderModelModalities } from "../../api/types";
import { ModalityBreakdown } from "../ModalityBreakdown";
import { InferenceProviderFields } from "./InferenceProviderFields";

const STEERABLE_FALLBACK_MODALITIES: ProviderModelModalities = {
  input: ["text", "image", "audio", "video", "file"],
  output: ["text"],
  tool_result: ["text", "image", "audio", "video", "file"],
};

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

  const providerKey =
    currentFormat === "ollama" || currentFormat === "steerable" ? currentFormat : "openrouter";
  const isOllama = providerKey === "ollama";
  const isSteerable = providerKey === "steerable";

  const [requiresModelIdentifier, setRequiresModelIdentifier] = useState(!isSteerable);
  const [showAllOllamaModels, setShowAllOllamaModels] = useState(false);
  const [providerModels, setProviderModels] = useState<ProviderModelInfo[]>([]);
  const [modelsLoading, setModelsLoading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setRequiresModelIdentifier(!isSteerable);
    getProviderInfo(providerKey)
      .then((info) => {
        if (!cancelled && typeof info?.requires_model_identifier === "boolean") {
          setRequiresModelIdentifier(info.requires_model_identifier);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setRequiresModelIdentifier(!isSteerable);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isSteerable, providerKey]);

  useEffect(() => {
    let cancelled = false;
    setModelsLoading(true);
    listProviderModels(providerKey, isOllama ? { includeRemote: showAllOllamaModels } : undefined)
      .then((models) => {
        if (!cancelled) {
          setProviderModels(Array.isArray(models) ? models : []);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setProviderModels([]);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setModelsLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isOllama, providerKey, showAllOllamaModels]);

  const selectedModelInfo = providerModels.find((m) => m.name === currentModel);
  const isListedModel = Boolean(selectedModelInfo);
  const displayedModalities = isSteerable
    ? providerModels[0]?.modalities ?? STEERABLE_FALLBACK_MODALITIES
    : selectedModelInfo?.modalities;

  return (
    <div className="config-form">
      {requiresModelIdentifier && (
        <div className="config-form-row">
          <div className="config-field">
            <label className="config-label">
              Provider Models {modelsLoading ? "(Loading...)" : ""}
            </label>
            <select
              className="config-select"
              value={isListedModel ? currentModel : "__custom__"}
              onChange={(e) => {
                const val = e.target.value;
                if (val !== "__custom__") {
                  updateDraft((d) => {
                    d.model_name = val;
                  });
                }
              }}
            >
              {providerModels.map((m) => (
                <option key={m.name} value={m.name}>
                  {m.name}
                </option>
              ))}
              <option value="__custom__">
                {providerModels.length === 0 && !modelsLoading
                  ? "Custom model identifier (no catalog models)..."
                  : "Custom model identifier..."}
              </option>
            </select>
            {isOllama && (
              <label className="config-checkbox-label" style={{ marginTop: "6px" }}>
                <input
                  type="checkbox"
                  checked={showAllOllamaModels}
                  onChange={(e) => setShowAllOllamaModels(e.target.checked)}
                />
                <span>
                  Show all Ollama library models (uncheck to list pulled local models only)
                </span>
              </label>
            )}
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
                  if (!d.inference) d.inference = {};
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
      )}

      <div className="config-field">
        <label className="config-label">Model Modalities</label>
        <ModalityBreakdown modalities={displayedModalities} />
      </div>

      <InferenceProviderFields
        format={currentFormat}
        credential={currentCredential}
        sessionTracking={currentSessionTracking}
        onChangeFormat={(val) =>
          updateDraft((d) => {
            if (!d.inference) d.inference = {};
            d.inference.provider = val;
            delete d.inference.format;
            delete d.inference.base_url;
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
