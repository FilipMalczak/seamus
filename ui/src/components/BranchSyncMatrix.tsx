import {
  ArrowDownRight,
  ArrowUpLeft,
  GitBranch,
  Loader2,
} from "lucide-react";
import type {
  GitDetailsMatrixDirection,
  GitDetailsMatrixEdge,
  GitDetailsMatrixEdgeStatus,
  GitDetailsMatrixRow,
} from "../api/types";

interface BranchSyncMatrixProps {
  rows: GitDetailsMatrixRow[];
  showInternal: boolean;
  busyKey: string | null;
  attachmentId: string;
  onSync: (
    edge: GitDetailsMatrixEdge,
    direction: GitDetailsMatrixDirection,
    branch: string,
    force?: boolean
  ) => void;
}

const EDGES: Array<{
  key: GitDetailsMatrixEdge;
  title: string;
  subtitle: string;
  leftLabel: string;
  rightLabel: string;
}> = [
  {
    key: "upstream_mirror",
    title: "Upstream ← Mirror",
    subtitle: "(push to upstream, pull from upstream)",
    leftLabel: "Upstream",
    rightLabel: "Mirror",
  },
  {
    key: "mirror_fork",
    title: "Mirror ← Fork",
    subtitle: "(push to mirror, pull from mirror)",
    leftLabel: "Mirror",
    rightLabel: "Fork",
  },
  {
    key: "fork_sandbox",
    title: "Fork ← Sandbox",
    subtitle: "(push to fork, pull from fork)",
    leftLabel: "Fork",
    rightLabel: "Sandbox",
  },
];

function formatCommitCount(count: number | null, suffix: "ahead" | "behind"): string {
  if (count === null) {
    return "—";
  }
  return `${count} ${count === 1 ? "commit" : "commits"} ${suffix}`;
}

