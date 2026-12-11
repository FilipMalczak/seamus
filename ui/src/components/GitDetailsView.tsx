import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowDownToLine,
  ArrowUpFromLine,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FolderGit2,
  GitBranch,
  KeyRound,
  Loader2,
  Minus,
  RefreshCw,
} from "lucide-react";
import {
  getSessionGitDetails,
  pullMountedRepoFromGitea,
  pushMountedRepoToGitea,
  syncMountedRepoMatrix,
} from "../api/client";
import type {
  GitDetailsMatrixDirection,
  GitDetailsMatrixEdge,
  MountedRepoGitDetails,
  PeerSyncStatus,
} from "../api/types";
import { BranchSyncMatrix } from "./BranchSyncMatrix";
import { PushToGitPopover } from "./PushToGitPopover";

interface GitDetailsViewProps {
  agentId: string | null;
  sessionId: string | null;
}

function fallbackPeerStatus(
  existsOnPeer: boolean,
  ahead: number | null,
  behind: number | null
): PeerSyncStatus {
  if (!existsOnPeer || ahead === null || behind === null) {
    return "missing";
  }
  return ahead === 0 && behind === 0 ? "ok" : "needs_sync";
}

function renderPeerStatusIcon(status: PeerSyncStatus, peerLabel: string) {
  if (status === "ok") {
    return (
      <span
        className="git-branch-peer-cell git-peer-ok"
        title={`Synced with ${peerLabel}`}
        aria-label={`Synced with ${peerLabel}`}
      >
        <CheckCircle2 className="git-icon-xs" />
      </span>
    );
  }
  if (status === "needs_sync") {
    return (
      <span
        className="git-branch-peer-cell git-peer-needs-sync"
        title={`Needs sync with ${peerLabel}`}
        aria-label={`Needs sync with ${peerLabel}`}
      >
        <AlertCircle className="git-icon-xs" />
      </span>
    );
  }
  return (
    <span
      className="git-branch-peer-cell git-peer-missing"
      title={`Not tracked on ${peerLabel}`}
      aria-label={`Not tracked on ${peerLabel}`}
    >
      <Minus className="git-icon-xs" />
    </span>
  );
}

