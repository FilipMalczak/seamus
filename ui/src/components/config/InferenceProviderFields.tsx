import { CredentialPicker } from "./CredentialPicker";
import { BASE_URL_PRESETS } from "./presets";

interface InferenceProviderFieldsProps {
  format: string;
  baseUrl: string;
  credential: string | null;
  sessionTracking?: boolean;
  labels?: {
    format?: string;
    baseUrl?: string;
    credential?: string;
    clearBtn?: string;
    credentialPlaceholder?: string;
  };
  onChangeFormat: (val: string) => void;
  onChangeBaseUrl: (val: string) => void;
  onChangeCredential: (val: string | null) => void;
  onChangeSessionTracking?: (val: boolean) => void;
}

export function InferenceProviderFields({
  format,
  baseUrl,
  credential,
  sessionTracking,
  labels,
  onChangeFormat,
  onChangeBaseUrl,
  onChangeCredential,
  onChangeSessionTracking,
}: InferenceProviderFieldsProps) {
  const formatLabel = labels?.format ?? "Inference Format";
  const baseUrlLabel = labels?.baseUrl ?? "Base URL";
  const credentialLabel = labels?.credential ?? "API Token Credential";
  const clearBtnLabel = labels?.clearBtn ?? "Clear (set null)";
  const credentialPlaceholder =
    labels?.credentialPlaceholder ?? "-- Select API token credential --";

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
            <option value="openrouter">openrouter (OpenRouter)</option>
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
                  onClick={() => {
                    onChangeBaseUrl(p.url);
                    onChangeFormat(p.format);
                  }}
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

      <CredentialPicker
        credential={credential}
        requiredType="api_token"
        label={credentialLabel}
        clearBtnLabel={clearBtnLabel}
        placeholder={credentialPlaceholder}
        onChangeCredential={onChangeCredential}
      />

      {format === "openrouter" && onChangeSessionTracking && (
        <div className="config-field">
          <label className="config-checkbox-label">
            <input
              type="checkbox"
              checked={sessionTracking ?? true}
              onChange={(e) => onChangeSessionTracking(e.target.checked)}
            />
            <span>OpenRouter Session Tracking</span>
          </label>
          <div className="config-hint">
            Sends UUID session_id for OpenRouter sticky routing and prompt-cache affinity.
          </div>
        </div>
      )}
    </>
  );
}
