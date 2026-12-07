import { useEffect, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Check,
  Code,
  Copy,
  Eye,
  EyeOff,
  FolderPlus,
  KeyRound,
  List,
  Lock,
  Plus,
  RefreshCw,
  Save,
  Trash2,
  X,
} from "lucide-react";
import {
  createOrUpdateVaultSecret,
  getVaultToken,
  listVaultSecrets,
} from "../api/client";
import type { SystemSettings, VaultSecretItem } from "../api/types";
import { CredentialsTab } from "./CredentialsTab";

interface SettingsModalProps {
  isOpen: boolean;
  initialSettings: SystemSettings;
  onClose: () => void;
  onSave: (updatedSettings: SystemSettings) => Promise<void>;
}

interface KeyValuePair {
  key: string;
  value: string;
}

export function SettingsModal({
  isOpen,
  initialSettings,
  onClose,
  onSave,
}: SettingsModalProps) {
  const [skillDirectories, setSkillDirectories] = useState<string[]>([]);
  const [terminalTimeoutSeconds, setTerminalTimeoutSeconds] = useState<number>(300);
  const [enableDelete, setEnableDelete] = useState<boolean>(false);
  const [showTreeCosts, setShowTreeCosts] = useState<boolean>(true);
  const [apiBatchSize, setApiBatchSize] = useState<number>(50);
  const [uiBatchSize, setUiBatchSize] = useState<number>(200);
  const [memoryBatchSize, setMemoryBatchSize] = useState<number>(300);
  const [recursionLimit, setRecursionLimit] = useState<number>(5000);
  const [newDirectory, setNewDirectory] = useState<string>("");
  const [rawJson, setRawJson] = useState<string>("");
  const [activeTab, setActiveTab] = useState<"paths" | "credentials" | "secrets" | "json">("paths");
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);

  // Secrets tab state
  const [secrets, setSecrets] = useState<VaultSecretItem[]>([]);
  const [secretsLoading, setSecretsLoading] = useState<boolean>(false);
  const [secretsError, setSecretsError] = useState<string | null>(null);
  const [secretsSuccess, setSecretsSuccess] = useState<string | null>(null);
  const [copiedExpr, setCopiedExpr] = useState<string | null>(null);
  const [newSecretPath, setNewSecretPath] = useState<string>("");
  const [secretFields, setSecretFields] = useState<KeyValuePair[]>([
    { key: "value", value: "" },
  ]);
  const [secretSaving, setSecretSaving] = useState<boolean>(false);

  // OpenBao login token state
  const [vaultToken, setVaultToken] = useState<string | null>(null);
  const [tokenRevealed, setTokenRevealed] = useState<boolean>(false);
  const [tokenLoading, setTokenLoading] = useState<boolean>(false);
  const [tokenCopied, setTokenCopied] = useState<boolean>(false);

  const loadSecrets = async () => {
    setSecretsLoading(true);
    setSecretsError(null);
    try {
      const res = await listVaultSecrets();
      setSecrets(res.secrets || []);
    } catch (err: any) {
      setSecretsError(err.message || "Failed to load secrets from OpenBao");
    } finally {
      setSecretsLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      const dirs = initialSettings.skill_directories || [];
      setSkillDirectories([...dirs]);
      setTerminalTimeoutSeconds(
        typeof initialSettings.terminal_session_timeout_seconds === "number"
          ? initialSettings.terminal_session_timeout_seconds
          : 300
      );
      setEnableDelete(Boolean(initialSettings.enable_delete));
      setShowTreeCosts(
        typeof initialSettings.show_tree_costs === "boolean"
          ? initialSettings.show_tree_costs
          : true
      );
      setApiBatchSize(
        typeof initialSettings.api_batch_size === "number"
          ? initialSettings.api_batch_size
          : 50
      );
      setUiBatchSize(
        typeof initialSettings.ui_batch_size === "number"
          ? initialSettings.ui_batch_size
          : 200
      );
      setMemoryBatchSize(
        typeof initialSettings.memory_batch_size === "number"
          ? initialSettings.memory_batch_size
          : 300
      );
      setRecursionLimit(
        typeof initialSettings.recursion_limit === "number"
          ? initialSettings.recursion_limit
          : 5000
      );
      setRawJson(JSON.stringify(initialSettings, null, 2));
      setNewDirectory("");
      setError(null);
      setSuccess(false);
      setActiveTab("paths");
      setSecretsError(null);
      setSecretsSuccess(null);
      setVaultToken(null);
      setTokenRevealed(false);
      setTokenCopied(false);
    }
  }, [isOpen, initialSettings]);

  useEffect(() => {
    if (isOpen && activeTab === "secrets") {
      void loadSecrets();
    }
  }, [isOpen, activeTab]);

  if (!isOpen) return null;

  const handleAddDirectory = () => {
    const trimmed = newDirectory.trim();
    if (!trimmed) return;
    if (skillDirectories.includes(trimmed)) {
      setError(`Directory "${trimmed}" is already added.`);
      return;
    }
    const updated = [...skillDirectories, trimmed];
    setSkillDirectories(updated);
    setNewDirectory("");
    setError(null);
    setRawJson(JSON.stringify({ skill_directories: updated }, null, 2));
  };

  const handleRemoveDirectory = (index: number) => {
    const updated = skillDirectories.filter((_, i) => i !== index);
    setSkillDirectories(updated);
    setError(null);
    setRawJson(JSON.stringify({ skill_directories: updated }, null, 2));
  };

  const handleSwitchTab = (tab: "paths" | "credentials" | "secrets" | "json") => {
    if (activeTab === "json" && tab !== "json") {
      try {
        const parsed = JSON.parse(rawJson);
        if (parsed && Array.isArray(parsed.skill_directories)) {
          setSkillDirectories(parsed.skill_directories.map(String));
          if (typeof parsed.enable_delete === "boolean") {
            setEnableDelete(parsed.enable_delete);
          }
          if (typeof parsed.show_tree_costs === "boolean") {
            setShowTreeCosts(parsed.show_tree_costs);
          }
          setError(null);
        } else {
          setError("JSON must contain a 'skill_directories' array.");
          return;
        }
      } catch (err: any) {
        setError(`Cannot switch view: ${err.message}`);
        return;
      }
    }
    if (tab === "json") {
      setRawJson(
        JSON.stringify(
          {
            skill_directories: skillDirectories,
            terminal_session_timeout_seconds: terminalTimeoutSeconds,
            enable_delete: enableDelete,
            show_tree_costs: showTreeCosts,
            api_batch_size: apiBatchSize,
            ui_batch_size: uiBatchSize,
            memory_batch_size: memoryBatchSize,
            recursion_limit: recursionLimit,
          },
          null,
          2
        )
      );
    }
    setError(null);
    setActiveTab(tab);
  };

  const handleFormatJson = () => {
    try {
      const parsed = JSON.parse(rawJson);
      setRawJson(JSON.stringify(parsed, null, 2));
      setError(null);
    } catch (err: any) {
      setError(`Cannot format: ${err.message}`);
    }
  };

  const handleSave = async () => {
    setError(null);
    let finalDirs: string[] = [];

    if (activeTab === "json") {
      try {
        const parsed = JSON.parse(rawJson);
        if (!parsed || !Array.isArray(parsed.skill_directories)) {
          setError("Configuration must contain a 'skill_directories' array.");
          return;
        }
        finalDirs = parsed.skill_directories.map(String);
      } catch (err: any) {
        setError(`Invalid JSON syntax: ${err.message}`);
        return;
      }
    } else {
      finalDirs = [...skillDirectories];
    }

    setSaving(true);
    try {
      let finalTimeout = terminalTimeoutSeconds;
      let finalEnableDelete = enableDelete;
      let finalShowTreeCosts = showTreeCosts;
      let finalApiBatchSize = apiBatchSize;
      let finalUiBatchSize = uiBatchSize;
      let finalMemoryBatchSize = memoryBatchSize;
      let finalRecursionLimit = recursionLimit;

      if (activeTab === "json") {
        const parsed = JSON.parse(rawJson);
        if (typeof parsed.terminal_session_timeout_seconds === "number") {
          finalTimeout = Math.max(0, Math.floor(parsed.terminal_session_timeout_seconds));
        }
        if (typeof parsed.enable_delete === "boolean") {
          finalEnableDelete = parsed.enable_delete;
        }
        if (typeof parsed.show_tree_costs === "boolean") {
          finalShowTreeCosts = parsed.show_tree_costs;
        }
        if (typeof parsed.api_batch_size === "number") {
          finalApiBatchSize = Math.max(1, Math.floor(parsed.api_batch_size));
        }
        if (typeof parsed.ui_batch_size === "number") {
          finalUiBatchSize = Math.max(1, Math.floor(parsed.ui_batch_size));
        }
        if (typeof parsed.memory_batch_size === "number") {
          finalMemoryBatchSize = Math.max(1, Math.floor(parsed.memory_batch_size));
        }
        if (typeof parsed.recursion_limit === "number") {
          finalRecursionLimit = Math.max(1, Math.floor(parsed.recursion_limit));
        }
      }

      if (finalApiBatchSize > finalUiBatchSize) {
        setError(`API batch size (${finalApiBatchSize}) cannot exceed UI batch size (${finalUiBatchSize}).`);
        setSaving(false);
        return;
      }
      if (finalUiBatchSize > finalMemoryBatchSize) {
        setError(`UI batch size (${finalUiBatchSize}) cannot exceed memory batch size (${finalMemoryBatchSize}).`);
        setSaving(false);
        return;
      }

      await onSave({
        skill_directories: finalDirs,
        terminal_session_timeout_seconds: finalTimeout,
        enable_delete: finalEnableDelete,
        show_tree_costs: finalShowTreeCosts,
        api_batch_size: finalApiBatchSize,
        ui_batch_size: finalUiBatchSize,
        memory_batch_size: finalMemoryBatchSize,
        recursion_limit: finalRecursionLimit,
      });
      setSuccess(true);
      setTimeout(() => {
        onClose();
      }, 600);
    } catch (err: any) {
      setError(`Failed to save settings: ${err.message || String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const handleToggleRevealToken = async () => {
    if (tokenRevealed) {
      setTokenRevealed(false);
      return;
    }
    if (vaultToken !== null) {
      setTokenRevealed(true);
      return;
    }
    setTokenLoading(true);
    setSecretsError(null);
    try {
      const res = await getVaultToken();
      setVaultToken(res.token || "");
      setTokenRevealed(true);
    } catch (err: any) {
      setSecretsError(err.message || "Failed to retrieve OpenBao login token");
    } finally {
      setTokenLoading(false);
    }
  };

  const handleCopyToken = async () => {
    try {
      let tokenToCopy = vaultToken;
      if (tokenToCopy === null) {
        const res = await getVaultToken();
        tokenToCopy = res.token || "";
        setVaultToken(tokenToCopy);
      }
      if (tokenToCopy) {
        await navigator.clipboard.writeText(tokenToCopy);
        setTokenCopied(true);
        setTimeout(() => setTokenCopied(false), 2000);
      }
    } catch (err: any) {
      setSecretsError(err.message || "Failed to copy OpenBao token");
    }
  };

  const handleAddSecretField = () => {
    setSecretFields([...secretFields, { key: "", value: "" }]);
  };

  const handleRemoveSecretField = (index: number) => {
    if (secretFields.length <= 1) return;
    setSecretFields(secretFields.filter((_, i) => i !== index));
  };

  const handleSecretFieldChange = (
    index: number,
    param: "key" | "value",
    val: string
  ) => {
    const updated = [...secretFields];
    updated[index][param] = val;
    setSecretFields(updated);
  };

  const handleSaveSecret = async (e: FormEvent) => {
    e.preventDefault();
    const cleanPath = newSecretPath.trim().replace(/^\/+/, "");
    if (!cleanPath) {
      setSecretsError("Secret path cannot be empty.");
      return;
    }

    const data: Record<string, string> = {};
    for (const f of secretFields) {
      const k = f.key.trim();
      if (!k) {
        setSecretsError("Field key cannot be empty.");
        return;
      }
      data[k] = f.value;
    }

    setSecretSaving(true);
    setSecretsError(null);
    setSecretsSuccess(null);
    try {
      await createOrUpdateVaultSecret(cleanPath, data);
      setSecretsSuccess(`Secret at '/${cleanPath}' saved.`);
      setNewSecretPath("");
      setSecretFields([{ key: "value", value: "" }]);
      await loadSecrets();
    } catch (err: any) {
      setSecretsError(err.message || "Failed to save secret to OpenBao");
    } finally {
      setSecretSaving(false);
    }
  };

  const copySecretExpr = (expr: string) => {
    void navigator.clipboard.writeText(expr);
    setCopiedExpr(expr);
    setTimeout(() => setCopiedExpr(null), 2000);
  };

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div className="modal-title">
            <span className="font-semibold text-zinc-100">System Settings</span>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Close modal"
          >
            <X size={18} />
          </button>
        </div>

        <div className="modal-body">
          {/* View Mode Toggle */}
          <div style={{ display: "flex", gap: "6px", marginBottom: "8px" }}>
            <button
              type="button"
              className={`btn-secondary ${activeTab === "paths" ? "active" : ""}`}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "4px",
                padding: "4px 10px",
                fontSize: "0.8rem",
                borderRadius: "4px",
                border: "1px solid var(--border-color)",
                background: activeTab === "paths" ? "var(--bg-tertiary)" : "transparent",
                color: activeTab === "paths" ? "#38bdf8" : "var(--text-secondary)",
                cursor: "pointer",
              }}
              onClick={() => handleSwitchTab("paths")}
            >
              <List size={14} />
              <span>General</span>
            </button>
            <button
              type="button"
              className={`btn-secondary ${activeTab === "credentials" ? "active" : ""}`}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "4px",
                padding: "4px 10px",
                fontSize: "0.8rem",
                borderRadius: "4px",
                border: "1px solid var(--border-color)",
                background: activeTab === "credentials" ? "var(--bg-tertiary)" : "transparent",
                color: activeTab === "credentials" ? "#38bdf8" : "var(--text-secondary)",
                cursor: "pointer",
              }}
              onClick={() => handleSwitchTab("credentials")}
            >
              <KeyRound size={14} />
              <span>Credentials</span>
            </button>
            <button
              type="button"
              className={`btn-secondary ${activeTab === "secrets" ? "active" : ""}`}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "4px",
                padding: "4px 10px",
                fontSize: "0.8rem",
                borderRadius: "4px",
                border: "1px solid var(--border-color)",
                background: activeTab === "secrets" ? "var(--bg-tertiary)" : "transparent",
                color: activeTab === "secrets" ? "#38bdf8" : "var(--text-secondary)",
                cursor: "pointer",
              }}
              onClick={() => handleSwitchTab("secrets")}
            >
              <Lock size={14} />
              <span>Secrets</span>
            </button>
            <button
              type="button"
              className={`btn-secondary ${activeTab === "json" ? "active" : ""}`}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "4px",
                padding: "4px 10px",
                fontSize: "0.8rem",
                borderRadius: "4px",
                border: "1px solid var(--border-color)",
                background: activeTab === "json" ? "var(--bg-tertiary)" : "transparent",
                color: activeTab === "json" ? "#38bdf8" : "var(--text-secondary)",
                cursor: "pointer",
              }}
              onClick={() => handleSwitchTab("json")}
            >
              <Code size={14} />
              <span>Raw JSON</span>
            </button>
          </div>

          {activeTab === "paths" && (
            <>
              {/* Prominent Warning Banner */}
              <div
                style={{
                  background: "rgba(245, 158, 11, 0.12)",
                  border: "1px solid rgba(245, 158, 11, 0.35)",
                  color: "#fbbf24",
                  padding: "8px 12px",
                  borderRadius: "6px",
                  fontSize: "0.8rem",
                  lineHeight: 1.4,
                  display: "flex",
                  gap: "8px",
                  alignItems: "flex-start",
                  marginBottom: "8px",
                }}
              >
                <AlertTriangle size={18} className="shrink-0 mt-0.5 text-amber-400" />
                <div>
                  <strong>System-level skills are DISRECOMMENDED</strong> and subject to removal.
                  They bypass workspace isolation and Git-tracked provenance. Prefer agent-level skills in{" "}
                  <code>&lt;workspace&gt;/data/.skills/</code>.
                </div>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                <div style={{ display: "flex", gap: "6px" }}>
                  <input
                    type="text"
                    placeholder="Host path (e.g. ~/.seamus/skills or ~/.skills)"
                    value={newDirectory}
                    onChange={(e) => setNewDirectory(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddDirectory();
                      }
                    }}
                    style={{
                      flex: 1,
                      background: "#090d16",
                      border: "1px solid var(--border-color)",
                      borderRadius: "5px",
                      padding: "6px 10px",
                      color: "var(--text-primary)",
                      fontSize: "0.85rem",
                      outline: "none",
                    }}
                  />
                  <button
                    type="button"
                    onClick={handleAddDirectory}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "4px",
                      background: "#0284c7",
                      border: "none",
                      color: "#fff",
                      borderRadius: "5px",
                      padding: "6px 12px",
                      fontSize: "0.8rem",
                      cursor: "pointer",
                    }}
                  >
                    <FolderPlus size={14} />
                    <span>Add</span>
                  </button>
                </div>

                <div
                  style={{
                    maxHeight: "220px",
                    overflowY: "auto",
                    border: "1px solid var(--border-color)",
                    borderRadius: "6px",
                    background: "#090d16",
                  }}
                >
                  {skillDirectories.length === 0 ? (
                    <div
                      style={{
                        padding: "16px",
                        textAlign: "center",
                        color: "var(--text-secondary)",
                        fontSize: "0.82rem",
                      }}
                    >
                      No system skill directories configured.
                    </div>
                  ) : (
                    skillDirectories.map((dir, idx) => (
                      <div
                        key={dir + idx}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          padding: "8px 12px",
                          borderBottom:
                            idx < skillDirectories.length - 1
                              ? "1px solid rgba(255, 255, 255, 0.05)"
                              : "none",
                          fontSize: "0.82rem",
                          fontFamily: "var(--font-mono)",
                          color: "#bae6fd",
                        }}
                      >
                        <span style={{ wordBreak: "break-all" }}>{dir}</span>
                        <button
                          type="button"
                          onClick={() => handleRemoveDirectory(idx)}
                          style={{
                            background: "transparent",
                            border: "none",
                            color: "#f87171",
                            cursor: "pointer",
                            padding: "2px",
                            display: "flex",
                            alignItems: "center",
                          }}
                          title="Remove directory"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div className="form-group" style={{ marginTop: "10px" }}>
                <label className="form-label" htmlFor="terminal-timeout-input">
                  Terminal Session Inactivity Timeout (seconds, 0 = never expire)
                </label>
                <input
                  id="terminal-timeout-input"
                  type="number"
                  min={0}
                  step={30}
                  className="form-input"
                  value={terminalTimeoutSeconds}
                  onChange={(e) => {
                    const val = Math.max(0, Number.parseInt(e.target.value || "0", 10) || 0);
                    setTerminalTimeoutSeconds(val);
                  }}
                />
              </div>

              <div className="form-group" style={{ marginTop: "10px" }}>
                <label className="form-label" htmlFor="api-batch-size-input">
                  API batch size (bubbles fetched per API batch)
                </label>
                <input
                  id="api-batch-size-input"
                  type="number"
                  min={1}
                  step={10}
                  className="form-input"
                  value={apiBatchSize}
                  onChange={(e) => {
                    const val = Math.max(1, Number.parseInt(e.target.value || "1", 10) || 1);
                    setApiBatchSize(val);
                  }}
                />
              </div>

              <div className="form-group" style={{ marginTop: "10px" }}>
                <label className="form-label" htmlFor="ui-batch-size-input">
                  UI batch size (bubbles rendered before and after scroll position)
                </label>
                <input
                  id="ui-batch-size-input"
                  type="number"
                  min={1}
                  step={20}
                  className="form-input"
                  value={uiBatchSize}
                  onChange={(e) => {
                    const val = Math.max(1, Number.parseInt(e.target.value || "1", 10) || 1);
                    setUiBatchSize(val);
                  }}
                />
              </div>

              <div className="form-group" style={{ marginTop: "10px" }}>
                <label className="form-label" htmlFor="memory-batch-size-input">
                  memory batch size (bubbles retained in memory before and after scroll position)
                </label>
                <input
                  id="memory-batch-size-input"
                  type="number"
                  min={1}
                  step={50}
                  className="form-input"
                  value={memoryBatchSize}
                  onChange={(e) => {
                    const val = Math.max(1, Number.parseInt(e.target.value || "1", 10) || 1);
                    setMemoryBatchSize(val);
                  }}
                />
              </div>

              <div className="form-group" style={{ marginTop: "10px" }}>
                <label className="form-label" htmlFor="recursion-limit-input">
                  Graph recursion limit (max LangGraph supersteps per turn)
                </label>
                <input
                  id="recursion-limit-input"
                  type="number"
                  min={1}
                  step={100}
                  className="form-input"
                  value={recursionLimit}
                  onChange={(e) => {
                    const val = Math.max(1, Number.parseInt(e.target.value || "1", 10) || 1);
                    setRecursionLimit(val);
                  }}
                />
              </div>

              <div className="form-group" style={{ marginTop: "16px" }}>
                <label className="form-label" style={{ display: "flex", alignItems: "center", gap: "8px", cursor: "pointer" }}>
                  <input
                    id="show-tree-costs-checkbox"
                    type="checkbox"
                    checked={showTreeCosts}
                    onChange={(e) => setShowTreeCosts(e.target.checked)}
                    style={{ cursor: "pointer" }}
                  />
                  <span>Show Costs in Navigation Tree</span>
                </label>
                <p style={{ fontSize: "12px", color: "var(--text-muted, #888)", marginTop: "4px", marginInline: 0 }}>
                  When enabled, accumulated LLM costs are displayed next to agent, session, and thread nodes in the navigation tree.
                </p>
              </div>

              <div className="form-group" style={{ marginTop: "16px" }}>
                <label className="form-label" style={{ display: "flex", alignItems: "center", gap: "8px", cursor: "pointer" }}>
                  <input
                    id="enable-delete-checkbox"
                    type="checkbox"
                    checked={enableDelete}
                    onChange={(e) => setEnableDelete(e.target.checked)}
                    style={{ cursor: "pointer" }}
                  />
                  <span>Enable Delete Features (Dangerous)</span>
                </label>
                <p style={{ fontSize: "12px", color: "var(--text-muted, #888)", marginTop: "4px", marginInline: 0 }}>
                  When enabled, hard delete icons appear next to agents and sessions in the navigation tree. Deletion permanently removes Gitea repositories and local copies.
                </p>
              </div>
            </>
          )}

          {activeTab === "secrets" && (
            <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
              {/* OpenBao Login Token Section */}
              <div
                style={{
                  border: "1px solid var(--border-color)",
                  borderRadius: "6px",
                  padding: "10px 12px",
                  background: "#090d16",
                  display: "flex",
                  flexDirection: "column",
                  gap: "6px",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                    <KeyRound size={14} className="text-amber-400" />
                    <span style={{ fontSize: "0.82rem", fontWeight: 600 }}>
                      OpenBao Login Token
                    </span>
                  </div>
                  <div style={{ display: "flex", gap: "6px" }}>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => void handleToggleRevealToken()}
                      disabled={tokenLoading}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "4px",
                        padding: "3px 8px",
                        fontSize: "0.75rem",
                      }}
                    >
                      {tokenRevealed ? <EyeOff size={13} /> : <Eye size={13} />}
                      <span>{tokenRevealed ? "Hide" : "Reveal Token"}</span>
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => void handleCopyToken()}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "4px",
                        padding: "3px 8px",
                        fontSize: "0.75rem",
                      }}
                    >
                      {tokenCopied ? <Check size={13} /> : <Copy size={13} />}
                      <span>{tokenCopied ? "Copied" : "Copy Token"}</span>
                    </button>
                  </div>
                </div>
                <div
                  style={{
                    fontFamily: "var(--font-mono)",
                    fontSize: "0.78rem",
                    color: tokenRevealed ? "#fde68a" : "var(--text-secondary)",
                    background: "rgba(255, 255, 255, 0.03)",
                    padding: "5px 8px",
                    borderRadius: "4px",
                    wordBreak: "break-all",
                  }}
                >
                  {tokenLoading
                    ? "Loading token..."
                    : tokenRevealed
                      ? vaultToken || "(No token configured)"
                      : "••••••••••••••••••••••••••••"}
                </div>
              </div>

              {/* Existing Secrets List */}
              <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                  }}
                >
                  <span
                    style={{
                      fontSize: "0.78rem",
                      fontWeight: 600,
                      color: "var(--text-secondary)",
                      textTransform: "uppercase",
                    }}
                  >
                    Configured Secrets ({secrets.length})
                  </span>
                  <button
                    type="button"
                    onClick={() => void loadSecrets()}
                    disabled={secretsLoading}
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "var(--text-secondary)",
                      cursor: "pointer",
                      display: "flex",
                      alignItems: "center",
                      gap: "4px",
                      fontSize: "0.75rem",
                    }}
                  >
                    <RefreshCw size={12} className={secretsLoading ? "animate-spin" : ""} />
                    <span>Refresh</span>
                  </button>
                </div>

                <div
                  style={{
                    maxHeight: "160px",
                    overflowY: "auto",
                    border: "1px solid var(--border-color)",
                    borderRadius: "6px",
                    background: "#090d16",
                  }}
                >
                  {secretsLoading && secrets.length === 0 ? (
                    <div
                      style={{
                        padding: "14px",
                        textAlign: "center",
                        color: "var(--text-secondary)",
                        fontSize: "0.8rem",
                      }}
                    >
                      Loading secrets...
                    </div>
                  ) : secrets.length === 0 ? (
                    <div
                      style={{
                        padding: "14px",
                        textAlign: "center",
                        color: "var(--text-secondary)",
                        fontSize: "0.8rem",
                      }}
                    >
                      No secrets stored in OpenBao yet.
                    </div>
                  ) : (
                    secrets.map((sec, idx) => (
                      <div
                        key={sec.path}
                        style={{
                          padding: "8px 10px",
                          borderBottom:
                            idx < secrets.length - 1
                              ? "1px solid rgba(255, 255, 255, 0.05)"
                              : "none",
                          display: "flex",
                          flexDirection: "column",
                          gap: "4px",
                        }}
                      >
                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                          }}
                        >
                          <span
                            style={{
                              fontFamily: "var(--font-mono)",
                              fontSize: "0.82rem",
                              color: "#bae6fd",
                            }}
                          >
                            /{sec.path}
                          </span>
                          {sec.version !== undefined && sec.version !== null && (
                            <span
                              style={{
                                fontSize: "0.7rem",
                                padding: "1px 6px",
                                borderRadius: "4px",
                                background: "rgba(56, 189, 248, 0.15)",
                                color: "#38bdf8",
                                fontFamily: "var(--font-mono)",
                              }}
                            >
                              v{sec.version}
                            </span>
                          )}
                        </div>
                        <div style={{ display: "flex", flexWrap: "wrap", gap: "4px" }}>
                          {sec.keys.map((k) => {
                            const expr =
                              k === "value"
                                ? `\${secret('/${sec.path}')}`
                                : `\${secret(path='/${sec.path}', field='${k}')}`;
                            const isCopied = copiedExpr === expr;
                            return (
                              <button
                                key={k}
                                type="button"
                                onClick={() => copySecretExpr(expr)}
                                title={`Click to copy ${expr}`}
                                style={{
                                  display: "inline-flex",
                                  alignItems: "center",
                                  gap: "4px",
                                  padding: "2px 6px",
                                  fontSize: "0.72rem",
                                  fontFamily: "var(--font-mono)",
                                  borderRadius: "4px",
                                  border: "1px solid var(--border-color)",
                                  background: "rgba(255, 255, 255, 0.04)",
                                  color: isCopied ? "#34d399" : "var(--text-primary)",
                                  cursor: "pointer",
                                }}
                              >
                                <span>{k}</span>
                                {isCopied ? <Check size={10} /> : <Copy size={10} />}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>

              {/* Add / Update Secret Form */}
              <form
                onSubmit={(e) => void handleSaveSecret(e)}
                style={{
                  border: "1px solid var(--border-color)",
                  borderRadius: "6px",
                  padding: "10px 12px",
                  background: "#090d16",
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                }}
              >
                <span
                  style={{
                    fontSize: "0.78rem",
                    fontWeight: 600,
                    color: "var(--text-secondary)",
                    textTransform: "uppercase",
                  }}
                >
                  Add or Update Secret
                </span>
                <input
                  type="text"
                  placeholder="Secret path (e.g. /api-key/inference/openrouter)"
                  value={newSecretPath}
                  onChange={(e) => setNewSecretPath(e.target.value)}
                  style={{
                    background: "var(--bg-primary)",
                    border: "1px solid var(--border-color)",
                    borderRadius: "5px",
                    padding: "5px 8px",
                    color: "var(--text-primary)",
                    fontSize: "0.8rem",
                    fontFamily: "var(--font-mono)",
                  }}
                />
                {secretFields.map((f, idx) => (
                  <div key={idx} style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                    <input
                      type="text"
                      placeholder="Field (default: value)"
                      value={f.key}
                      onChange={(e) => handleSecretFieldChange(idx, "key", e.target.value)}
                      style={{
                        width: "35%",
                        background: "var(--bg-primary)",
                        border: "1px solid var(--border-color)",
                        borderRadius: "5px",
                        padding: "5px 8px",
                        color: "var(--text-primary)",
                        fontSize: "0.8rem",
                        fontFamily: "var(--font-mono)",
                      }}
                    />
                    <input
                      type={f.value.trim().startsWith("${secret(") ? "text" : "password"}
                      placeholder="Secret value"
                      value={f.value}
                      onChange={(e) => handleSecretFieldChange(idx, "value", e.target.value)}
                      style={{
                        flex: 1,
                        background: "var(--bg-primary)",
                        border: "1px solid var(--border-color)",
                        borderRadius: "5px",
                        padding: "5px 8px",
                        color: "var(--text-primary)",
                        fontSize: "0.8rem",
                        fontFamily: "var(--font-mono)",
                      }}
                    />
                    {secretFields.length > 1 && (
                      <button
                        type="button"
                        onClick={() => handleRemoveSecretField(idx)}
                        style={{
                          background: "transparent",
                          border: "none",
                          color: "#f87171",
                          cursor: "pointer",
                          padding: "2px",
                        }}
                        title="Remove field"
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                ))}
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    marginTop: "2px",
                  }}
                >
                  <button
                    type="button"
                    onClick={handleAddSecretField}
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "#38bdf8",
                      fontSize: "0.76rem",
                      cursor: "pointer",
                      display: "flex",
                      alignItems: "center",
                      gap: "4px",
                    }}
                  >
                    <Plus size={12} />
                    <span>Add field</span>
                  </button>
                  <button
                    type="submit"
                    disabled={secretSaving}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "4px",
                      background: "#0284c7",
                      border: "none",
                      color: "#fff",
                      borderRadius: "5px",
                      padding: "5px 12px",
                      fontSize: "0.78rem",
                      cursor: "pointer",
                    }}
                  >
                    <Plus size={13} />
                    <span>{secretSaving ? "Saving..." : "Save Secret"}</span>
                  </button>
                </div>
              </form>

              {secretsError && <div className="alert-error">{secretsError}</div>}
              {secretsSuccess && (
                <div className="alert-success">
                  <Check size={14} /> {secretsSuccess}
                </div>
              )}
            </div>
          )}

          {activeTab === "credentials" && <CredentialsTab />}

          {activeTab === "json" && (
            <div className="editor-wrapper">
              <textarea
                className="json-textarea"
                rows={10}
                value={rawJson}
                onChange={(e) => {
                  setRawJson(e.target.value);
                  setError(null);
                }}
                spellCheck={false}
              />
            </div>
          )}

          {error && <div className="alert-error">{error}</div>}
          {success && (
            <div className="alert-success">
              <Check size={14} /> Settings saved successfully!
            </div>
          )}
        </div>

        <div className="modal-footer">
          {activeTab === "json" ? (
            <button
              type="button"
              className="btn-secondary"
              onClick={handleFormatJson}
              title="Prettify JSON syntax"
            >
              <Code size={14} />
              <span>Format JSON</span>
            </button>
          ) : (
            <div />
          )}

          <div className="footer-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={saving}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={handleSave}
              disabled={saving}
            >
              <Save size={14} />
              <span>{saving ? "Saving..." : "Save Settings"}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
