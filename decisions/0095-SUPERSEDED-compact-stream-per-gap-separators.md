> Superseded by [0126-02-compact-stream-gap-separator-ownership.md](./0126-02-compact-stream-gap-separator-ownership.md).

# 0095. Compact Stream Per-Gap Separators (Hidden-Before Maps & Trailing Summary)

Date: 2026-12-06

## Status

Superseded by [0126-02-compact-stream-gap-separator-ownership.md](./0126-02-compact-stream-gap-separator-ownership.md).

Supersedes [0094-SUPERSEDED-compact-stream-mode.md](./0094-SUPERSEDED-compact-stream-mode.md) for separator placement and hidden-content reporting only. The 0094 toggle state model (ellipsis toggle, R/T coupling, fetch-omission plumbing, `ChatStreamToggles` extraction) and the `CompactStreamSeparator` visual design (non-bubble row, full-viewport-width rule, pixel trace capped at 25 slots with exactly 3 gray omitted middle squares when truncated) remain in force.

## Context

[0094-SUPERSEDED-compact-stream-mode.md](./0094-SUPERSEDED-compact-stream-mode.md)
placed one compact stream separator above each **assistant message** with
hidden content, reporting only that message's own omitted parts via per-message
`hiddenReasoningCount` / `hiddenToolCallCount` fields. Reviewing live usage
showed this does not match how users read a chat transcript: hidden content is
often followed by *another* message (including user messages) before any
assistant text appears, so a separator attached to an assistant message sits in
the wrong place and describes the wrong span. A separator belongs **between any
two consecutive visible text bubbles**, summarizing exactly the hidden content
in the gap between them — regardless of who wrote either message.

## Decision

1. **Per-gap hidden summaries on the backend** (`src/seamus/harness/messages.py`,
   `src/seamus/server/schemas.py`): when either category is omitted from a
   `/messages` fetch, `paginate_chat_messages` computes a gap map with
   `_compute_hidden_before_map(messages, include_reasoning, include_tool_calls)`
   and attaches it as `ChatMessageResponse.hiddenBefore` — a
   `dict[str, HiddenContentSummarySchema] | None` keyed by the **closing text
   bubble id** — plus a page-level `PaginatedMessagesResponse.trailingHidden`
   for the still-open final gap. The old per-message
   `hiddenReasoningCount` / `hiddenToolCallCount` fields are removed.

   - **Gap semantics**: a gap is the stretch of hidden items between two
     *visible text anchors*: user messages (`msg.id`), assistant text parts
     (`part.id`), or legacy flat assistant text (`{msg.id}-text`). Hidden
     content **folds across message boundaries** — a separator between any two
     consecutive visible text bubbles reports exactly what is hidden between
     them, regardless of which message owns either side.
   - **Boundary resets**: thread transitions, attempt transitions, `runError`
     cards, `inferenceStopped` separators, and synthetic messages
     (`SYNTHETIC_MESSAGE_INDICATOR`) reset the pending gap to zero — they are
     structural boundaries, not hidden content, and must not be summarized
     across.
   - **User messages anchor gaps**: they flush the pending gap under their own
     id (receiving a separator above them when hidden content precedes them)
     and never carry hidden content themselves.
   - `HiddenContentSummarySchema` = `{reasoningCount: int = 0, toolCallCount: int = 0,
     pixelKinds: list[Literal["reasoning", "tool"]]}`. Empty non-streaming
     reasoning parts are never counted (decision 0086 exclusion preserved).
     `pixelKinds` preserves true stream order. User messages carry `hiddenBefore`
     too (they anchor/flush gaps); messages with no gap above their text have
     `hiddenBefore` absent or empty for their key.
   - When **both** categories are included, the gap map is empty and
     `trailingHidden` is `null` — no summaries are meaningful.
   - **Page slicing**: when the page does not reach the conversation tail
     (`end_idx < total_bubbles`), `trailingHidden` is zeroed — the true
     trailing gap belongs to the tail page. Empty-result early returns also
     carry a zeroed `trailingHidden`.

