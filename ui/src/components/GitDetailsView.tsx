import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowDownToLine,
  ArrowUpFromLine,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CloudDownload,
  ExternalLink,
  FolderGit2,
  GitCommitHorizontal,
  GitPullRequest,
  KeyRound,
  Loader2,
  Minus,
  RefreshCw,
  Sparkles,
} from "lucide-react";
import {
  commitMountedRepoAll,
  createMountedRepoPr,
  generateMountedRepoPrDescription,
  getMountedRepoPr,
  getSessionGitDetails,
  fetchMountedRepoUpstream,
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
import { BranchName } from "./BranchName";
import { BranchSyncMatrix } from "./BranchSyncMatrix";
import { PushToGitPopover } from "./PushToGitPopover";

interface GitDetailsViewProps {
  agentId: string | null;
  sessionId: string | null;
}

type PrDraftState = {
  fromBranch: string;
  toBranch: string;
  title: string;
  body: string;
  draft: boolean;
  addSessionDetails?: boolean;
};

function readSessionJson<T>(key: string | null, fallback: T): T {
  if (!key || typeof window === "undefined") return fallback;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as T) : fallback;
  } catch {
    return fallback;
  }
}

function writeSessionJson<T>(key: string | null, value: T): void {
  if (!key || typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota / privacy mode errors
  }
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

function renderPeerStatusIcon(
  status: PeerSyncStatus,
  peerLabel: string,
  ahead: number | null = null,
  behind: number | null = null
) {
  const hasCounts = (ahead ?? 0) > 0 || (behind ?? 0) > 0;
  const countTitle = [
    ahead ? `${ahead} ahead` : null,
    behind ? `${behind} behind` : null,
  ]
    .filter(Boolean)
    .join(", ");
  const countBadge = hasCounts ? (
    <span className="git-peer-count">
      {ahead ? `↑${ahead}` : null}
      {behind ? `↓${behind}` : null}
    </span>
  ) : null;

  if (status === "ok") {
    return (
      <span
        className="git-branch-peer-cell git-peer-ok"
        title={`In sync with ${peerLabel}`}
        aria-label={`In sync with ${peerLabel}`}
      >
        <CheckCircle2 className="git-icon-xs" />
        {countBadge}
      </span>
    );
  }
  if (status === "needs_sync") {
    const title = countTitle
      ? `${countTitle} ${peerLabel}`
      : `Needs sync with ${peerLabel}`;
    return (
      <span
        className="git-branch-peer-cell git-peer-needs-sync"
        title={title}
        aria-label={title}
      >
        <AlertCircle className="git-icon-xs" />
        {countBadge}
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
  const [fetchingAll, setFetchingAll] = useState<boolean>(false);
  const [actionMsg, setActionMsg] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [commitMessages, setCommitMessages] = useState<Record<string, string>>({});
  const [showInternal, setShowInternal] = useState<Record<string, boolean>>({});
  const [showExternal, setShowExternal] = useState<Record<string, boolean>>({});
  const [showMatrixInternal, setShowMatrixInternal] = useState<Record<string, boolean>>({});
  const [showMatrixExternal, setShowMatrixExternal] = useState<Record<string, boolean>>({});
  const [collapsedRepos, setCollapsedRepos] = useState<Record<string, boolean>>({});
  const [collapsedMatrix, setCollapsedMatrix] = useState<Record<string, boolean>>({});
  const prDraftsKey =
    agentId && sessionId ? `seamus.gitDetails.prDrafts:${agentId}:${sessionId}` : null;
  const prFormOpenKey =
    agentId && sessionId ? `seamus.gitDetails.prFormOpen:${agentId}:${sessionId}` : null;

  const [prFormOpen, setPrFormOpen] = useState<Record<string, boolean>>(() =>
    readSessionJson(prFormOpenKey, {})
  );
  const [prError, setPrError] = useState<Record<string, string>>({});
  const [prDrafts, setPrDrafts] = useState<Record<string, PrDraftState>>(() =>
    readSessionJson(prDraftsKey, {})
  );

  useEffect(() => {
    setPrFormOpen(readSessionJson(prFormOpenKey, {}));
    setPrDrafts(readSessionJson(prDraftsKey, {}));
    setPrError({});
  }, [prFormOpenKey, prDraftsKey]);

  const updatePrFormOpen = useCallback(
    (updater: (prev: Record<string, boolean>) => Record<string, boolean>) => {
      setPrFormOpen((prev) => {
        const next = updater(prev);
        writeSessionJson(prFormOpenKey, next);
        return next;
      });
    },
    [prFormOpenKey]
  );

  const updatePrDrafts = useCallback(
    (updater: (prev: Record<string, PrDraftState>) => Record<string, PrDraftState>) => {
      setPrDrafts((prev) => {
        const next = updater(prev);
        writeSessionJson(prDraftsKey, next);
        return next;
      });
    },
    [prDraftsKey]
  );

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

  const handleFetchRepo = async (repo: MountedRepoGitDetails) => {
    if (!agentId || !sessionId) return;
    const key = `${repo.attachment_id}:fetch`;
    setBusyKey(key);
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await fetchMountedRepoUpstream(agentId, sessionId, repo.attachment_id);
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: true, text: res.output || "Fetched upstream refs." },
      }));
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ok: false,
          text: err?.message || "Upstream fetch failed.",
        },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handleCommitAll = async (repo: MountedRepoGitDetails) => {
    if (!agentId || !sessionId) return;
    const key = `${repo.attachment_id}:commit`;
    setBusyKey(key);
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await commitMountedRepoAll(agentId, sessionId, repo.attachment_id, {
        message: (commitMessages[repo.attachment_id] ?? "").trim(),
      });
      setCommitMessages((prev) => ({ ...prev, [repo.attachment_id]: "" }));
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: true, text: res.output || "Committed changes." },
      }));
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: { ok: false, text: err?.message || "Commit failed." },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const getPrDraft = (repo: MountedRepoGitDetails) => {
    const existing = prDrafts[repo.attachment_id];
    if (existing) {
      return {
        ...existing,
        addSessionDetails: existing.addSessionDetails ?? true,
      };
    }
    return {
      fromBranch: repo.current_branch,
      toBranch: repo.configured_branch,
      title: "",
      body: "",
      draft: false,
      addSessionDetails: true,
    };
  };

  const openPrCreator = (repo: MountedRepoGitDetails) => {
    setPrError((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    updatePrDrafts((prev) => ({
      ...prev,
      [repo.attachment_id]: prev[repo.attachment_id] ?? {
        fromBranch: repo.current_branch,
        toBranch: repo.configured_branch,
        title: "",
        body: "",
        draft: false,
        addSessionDetails: true,
      },
    }));
    updatePrFormOpen((prev) => ({ ...prev, [repo.attachment_id]: true }));
  };

  const handleGeneratePrDescription = async (repo: MountedRepoGitDetails) => {
    if (!agentId || !sessionId) return;
    const draft = getPrDraft(repo);
    const key = `${repo.attachment_id}:pr-gen`;
    setBusyKey(key);
    setPrError((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await generateMountedRepoPrDescription(
        agentId,
        sessionId,
        repo.attachment_id,
        {
          from_branch: draft.fromBranch,
          to_branch: draft.toBranch,
        }
      );
      updatePrDrafts((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ...draft,
          fromBranch: res.from_branch,
          toBranch: res.to_branch,
          title: res.title,
          body: res.description,
        },
      }));
    } catch (err: any) {
      const errText = err?.message || "Failed to generate PR description.";
      setPrError((prev) => ({ ...prev, [repo.attachment_id]: errText }));
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ok: false,
          text: errText,
        },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handleCreatePr = async (repo: MountedRepoGitDetails) => {
    if (!agentId || !sessionId) return;
    const draft = getPrDraft(repo);
    if (!draft.title.trim()) {
      setPrError((prev) => ({ ...prev, [repo.attachment_id]: "PR title is required." }));
      return;
    }
    const key = `${repo.attachment_id}:pr-create`;
    setBusyKey(key);
    setPrError((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    setActionMsg((prev) => {
      const next = { ...prev };
      delete next[repo.attachment_id];
      return next;
    });
    try {
      const res = await createMountedRepoPr(agentId, sessionId, repo.attachment_id, {
        from_branch: draft.fromBranch,
        to_branch: draft.toBranch,
        title: draft.title.trim(),
        body: draft.body,
        draft: draft.draft,
        add_session_details: draft.addSessionDetails ?? true,
      });
      updatePrFormOpen((prev) => ({ ...prev, [repo.attachment_id]: false }));
      updatePrDrafts((prev) => {
        const next = { ...prev };
        delete next[repo.attachment_id];
        return next;
      });
      const warn = res.gitea_pr_error ? ` (Gitea PR warning: ${res.gitea_pr_error})` : "";
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ok: true,
          text: `Created PR #${res.pr.number}${warn}`,
        },
      }));
      await loadDetails();
    } catch (err: any) {
      const errText = err?.message || "Failed to create Pull Request.";
      setPrError((prev) => ({ ...prev, [repo.attachment_id]: errText }));
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ok: false,
          text: errText,
        },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRefreshPr = async (repo: MountedRepoGitDetails) => {
    if (!agentId || !sessionId) return;
    const key = `${repo.attachment_id}:pr-refresh`;
    setBusyKey(key);
    try {
      await getMountedRepoPr(agentId, sessionId, repo.attachment_id, true);
      await loadDetails();
    } catch (err: any) {
      setActionMsg((prev) => ({
        ...prev,
        [repo.attachment_id]: {
          ok: false,
          text: err?.message || "Failed to refresh PR status.",
        },
      }));
    } finally {
      setBusyKey(null);
    }
  };

  const handleFetchAll = async () => {
    if (!agentId || !sessionId) return;
    setFetchingAll(true);
    try {
      const results = await Promise.allSettled(
        repos.map((repo) => fetchMountedRepoUpstream(agentId, sessionId, repo.attachment_id))
      );
      setActionMsg((prev) => {
        const next = { ...prev };
        results.forEach((result, index) => {
          const repo = repos[index];
          if (!repo) return;
          if (result.status === "fulfilled") {
            next[repo.attachment_id] = {
              ok: true,
              text: result.value.output || "Fetched upstream refs.",
            };
          } else {
            const reason = result.reason;
            next[repo.attachment_id] = {
              ok: false,
              text: (reason && reason.message) || "Upstream fetch failed.",
            };
          }
        });
        return next;
      });
      await loadDetails();
    } finally {
      setFetchingAll(false);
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
        <div className="git-details-header-actions">
          <button
            type="button"
            className="changes-gitea-link-pill"
            onClick={() => void handleFetchAll()}
            disabled={fetchingAll || loading || repos.length === 0}
            title="Fetch latest upstream refs for all mounted repositories"
          >
            <CloudDownload className={`git-icon-sm ${fetchingAll ? "animate-spin" : ""}`} />
            <span>Fetch</span>
          </button>
          <button
            type="button"
            className="changes-gitea-link-pill"
            onClick={() => void loadDetails()}
            disabled={loading}
            title="Reload GIT details (also refreshes branch divergence)"
          >
            <RefreshCw className={`git-icon-sm ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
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
          const isExternalShown = Boolean(showExternal[repo.attachment_id]);
          const isMatrixInternalShown = Boolean(showMatrixInternal[repo.attachment_id]);
          const isMatrixExternalShown = Boolean(showMatrixExternal[repo.attachment_id]);
          const isRepoCollapsed = Boolean(collapsedRepos[repo.attachment_id]);
          const isMatrixCollapsed = Boolean(collapsedMatrix[repo.attachment_id]);
          const matrixRows = repo.branch_matrix || [];
          const externalMatrixCount = matrixRows.filter(
            (r) => !r.is_initial && !r.is_current
          ).length;
          const internalMatrixCount = matrixRows.filter((r) => r.is_internal).length;
          const userGiteaBranches = repo.gitea_branches.filter((b) => !b.is_internal);
          const externalGiteaBranches = repo.gitea_branches.filter(
            (b) => b.name !== repo.configured_branch && b.name !== repo.current_branch
          );
          const internalGiteaBranches = repo.gitea_branches.filter((b) => b.is_internal);
          const displayedGiteaBranches = repo.gitea_branches.filter(
            (b) =>
              b.name === repo.configured_branch ||
              b.name === repo.current_branch ||
              (isExternalShown && b.name !== repo.configured_branch && b.name !== repo.current_branch) ||
              (isInternalShown && b.is_internal)
          );
          const commitEnabled =
            Boolean((commitMessages[repo.attachment_id] ?? "").trim()) &&
            repo.has_uncommitted_changes &&
            busyKey === null &&
            !loading;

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
                    <BranchName
                      tone="initial"
                      label="initial"
                      name={repo.configured_branch}
                      title={`Initial branch configured when mounting this repository: ${repo.configured_branch}`}
                      ariaLabel={`Initial branch: ${repo.configured_branch}`}
                    />
                    <BranchName
                      tone="current"
                      label="current"
                      name={repo.current_branch}
                      title={
                        repo.branch_changed
                          ? `Current checked-out branch in sandbox: ${repo.current_branch} (changed from initial '${repo.configured_branch}')`
                          : `Current checked-out branch in sandbox: ${repo.current_branch} (matches initial configured branch)`
                      }
                      ariaLabel={`Current branch: ${repo.current_branch}`}
                    />
                  </div>
                  {repo.has_uncommitted_changes && (
                    <span className="changes-mounted-uncommitted-badge">
                      {repo.uncommitted_files_count} uncommitted
                    </span>
                  )}
                </div>
                <div className="git-repo-card-actions">
                  <div className="git-repo-card-commits">
                    base {repo.base_commit.slice(0, 7)} · head {repo.head_commit.slice(0, 7)}
                  </div>
                  <button
                    type="button"
                    className="changes-gitea-link-pill"
                    onClick={() => void handleFetchRepo(repo)}
                    disabled={busyKey !== null || loading}
                    title={`Fetch latest upstream refs for ${repo.mount_name}`}
                  >
                    <CloudDownload
                      className={`git-icon-sm ${
                        busyKey === `${repo.attachment_id}:fetch` ? "animate-spin" : ""
                      }`}
                    />
                    <span>Fetch</span>
                  </button>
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
                      <span className="git-remote-branch">
                        Branch:{" "}
                        <BranchName
                          name={repo.configured_branch}
                          title={`Initial branch configured when mounting this repository: ${repo.configured_branch}`}
                        />
                      </span>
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

                {repo.upstream_fetch_error && (
                  <div className="git-action-msg err">
                    Upstream fetch failed: {repo.upstream_fetch_error}
                  </div>
                )}

                {msg && (
                  <div className={`git-action-msg ${msg.ok ? "ok" : "err"}`}>
                    {msg.text}
                  </div>
                )}

                <div className="git-commit-panel">
                  <div className="git-commit-row">
                    <GitCommitHorizontal className="git-icon-sm" />
                    <input
                      type="text"
                      className="git-commit-input"
                      aria-label={`Commit message for ${repo.mount_name}`}
                      placeholder={
                        repo.has_uncommitted_changes
                          ? "Commit message"
                          : "No uncommitted changes"
                      }
                      value={commitMessages[repo.attachment_id] ?? ""}
                      disabled={!repo.has_uncommitted_changes || busyKey !== null || loading}
                      onChange={(e) =>
                        setCommitMessages((prev) => ({
                          ...prev,
                          [repo.attachment_id]: e.target.value,
                        }))
                      }
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          if (commitEnabled) void handleCommitAll(repo);
                        }
                      }}
                    />
                    <button
                      type="button"
                      className="git-commit-btn"
                      disabled={!commitEnabled}
                      title={`Commit all uncommitted changes on '${repo.current_branch}' (does not push)`}
                      onClick={() => void handleCommitAll(repo)}
                    >
                      {busyKey === `${repo.attachment_id}:commit` ? (
                        <Loader2 className="git-icon-sm animate-spin" />
                      ) : (
                        <GitCommitHorizontal className="git-icon-sm" />
                      )}
                      <span>Commit all</span>
                    </button>
                  </div>
                  <div className="git-commit-hint">
                    {repo.has_uncommitted_changes
                      ? `Stages and commits all ${repo.uncommitted_files_count} uncommitted change(s) on ${repo.current_branch}. Does not push.`
                      : "Working copy is clean; nothing to commit."}
                  </div>
                </div>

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
                                <BranchName name={b.name} />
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
                                {renderPeerStatusIcon(
                                  upstreamStatus,
                                  "Upstream",
                                  b.upstream_ahead ?? null,
                                  b.upstream_behind ?? null
                                )}
                                {renderPeerStatusIcon(
                                  mirrorStatus,
                                  "Mirror",
                                  b.mirror_ahead ?? null,
                                  b.mirror_behind ?? null
                                )}
                                {renderPeerStatusIcon(
                                  forkStatus,
                                  "Session Fork",
                                  b.ahead_of_gitea,
                                  b.behind_gitea
                                )}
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
                      {externalGiteaBranches.length > 0 && (
                        <button
                          type="button"
                          className="git-internal-toggle-btn"
                          onClick={() =>
                            setShowExternal((prev) => ({
                              ...prev,
                              [repo.attachment_id]: !isExternalShown,
                            }))
                          }
                        >
                          {isExternalShown ? "Hide external" : "Show external"}
                        </button>
                      )}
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
                                <BranchName name={b.name} />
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
                                {renderPeerStatusIcon(
                                  upstreamStatus,
                                  "Upstream",
                                  b.upstream_ahead ?? null,
                                  b.upstream_behind ?? null
                                )}
                                {renderPeerStatusIcon(
                                  mirrorStatus,
                                  "Mirror",
                                  b.mirror_ahead ?? null,
                                  b.mirror_behind ?? null
                                )}
                                {renderPeerStatusIcon(
                                  sandboxStatus,
                                  "Sandbox",
                                  b.ahead_of_sandbox,
                                  b.behind_sandbox
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </div>

                {/* External Forge Pull Request */}
                {repo.forge_id && (
                  <div className="git-matrix-card">
                    <div className="git-branches-card-header">
                      <div className="git-branches-card-title">
                        Pull Request ({repo.forge_name || repo.forge_id})
                      </div>
                      {repo.open_pr && (
                        <button
                          type="button"
                          className="git-internal-toggle-btn"
                          disabled={busyKey !== null}
                          onClick={() => void handleRefreshPr(repo)}
                          title="Refresh Pull Request status from forge"
                        >
                          {busyKey === `${repo.attachment_id}:pr-refresh`
                            ? "Refreshing..."
                            : "Refresh PR"}
                        </button>
                      )}
                    </div>

                    {prError[repo.attachment_id] && (
                      <div className="git-action-msg err">{prError[repo.attachment_id]}</div>
                    )}

                    {repo.open_pr ? (
                      <div className="git-pr-card">
                        <div className="git-pr-card-top">
                          <a
                            href={repo.open_pr.url}
                            target="_blank"
                            rel="noreferrer"
                            className="git-remote-link git-pr-title-link"
                          >
                            <GitPullRequest className="git-icon-xs" />
                            <span>
                              #{repo.open_pr.number}: {repo.open_pr.title}
                            </span>
                            <ExternalLink className="git-icon-xs" />
                          </a>
                          <span className="git-pr-state-pill">{repo.open_pr.state}</span>
                        </div>
                        <div className="git-pr-card-meta">
                          <BranchName name={repo.open_pr.head_branch} />
                          <span>→</span>
                          <BranchName name={repo.open_pr.base_branch} />
                          {repo.open_pr.gitea_pr_url && (
                            <>
                              <span>·</span>
                              <a
                                href={repo.open_pr.gitea_pr_url}
                                target="_blank"
                                rel="noreferrer"
                                className="git-remote-link"
                              >
                                <span>
                                  Gitea PR #{repo.open_pr.gitea_pr_number ?? "fork"}
                                </span>
                                <ExternalLink className="git-icon-xs" />
                              </a>
                            </>
                          )}
                        </div>
                      </div>
                    ) : !repo.has_forge_credential ? (
                      <div className="git-muted-note">
                        Configure a Forge API Token credential in Agent Config to create Pull
                        Requests on {repo.forge_name || repo.forge_id}.
                      </div>
                    ) : !prFormOpen[repo.attachment_id] ? (
                      <div className="git-sync-controls">
                        <button
                          type="button"
                          className="changes-gitea-link-pill"
                          disabled={busyKey !== null}
                          onClick={() => openPrCreator(repo)}
                          title={`Create Pull Request on ${repo.forge_name || repo.forge_id}`}
                        >
                          <GitPullRequest className="git-icon-xs" />
                          <span>Create Pull Request</span>
                        </button>
                      </div>
                    ) : (
                      (() => {
                        const prDraft = getPrDraft(repo);
                        const branchOptions = Array.from(
                          new Set([
                            repo.current_branch,
                            repo.configured_branch,
                            ...repo.sandbox_branches.map((b) => b.name),
                            ...repo.gitea_branches
                              .filter((b) => !b.is_internal)
                              .map((b) => b.name),
                          ])
                        ).filter(Boolean);
                        return (
                          <div className="git-pr-form">
                            <div className="git-pr-branch-row">
                              <label className="git-pr-branch-field">
                                <span>From</span>
                                <select
                                  className="config-select"
                                  value={prDraft.fromBranch}
                                  onChange={(e) =>
                                    updatePrDrafts((prev) => ({
                                      ...prev,
                                      [repo.attachment_id]: {
                                        ...prDraft,
                                        fromBranch: e.target.value,
                                      },
                                    }))
                                  }
                                >
                                  {branchOptions.map((b) => (
                                    <option key={`from-${b}`} value={b}>
                                      {b}
                                    </option>
                                  ))}
                                </select>
                              </label>
                              <label className="git-pr-branch-field">
                                <span>To</span>
                                <select
                                  className="config-select"
                                  value={prDraft.toBranch}
                                  onChange={(e) =>
                                    updatePrDrafts((prev) => ({
                                      ...prev,
                                      [repo.attachment_id]: {
                                        ...prDraft,
                                        toBranch: e.target.value,
                                      },
                                    }))
                                  }
                                >
                                  {branchOptions.map((b) => (
                                    <option key={`to-${b}`} value={b}>
                                      {b}
                                    </option>
                                  ))}
                                </select>
                              </label>
                              <button
                                type="button"
                                className="changes-gitea-link-pill"
                                disabled={busyKey !== null}
                                onClick={() => void handleGeneratePrDescription(repo)}
                                title="Draft PR title and description using the PR daemon"
                              >
                                {busyKey === `${repo.attachment_id}:pr-gen` ? (
                                  <Loader2 className="git-icon-xs animate-spin" />
                                ) : (
                                  <Sparkles className="git-icon-xs" />
                                )}
                                <span>Generate with AI</span>
                              </button>
                            </div>
                            <input
                              type="text"
                              className="config-input"
                              placeholder="Pull Request title"
                              value={prDraft.title}
                              onChange={(e) =>
                                updatePrDrafts((prev) => ({
                                  ...prev,
                                  [repo.attachment_id]: {
                                    ...prDraft,
                                    title: e.target.value,
                                  },
                                }))
                              }
                            />
                            <textarea
                              className="config-textarea git-pr-body-input"
                              rows={5}
                              placeholder="Pull Request description (Markdown)"
                              value={prDraft.body}
                              onChange={(e) =>
                                updatePrDrafts((prev) => ({
                                  ...prev,
                                  [repo.attachment_id]: {
                                    ...prDraft,
                                    body: e.target.value,
                                  },
                                }))
                              }
                            />
                            <div className="git-pr-form-actions">
                              <div className="git-pr-form-toggles">
                                <label className="git-pr-draft-toggle">
                                  <input
                                    type="checkbox"
                                    checked={prDraft.draft}
                                    onChange={(e) =>
                                      updatePrDrafts((prev) => ({
                                        ...prev,
                                        [repo.attachment_id]: {
                                          ...prDraft,
                                          draft: e.target.checked,
                                        },
                                      }))
                                    }
                                  />
                                  <span>Create as draft</span>
                                </label>
                                <label className="git-pr-draft-toggle">
                                  <input
                                    type="checkbox"
                                    checked={prDraft.addSessionDetails ?? true}
                                    onChange={(e) =>
                                      updatePrDrafts((prev) => ({
                                        ...prev,
                                        [repo.attachment_id]: {
                                          ...prDraft,
                                          addSessionDetails: e.target.checked,
                                        },
                                      }))
                                    }
                                  />
                                  <span>Add session details</span>
                                </label>
                              </div>
                              <div className="git-pr-form-buttons">
                                <button
                                  type="button"
                                  className="git-internal-toggle-btn"
                                  disabled={busyKey !== null}
                                  onClick={() => {
                                    updatePrFormOpen((prev) => ({
                                      ...prev,
                                      [repo.attachment_id]: false,
                                    }));
                                    updatePrDrafts((prev) => {
                                      const next = { ...prev };
                                      delete next[repo.attachment_id];
                                      return next;
                                    });
                                  }}
                                >
                                  Cancel
                                </button>
                                <button
                                  type="button"
                                  className="changes-gitea-link-pill"
                                  disabled={busyKey !== null || !prDraft.title.trim()}
                                  onClick={() => void handleCreatePr(repo)}
                                >
                                  {busyKey === `${repo.attachment_id}:pr-create` ? (
                                    <Loader2 className="git-icon-xs animate-spin" />
                                  ) : (
                                    <GitPullRequest className="git-icon-xs" />
                                  )}
                                  <span>Create Pull Request</span>
                                </button>
                              </div>
                            </div>
                          </div>
                        );
                      })()
                    )}
                  </div>
                )}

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
                    {externalMatrixCount > 0 && (
                      <button
                        type="button"
                        className="git-internal-toggle-btn"
                        onClick={() =>
                          setShowMatrixExternal((prev) => ({
                            ...prev,
                            [repo.attachment_id]: !isMatrixExternalShown,
                          }))
                        }
                      >
                        {isMatrixExternalShown ? "Hide external" : "Show external"}
                      </button>
                    )}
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
                        showExternal={isMatrixExternalShown}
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