export function BranchSyncMatrix({
  rows,
  showInternal,
  busyKey,
  attachmentId,
  onSync,
}: BranchSyncMatrixProps) {
  const normalRows = rows.filter((r) => !r.is_internal);
  const internalRows = rows.filter((r) => r.is_internal);
  const displayedRows = showInternal ? [...normalRows, ...internalRows] : normalRows;

  if (displayedRows.length === 0) {
    return (
      <div className="git-muted-note">
        No branches available for synchronization matrix.
      </div>
    );
  }

  return (
    <div className="git-matrix-wrapper">
      <div className="git-matrix-scroll">
        <table className="git-matrix-table">
          <colgroup>
            <col className="git-matrix-col-branch" />
            <col className="git-matrix-col-half" />
            <col className="git-matrix-col-half" />
            <col className="git-matrix-col-half" />
            <col className="git-matrix-col-half" />
            <col className="git-matrix-col-half" />
            <col className="git-matrix-col-half" />
          </colgroup>
          <thead>
            <tr>
              <th className="git-matrix-th-branch">Branch</th>
              <th className="git-matrix-th-repo git-matrix-th-upstream" colSpan={1}>
                Upstream
              </th>
              <th className="git-matrix-th-repo git-matrix-th-span" colSpan={2}>
                Mirror
              </th>
              <th className="git-matrix-th-repo git-matrix-th-span" colSpan={2}>
                Fork
              </th>
              <th className="git-matrix-th-repo git-matrix-th-sandbox" colSpan={1}>
                Sandbox
              </th>
            </tr>
          </thead>
          <tbody>
            {displayedRows.map((row) => (
              <tr
                key={row.branch}
                className={row.is_internal ? "git-matrix-row-internal" : undefined}
              >
                <td className="git-matrix-td-branch" colSpan={1}>
                  <div className="git-matrix-branch-cell">
                    <GitBranch className="git-icon-xs git-branch-icon" />
                    <span className="git-branch-name" title={row.branch}>
                      {row.branch}
                    </span>
                    <div className="git-branch-badges">
                      {row.is_initial && (
                        <span
                          className="git-badge-initial"
                          title={`Initial configured branch: ${row.branch}`}
                        >
                          initial
                        </span>
                      )}
                      {row.is_current && (
                        <span
                          className="git-badge-current"
                          title={`Current sandbox branch: ${row.branch}`}
                        >
                          current
                        </span>
                      )}
                      {row.is_internal && (
                        <span
                          className="git-badge-internal"
                          title="Fork-internal branch representing agent state (never pushed to Mirror)"
                        >
                          internal
                        </span>
                      )}
                    </div>
                  </div>
                </td>

                {EDGES.map((edge) => {
                  if (row.is_internal && edge.key === "fork_sandbox") {
                    return (
                      <td
                        key={edge.key}
                        colSpan={2}
                        className="git-matrix-td-edge git-matrix-td-crossed"
                        title="Internal branches are tracked by the harness and cannot be pushed or pulled with the sandbox"
                      >
                        <div
                          className="git-matrix-cell-crossed"
                          aria-label="Not applicable for internal branches"
                        >
                          —
                        </div>
                      </td>
                    );
                  }

                  const status: GitDetailsMatrixEdgeStatus = row[edge.key];
                  const isForcePush =
                    status.ahead !== null &&
                    status.behind !== null &&
                    status.ahead > 0 &&
                    status.behind > 0;
                  const pushKey = `${attachmentId}:matrix:${edge.key}:push:${row.branch}`;
                  const pullKey = `${attachmentId}:matrix:${edge.key}:pull:${row.branch}`;
                  const isPushing = busyKey === pushKey;
                  const isPulling = busyKey === pullKey;

                  return (
                    <td key={edge.key} colSpan={2} className="git-matrix-td-edge">
                      <div className="git-matrix-cell">
                        <button
                          type="button"
                          className={`git-matrix-action-btn git-matrix-push-btn${
                            isForcePush ? " git-matrix-force-push-btn" : ""
                          }`}
                          disabled={!status.can_push || busyKey !== null}
                          onClick={() => onSync(edge.key, "push", row.branch, isForcePush)}
                          title={
                            status.can_push
                              ? isForcePush
                                ? `Force push '${row.branch}' from ${edge.rightLabel} to ${edge.leftLabel} (--force)`
                                : `Push '${row.branch}' from ${edge.rightLabel} to ${edge.leftLabel}`
                              : `Push from ${edge.rightLabel} to ${edge.leftLabel} unavailable`
                          }
                        >
                          {isPushing ? (
                            <Loader2 className="git-icon-xs animate-spin" />
                          ) : (
                            <ArrowUpLeft className="git-icon-xs" />
                          )}
                          <span>{isForcePush ? "Force push" : "Push"}</span>
                        </button>

                        <div className="git-matrix-status">
                          <div
                            className={`git-matrix-status-north ${
                              status.ahead !== null && status.ahead > 0 ? "has-diff" : ""
                            }`}
                          >
                            {formatCommitCount(status.ahead, "ahead")}
                          </div>
                          <div className="git-matrix-status-center" aria-hidden="true" />
                          <div
                            className={`git-matrix-status-south ${
                              status.behind !== null && status.behind > 0 ? "has-diff" : ""
                            }`}
                          >
                            {formatCommitCount(status.behind, "behind")}
                          </div>
                        </div>

                        <button
                          type="button"
                          className="git-matrix-action-btn git-matrix-pull-btn"
                          disabled={!status.can_pull || busyKey !== null}
                          onClick={() => onSync(edge.key, "pull", row.branch)}
                          title={
                            status.can_pull
                              ? `Pull '${row.branch}' from ${edge.leftLabel} to ${edge.rightLabel}`
                              : `Pull from ${edge.leftLabel} to ${edge.rightLabel} unavailable`
                          }
                        >
                          {isPulling ? (
                            <Loader2 className="git-icon-xs animate-spin" />
                          ) : (
                            <ArrowDownRight className="git-icon-xs" />
                          )}
                          <span>Pull</span>
                        </button>
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="git-matrix-footer">
        Push moves changes to the left. Pull fetches changes from the left.
      </div>
    </div>
  );
}