2. **Frontend per-gap computation for live messages**
   (`ui/src/utils/sequence.ts`): `computeCompactGaps(messages, trailingSeed)`
   computes the same gap map over in-memory messages, exposing the open tail
   gap under the `TRAILING_GAP_KEY` (`"__trailing__"`) sentinel. Mixed state
   (fetched-pruned region + live messages) is handled in one walk:
   - Messages fetched from an omitting endpoint are detected by
     `isBackendGapRegionMessage` (`hiddenBefore != null`) and use their
     backend `hiddenBefore` maps verbatim — their payloads have hidden parts
     pruned, so local counting would undercount.
   - Live messages (no `hiddenBefore`) accumulate hidden items from their full
     local parts. The fetch's `trailingHidden` is applied as a seed **once**,
     before the first live message's hidden items accumulate, so hidden
     content preceding the first live text bubble is not lost.
   - Only visible text bubbles anchor gaps; zero-count gaps render no
     separator.

3. **Trailing seed lifecycle** (`ui/src/hooks/useThreadStream.ts`): a
   `trailingHiddenRef` in the hook return tracks the latest fetch's tail gap.
   It is updated at the initial fetch, in `syncVisibilityWindow`, and in
   `jumpToLatest`; in `loadNewerMessages` only when the fetch reaches the true
   tail (`!res.has_more_after`); and reset to `null` on SSE connect-reset and
   when `pruneMemory`'s keep-end truncation means the kept region no longer
   reaches the tail. Rule: with an omitting fetch, keep the response's
   `trailingHidden` only when `!has_more_after`; otherwise `null`.

4. **Separator placement in `MessageItem`** (`ui/src/components/MessageItem.tsx`):
   one `CompactStreamSeparator` is rendered **above each visible text bubble**
   — each assistant text part, legacy assistant text, and user bubbles —
   resolved via `gapFor(key)` (backend `hiddenBefore[key]` ?? the
   `compactGaps` prop; the union of `HiddenContentSummary` and `CompactGap`
   shapes is normalized at the call site). `gapForOwnContribution()` covers the
   live hidden-only standalone row: a message whose visible parts were all
   omitted has no text bubble to anchor a gap, so it renders its own hidden
   contribution as a standalone separator row instead of `null` (skipped for
   backend-region messages, whose payloads never contain the hidden parts).
   Zero-count gaps render nothing. The old `computeHiddenContent`
   per-message path is removed.

5. **Response-level trailing separator** (`ui/src/components/ChatArea.tsx`):
   `compactModeActive = compactMode && (!showReasoning || !showToolCalls)`;
   `compactGaps` is memoized from `computeCompactGaps(messages,
   trailingHiddenRef.current)` and passed to every `MessageItem`. The
   conversation tail gap (`TRAILING_GAP_KEY`) renders once after the message
   list, before `viewportEndRef`.

## Consequences

- Separators now answer "what was hidden between these two visible bubbles",
  wherever the boundary falls — including above user messages — instead of
  describing a single assistant message.
- The backend contract moves from per-message count fields to a keyed gap map;
  both `ChatMessageResponse` and `PaginatedMessagesResponse` carry hidden
  content summaries only when a category is omitted.
- Compact separators remain non-bubble rows: no `data-bubble-id`, never part
  of `extractBubblesFromMessages`, `computeBubbleSequenceIndices`, anchor
  tracking, or virtualization (0094, unchanged).
- Fully-hidden historical turns remain absent from fetched pages (0094 fetch
  economy, unchanged); their content is accounted for in the gap summary of
  the next visible text bubble instead of a standalone row.
- Related: [0094-SUPERSEDED-compact-stream-mode.md](./0094-SUPERSEDED-compact-stream-mode.md),
  [0086-chat-stream-visibility-and-history-fixes.md](./0086-chat-stream-visibility-and-history-fixes.md),
  [0071-paginated-chat-scroll-and-memory-limits.md](./0071-paginated-chat-scroll-and-memory-limits.md).