export function GitDetailsView({ agentId, sessionId }: GitDetailsViewProps) {
  const [repos, setRepos] = useState<MountedRepoGitDetails[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [showInternal, setShowInternal] = useState<Record<string, boolean>>({});
  const [showMatrixInternal, setShowMatrixInternal] = useState<Record<string, boolean>>({});
  const [collapsedRepos, setCollapsedRepos] = useState<Record<string, boolean>>({});
  const [collapsedMatrix, setCollapsedMatrix] = useState<Record<string, boolean>>({});

  const loadDetails = useCallback(async () => {
    if (!agentId || !sessionId) {
      setRepos([]);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await getSessionGitDetails(agentId, sessionId);
      setRepos(data.repositories || []);
    } catch (err: any) {
      setError(err?.message || "Failed to load GIT details.");
    } finally {
      setLoading(false);
    }
  }, [agentId, sessionId]);

  useEffect(() => {
    void loadDetails();
  }, [loadDetails]);

  const handlePushToGitea = async (repo: MountedRepoGitDetails, pushAll: boolean) => {
    if (!agentId || !sessionId) return;
    const key = `${repo.attachment_id}:${pushAll ? "push-all" : "push-cur"}`;
    setBusyKey(key);
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await pushMountedRepoToGitea(agentId, sessionId, repo.attachment_id, {
        branches: pushAll ? [] : [repo.current_branch],
        all: pushAll,
        tags: false,
      });
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: true, text: res.output || "Pushed to Gitea." },
      }));
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: false, text: err?.message || "Push to Gitea failed." },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handlePullFromGitea = async (repo: MountedRepoGitDetails, branchName?: string) => {
    if (!agentId || !sessionId) return;
    const targetBranch = branchName ?? repo.current_branch;
    const key = `${repo.attachment_id}:pull:${targetBranch}`;
    setBusyKey(key);
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await pullMountedRepoFromGitea(agentId, sessionId, repo.attachment_id, {
        branch: targetBranch,
      });
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: true, text: res.output || "Pulled from Gitea." },
      }));
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: false, text: err?.message || "Pull from Gitea failed." },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handleMatrixSync = async (
    repo: MountedRepoGitDetails,
    edge: GitDetailsMatrixEdge,
    direction: GitDetailsMatrixDirection,
    branch: string,
    force = false
  ) => {
    if (!agentId || !sessionId) return;
    const key = `${repo.attachment_id}:matrix:${edge}:${direction}:${branch}`;
    setBusyKey(key);
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await syncMountedRepoMatrix(agentId, sessionId, repo.attachment_id, {
        edge,
        direction,
        branch,
        force,
      });
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: true, text: res.output || "Synchronized." },
      }));
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: false, text: err?.message || "Matrix sync failed." },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  if (!agentId || !sessionId) {
    return (
      <div className="git-details-empty-state">
        Select an agent and session to inspect mounted repository GIT details.
      </div>
    );
  }

  return (
    <div className="git-details-view">
      <div className="git-details-header">
        <div>
          <h2 className="git-details-title">GIT details</h2>
          <p className="git-details-subtitle">
            Remotes, sandbox &amp; Gitea branches, ahead/behind divergence, and push/pull controls.
          </p>
        </div>
        <button
          type="button"
          className="changes-gitea-link-pill"
          onClick={() => void loadDetails()}
          disabled={loading}
          title="Fetch from Gitea and refresh branch divergence"
        >
          <RefreshCw className={`git-icon-sm ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {error && (
        <div className="git-details-error">
          <AlertCircle className="git-icon-md" />
          <span>{error}</span>
        </div>
      )}

      {loading && repos.length === 0 ? (
        <div className="git-details-loading">
          <Loader2 className="git-icon-md animate-spin" />
          <span>Loading repository GIT details...</span>
        </div>
      ) : repos.length === 0 ? (
        <div className="git-details-empty-card">
          No mounted external repositories found for this session.
        </div>
      ) : (
        repos.map((repo) => {
          const msg = actionMsg[repo.attachment_id];
          const isInternalShown = Boolean(showInternal[repo.attachment_id]);
          const isMatrixInternalShown = Boolean(showMatrixInternal[repo.attachment_id]);
          const isRepoCollapsed = Boolean(collapsedRepos[repo.attachment_id]);
          const isMatrixCollapsed = Boolean(collapsedMatrix[repo.attachment_id]);
          const matrixRows = repo.branch_matrix || [];
          const internalMatrixCount = matrixRows.filter((r) => r.is_internal).length;
          const userGiteaBranches = repo.gitea_branches.filter((b) => !b.is_internal);
          const internalGiteaBranches = repo.gitea_branches.filter((b) => b.is_internal);
          const displayedGiteaBranches = isInternalShown
            ? repo.gitea_branches
            : userGiteaBranches;

          return (
            <section key={repo.attachment_id} className="git-repo-card">
              {/* Header */}
              <div className="git-repo-card-header">
                <div className="git-repo-card-title-group">
                  <button
                    type="button"
                    className="git-collapse-btn"
                    aria-expanded={!isRepoCollapsed}
                    aria-label={
                      isRepoCollapsed
                        ? `Expand ${repo.mount_name} repository details`
                        : `Collapse ${repo.mount_name} repository details`
                    }
                    title={
                      isRepoCollapsed
                        ? "Expand repository details"
                        : "Collapse repository details"
                    }
                    onClick={() =>
                      setCollapsedRepos((prev) => ({
                        ...prev,
                        [repo.attachment_id]: !isRepoCollapsed,
                      }))
                    }
                  >
                    {isRepoCollapsed ? (
                      <ChevronRight className="git-icon-sm" />
                    ) : (
                      <ChevronDown className="git-icon-sm" />
                    )}
                  </button>
                  <FolderGit2 className="git-icon-md git-repo-icon" />
                  <span className="git-repo-card-name">{repo.mount_name}</span>
                  <code className="changes-mounted-repo-path">{repo.mount_path}</code>
                  <div className="git-branch-pill-pair">
                    <span
                      className="git-branch-pill git-branch-pill-initial"
                      title={`Initial branch configured when mounting this repository: ${repo.configured_branch}`}
                      aria-label={`Initial branch: ${repo.configured_branch}`}
                    >
                      <GitBranch className="git-icon-xs" />
                      <span className="git-branch-pill-label">initial</span>
                      <span className="git-branch-pill-value">{repo.configured_branch}</span>
                    </span>
                    <span
                      className="git-branch-pill git-branch-pill-current"
                      title={
                        repo.branch_changed
                          ? `Current checked-out branch in sandbox: ${repo.current_branch} (changed from initial '${repo.configured_branch}')`
                          : `Current checked-out branch in sandbox: ${repo.current_branch} (matches initial configured branch)`
                      }
                      aria-label={`Current branch: ${repo.current_branch}`}
                    >
                      <GitBranch className="git-icon-xs" />
                      <span className="git-branch-pill-label">current</span>
                      <span className="git-branch-pill-value">{repo.current_branch}</span>
                    </span>
                  </div>
                  {repo.has_uncommitted_changes && (
                    <span className="changes-mounted-uncommitted-badge">
                      {repo.uncommitted_files_count} uncommitted
                    </span>
                  )}
                </div>
                <div className="git-repo-card-commits">
                  base {repo.base_commit.slice(0, 7)} · head {repo.head_commit.slice(0, 7)}
                </div>
              </div>

              {!isRepoCollapsed && (
              <div className="git-repo-card-body">
                {/* Remotes: upstream (world-most) -> mirror -> session fork (agent-most) */}
                <div className="git-remotes-grid">
                  <div className="git-remote-card">
                    <div className="git-remote-label">Original Upstream</div>
                    <div className="git-remote-url">
                      {repo.url.startsWith("http") ? (
                        <a
                          href={repo.url}
                          target="_blank"
                          rel="noreferrer"
                          className="git-remote-link"
                        >
                          <span>{repo.url}</span>
                          <ExternalLink className="git-icon-xs" />
                        </a>
                      ) : (
                        repo.url
                      )}
                    </div>
                    <div className="git-remote-meta">
                      <span>Branch: {repo.configured_branch}</span>
                      <span>·</span>
                      <span className="git-remote-cred">
                        <KeyRound className="git-icon-xs" />
                        {repo.has_credential
                          ? `Credential: ${repo.credential_id || "configured"}`
                          : "No credential"}
                      </span>
                    </div>
                  </div>

                  <div className="git-remote-card">
                    <div className="git-remote-label">Gitea Mirror</div>
                    {repo.gitea_mirror_url ? (
                      <div className="git-remote-url">
                        <a
                          href={repo.gitea_mirror_url}
                          target="_blank"
                          rel="noreferrer"
                          className="git-remote-link"
                        >
                          <span>{repo.gitea_mirror_url}</span>
                          <ExternalLink className="git-icon-xs" />
                        </a>
                      </div>
                    ) : (
                      <div className="git-muted-note">Gitea persistence disabled</div>
                    )}
                  </div>

                  <div className="git-remote-card">
                    <div className="git-remote-label">Gitea Session Fork</div>
                    {repo.gitea_repo_url ? (
                      <div className="git-remote-url">
                        <a
                          href={repo.gitea_repo_url}
                          target="_blank"
                          rel="noreferrer"
                          className="git-remote-link"
                        >
                          <span>{repo.gitea_repo_url}</span>
                          <ExternalLink className="git-icon-xs" />
                        </a>
                      </div>
                    ) : (
                      <div className="git-muted-note">Gitea persistence disabled</div>
                    )}
                    {(repo.gitea_compare_url ||
                      repo.gitea_semantic_branch_url ||
                      repo.gitea_checkpoint_branch_url) && (
                      <div className="git-remote-pills">
                        {repo.gitea_compare_url && (
                          <a
                            href={repo.gitea_compare_url}
                            target="_blank"
                            rel="noreferrer"
                            className="changes-gitea-link-pill"
                          >
                            <span>Compare</span>
                            <ExternalLink className="git-icon-xs" />
                          </a>
                        )}
                        {repo.gitea_semantic_branch_url && (
                          <a
                            href={repo.gitea_semantic_branch_url}
                            target="_blank"
                            rel="noreferrer"
                            className="changes-gitea-link-pill"
                          >
                            <span>Semantic</span>
                            <ExternalLink className="git-icon-xs" />
                          </a>
                        )}
                        {repo.gitea_checkpoint_branch_url && (
                          <a
                            href={repo.gitea_checkpoint_branch_url}
                            target="_blank"
                            rel="noreferrer"
                            className="changes-gitea-link-pill"
                          >
                            <span>Checkpoints</span>
                            <ExternalLink className="git-icon-xs" />
                          </a>
                        )}
                      </div>
                    )}
                  </div>
                </div>

                {msg && (
                  <div className={`git-action-msg ${msg.ok ? "ok" : "err"}`}>
                    {msg.text}
                  </div>
                )}

                {/* Branches & Ahead/Behind */}
                <div className="git-branches-grid">
                  {/* Sandbox Branches */}
                  <div className="git-branches-card">
                    <div className="git-branches-card-header">
                      <div className="git-branches-card-title">
                        Sandbox Branches ({repo.sandbox_branches.length})
                      </div>
                    </div>
                    {repo.sandbox_branches.length === 0 ? (
                      <div className="git-muted-note">No local branches found.</div>
                    ) : (
                      <div className="git-branch-list">
                        <div className="git-branch-table-header">
                          <span>Branch</span>
                          <div className="git-branch-peer-cols">
                            <span className="git-branch-peer-col-label" title="Upstream">
                              U
                            </span>
                            <span className="git-branch-peer-col-label" title="Mirror">
                              M
                            </span>
                            <span className="git-branch-peer-col-label" title="Session Fork">
                              F
                            </span>
                          </div>
                        </div>
                        {repo.sandbox_branches.map((b) => {
                          const upstreamStatus = b.upstream_status ?? "missing";
                          const mirrorStatus = b.mirror_status ?? "missing";
                          const forkStatus =
                            b.fork_status ??
                            fallbackPeerStatus(
                              b.exists_on_gitea,
                              b.ahead_of_gitea,
                              b.behind_gitea
                            );
                          return (
                            <div key={b.name} className="git-branch-row">
                              <div className="git-branch-name-group">
                                <GitBranch className="git-icon-xs git-branch-icon" />
                                <span className="git-branch-name">{b.name}</span>
                                <code className="git-branch-sha">{b.short_sha}</code>
                                <div className="git-branch-badges">
                                  {b.name === repo.configured_branch && (
                                    <span
                                      className="git-badge-initial"
                                      title={`Initial branch configured when mounting this repository: ${repo.configured_branch}`}
                                    >
                                      initial
                                    </span>
                                  )}
                                  {b.is_current && (
                                    <span
                                      className="git-badge-current"
                                      title={`Current checked-out branch in sandbox: ${b.name}`}
                                    >
                                      current
                                    </span>
                                  )}
                                </div>
                              </div>
                              <div className="git-branch-peer-cols">
                                {renderPeerStatusIcon(upstreamStatus, "Upstream")}
                                {renderPeerStatusIcon(mirrorStatus, "Mirror")}
                                {renderPeerStatusIcon(forkStatus, "Session Fork")}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* Session Fork Branches */}
                  <div className="git-branches-card">
                    <div className="git-branches-card-header">
                      <div className="git-branches-card-title">
                        Session Fork Branches ({userGiteaBranches.length}
                        {internalGiteaBranches.length > 0
                          ? ` + ${internalGiteaBranches.length} internal`
                          : ""}
                        )
                      </div>
                      {internalGiteaBranches.length > 0 && (
                        <button
                          type="button"
                          className="git-internal-toggle-btn"
                          onClick={() =>
                            setShowInternal((prev) => ({
                              ...prev,
                              [repo.attachment_id]: !isInternalShown,
                            }))
                          }
                        >
                          {isInternalShown ? "Hide internal" : "Show internal"}
                        </button>
                      )}
                    </div>
                    {displayedGiteaBranches.length === 0 ? (
                      <div className="git-muted-note">No session fork branches found.</div>
                    ) : (
                      <div className="git-branch-list">
                        <div className="git-branch-table-header">
                          <span>Branch</span>
                          <div className="git-branch-peer-cols">
                            <span className="git-branch-peer-col-label" title="Upstream">
                              U
                            </span>
                            <span className="git-branch-peer-col-label" title="Mirror">
                              M
                            </span>
                            <span className="git-branch-peer-col-label" title="Sandbox">
                              S
                            </span>
                          </div>
                        </div>
                        {displayedGiteaBranches.map((b) => {
                          const upstreamStatus = b.upstream_status ?? "missing";
                          const mirrorStatus = b.mirror_status ?? "missing";
                          const sandboxStatus =
                            b.sandbox_status ??
                            fallbackPeerStatus(
                              b.exists_in_sandbox,
                              b.ahead_of_sandbox,
                              b.behind_sandbox
                            );
                          return (
                            <div key={b.name} className="git-branch-row">
                              <div className="git-branch-name-group">
                                <GitBranch className="git-icon-xs git-branch-icon" />
                                <span className="git-branch-name">{b.name}</span>
                                <code className="git-branch-sha">{b.short_sha}</code>
                                <div className="git-branch-badges">
                                  {b.name === repo.configured_branch && (
                                    <span
                                      className="git-badge-initial"
                                      title={`Initial branch configured when mounting this repository: ${repo.configured_branch}`}
                                    >
                                      initial
                                    </span>
                                  )}
                                  {b.name === repo.current_branch && (
                                    <span
                                      className="git-badge-current"
                                      title={`Current checked-out branch in sandbox: ${repo.current_branch}`}
                                    >
                                      current
                                    </span>
                                  )}
                                  {b.is_internal && (
                                    <span className="git-badge-internal">internal</span>
                                  )}
                                </div>
                              </div>
                              <div className="git-branch-peer-cols">
                                {renderPeerStatusIcon(upstreamStatus, "Upstream")}
                                {renderPeerStatusIcon(mirrorStatus, "Mirror")}
                                {renderPeerStatusIcon(sandboxStatus, "Sandbox")}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </div>

                {/* Repo / Branch Matrix */}
                <div className="git-matrix-card">
                  <div className="git-branches-card-header">
                    <div className="git-matrix-header-group">
                      <button
                        type="button"
                        className="git-collapse-btn"
                        aria-expanded={!isMatrixCollapsed}
                        aria-label={
                          isMatrixCollapsed
                            ? `Expand ${repo.mount_name} repo/branch matrix`
                            : `Collapse ${repo.mount_name} repo/branch matrix`
                        }
                        title={
                          isMatrixCollapsed
                            ? "Expand repo/branch matrix"
                            : "Collapse repo/branch matrix"
                        }
                        onClick={() =>
                          setCollapsedMatrix((prev) => ({
                            ...prev,
                            [repo.attachment_id]: !isMatrixCollapsed,
                          }))
                        }
                      >
                        {isMatrixCollapsed ? (
                          <ChevronRight className="git-icon-sm" />
                        ) : (
                          <ChevronDown className="git-icon-sm" />
                        )}
                      </button>
                      <div className="git-branches-card-title">Repo / Branch Matrix</div>
                    </div>
                    {internalMatrixCount > 0 && (
                      <button
                        type="button"
                        className="git-internal-toggle-btn"
                        onClick={() =>
                          setShowMatrixInternal((prev) => ({
                            ...prev,
                            [repo.attachment_id]: !isMatrixInternalShown,
                          }))
                        }
                      >
                        {isMatrixInternalShown ? "Hide internal" : "Show internal"}
                      </button>
                    )}
                  </div>
                  {!isMatrixCollapsed && (
                    <>
                      {(repo.gitea_enabled || repo.has_credential) && (
                        <div className="git-sync-controls">
                          {repo.gitea_enabled && (
                            <button
                              type="button"
                              className="changes-gitea-link-pill"
                              disabled={busyKey !== null}
                              onClick={() => void handlePushToGitea(repo, true)}
                              title="Push all local sandbox branches to Gitea"
                            >
                              {busyKey === `${repo.attachment_id}:push-all` ? (
                                <Loader2 className="git-icon-xs animate-spin" />
                              ) : (
                                <ArrowUpFromLine className="git-icon-xs" />
                              )}
                              <span>Push all → Gitea</span>
                            </button>
                          )}

                          {repo.has_credential && (
                            <PushToGitPopover
                              agentId={agentId}
                              sessionId={sessionId}
                              repoId={repo.attachment_id}
                              defaultBranch={repo.current_branch}
                              onPushed={() => void loadDetails()}
                            />
                          )}

                          {repo.gitea_enabled && (
                            <>
                              <button
                                type="button"
                                className="changes-gitea-link-pill"
                                disabled={busyKey !== null}
                                onClick={() => void handlePullFromGitea(repo)}
                                title={`Pull '${repo.current_branch}' from Gitea into sandbox`}
                              >
                                {busyKey === `${repo.attachment_id}:pull:${repo.current_branch}` ? (
                                  <Loader2 className="git-icon-xs animate-spin" />
                                ) : (
                                  <ArrowDownToLine className="git-icon-xs" />
                                )}
                                <span>Pull Gitea → {repo.current_branch}</span>
                              </button>
                              <button
                                type="button"
                                className="changes-gitea-link-pill"
                                disabled={busyKey !== null}
                                onClick={() => void handlePushToGitea(repo, false)}
                                title={`Push '${repo.current_branch}' from sandbox to Gitea`}
                              >
                                {busyKey === `${repo.attachment_id}:push-cur` ? (
                                  <Loader2 className="git-icon-xs animate-spin" />
                                ) : (
                                  <ArrowUpFromLine className="git-icon-xs" />
                                )}
                                <span>Push {repo.current_branch} → Gitea</span>
                              </button>
                            </>
                          )}
                        </div>
                      )}

                      <BranchSyncMatrix
                        rows={matrixRows}
                        showInternal={isMatrixInternalShown}
                        busyKey={busyKey}
                        attachmentId={repo.attachment_id}
                        onSync={(edge, direction, branch, force) =>
                          void handleMatrixSync(repo, edge, direction, branch, force)
                        }
                      />
                    </>
                  )}
                </div>
              </div>
              )}
            </section>
          );
        })
      )}
    </div>
  );
}

