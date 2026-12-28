import { CredentialPicker } from "./CredentialPicker";

interface InferenceProviderFieldsProps {
  format: string;
  credential: string | null;
  sessionTracking?: boolean;
  labels?: {
    format?: string;
    credential?: string;
    clearBtn?: string;
    credentialPlaceholder?: string;
  };
  onChangeFormat: (val: string) => void;
  onChangeCredential: (val: string | null) => void;
  onChangeSessionTracking?: (val: boolean) => void;
}

export function InferenceProviderFields({
  format,
  credential,
  sessionTracking,
  labels,
  onChangeFormat,
  onChangeCredential,
  onChangeSessionTracking,
}: InferenceProviderFieldsProps) {
  const formatLabel = labels?.format ?? "Provider";
  const credentialLabel = labels?.credential ?? "API Token Credential";
  const clearBtnLabel = labels?.clearBtn ?? "Clear (set null)";
  const credentialPlaceholder =
    labels?.credentialPlaceholder ?? "-- Select API token credential --";

  return (
    <>
      <div className="config-field">
        <label className="config-label">{formatLabel}</label>
        <select
          className="config-select"
          value={format}
          onChange={(e) => onChangeFormat(e.target.value)}
        >
          <option value="openrouter">openrouter (OpenRouter)</option>
          <option value="ollama">ollama (Local Ollama)</option>
          <option value="steerable">steerable (Scripted Responses)</option>
        </select>
      </div>

      {format === "openrouter" && (
        <CredentialPicker
          credential={credential}
          requiredType="api_token"
          label={credentialLabel}
          clearBtnLabel={clearBtnLabel}
          placeholder={credentialPlaceholder}
          onChangeCredential={onChangeCredential}
        />
      )}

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
