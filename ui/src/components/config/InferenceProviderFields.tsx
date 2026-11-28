import { useState } from "react";
import { Eye, EyeOff } from "lucide-react";
import { BASE_URL_PRESETS } from "./presets";

interface InferenceProviderFieldsProps {
  format: string;
  baseUrl: string;
  apiKey: string | null;
  labels?: {
    format?: string;
    baseUrl?: string;
    apiKey?: string;
    clearBtn?: string;
    apiKeyPlaceholder?: string;
    showTitle?: string;
    hideTitle?: string;
  };
  onChangeFormat: (val: string) => void;
  onChangeBaseUrl: (val: string) => void;
  onChangeApiKey: (val: string | null) => void;
}

export function InferenceProviderFields({
  format,
  baseUrl,
  apiKey,
  labels,
  onChangeFormat,
  onChangeBaseUrl,
  onChangeApiKey,
}: InferenceProviderFieldsProps) {
  const [showApiKey, setShowApiKey] = useState<boolean>(false);

  const formatLabel = labels?.format ?? "Inference Format";
  const baseUrlLabel = labels?.baseUrl ?? "Base URL";
  const apiKeyLabel = labels?.apiKey ?? "API Key";
  const clearBtnLabel = labels?.clearBtn ?? "Clear (set null)";
  const apiKeyPlaceholder =
    labels?.apiKeyPlaceholder ?? "${secret('/api-key/inference/openrouter')}";
  const showTitle = labels?.showTitle ?? "Show API key";
  const hideTitle = labels?.hideTitle ?? "Hide API key";

  return (
    <>
      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">{formatLabel}</label>
          <select
            className="config-select"
            value={format}
            onChange={(e) => onChangeFormat(e.target.value)}
          >
            <option value="openai">openai (OpenAI-compatible)</option>
            <option value="ollama">ollama (Local Ollama)</option>
            <option value="steerable">steerable (Scripted Responses)</option>
          </select>
        </div>

        <div className="config-field">
          <div className="config-label-row">
            <label className="config-label">{baseUrlLabel}</label>
            <div className="config-preset-pills">
              {BASE_URL_PRESETS.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  className={`config-preset-pill ${baseUrl === p.url ? "active" : ""}`}
                  onClick={() => onChangeBaseUrl(p.url)}
                >
                  {p.label}
                </button>
              ))}
            </div>
          </div>
          <input
            type="text"
            className="config-input"
            value={baseUrl}
            placeholder="https://openrouter.ai/api/v1"
            onChange={(e) => onChangeBaseUrl(e.target.value)}
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">
            {apiKeyLabel}{" "}
            <span className="config-label-subtle">
              ({apiKey === null ? "null / unset" : "configured"})
            </span>
          </label>
          {apiKey !== null && (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() => onChangeApiKey(null)}
            >
              {clearBtnLabel}
            </button>
          )}
        </div>
        <div className="config-input-with-action">
          <input
            type={
              showApiKey || (apiKey ?? "").trim().startsWith("${secret(")
                ? "text"
                : "password"
            }
            className="config-input"
            value={apiKey ?? ""}
            placeholder={apiKeyPlaceholder}
            onChange={(e) => {
              const val = e.target.value;
              onChangeApiKey(val === "" ? null : val);
            }}
          />
          <button
            type="button"
            className="icon-btn"
            onClick={() => setShowApiKey((prev) => !prev)}
            title={showApiKey ? hideTitle : showTitle}
          >
            {showApiKey ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
          </button>
        </div>
      </div>
    </>
  );
}
