import { ArrowDownRight, ArrowUpLeft, Loader2 } from "lucide-react";
import type { GitDetailsMatrixDirection, GitDetailsMatrixRow } from "../api/types";
import type { MatrixLayer } from "../api/client";

interface RemoteBranchesMatrixProps {
  rows: GitDetailsMatrixRow[];
  attachmentId: string;
  busyKey: string | null;
  selectedBranch: string;
  /** An upstream push hop needs a configured credential; the per-edge flags cannot express it. */
  hasCredential: boolean;
  onChainSync: (direction: GitDetailsMatrixDirection, from: MatrixLayer, to: MatrixLayer) => void;
}

const LAYERS: Array<{ key: MatrixLayer; label: string; index: number }> = [
  { key: "upstream", label: "Upstream", index: 0 },
  { key: "mirror", label: "Mirror", index: 1 },
  { key: "fork", label: "Fork", index: 2 },
  { key: "sandbox", label: "Sandbox", index: 3 },
];

/**
 * Hop `i` joins layer `i` and layer `i + 1`, so the edge sitting under column `i`
 * is the one that borders that column on the world-ward side.
 */
const HOP_EDGES = ["upstream_mirror", "mirror_fork", "fork_sandbox"] as const;

const ROW_LAYERS = [...LAYERS].reverse();

function layerLabel(layer: MatrixLayer): string {
  return LAYERS.find((l) => l.key === layer)?.label ?? layer;
}

function formatCounts(ahead: number | null, behind: number | null): string {
  const arrowUp = ahead === null ? "—" : `↑${ahead}`;
  const arrowDown = behind === null ? "—" : `↓${behind}`;
  return `${arrowUp} / ${arrowDown}`;
}

export function RemoteBranchesMatrix({
  rows,
  attachmentId,
  busyKey,
  selectedBranch,
  hasCredential,
  onChainSync,
}: RemoteBranchesMatrixProps) {
  const row = rows.find((r) => r.branch === selectedBranch);

  if (!row) {
    return <div className="git-muted-note">No branch selected for remote sync.</div>;
  }

  const summaryCell = (columnIndex: number) => {
    if (columnIndex >= HOP_EDGES.length) {
      return (
        <td key={`summary-${columnIndex}`} className="git-chain-summary-cell">
          —
        </td>
      );
    }
    const edge = HOP_EDGES[columnIndex];
    const status = row[edge];
    const toLabel = layerLabel(LAYERS[columnIndex + 1].key);
    const fromLabel = layerLabel(LAYERS[columnIndex].key);
    return (
      <td
        key={`summary-${columnIndex}`}
        className="git-chain-summary-cell"
        title={`${status.ahead ?? 0} ahead, ${status.behind ?? 0} behind ${fromLabel}→${toLabel}`}
      >
        {formatCounts(status.ahead, status.behind)}
      </td>
    );
  };

  const chainCell = (rowLayer: (typeof LAYERS)[number], columnLayer: (typeof LAYERS)[number]) => {
    const key = `cell-${rowLayer.key}-${columnLayer.key}`;
    if (columnLayer.index >= rowLayer.index) {
      return (
        <td
          key={key}
          className="git-chain-td git-chain-td-disabled"
          title="Chains only run from a more agent-ward layer to a more world-ward one"
        >
          —
        </td>
      );
    }

    // Each edge's flags describe that hop alone: `can_push` only requires the branch to exist on
    // the edge's agent-ward side and `can_pull` only on its world-ward side. An earlier hop in the
    // chain creates exactly that side, so only the *first* hop has to be satisfiable from the
    // chain's own source layer — pull starts at `columnLayer` (ascending hops), push at `rowLayer`
    // (descending hops). Requiring every hop would forbid pushing a sandbox-only branch, which is
    // the most common chain, and pulling a branch that exists only upstream.
    const firstPullHop = HOP_EDGES[columnLayer.index];
    const firstPushHop = HOP_EDGES[rowLayer.index - 1];
    // An upstream push lands on a network remote, which is only possible with a credential; this
    // is the one condition `can_push` cannot express, and it applies wherever the chain ends there.
    const pushNeedsCredential = columnLayer.index === 0 && !hasCredential;
    const blockedPull = row[firstPullHop].can_pull ? null : firstPullHop;
    const blockedPush = pushNeedsCredential
      ? "no Git credential"
      : row[firstPushHop].can_push
        ? null
        : firstPushHop;

    const fromLabel = layerLabel(rowLayer.key);
    const toLabel = layerLabel(columnLayer.key);
    // World -> agent order: pull traverses it left to right, push right to left.
    const path = LAYERS.slice(columnLayer.index, rowLayer.index + 1)
      .map((layer) => layer.key)
      .join("→");

    const baseKey = `${attachmentId}:chain`;
    const pushKey = `${baseKey}:push:${rowLayer.key}:${columnLayer.key}:${selectedBranch}`;
    const pullKey = `${baseKey}:pull:${rowLayer.key}:${columnLayer.key}:${selectedBranch}`;
    const isPushing = busyKey === pushKey;
    const isPulling = busyKey === pullKey;

    return (
      <td key={key} className="git-chain-td">
        <div className="git-chain-cell">
          <button
            type="button"
            className="git-chain-btn git-chain-push-btn"
            disabled={Boolean(blockedPush) || busyKey !== null}
            onClick={() => onChainSync("push", rowLayer.key, columnLayer.key)}
            title={
              blockedPush
                ? `Unavailable: ${blockedPush} push`
                : `Push '${selectedBranch}' from ${fromLabel} to ${toLabel} (${path})`
            }
          >
            {isPushing ? (
              <Loader2 className="git-icon-xs animate-spin" />
            ) : (
              <ArrowUpLeft className="git-icon-xs" />
            )}
            <span>Push</span>
          </button>
          <button
            type="button"
            className="git-chain-btn git-chain-pull-btn"
            disabled={Boolean(blockedPull) || busyKey !== null}
            onClick={() => onChainSync("pull", rowLayer.key, columnLayer.key)}
            title={
              blockedPull
                ? `Unavailable: ${blockedPull} pull`
                : `Pull '${selectedBranch}' from ${toLabel} to ${fromLabel} (${path})`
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
  };

  return (
    <div className="git-chain-wrapper">
      <div className="git-chain-scroll">
        <table className="git-chain-table" aria-label="Remote branch chain sync matrix">
          <thead>
            <tr>
              <th className="git-chain-th git-chain-th-corner" aria-label="From to">
                ±
              </th>
              {LAYERS.map((layer) => (
                <th key={layer.key} className="git-chain-th">
                  {layer.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr className="git-chain-summary-row">
              <td className="git-chain-row-label git-chain-summary-label">Δ</td>
              {LAYERS.map((_layer, columnIndex) => summaryCell(columnIndex))}
            </tr>
            {ROW_LAYERS.map((rowLayer) => (
              <tr key={rowLayer.key} className="git-chain-row">
                <td className="git-chain-row-label">{rowLayer.label}</td>
                {LAYERS.map((columnLayer) => chainCell(rowLayer, columnLayer))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="git-chain-footer">
        Rows are "from", columns are "to". Pull runs world-ward → agent-ward; push is the reverse.
      </div>
    </div>
  );
}
