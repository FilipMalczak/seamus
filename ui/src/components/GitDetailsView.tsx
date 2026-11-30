import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowDownToLine,
  ArrowUpFromLine,
  ExternalLink,
  FolderGit2,
  GitBranch,
  KeyRound,
  Loader2,
  RefreshCw,
} from "lucide-react";
import {
  getSessionGitDetails,
  pullMountedRepoFromGitea,
  pushMountedRepoToGitea,
} from "../api/client";
import type { MountedRepoGitDetails } from "../api/types";
import { PushToGitPopover } from "./PushToGitPopover";

interface GitDetailsViewProps {
  agentId: string | null;
  sessionId: string | null;
}

function formatAheadBehind(
  ahead: number | null,
  behind: number | null,
  existsOnPeer: boolean,
  peerLabel: string
): { text: string; tone: "sync" | "ahead" | "behind" | "diverged" | "missing" } {
  if (!existsOnPeer || ahead === null || behind === null) {
    return { text: `Not on ${peerLabel}`, tone: "missing" };
  }
  if (ahead === 0 && behind === 0) {
    return { text: `In sync with ${peerLabel}`, tone: "sync" };
  }
  if (ahead > 0 && behind === 0) {
    return { text: `+${ahead} ahead of ${peerLabel}`, tone: "ahead" };
  }
  if (ahead === 0 && behind > 0) {
    return { text: `-${behind} behind ${peerLabel}`, tone: "behind" };
  }
  return { text: `+${ahead} / -${behind} vs ${peerLabel}`, tone: "diverged" };
}

function toneClass(tone: "sync" | "ahead" | "behind" | "diverged" | "missing"): string {
  switch (tone) {
    case "sync":
      return "text-emerald-400 border-emerald-500/30 bg-emerald-500/10";
    case "ahead":
      return "text-sky-400 border-sky-500/30 bg-sky-500/10";
    case "behind":
      return "text-amber-400 border-amber-500/30 bg-amber-500/10";
    case "diverged":
      return "text-rose-400 border-rose-500/30 bg-rose-500/10";
    default:
      return "text-zinc-400 border-zinc-700 bg-zinc-800/60";
  }
}

