import { useState, type FormEvent } from "react";
import { AlertTriangle, Upload, X } from "lucide-react";

import {
  importSessionArchive,
  type SessionImportResponse,
} from "../api/client";

export interface ImportSessionModalProps {
  isOpen: boolean;
  agents: Array<{ id: string; name?: string | null }>;
  initialAgentId: string | null;
  onClose: () => void;
  onImported: (result: SessionImportResponse, targetAgentId: string) => void | Promise<void>;
}

export function ImportSessionModal({
  isOpen,
  agents,
  initialAgentId,
  onClose,
  onImported,
}: ImportSessionModalProps) {
  const [targetAgentId, setTargetAgentId] = useState<string>(
    initialAgentId || agents[0]?.id || ""
  );
  const [file, setFile] = useState<File | null>(null);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importResult, setImportResult] = useState<SessionImportResponse | null>(null);

  if (!isOpen) return null;

  const effectiveAgentId = targetAgentId || initialAgentId || agents[0]?.id || "";

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!effectiveAgentId || !file) return;
    setImporting(true);
    setError(null);
    try {
      const res = await importSessionArchive(effectiveAgentId, file);
      await onImported(res, effectiveAgentId);
      if (res.warnings.length > 0) {
        setImportResult(res);
      } else {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div
        className="modal-panel import-session-modal"
        data-testid="import-session-modal"
        style={{ maxWidth: "480px" }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <div className="modal-title">
            <h3>Import Session Archive</h3>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close modal">
            <X size={18} />
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
            <label style={{ display: "flex", flexDirection: "column", gap: "6px", fontSize: "0.85rem" }}>
              <span>Landing Agent</span>
              <select
                value={effectiveAgentId}
                onChange={(e) => setTargetAgentId(e.target.value)}
                disabled={importing || Boolean(importResult)}
                data-testid="import-target-agent"
              >
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name || a.id}
                  </option>
                ))}
              </select>
            </label>

            <label style={{ display: "flex", flexDirection: "column", gap: "6px", fontSize: "0.85rem" }}>
              <span>Session Archive (.tar.gz / .seamus.tar.gz)</span>
              <input
                type="file"
                accept=".gz,.tar.gz,.tgz"
                disabled={importing || Boolean(importResult)}
                data-testid="import-archive-file"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
            </label>

            {error && (
              <div className="transcript-error" role="alert">
                {error}
              </div>
            )}

            {importResult && importResult.warnings.length > 0 && (
              <div
                role="status"
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: "6px",
                  padding: "10px 12px",
                  borderRadius: "6px",
                  border: "1px solid rgba(245, 158, 11, 0.4)",
                  background: "rgba(245, 158, 11, 0.1)",
                  fontSize: "0.82rem",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: "6px", fontWeight: 600 }}>
                  <AlertTriangle size={15} className="text-amber-400" />
                  <span>Session imported with recoverable warnings</span>
                </div>
                {importResult.warnings.map((w, idx) => (
                  <div key={idx}>{w}</div>
                ))}
              </div>
            )}
          </div>

          <div className="modal-footer" style={{ display: "flex", justifyContent: "flex-end", gap: "8px", padding: "12px 16px" }}>
            <button type="button" className="btn-secondary" onClick={onClose}>
              {importResult ? "Done" : "Cancel"}
            </button>
            {!importResult && (
              <button
                type="submit"
                className="btn-primary"
                disabled={importing || !effectiveAgentId || !file}
                data-testid="import-session-submit"
                style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}
              >
                <Upload size={14} />
                <span>{importing ? "Importing..." : "Import Session"}</span>
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  );
}
