import { useEffect, useState } from "react";
import { Archive, CheckCircle2, KeyRound, Plus, RefreshCw, ShieldAlert } from "lucide-react";
import {
  archiveCredential,
  createOrUpdateVaultSecret,
  getCredentialImpact,
  listCredentials,
  testCredential,
  upsertCredential,
} from "../api/client";
import type {
  CredentialItem,
  CredentialLeafInput,
  CredentialStatus,
  CredentialType,
} from "../api/types";

interface LeafEditorState {
  mode: "secret" | "literal";
  secretPath: string;
  secretField: string;
  literalValue: string;
}

const STATUS_LABELS: Record<CredentialStatus, string> = {
  ok: "OK",
  missing_credential: "Missing credential",
  archived_credential: "Archived credential",
  type_mismatch: "Type mismatch",
  missing_secret: "Missing secret",
  unreachable_vault: "Unreachable vault",
};

const TYPE_LABELS: Record<CredentialType, string> = {
  api_token: "API token",
  login_password: "Login + password",
  ssh_key: "SSH key",
};

const emptyLeaf = (defaultPath = "/api-key/inference/openrouter"): LeafEditorState => ({
  mode: "secret",
  secretPath: defaultPath,
  secretField: "value",
  literalValue: "",
});

function buildLeafPayload(state: LeafEditorState): CredentialLeafInput {
  if (state.mode === "secret") {
    return {
      $secret: {
        path: state.secretPath.trim(),
        field: state.secretField.trim() || "value",
      },
    };
  }
  return { $literal: state.literalValue };
}

function LeafEditor({
  label,
  state,
  onChange,
  multiline = false,
}: {
  label: string;
  state: LeafEditorState;
  onChange: (next: LeafEditorState) => void;
  multiline?: boolean;
}) {
  return (
    <div className="credentials-leaf-editor" data-testid="credentials-leaf-editor">
      <div className="credentials-leaf-header">
        <span className="credentials-leaf-header-label">{label}</span>
        <div className="credentials-mode-toggle" role="group" aria-label={`${label} source`}>
          <label
            className={`credentials-mode-option${state.mode === "secret" ? " is-active" : ""}`}
          >
            <input
              type="radio"
              checked={state.mode === "secret"}
              onChange={() => onChange({ ...state, mode: "secret" })}
            />
            OpenBao Secret
          </label>
          <label
            className={`credentials-mode-option${state.mode === "literal" ? " is-active" : ""}`}
          >
            <input
              type="radio"
              checked={state.mode === "literal"}
              onChange={() => onChange({ ...state, mode: "literal" })}
            />
            Literal
          </label>
        </div>
      </div>

      {state.mode === "secret" ? (
        <div className="credentials-leaf-inputs">
          <input
            type="text"
            className="config-input credentials-leaf-path"
            placeholder="/path/to/secret"
            value={state.secretPath}
            onChange={(e) => onChange({ ...state, secretPath: e.target.value })}
          />
          <input
            type="text"
            className="config-input credentials-leaf-field"
            placeholder="value"
            value={state.secretField}
            onChange={(e) => onChange({ ...state, secretField: e.target.value })}
          />
        </div>
      ) : multiline ? (
        <textarea
          className="config-input credentials-leaf-literal"
          placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
          value={state.literalValue}
          onChange={(e) => onChange({ ...state, literalValue: e.target.value })}
        />
      ) : (
        <input
          type="password"
          className="config-input"
          placeholder="Enter literal value"
          value={state.literalValue}
          onChange={(e) => onChange({ ...state, literalValue: e.target.value })}
        />
      )}
    </div>
  );
}