export function GitDetailsView({ agentId, sessionId }: GitDetailsViewProps) {
  const [repos, setRepos] = useState<MountedRepoGitDetails[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [showInternal, setShowInternal] = useState<Record<string, boolean>>({});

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

  if (!agentId || !sessionId) {
    return (
      <div className="p-6 text-sm text-zinc-400">
        Select an agent and session to inspect mounted repository GIT details.
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full overflow-y-auto p-5 space-y-5 bg-zinc-950 text-zinc-100">
      <div className="flex items-center justify-between border-b border-zinc-800 pb-3">
        <div>
          <h2 className="text-base font-semibold text-zinc-100">GIT details</h2>
          <p className="text-xs text-zinc-400">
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
          <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded border border-red-800/60 bg-red-950/40 px-3 py-2 text-xs text-red-300">
          <AlertCircle className="size-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && repos.length === 0 ? (
        <div className="flex items-center gap-2 text-xs text-zinc-400 py-8">
          <Loader2 className="size-4 animate-spin" />
          <span>Loading repository GIT details...</span>
        </div>
      ) : repos.length === 0 ? (
        <div className="rounded border border-zinc-800 bg-zinc-900/50 p-6 text-sm text-zinc-400">
          No mounted external repositories found for this session.
        </div>
      ) : (
        repos.map((repo) => {
          const msg = actionMsg[repo.attachment_id];
          const isInternalShown = Boolean(showInternal[repo.attachment_id]);
          const userGiteaBranches = repo.gitea_branches.filter((b) => !b.is_internal);
          const internalGiteaBranches = repo.gitea_branches.filter((b) => b.is_internal);
          const displayedGiteaBranches = isInternalShown
            ? repo.gitea_branches
            : userGiteaBranches;

          return (
            <section
              key={repo.attachment_id}
              className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-4 space-y-4"
            >
              {/* Header */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800 pb-3">
                <div className="flex flex-wrap items-center gap-2">
                  <FolderGit2 className="size-4 text-emerald-400" />
                  <span className="text-sm font-semibold text-zinc-100">{repo.mount_name}</span>
                  <code className="changes-mounted-repo-path">{repo.mount_path}</code>
                  <span
                    className={`changes-mounted-branch-badge ${repo.branch_changed ? "changed" : ""}`}
                    title={`Initial configured branch: ${repo.configured_branch}`}
                  >
                    <GitBranch className="size-3" />
                    {repo.branch_changed
                      ? `${repo.configured_branch} → ${repo.current_branch}`
                      : repo.current_branch}
                  </span>
                  {repo.has_uncommitted_changes && (
                    <span className="changes-mounted-uncommitted-badge">
                      {repo.uncommitted_files_count} uncommitted
                    </span>
                  )}
                </div>
                <div className="text-[11px] font-mono text-zinc-400">
                  base {repo.base_commit.slice(0, 7)} · head {repo.head_commit.slice(0, 7)}
                </div>
              </div>

              {/* Remotes */}
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
                  <div className="text-[11px] font-medium uppercase tracking-wider text-zinc-400">
                    Original Upstream
                  </div>
                  <div className="break-all font-mono text-zinc-200">
                    {repo.url.startsWith("http") ? (
                      <a
                        href={repo.url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 hover:underline text-emerald-300"
                      >
                        <span>{repo.url}</span>
                        <ExternalLink className="size-3 shrink-0" />
                      </a>
                    ) : (
                      repo.url
                    )}
                  </div>
                  <div className="flex items-center gap-2 text-[11px] text-zinc-400 pt-1">
                    <span>Branch: {repo.configured_branch}</span>
                    <span>·</span>
                    <span className="inline-flex items-center gap-1">
                      <KeyRound className="size-3" />
                      {repo.has_credential
                        ? `Credential: ${repo.credential_id || "configured"}`
                        : "No credential"}
                    </span>
                  </div>
                </div>

                <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
                  <div className="text-[11px] font-medium uppercase tracking-wider text-zinc-400">
                    Gitea Session Fork
                  </div>
                  {repo.gitea_repo_url ? (
                    <div className="break-all font-mono">
                      <a
                        href={repo.gitea_repo_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 hover:underline text-emerald-300"
                      >
                        <span>{repo.gitea_repo_url}</span>
                        <ExternalLink className="size-3 shrink-0" />
                      </a>
                    </div>
                  ) : (
                    <div className="text-zinc-500">Gitea persistence disabled</div>
                  )}
                  {(repo.gitea_compare_url ||
                    repo.gitea_semantic_branch_url ||
                    repo.gitea_checkpoint_branch_url) && (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {repo.gitea_compare_url && (
                        <a
                          href={repo.gitea_compare_url}
                          target="_blank"
                          rel="noreferrer"
                          className="changes-gitea-link-pill"
                        >
                          <span>Compare</span>
                          <ExternalLink className="size-3" />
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
                          <ExternalLink className="size-3" />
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
                          <ExternalLink className="size-3" />
                        </a>
                      )}
                    </div>
                  )}
                </div>

                <div className="rounded border border-zinc-800 bg-zinc-950/60 p-3 space-y-1">
                  <div className="text-[11px] font-medium uppercase tracking-wider text-zinc-400">
                    Gitea Mirror
                  </div>
                  {repo.gitea_mirror_url ? (
                    <div className="break-all font-mono">
                      <a
                        href={repo.gitea_mirror_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 hover:underline text-emerald-300"
                      >
                        <span>{repo.gitea_mirror_url}</span>
                        <ExternalLink className="size-3 shrink-0" />
                      </a>
                    </div>
                  ) : (
                    <div className="text-zinc-500">Gitea persistence disabled</div>
                  )}
                  <div className="text-[11px] text-zinc-500 pt-1">
                    Downstream pull from upstream is not yet enabled.
                  </div>
                </div>
              </div>

              {/* Sync Controls */}
              <div className="flex flex-wrap items-center gap-2 pt-1">
                {repo.gitea_enabled && (
                  <>
                    <button
                      type="button"
                      className="changes-gitea-link-pill"
                      disabled={busyKey !== null}
                      onClick={() => void handlePushToGitea(repo, false)}
                      title={`Push '${repo.current_branch}' from sandbox to Gitea`}
                    >
                      {busyKey === `${repo.attachment_id}:push-cur` ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <ArrowUpFromLine className="size-3" />
                      )}
                      <span>Push {repo.current_branch} → Gitea</span>
                    </button>
                    <button
                      type="button"
                      className="changes-gitea-link-pill"
                      disabled={busyKey !== null}
                      onClick={() => void handlePushToGitea(repo, true)}
                      title="Push all local sandbox branches to Gitea"
                    >
                      {busyKey === `${repo.attachment_id}:push-all` ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <ArrowUpFromLine className="size-3" />
                      )}
                      <span>Push all → Gitea</span>
                    </button>
                    <button
                      type="button"
                      className="changes-gitea-link-pill"
                      disabled={busyKey !== null}
                      onClick={() => void handlePullFromGitea(repo)}
                      title={`Pull '${repo.current_branch}' from Gitea into sandbox`}
                    >
                      {busyKey === `${repo.attachment_id}:pull:${repo.current_branch}` ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <ArrowDownToLine className="size-3" />
                      )}
                      <span>Pull Gitea → {repo.current_branch}</span>
                    </button>
                  </>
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
              </div>

              {msg && (
                <div
                  className={`rounded border px-3 py-2 text-xs font-mono whitespace-pre-wrap ${
                    msg.ok
                      ? "border-emerald-700/50 bg-emerald-950/30 text-emerald-300"
                      : "border-red-700/50 bg-red-950/30 text-red-300"
                  }`}
                >
                  {msg.text}
                </div>
              )}

              {/* Branches & Ahead/Behind */}
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {/* Sandbox Branches */}
                <div className="rounded border border-zinc-800 bg-zinc-950/50 p-3 space-y-2">
                  <div className="text-xs font-semibold text-zinc-200">
                    Sandbox Branches ({repo.sandbox_branches.length})
                  </div>
                  {repo.sandbox_branches.length === 0 ? (
                    <div className="text-xs text-zinc-500">No local branches found.</div>
                  ) : (
                    <div className="space-y-1.5">
                      {repo.sandbox_branches.map((b) => {
                        const div = formatAheadBehind(
                          b.ahead_of_gitea,
                          b.behind_gitea,
                          b.exists_on_gitea,
                          "Gitea"
                        );
                        return (
                          <div
                            key={b.name}
                            className="flex flex-wrap items-center justify-between gap-2 rounded border border-zinc-800/80 bg-zinc-900/60 px-2.5 py-1.5 text-xs"
                          >
                            <div className="flex items-center gap-1.5 min-w-0">
                              <GitBranch className="size-3 shrink-0 text-zinc-400" />
                              <span className="font-mono text-zinc-100 truncate">{b.name}</span>
                              <code className="text-[11px] text-zinc-400">{b.short_sha}</code>
                              {b.is_current && (
                                <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                  current
                                </span>
                              )}
                            </div>
                            <span
                              className={`rounded border px-1.5 py-0.5 text-[11px] ${toneClass(div.tone)}`}
                            >
                              {div.text}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Gitea Branches */}
                <div className="rounded border border-zinc-800 bg-zinc-950/50 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <div className="text-xs font-semibold text-zinc-200">
                      Gitea Branches ({userGiteaBranches.length}
                      {internalGiteaBranches.length > 0
                        ? ` + ${internalGiteaBranches.length} internal`
                        : ""}
                      )
                    </div>
                    {internalGiteaBranches.length > 0 && (
                      <button
                        type="button"
                        className="text-[11px] text-zinc-400 hover:text-zinc-200 underline"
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
                    <div className="text-xs text-zinc-500">No Gitea branches found.</div>
                  ) : (
                    <div className="space-y-1.5">
                      {displayedGiteaBranches.map((b) => {
                        const div = formatAheadBehind(
                          b.ahead_of_sandbox,
                          b.behind_sandbox,
                          b.exists_in_sandbox,
                          "Sandbox"
                        );
                        return (
                          <div
                            key={b.name}
                            className="flex flex-wrap items-center justify-between gap-2 rounded border border-zinc-800/80 bg-zinc-900/60 px-2.5 py-1.5 text-xs"
                          >
                            <div className="flex items-center gap-1.5 min-w-0">
                              <GitBranch className="size-3 shrink-0 text-zinc-400" />
                              <span className="font-mono text-zinc-100 truncate">{b.name}</span>
                              <code className="text-[11px] text-zinc-400">{b.short_sha}</code>
                              {b.is_internal && (
                                <span className="rounded bg-zinc-700/60 px-1.5 py-0.5 text-[10px] text-zinc-300">
                                  internal
                                </span>
                              )}
                            </div>
                            <div className="flex items-center gap-1.5">
                              <span
                                className={`rounded border px-1.5 py-0.5 text-[11px] ${toneClass(div.tone)}`}
                              >
                                {div.text}
                              </span>
                              {!b.is_internal && repo.gitea_enabled && (
                                <button
                                  type="button"
                                  className="changes-gitea-link-pill"
                                  disabled={busyKey !== null}
                                  onClick={() => void handlePullFromGitea(repo, b.name)}
                                  title={`Pull '${b.name}' from Gitea into sandbox`}
                                >
                                  {busyKey === `${repo.attachment_id}:pull:${b.name}` ? (
                                    <Loader2 className="size-3 animate-spin" />
                                  ) : (
                                    <ArrowDownToLine className="size-3" />
                                  )}
                                  <span>Pull</span>
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            </section>
          );
        })
      )}
    </div>
  );
}

