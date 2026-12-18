# 0126-02. Compact Stream Gap Separator Ownership

Date: 2026-12-15

## Status

Accepted; supersedes [0095-SUPERSEDED-compact-stream-per-gap-separators.md](./0095-SUPERSEDED-compact-stream-per-gap-separators.md) for frontend handling of live hidden-only activity and fetched tail summaries. Backend per-gap summaries, fetch omission, separator visual design, and bubble/virtualization boundaries remain as specified by 0095 and 0094.

## Context

The frontend's per-gap map and `MessageItem` each emitted separators for live hidden-only activity. This duplicated one hidden span: the individual message produced a standalone separator while `computeCompactGaps()` also carried the same hidden parts into the next visible bubble's gap or the open tail. Separately, a fetched `trailingHidden` value was applied only upon entering a live message, leaving the open separator absent when the fetched page itself was already at the tail.

## Decision

- `computeCompactGaps()` is the sole owner of hidden-only live activity. It aggregates those parts in the pending gap, which is shown once above the next visible text bubble or at the open tail. `MessageItem` does not emit a standalone separator for a hidden-only message.
- The fetched `trailingHidden` summary remains pending at the fetched/live boundary and is exposed at the open tail when no live messages follow. If live content follows, it is consumed once before that content is accumulated. A structural boundary (thread or attempt transition, run error, inference stopped, daemon, synthetic, or supervisory message) discards the seed and any pending gap, preventing cross-boundary attribution.
- Zero-count gaps remain suppressed. Backend `hiddenBefore` maps remain authoritative and unchanged; separators remain non-bubble rows outside bubble navigation and virtualization.

## Consequences

- Fetched-only and live open-tail gaps render consistently, without requiring a later text event to make fetched trailing omissions visible.
- Hidden-only live activity cannot render both a standalone message row and its aggregate gap summary.
- The virtualized list may omit hidden-only message bubbles without losing separator counts because gap computation continues to walk the full message stream.

## Related

- [0095-SUPERSEDED-compact-stream-per-gap-separators.md](./0095-SUPERSEDED-compact-stream-per-gap-separators.md)
- [0094-SUPERSEDED-compact-stream-mode.md](./0094-SUPERSEDED-compact-stream-mode.md)
