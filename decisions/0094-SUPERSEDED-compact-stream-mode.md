# 0094. Compact Stream Mode (Ellipsis Toggle, Hidden Counts, Compact Separators)

Date: 2026-12-05

> **SUPERSEDED by [0095-SUPERSEDED-compact-stream-per-gap-separators.md](./0095-SUPERSEDED-compact-stream-per-gap-separators.md)** — the per-message separator placement and `hiddenReasoningCount` / `hiddenToolCallCount` fields described here were replaced by per-gap separators anchored between consecutive visible text bubbles, backed by `hiddenBefore` gap maps and `trailingHidden`.

## Status

Superseded

## Context

The top-bar reasoning `[R]` / tool-call `[T]` toggles from
[0086-chat-stream-visibility-and-history-fixes.md](./0086-chat-stream-visibility-and-history-fixes.md)
control both DOM rendering and HTTP fetch inclusion, but users reviewing long
autonomous runs must toggle each category separately. A one-click **compact
stream mode** should hide all hidden-content categories at once, fetch only
what the UI needs, and still show a lightweight per-turn trace of what was
omitted — without changing bubble navigation, anchoring, or virtualization
semantics.

## Decision

1. **Ellipsis toggle state model**: the `[R] [T]` pair is replaced by
   `[...] | [R] [T]`. A third UI state `compactMode` (lucide `MoreHorizontal`,
   persisted in `localStorage` as `seamus.chat.compactMode`) is owned by
   `App.tsx`. While compact:
   - App passes `showReasoning && !compactMode` / `showToolCalls && !compactMode`
     to `ChatArea`, so the existing `include_reasoning`/`include_tool_calls`
     fetch plumbing omits both categories — fetch economy is achieved by
     reusing the 0086 mechanism, not new hook state.
   - The `[R]`/`[T]` buttons stay clickable and their remembered state is
     preserved (state + localStorage), but they render forced-grayed and
     `aria-pressed="false"`.
   - Clicking `[R]`/`[T]` while compact flips that category **and** turns
     compact off; turning the ellipsis off restores the remembered R/T state.
     Leaving compact inherits the 0086 per-category `hasOmitted*Ref` upfetch
     (entering compact early-returns in `syncVisibilityWindow` — no fetch).

2. **Hidden counts via parametrized endpoints**: no new endpoint.
   `paginate_chat_messages` (`src/seamus/harness/messages.py`) attaches
   `hiddenReasoningCount` / `hiddenToolCallCount` to each returned assistant
   message, computed from the **original** (pre-projection) message via
   `_count_hidden_content`. Count semantics mirror the bubble extractor:
   empty non-streaming reasoning parts are never counted. When a category is
   included, its field is `null`; when omitted, it is an integer (`0` when
   nothing was hidden). `ChatMessageResponse` (`schemas.py`) and the frontend
   `ChatMessage` type carry the optional fields.

3. **Compact stream separator**: one separator per assistant message, at the
   top of its content container, rendered only while compact. Structure
   mirrors `BranchProvenanceSeparator` (`.separator-line` + pill +
   `.separator-line`) with a colored pixel trace (sky `#38bdf8` per hidden
   reasoning section, amber `#fbbf24` per hidden tool call) and a text label
   (`"N reasoning section(s), M tool call(s)"`, singular/plural, zero-count
   categories omitted).
   - Separators are **not bubbles**: no `data-bubble-id`, never part of
     `extractBubblesFromMessages`, `computeBubbleSequenceIndices`, anchor
     tracking, or virtualization.
   - Count resolution per category: `backendCount ?? localCount`. Backend
     counts (fetched payloads, hidden parts pruned) are authoritative; local
     counting (full parts from SSE/live or older full-include fetches)
     applies otherwise. Pixel order uses true stream order when derived
     locally; with backend counts it falls back to canonical order
     (reasoning run, then tool run), since true interleaving is unknowable.
   - Pixel trace is capped at 12 slots: when truncated, first 4 real + 4 gray
     `.omitted` middle + last 4 real. The text label is always present.
   - A hidden-only message (all content omitted) renders a standalone
     separator row instead of `null` **only when compact is on**; in-memory
     messages keep full parts, so this occurs mainly for the live-streaming
     case. Fully-hidden historical turns are absent from fetched pages and
     get no separator — a documented consequence of fetch economy.

4. **Toggle cluster extraction**: the `.main-panel-tab-toggles` block moves
   out of `App.tsx` into `ui/src/components/ChatStreamToggles.tsx`, a
   controlled component owning the next-value computation and the
   R/T-click-while-compact coupling, keeping App thin and the behavior
   unit-testable.

## Consequences

- One click hides all hidden content and skips fetching it; one more restores
  remembered visibility with the existing upfetch path.
- Counts and pixel traces stay consistent with what the bubble extractor
  would have rendered, including the empty-reasoning exclusion.
- Compact separators cannot disturb pagination, sequence numbering, or
  anchor restoration.
- Related: [0086-chat-stream-visibility-and-history-fixes.md](./0086-chat-stream-visibility-and-history-fixes.md),
  [0071-paginated-chat-scroll-and-memory-limits.md](./0071-paginated-chat-scroll-and-memory-limits.md).
