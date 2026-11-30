import { useEffect, useState } from "react";
import { Plus, RefreshCw } from "lucide-react";
import { listCredentials, upsertCredential } from "../../api/client";
import type { CredentialItem, CredentialType } from "../../api/types";

interface CredentialPickerProps {
  credential: string | null;
  requiredType?: CredentialType;
  allowedTypes?: CredentialType[];
  label?: string;
  clearBtnLabel?: string;
  placeholder?: string;
  onChangeCredential: (val: string | null) => void;
}

export function CredentialPicker({
  credential,
  requiredType = "api_token",
  allowedTypes,
  label = "API Token Credential",
  clearBtnLabel = "Clear (set null)",
  placeholder = "-- Select credential --",
  onChangeCredential,
}: CredentialPickerProps) {
  const effectiveTypes = allowedTypes && allowedTypes.length > 0 ? allowedTypes : [requiredType];
  const [items, setItems] = useState<CredentialItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [showCreate, setShowCreate] = useState<boolean>(false);
  const [newId, setNewId] = useState<string>("");
  const [createType, setCreateType] = useState<CredentialType>(effectiveTypes[0]);
  const [leafMode, setLeafMode] = useState<"secret" | "literal">("secret");
  const [secretPath, setSecretPath] = useState<string>("/api-key/inference/openrouter");
  const [secretField, setSecretField] = useState<string>("value");
  const [literalValue, setLiteralValue] = useState<string>("");
  const [usernameValue, setUsernameValue] = useState<string>("");
  const [createErr, setCreateErr] = useState<string | null>(null);
  const [creating, setCreating] = useState<boolean>(false);

  const loadCredentials = async () => {
    setLoading(true);
    try {
      const res = await listCredentials(
        effectiveTypes.length === 1 ? { type: effectiveTypes[0] } : undefined
      );
      const filtered = (res.credentials || []).filter((c) => effectiveTypes.includes(c.type));
      setItems(filtered);
    } catch {
      // Keep existing list on transient error
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadCredentials();
  }, [effectiveTypes.join(",")]);

  const handleQuickCreate = async () => {
    const trimmedId = newId.trim();
    if (!trimmedId) {
      setCreateErr("Credential ID is required.");
      return;
    }
    setCreateErr(null);
    setCreating(true);
    try {
      const mainLeaf =
        leafMode === "secret"
          ? { $secret: { path: secretPath.trim(), field: secretField.trim() || "value" } }
          : { $literal: literalValue };
      const payload: Record<string, unknown> = { id: trimmedId, type: createType };
      if (createType === "api_token") {
        payload.token = mainLeaf;
      } else if (createType === "login_password") {
        payload.username = { $literal: usernameValue.trim() || "git" };
        payload.password = mainLeaf;
      } else if (createType === "ssh_key") {
        payload.private_key = mainLeaf;
      }
      const saved = await upsertCredential(payload);
      await loadCredentials();
      onChangeCredential(saved.id);
      setShowCreate(false);
      setNewId("");
      setLiteralValue("");
      setUsernameValue("");
    } catch (err: any) {
      setCreateErr(err?.message || "Failed to create credential.");
    } finally {
      setCreating(false);
    }
  };

  const selectedItem = items.find((c) => c.id === credential);
  const showFallbackOption = Boolean(credential && !selectedItem);

  return (
    <div className="config-field">
      <div className="config-label-row">
        <label className="config-label">
          {label}{" "}
          <span className="config-label-subtle">
            ({credential === null ? "null / unset" : selectedItem ? selectedItem.status : "configured"})
          </span>
        </label>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="config-clear-btn"
            onClick={() => void loadCredentials()}
            title="Refresh credentials"
          >
            <RefreshCw className={`size-3 inline ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            className="config-clear-btn"
            onClick={() => setShowCreate((prev) => !prev)}
          >
            <Plus className="size-3 inline mr-0.5" />
            {showCreate ? "Cancel" : "New"}
          </button>
          {credential !== null && (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() => onChangeCredential(null)}
            >
              {clearBtnLabel}
            </button>
          )}
        </div>
      </div>

      <select
        className="config-select"
        value={credential ?? ""}
        onChange={(e) => {
          const val = e.target.value;
          onChangeCredential(val === "" ? null : val);
        }}
      >
        <option value="">{placeholder}</option>
        {showFallbackOption && (
          <option value={credential ?? ""}>
            {credential} {items.length > 0 ? "(missing / archived)" : "(configured)"}
          </option>
        )}
        {items.map((item) => (
          <option key={item.id} value={item.id}>
            {item.id} ({item.status})
          </option>
        ))}
      </select>

      {selectedItem && selectedItem.status !== "ok" && (
        <div className="text-xs text-amber-400 mt-1">
          Credential &ldquo;{selectedItem.id}&rdquo; status: {selectedItem.status}
          {selectedItem.status_reason ? ` — ${selectedItem.status_reason}` : ""}
        </div>
      )}

      {showCreate && (
        <div className="mt-2 p-2.5 rounded border border-zinc-800 bg-zinc-900/60 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-zinc-200">
              Create {effectiveTypes.length === 1 ? createType : "credential"}
            </span>
            {effectiveTypes.length > 1 && (
              <select
                className="config-select w-auto text-xs"
                value={createType}
                onChange={(e) => setCreateType(e.target.value as CredentialType)}
              >
                {effectiveTypes.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            )}
          </div>
          <input
            type="text"
            className="config-input"
            placeholder="Credential ID (e.g. openrouter, github-git)"
            value={newId}
            onChange={(e) => setNewId(e.target.value)}
          />
          {createType === "login_password" && (
            <input
              type="text"
              className="config-input"
              placeholder="Username (e.g. git or x-access-token)"
              value={usernameValue}
              onChange={(e) => setUsernameValue(e.target.value)}
            />
          )}
          <div className="flex items-center gap-3 text-xs text-zinc-300">
            <label className="flex items-center gap-1 cursor-pointer">
              <input
                type="radio"
                checked={leafMode === "secret"}
                onChange={() => setLeafMode("secret")}
              />
              OpenBao Secret
            </label>
            <label className="flex items-center gap-1 cursor-pointer">
              <input
                type="radio"
                checked={leafMode === "literal"}
                onChange={() => setLeafMode("literal")}
              />
              Literal Token
            </label>
          </div>
          {leafMode === "secret" ? (
            <div className="flex gap-2">
              <input
                type="text"
                className="config-input flex-1"
                placeholder="/api-key/inference/openrouter"
                value={secretPath}
                onChange={(e) => setSecretPath(e.target.value)}
              />
              <input
                type="text"
                className="config-input w-28"
                placeholder="value"
                value={secretField}
                onChange={(e) => setSecretField(e.target.value)}
              />
            </div>
          ) : (
            <input
              type="password"
              className="config-input"
              placeholder="Paste API token"
              value={literalValue}
              onChange={(e) => setLiteralValue(e.target.value)}
            />
          )}
          {createErr && <div className="text-xs text-rose-400">{createErr}</div>}
          <div className="flex justify-end">
            <button
              type="button"
              className="btn-primary text-xs px-2.5 py-1"
              disabled={creating}
              onClick={() => void handleQuickCreate()}
            >
              {creating ? "Creating..." : "Create & Select"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
