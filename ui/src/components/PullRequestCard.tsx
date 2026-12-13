import { useState } from "react";
import {
  ArrowDownRight,
  ArrowUpLeft,
  ExternalLink,
  GitPullRequest,
  Loader2,
  RefreshCw,
} from "lucide-react";
import type {
  GitDetailsPullRequest,
  GitDetailsPullRequestDirection,
  GitDetailsPullRequestEdge,
  MountedRepoGitDetails,
} from "../api/types";

interface PullRequestCardProps {
  repo: MountedRepoGitDetails;
  busyKey: string | null;
  onCreate: (repo: MountedRepoGitDetails, commitUncommitted: boolean) => void;
  onSync: (repo: MountedRepoGitDetails) => void;
  onEdgeSync: (
    repo: MountedRepoGitDetails,
    edge: GitDetailsPullRequestEdge,
    direction: GitDetailsPullRequestDirection
  ) => void;
}

const EDGES: Array<{
  key: GitDetailsPullRequestEdge;
  title: string;
  subtitle: string;
  leftLabel: string;
  rightLabel: string;
}> = [
  {
    key: "upstream_mirror",
    title: "Upstream ← Mirror",
    subtitle: "(push comments into the upstream PR, pull from it)",
    leftLabel: "Upstream",
    rightLabel: "Mirror",
  },
  {
    key: "mirror_fork",
    title: "Mirror ← Fork",
    subtitle: "(push comments into the mirror PR, pull from it)",
    leftLabel: "Mirror",
    rightLabel: "Fork",
  },
  {
    key: "fork_clone",
    title: "Fork ← Sandbox",
    subtitle: "(push comments into the fork PR, pull from it)",
    leftLabel: "Fork",
    rightLabel: "Sandbox",
  },
];

const LAYER_LABELS: Record<string, string> = {
  upstream: "Upstream",
  mirror: "Mirror",
  fork: "Fork",
  clone: "Sandbox",
};

function formatElementCount(count: number | null, suffix: "ahead" | "behind"): string {
  if (count === null) {
    return "—";
  }
  return `${count} ${count === 1 ? "element" : "elements"} ${suffix}`;
}

function renderLayer(layer: GitDetailsPullRequest["layers"][number]) {
  const label = LAYER_LABELS[layer.layer] ?? layer.layer;
  return (
    <li key={layer.layer} className="git-pr-layer-row">
      <span className={`git-pr-layer-pill git-pr-layer-${layer.layer}`}>{label}</span>
      {layer.number !== null ? (
        layer.url ? (
          <a
            className="git-pr-layer-link"
            href={layer.url}
            target="_blank"
            rel="noreferrer"
          >
            #{layer.number}
            <ExternalLink className="git-icon-xs" />
          </a>
        ) : (
          <span className="git-pr-layer-number">#{layer.number}</span>
        )
      ) : (
        <span className="git-pr-layer-number git-pr-layer-absent">no PR</span>
      )}
      {layer.state && <span className="git-pr-layer-state">{layer.state}</span>}
      {layer.repo && (
        <span className="git-pr-layer-repo" title="Repository that owns this pull request">
          {layer.repo}
        </span>
      )}
      {layer.head && (
        <span className="git-pr-layer-refs" title="head → base">
          {layer.head}
          {layer.base ? ` → ${layer.base}` : ""}
        </span>
      )}
      <span className="git-pr-layer-counts">
        {formatElementCount(layer.ahead, "ahead")} / {formatElementCount(layer.behind, "behind")}
      </span>
    </li>
  );
}