function CredentialRow({
  item,
  onTest,
  onEdit,
  onArchive,
}: {
  item: CredentialItem;
  onTest: (id: string) => void;
  onEdit: (item: CredentialItem) => void;
  onArchive: (id: string) => void;
}) {
  const statusLabel = STATUS_LABELS[item.status] ?? item.status;
  return (
    <div
      className={`credentials-item${item.archived ? " is-archived" : ""}`}
      data-testid="credential-item"
      data-credential-id={item.id}
    >
      <div className="credentials-item-main">
        <div className="credentials-item-head">
          <span className="credentials-id" data-testid="credential-id">
            {item.id}
          </span>
          <span className="credentials-badge is-type" title={item.type}>
            {TYPE_LABELS[item.type] ?? item.type}
          </span>
          {item.status === "ok" ? (
            <span className="credentials-badge is-ok">
              <CheckCircle2 /> {statusLabel}
            </span>
          ) : (
            <span className="credentials-badge is-warn" title={item.status_reason ?? statusLabel}>
              <ShieldAlert /> {statusLabel}
            </span>
          )}
          {item.archived && <span className="credentials-badge is-archived">Archived</span>}
          <span className="credentials-usage">used by {item.used_by_count}</span>
        </div>
        {item.description && <div className="credentials-item-desc">{item.description}</div>}
        <div className="credentials-leaf-list">
          {Object.entries(item.leaves).map(([k, leaf]) => (
            <span key={k} className="credentials-leaf">
              <span className="credentials-leaf-key">{k}</span>
              {"$secret" in leaf
                ? `secret(${leaf.$secret.path}#${leaf.$secret.field})`
                : "literal(***)"}
            </span>
          ))}
        </div>
      </div>
      {!item.archived && (
        <div className="credentials-item-actions">
          <button
            type="button"
            className="btn-secondary credentials-action"
            onClick={() => onTest(item.id)}
            data-testid="credential-test"
          >
            Test
          </button>
          <button
            type="button"
            className="btn-secondary credentials-action"
            onClick={() => onEdit(item)}
            data-testid="credential-edit"
          >
            Edit
          </button>
          <button
            type="button"
            className="btn-secondary credentials-action is-danger"
            onClick={() => onArchive(item.id)}
            title="Archive credential"
            aria-label={`Archive credential ${item.id}`}
          >
            <Archive />
          </button>
        </div>
      )}
    </div>
  );
}

