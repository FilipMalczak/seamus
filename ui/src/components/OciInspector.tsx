import { useCallback, useEffect, useState } from "react";
import { AlertCircle, Box, Container, HardDrive, Loader2, RefreshCw } from "lucide-react";
import { getSessionOciInspection } from "../api/client";
import type { OciInspectReport } from "../api/types";

interface OciInspectorProps {
  agentId: string;
  sessionId: string;
  source?: "live" | "archive";
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value.toFixed(value >= 10 ? 1 : 2)} ${units[idx]}`;
}

function shortId(rawId: string): string {
  const cleaned = rawId.replace(/^sha256:/, "");
  return cleaned.slice(0, 12);
}

function humanizeState(state: string): { label: string; tone: "ok" | "warn" | "err" | "muted" } {
  const lower = state.toLowerCase();
  if (lower === "running") return { label: "Running", tone: "ok" };
  if (lower === "paused" || lower === "restarting" || lower === "created") {
    return { label: lower.charAt(0).toUpperCase() + lower.slice(1), tone: "warn" };
  }
  if (lower === "dead" || lower === "removing") {
    return { label: lower.charAt(0).toUpperCase() + lower.slice(1), tone: "err" };
  }
  if (lower === "exited") return { label: "Exited", tone: "muted" };
  return { label: state || "Unknown", tone: "muted" };
}

export function OciInspector({ agentId, sessionId, source = "live" }: OciInspectorProps) {
  const [report, setReport] = useState<OciInspectReport | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const fetchOci = useCallback(async () => {
    if (source === "archive") {
      setReport(null);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await getSessionOciInspection(agentId, sessionId);
      setReport(data);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [agentId, sessionId, source]);

  useEffect(() => {
    void fetchOci();
  }, [fetchOci]);

  if (source === "archive") {
    return (
      <div className="inspector-oci-panel" data-testid="inspector-oci-panel">
        <div className="inspector-empty-state">
          <Container className="inspector-oci-empty-icon" />
          <p>Live OCI daemon inspection is not available on archived sessions.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="inspector-oci-panel" data-testid="inspector-oci-panel">
      <div className="inspector-oci-toolbar">
        <div className="inspector-oci-status-summary">
          <span
            className={`inspector-oci-badge ${
              !report?.dind_available
                ? "tone-muted"
                : report.sidecar_running
                  ? "tone-ok"
                  : "tone-warn"
            }`}
            title={
              report
                ? `dind_available=${String(report.dind_available)}, sidecar_running=${String(report.sidecar_running)}`
                : "loading"
            }
          >
            {!report
              ? "Checking daemon..."
              : !report.dind_available
                ? "DinD disabled"
                : report.sidecar_running
                  ? "Daemon running"
                  : "Daemon stopped"}
          </span>

          {report && (
            <span className="inspector-oci-mono-meta" title="DinD sidecar container name">
              {report.sidecar_name}
            </span>
          )}

          {report && (
            <span
              className="inspector-oci-storage-meta"
              title="Session-scoped /var/lib/docker persistence on disk"
            >
              <HardDrive className="inspector-oci-icon-sm" />
              {report.has_persisted_state
                ? `Persisted state: ${formatBytes(report.persisted_bytes)}`
                : "No persisted OCI state yet"}
            </span>
          )}
        </div>

        <button
          type="button"
          className="inspector-oci-refresh-btn"
          onClick={() => void fetchOci()}
          disabled={loading}
          title="Refresh OCI images and containers"
          aria-label="Refresh OCI images and containers"
        >
          <RefreshCw className={`inspector-oci-icon-sm ${loading ? "spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {error && (
        <div className="inspector-oci-error" role="alert">
          <AlertCircle className="inspector-oci-icon-sm" />
          <span>{error}</span>
        </div>
      )}

      {report?.error && (
        <div className="inspector-oci-error" role="alert">
          <AlertCircle className="inspector-oci-icon-sm" />
          <span>{report.error}</span>
        </div>
      )}

      {loading && !report && (
        <div className="inspector-loading-state">
          <Loader2 className="inspector-oci-icon-md spin" />
          <span>Querying sandbox OCI daemon...</span>
        </div>
      )}

      {report && !report.sidecar_running && (
        <div className="inspector-oci-notice">
          {report.dind_available
            ? "The sandbox DinD sidecar is currently stopped (it starts lazily on the next sandbox execution). Persisted images and volumes on disk remain intact."
            : "DinD sidecars are disabled or the host Docker socket is unavailable in this backend."}
        </div>
      )}

      {report && report.sidecar_running && (
        <div className="inspector-oci-sections">
          <section className="inspector-oci-section">
            <div className="inspector-oci-section-header">
              <Container className="inspector-oci-icon-sm" />
              <h3>Containers</h3>
              <span className="tab-counter">{report.containers.length}</span>
            </div>

            {report.containers.length === 0 ? (
              <p className="inspector-oci-empty-text">
                No containers managed by this sandbox daemon yet.
              </p>
            ) : (
              <div className="inspector-oci-table-wrap">
                <table className="inspector-oci-table">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Image</th>
                      <th>State</th>
                      <th>Ports</th>
                      <th>Status</th>
                      <th>ID</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.containers.map((c) => {
                      const stateMeta = humanizeState(c.state);
                      return (
                        <tr key={c.id}>
                          <td className="inspector-oci-mono">{c.name || shortId(c.id)}</td>
                          <td className="inspector-oci-mono">{c.image}</td>
                          <td>
                            <span
                              className={`inspector-oci-badge tone-${stateMeta.tone}`}
                              title={c.state}
                            >
                              {stateMeta.label}
                            </span>
                          </td>
                          <td className="inspector-oci-mono">{c.ports || "—"}</td>
                          <td>{c.status || "—"}</td>
                          <td className="inspector-oci-mono" title={c.id}>
                            {shortId(c.id)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="inspector-oci-section">
            <div className="inspector-oci-section-header">
              <Box className="inspector-oci-icon-sm" />
              <h3>Images</h3>
              <span className="tab-counter">{report.images.length}</span>
            </div>

            {report.images.length === 0 ? (
              <p className="inspector-oci-empty-text">
                No OCI images cached in this sandbox daemon yet.
              </p>
            ) : (
              <div className="inspector-oci-table-wrap">
                <table className="inspector-oci-table">
                  <thead>
                    <tr>
                      <th>Repository</th>
                      <th>Tag</th>
                      <th>Size</th>
                      <th>Created</th>
                      <th>ID</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.images.map((img) => (
                      <tr key={`${img.id}-${img.repository}-${img.tag}`}>
                        <td className="inspector-oci-mono">{img.repository}</td>
                        <td className="inspector-oci-mono">{img.tag}</td>
                        <td>{img.size || "—"}</td>
                        <td>{img.created_since || "—"}</td>
                        <td className="inspector-oci-mono" title={img.id}>
                          {shortId(img.id)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