export function PullRequestCard({
  repo,
  busyKey,
  onCreate,
  onSync,
  onEdgeSync,
}: PullRequestCardProps) {
  const [confirming, setConfirming] = useState<boolean>(false);
  const pullRequest = repo.pull_request;
  const edges = new Map(
    (pullRequest?.edges ?? []).map((edge) => [edge.edge, edge])
  );
  const createKey = `${repo.attachment_id}:pr:create`;
  const syncKey = `${repo.attachment_id}:pr:sync`;
  const canCreate = repo.gitea_enabled;
  // A clean working copy makes the commit choice meaningless: the sandbox head is pushed as-is.
  const isDirty = repo.has_uncommitted_changes;
  const title = canCreate
    ? "External pull request across upstream, mirror, fork, and sandbox"
    : "Gitea persistence is disabled; external pull requests need Gitea enabled.";
  const createTitle = repo.has_credential
    ? "Create the pull request from this session's fork into the mirror"
    : "Needs an api_token repository credential to talk to the forge";

  return (
    <div className="git-pr-card" title={title}>
      <div className="git-pr-card-header">
        <GitPullRequest className="git-icon-sm" />
        <span className="git-pr-card-title">Pull Requests</span>
        {pullRequest?.state && (
          <span className={`git-pr-card-state git-pr-card-state-${pullRequest.state}`}>
            {pullRequest.state}
          </span>
        )}
        <div className="git-pr-card-header-actions">
          <button
            type="button"
            className="changes-gitea-link-pill"
            disabled={busyKey !== null || !pullRequest?.available}
            title="Re-read every pull request layer from its forge"
            onClick={() => onSync(repo)}
          >
            {busyKey === syncKey ? (
              <Loader2 className="git-icon-xs animate-spin" />
            ) : (
              <RefreshCw className="git-icon-xs" />
            )}
            <span>Sync</span>
          </button>
          <button
            type="button"
            className="changes-gitea-link-pill"
            disabled={busyKey !== null || !canCreate || pullRequest?.available}
            title={pullRequest?.available ? "A pull request already exists" : createTitle}
            onClick={() => setConfirming(true)}
          >
            <GitPullRequest className="git-icon-xs" />
            <span>Create PR</span>
          </button>
        </div>
      </div>

      {confirming && (
        <div className="git-pr-confirm">
          <span className="git-pr-confirm-text">
            {isDirty
              ? `${repo.uncommitted_files_count} uncommitted ${
                  repo.uncommitted_files_count === 1 ? "file" : "files"
                } in the sandbox. Commit them into the pull request branch?`
              : "Create the pull request from this session's fork into the mirror? The sandbox " +
                "head is pushed first, so the PR reflects your latest commit."}
          </span>
          <div className="git-pr-confirm-actions">
            <button
              type="button"
              className="changes-gitea-link-pill"
              disabled={busyKey !== null}
              onClick={() => {
                setConfirming(false);
                onCreate(repo, isDirty);
              }}
            >
              {busyKey === createKey ? (
                <Loader2 className="git-icon-xs animate-spin" />
              ) : null}
              <span>{isDirty ? "Yes, commit & create" : "Create pull request"}</span>
            </button>
            {isDirty && (
              <button
                type="button"
                className="changes-gitea-link-pill"
                disabled={busyKey !== null}
                onClick={() => {
                  setConfirming(false);
                  onCreate(repo, false);
                }}
              >
                <span>Create without committing</span>
              </button>
            )}
            <button
              type="button"
              className="changes-gitea-link-pill"
              onClick={() => setConfirming(false)}
            >
              <span>Cancel</span>
            </button>
          </div>
        </div>
      )}

      {pullRequest?.error && (
        <div className="git-muted-note">Pull request state unavailable: {pullRequest.error}</div>
      )}

      {!pullRequest || !pullRequest.available ? (
        <div className="git-pr-placeholder">
          {canCreate
            ? "No external pull request yet. The agent can still comment once one exists."
            : "Enable Gitea persistence to create external pull requests."}
        </div>
      ) : (
        <>
          <ul className="git-pr-layer-list">{pullRequest.layers.map(renderLayer)}</ul>
          <div className="git-pr-edges">
            {EDGES.map((edge) => {
              const status = edges.get(edge.key);
              const isPushing =
                busyKey === `${repo.attachment_id}:pr:${edge.key}:push`;
              const isPulling =
                busyKey === `${repo.attachment_id}:pr:${edge.key}:pull`;
              return (
                <div key={edge.key} className="git-pr-edge-row">
                  <div className="git-pr-edge-heading">
                    <span className="git-pr-edge-title">{edge.title}</span>
                    <span className="git-pr-edge-subtitle">{edge.subtitle}</span>
                  </div>
                  <div className="git-pr-edge-actions">
                    <button
                      type="button"
                      className="git-matrix-action-btn git-matrix-push-btn"
                      disabled={!status?.can_push || busyKey !== null}
                      title={
                        status?.can_push
                          ? `Push sandbox comments from ${edge.rightLabel} to ${edge.leftLabel}`
                          : `Push from ${edge.rightLabel} to ${edge.leftLabel} unavailable`
                      }
                      onClick={() => onEdgeSync(repo, edge.key, "push")}
                    >
                      {isPushing ? (
                        <Loader2 className="git-icon-xs animate-spin" />
                      ) : (
                        <ArrowUpLeft className="git-icon-xs" />
                      )}
                      <span>Push</span>
                    </button>
                    <div className="git-pr-edge-counts">
                      <span
                        className={
                          (status?.ahead ?? 0) > 0 ? "has-diff" : undefined
                        }
                      >
                        {formatElementCount(status?.ahead ?? null, "ahead")}
                      </span>
                      <span
                        className={
                          (status?.behind ?? 0) > 0 ? "has-diff" : undefined
                        }
                      >
                        {formatElementCount(status?.behind ?? null, "behind")}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="git-matrix-action-btn git-matrix-pull-btn"
                      disabled={!status?.can_pull || busyKey !== null}
                      title={
                        status?.can_pull
                          ? `Pull comments from ${edge.leftLabel} to ${edge.rightLabel}`
                          : `Pull from ${edge.leftLabel} to ${edge.rightLabel} unavailable`
                      }
                      onClick={() => onEdgeSync(repo, edge.key, "pull")}
                    >
                      {isPulling ? (
                        <Loader2 className="git-icon-xs animate-spin" />
                      ) : (
                        <ArrowDownRight className="git-icon-xs" />
                      )}
                      <span>Pull</span>
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          <div className="git-matrix-footer">
            Push moves comment elements to the left. Pull fetches elements from the left.
          </div>
        </>
      )}
    </div>
  );
}