export function CredentialsTab() {
  const [credentials, setCredentials] = useState<CredentialItem[]>([]);
  const [includeArchived, setIncludeArchived] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  // Create / edit state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [credId, setCredId] = useState<string>("");
  const [credType, setCredType] = useState<CredentialType>("api_token");
  const [description, setDescription] = useState<string>("");
  const [tokenLeaf, setTokenLeaf] = useState<LeafEditorState>(() =>
    emptyLeaf("/api-key/inference/openrouter")
  );
  const [usernameLeaf, setUsernameLeaf] = useState<LeafEditorState>(() => ({
    mode: "literal",
    secretPath: "/git/username",
    secretField: "value",
    literalValue: "",
  }));
  const [passwordLeaf, setPasswordLeaf] = useState<LeafEditorState>(() =>
    emptyLeaf("/git/token")
  );
  const [privateKeyLeaf, setPrivateKeyLeaf] = useState<LeafEditorState>(() =>
    emptyLeaf("/git/ssh-key")
  );
  const [passphraseLeaf, setPassphraseLeaf] = useState<LeafEditorState>(() =>
    emptyLeaf("/git/ssh-passphrase")
  );
  const [usePassphrase, setUsePassphrase] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);

  // Optional inline secret creation for api_token
  const [showInlineSecret, setShowInlineSecret] = useState<boolean>(false);
  const [inlineSecretValue, setInlineSecretValue] = useState<string>("");

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await listCredentials({ includeArchived });
      setCredentials(res.credentials || []);
    } catch (err: any) {
      setError(err?.message || "Failed to load credentials.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [includeArchived]);

  const resetForm = () => {
    setEditingId(null);
    setCredId("");
    setCredType("api_token");
    setDescription("");
    setTokenLeaf(emptyLeaf("/api-key/inference/openrouter"));
    setUsernameLeaf({
      mode: "literal",
      secretPath: "/git/username",
      secretField: "value",
      literalValue: "",
    });
    setPasswordLeaf(emptyLeaf("/git/token"));
    setPrivateKeyLeaf(emptyLeaf("/git/ssh-key"));
    setPassphraseLeaf(emptyLeaf("/git/ssh-passphrase"));
    setUsePassphrase(false);
    setShowInlineSecret(false);
    setInlineSecretValue("");
  };

  const handleEdit = (item: CredentialItem) => {
    setEditingId(item.id);
    setCredId(item.id);
    setCredType(item.type);
    setDescription(item.description || "");
    const toState = (leaf: any, fallbackPath: string): LeafEditorState => {
      if (leaf && "$secret" in leaf) {
        return {
          mode: "secret",
          secretPath: leaf.$secret.path,
          secretField: leaf.$secret.field,
          literalValue: "",
        };
      }
      return {
        mode: "literal",
        secretPath: fallbackPath,
        secretField: "value",
        literalValue: "",
      };
    };
    if (item.type === "api_token") {
      setTokenLeaf(toState(item.leaves.token, "/api-key/inference/openrouter"));
    } else if (item.type === "login_password") {
      setUsernameLeaf(toState(item.leaves.username, "/git/username"));
      setPasswordLeaf(toState(item.leaves.password, "/git/token"));
    } else if (item.type === "ssh_key") {
      setPrivateKeyLeaf(toState(item.leaves.private_key, "/git/ssh-key"));
      if (item.leaves.passphrase) {
        setUsePassphrase(true);
        setPassphraseLeaf(toState(item.leaves.passphrase, "/git/ssh-passphrase"));
      } else {
        setUsePassphrase(false);
      }
    }
  };

  const handleSave = async () => {
    const trimmedId = credId.trim();
    if (!trimmedId) {
      setError("Credential ID is required.");
      return;
    }
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      if (
        credType === "api_token" &&
        tokenLeaf.mode === "secret" &&
        showInlineSecret &&
        inlineSecretValue.trim()
      ) {
        await createOrUpdateVaultSecret(tokenLeaf.secretPath.trim(), {
          [tokenLeaf.secretField.trim() || "value"]: inlineSecretValue,
        });
      }

      const payload: Record<string, unknown> = {
        id: trimmedId,
        type: credType,
        description: description.trim() || null,
      };
      if (credType === "api_token") {
        payload.token = buildLeafPayload(tokenLeaf);
      } else if (credType === "login_password") {
        payload.username = buildLeafPayload(usernameLeaf);
        payload.password = buildLeafPayload(passwordLeaf);
      } else if (credType === "ssh_key") {
        payload.private_key = buildLeafPayload(privateKeyLeaf);
        payload.passphrase = usePassphrase ? buildLeafPayload(passphraseLeaf) : null;
      }

      const saved = await upsertCredential(payload);
      setSuccess(`Saved credential "${saved.id}" (status: ${saved.status}).`);
      resetForm();
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to save credential.");
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (id: string) => {
    setError(null);
    setSuccess(null);
    try {
      const updated = await testCredential(id);
      setSuccess(`Tested "${id}": ${updated.status}${updated.status_reason ? ` (${updated.status_reason})` : ""}`);
      await load();
    } catch (err: any) {
      setError(err?.message || `Failed to test credential "${id}".`);
    }
  };

  const handleArchive = async (id: string) => {
    setError(null);
    setSuccess(null);
    try {
      const impact = await getCredentialImpact(id);
      if (impact.total_count > 0) {
        const confirmed = window.confirm(
          `Credential "${id}" is referenced by ${impact.total_count} config(s) ` +
            `(template: ${impact.template ? "yes" : "no"}, ` +
            `agents: ${impact.agent_ids.length}, sessions: ${impact.session_ids.length}).\n\n` +
            `Archiving it will block those sessions until reconfigured. Continue?`
        );
        if (!confirmed) return;
      }
      await archiveCredential(id);
      setSuccess(`Archived credential "${id}".`);
      await load();
    } catch (err: any) {
      setError(err?.message || `Failed to archive credential "${id}".`);
    }
  };

  const activeCredentials = credentials.filter((item) => !item.archived);
  const archivedCredentials = credentials.filter((item) => item.archived);

  return (
    <div className="credentials-tab" data-testid="credentials-tab">
      <div className="credentials-header">
        <div className="credentials-title-group">
          <h4 className="credentials-title">
            <KeyRound />
            Typed Credentials
          </h4>
          <p className="credentials-subtitle">
            Credentials map typed auth definitions (<code>api_token</code>,{" "}
            <code>login_password</code>, <code>ssh_key</code>) to OpenBao secrets or literals.
            Credential IDs are immutable once created.
          </p>
        </div>
        <div className="credentials-toolbar">
          <label className="credentials-archived-toggle">
            <input
              type="checkbox"
              checked={includeArchived}
              onChange={(e) => setIncludeArchived(e.target.checked)}
            />
            Show archived
          </label>
          <button
            type="button"
            className="btn-secondary credentials-refresh"
            onClick={() => void load()}
          >
            <RefreshCw className={loading ? "is-spinning" : undefined} />
            Refresh
          </button>
        </div>
      </div>

      {(error || success) && (
        <div className="credentials-alerts">
          {error && (
            <div className="alert-error" data-testid="credentials-error">
              {error}
            </div>
          )}
          {success && (
            <div className="alert-success" data-testid="credentials-success">
              {success}
            </div>
          )}
        </div>
      )}

      <section className="credentials-card">
        <header className="credentials-card-header">
          <div className="credentials-card-title">Known credentials</div>
          <div className="credentials-card-subtitle">
            {credentials.length === 0
              ? "No credentials configured"
              : `${activeCredentials.length} active${
                  archivedCredentials.length > 0
                    ? `, ${archivedCredentials.length} archived`
                    : ""
                }`}
          </div>
        </header>
        <div className="credentials-card-body">
          {credentials.length === 0 ? (
            <div className="credentials-empty" data-testid="credentials-empty">
              No credentials configured yet.
            </div>
          ) : (
            <>
              {activeCredentials.length > 0 && (
                <div className="credentials-list">
                  {activeCredentials.map((item) => (
                    <CredentialRow
                      key={item.id}
                      item={item}
                      onTest={(id) => void handleTest(id)}
                      onEdit={handleEdit}
                      onArchive={(id) => void handleArchive(id)}
                    />
                  ))}
                </div>
              )}
              {archivedCredentials.length > 0 && (
                <div className="credentials-list-group">
                  <div className="credentials-list-group-title">Archived</div>
                  <div className="credentials-list">
                    {archivedCredentials.map((item) => (
                      <CredentialRow
                        key={item.id}
                        item={item}
                        onTest={(id) => void handleTest(id)}
                        onEdit={handleEdit}
                        onArchive={(id) => void handleArchive(id)}
                      />
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </section>

      <section className="credentials-card">
        <header className="credentials-card-header">
          <div className="credentials-card-title">
            <Plus />
            {editingId ? `Edit credential "${editingId}"` : "Create credential"}
          </div>
          {editingId && (
            <button type="button" className="config-clear-btn" onClick={resetForm}>
              Cancel edit
            </button>
          )}
        </header>
        <div className="credentials-card-body credentials-form">
          <div className="credentials-section">
            <div className="credentials-section-title">Identity</div>
            <div className="credentials-field-grid">
              <div className="credentials-field">
                <label className="config-label">Credential ID (immutable slug)</label>
                <input
                  type="text"
                  className="config-input"
                  placeholder="openrouter"
                  value={credId}
                  disabled={Boolean(editingId)}
                  onChange={(e) => setCredId(e.target.value)}
                />
              </div>
              <div className="credentials-field">
                <label className="config-label">Type</label>
                <select
                  className="config-select"
                  value={credType}
                  onChange={(e) => setCredType(e.target.value as CredentialType)}
                  data-testid="credential-type"
                >
                  <option value="api_token">api_token (API / Bearer Token)</option>
                  <option value="login_password">login_password (Username + Password)</option>
                  <option value="ssh_key">ssh_key (SSH Private Key)</option>
                </select>
              </div>
            </div>
            <div className="credentials-field">
              <label className="config-label">Description (optional)</label>
              <input
                type="text"
                className="config-input"
                placeholder="e.g. OpenRouter production key"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>
          </div>

          <div className="credentials-section">
            <div className="credentials-section-title">Leaves</div>

            {credType === "api_token" && (
              <div className="credentials-section-body">
                <LeafEditor label="Token" state={tokenLeaf} onChange={setTokenLeaf} />
                {tokenLeaf.mode === "secret" && (
                  <div className="credentials-inline-secret">
                    <label className="credentials-inline-check">
                      <input
                        type="checkbox"
                        checked={showInlineSecret}
                        onChange={(e) => setShowInlineSecret(e.target.checked)}
                      />
                      Also write/create this secret in OpenBao now
                    </label>
                    {showInlineSecret && (
                      <input
                        type="password"
                        className="config-input"
                        placeholder="Secret value to store in OpenBao at the path above"
                        value={inlineSecretValue}
                        onChange={(e) => setInlineSecretValue(e.target.value)}
                      />
                    )}
                  </div>
                )}
              </div>
            )}

            {credType === "login_password" && (
              <div className="credentials-section-body">
                <LeafEditor label="Username" state={usernameLeaf} onChange={setUsernameLeaf} />
                <LeafEditor label="Password" state={passwordLeaf} onChange={setPasswordLeaf} />
              </div>
            )}

            {credType === "ssh_key" && (
              <div className="credentials-section-body">
                <LeafEditor
                  label="Private Key"
                  state={privateKeyLeaf}
                  onChange={setPrivateKeyLeaf}
                  multiline
                />
                <label className="credentials-inline-check">
                  <input
                    type="checkbox"
                    checked={usePassphrase}
                    onChange={(e) => setUsePassphrase(e.target.checked)}
                  />
                  Key has a passphrase
                </label>
                {usePassphrase && (
                  <LeafEditor
                    label="Passphrase"
                    state={passphraseLeaf}
                    onChange={setPassphraseLeaf}
                  />
                )}
              </div>
            )}
          </div>

          <div className="credentials-form-actions">
            <button
              type="button"
              className="btn-primary credentials-save"
              disabled={saving}
              onClick={() => void handleSave()}
              data-testid="credential-save"
            >
              {saving ? "Saving..." : editingId ? "Update Credential" : "Create Credential"}
            </button>
          </div>
        </div>
      </section>
    </div>
  );
}

