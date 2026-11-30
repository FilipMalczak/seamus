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
import type { CredentialItem, CredentialLeafInput, CredentialType } from "../api/types";

interface LeafEditorState {
  mode: "secret" | "literal";
  secretPath: string;
  secretField: string;
  literalValue: string;
}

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
    <div className="p-2.5 rounded border border-zinc-800 bg-zinc-900/40 space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium text-zinc-200">{label}</span>
        <div className="flex items-center gap-3 text-xs text-zinc-300">
          <label className="flex items-center gap-1 cursor-pointer">
            <input
              type="radio"
              checked={state.mode === "secret"}
              onChange={() => onChange({ ...state, mode: "secret" })}
            />
            OpenBao Secret
          </label>
          <label className="flex items-center gap-1 cursor-pointer">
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
        <div className="flex gap-2">
          <input
            type="text"
            className="config-input flex-1"
            placeholder="/path/to/secret"
            value={state.secretPath}
            onChange={(e) => onChange({ ...state, secretPath: e.target.value })}
          />
          <input
            type="text"
            className="config-input w-28"
            placeholder="value"
            value={state.secretField}
            onChange={(e) => onChange({ ...state, secretField: e.target.value })}
          />
        </div>
      ) : multiline ? (
        <textarea
          className="config-input w-full font-mono text-xs min-h-[72px]"
          placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
          value={state.literalValue}
          onChange={(e) => onChange({ ...state, literalValue: e.target.value })}
        />
      ) : (
        <input
          type="password"
          className="config-input w-full"
          placeholder="Enter literal value"
          value={state.literalValue}
          onChange={(e) => onChange({ ...state, literalValue: e.target.value })}
        />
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

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h4 className="text-sm font-semibold text-zinc-100 flex items-center gap-1.5">
            <KeyRound className="size-4 text-sky-400" />
            Typed Credentials
          </h4>
          <p className="text-xs text-zinc-400">
            Credentials map typed auth definitions (<code>api_token</code>,{" "}
            <code>login_password</code>, <code>ssh_key</code>) to OpenBao secrets or literals.
            Credential IDs are immutable once created.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <label className="text-xs text-zinc-400 flex items-center gap-1 cursor-pointer">
            <input
              type="checkbox"
              checked={includeArchived}
              onChange={(e) => setIncludeArchived(e.target.checked)}
            />
            Show archived
          </label>
          <button
            type="button"
            className="btn-secondary text-xs px-2 py-1"
            onClick={() => void load()}
          >
            <RefreshCw className={`size-3.5 inline mr-1 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="p-2 rounded bg-rose-950/60 border border-rose-800 text-xs text-rose-300">
          {error}
        </div>
      )}
      {success && (
        <div className="p-2 rounded bg-emerald-950/60 border border-emerald-800 text-xs text-emerald-300">
          {success}
        </div>
      )}

      {/* Existing credentials list */}
      <div className="space-y-2">
        {credentials.length === 0 ? (
          <div className="text-xs text-zinc-500 py-3 text-center border border-dashed border-zinc-800 rounded">
            No credentials configured yet.
          </div>
        ) : (
          credentials.map((item) => (
            <div
              key={item.id}
              className="p-2.5 rounded border border-zinc-800 bg-zinc-900/50 flex items-start justify-between gap-3"
            >
              <div className="space-y-1 min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-mono text-xs font-semibold text-zinc-100">{item.id}</span>
                  <span className="text-[11px] px-1.5 py-0.5 rounded bg-zinc-800 text-sky-300 font-mono">
                    {item.type}
                  </span>
                  {item.status === "ok" ? (
                    <span className="text-[11px] px-1.5 py-0.5 rounded bg-emerald-950 text-emerald-300 flex items-center gap-1">
                      <CheckCircle2 className="size-3" /> ok
                    </span>
                  ) : (
                    <span
                      className="text-[11px] px-1.5 py-0.5 rounded bg-amber-950 text-amber-300 flex items-center gap-1"
                      title={item.status_reason ?? undefined}
                    >
                      <ShieldAlert className="size-3" /> {item.status}
                    </span>
                  )}
                  <span className="text-[11px] text-zinc-400">
                    used by {item.used_by_count}
                  </span>
                  {item.archived && (
                    <span className="text-[11px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-400">
                      archived
                    </span>
                  )}
                </div>
                {item.description && (
                  <div className="text-xs text-zinc-400">{item.description}</div>
                )}
                <div className="flex flex-wrap gap-2 text-[11px] text-zinc-400 font-mono">
                  {Object.entries(item.leaves).map(([k, leaf]) => (
                    <span key={k} className="bg-zinc-950/60 px-1.5 py-0.5 rounded border border-zinc-800/80">
                      {k}:{" "}
                      {"$secret" in leaf
                        ? `secret(${leaf.$secret.path}#${leaf.$secret.field})`
                        : "literal(***)"}
                    </span>
                  ))}
                </div>
              </div>
              {!item.archived && (
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    className="btn-secondary text-xs px-2 py-1"
                    onClick={() => void handleTest(item.id)}
                  >
                    Test
                  </button>
                  <button
                    type="button"
                    className="btn-secondary text-xs px-2 py-1"
                    onClick={() => handleEdit(item)}
                  >
                    Edit
                  </button>
                  <button
                    type="button"
                    className="btn-secondary text-xs px-2 py-1 text-rose-300"
                    onClick={() => void handleArchive(item.id)}
                    title="Archive credential"
                  >
                    <Archive className="size-3.5" />
                  </button>
                </div>
              )}
            </div>
          ))
        )}
      </div>

      {/* Create / Edit form */}
      <div className="p-3 rounded border border-zinc-800 bg-zinc-900/30 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-zinc-200 flex items-center gap-1">
            <Plus className="size-3.5" />
            {editingId ? `Edit Credential "${editingId}"` : "Create Credential"}
          </span>
          {editingId && (
            <button type="button" className="config-clear-btn" onClick={resetForm}>
              Cancel Edit
            </button>
          )}
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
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
          <div>
            <label className="config-label">Type</label>
            <select
              className="config-select"
              value={credType}
              onChange={(e) => setCredType(e.target.value as CredentialType)}
            >
              <option value="api_token">api_token (API / Bearer Token)</option>
              <option value="login_password">login_password (Username + Password)</option>
              <option value="ssh_key">ssh_key (SSH Private Key)</option>
            </select>
          </div>
        </div>

        <div>
          <label className="config-label">Description (optional)</label>
          <input
            type="text"
            className="config-input"
            placeholder="e.g. OpenRouter production key"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>

        {credType === "api_token" && (
          <div className="space-y-2">
            <LeafEditor label="Token" state={tokenLeaf} onChange={setTokenLeaf} />
            {tokenLeaf.mode === "secret" && (
              <div className="space-y-1.5">
                <label className="text-xs text-zinc-400 flex items-center gap-1.5 cursor-pointer">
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
          <div className="space-y-2">
            <LeafEditor label="Username" state={usernameLeaf} onChange={setUsernameLeaf} />
            <LeafEditor label="Password" state={passwordLeaf} onChange={setPasswordLeaf} />
          </div>
        )}

        {credType === "ssh_key" && (
          <div className="space-y-2">
            <LeafEditor
              label="Private Key"
              state={privateKeyLeaf}
              onChange={setPrivateKeyLeaf}
              multiline
            />
            <label className="text-xs text-zinc-400 flex items-center gap-1.5 cursor-pointer">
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

        <div className="flex justify-end">
          <button
            type="button"
            className="btn-primary text-xs px-3 py-1.5"
            disabled={saving}
            onClick={() => void handleSave()}
          >
            {saving ? "Saving..." : editingId ? "Update Credential" : "Create Credential"}
          </button>
        </div>
      </div>
    </div>
  );
}

