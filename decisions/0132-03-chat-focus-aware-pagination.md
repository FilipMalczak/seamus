# 0132-03. Chat Focus-Aware Pagination

## Decision

Extend Chat focus mode's presentation-only projection with opt-in focus-aware history pagination. `GET .../messages` accepts `focus_only=true`; the default remains false and preserves standard transcript pagination. When enabled, only nonblank ordinary user messages and assistant response-text bubbles count toward page limits, totals, cursors, and has-more flags. Assistant text parts remain individually pageable and the response continues to use the established partial-message assembly. Synthetic and supervisory prefixed text, and all non-text/platform categories, are excluded in alignment with `ChatArea::focusMessages`.

Active and archived session/thread routes share this behavior, including archived session reads for explicit attempts. The UI carries focus mode through all history fetches and reloads the appropriate page when focus changes. It retains one shared live stream and SSE subscription across toggles; live updates continue to be projected client-side. Leaving focus reloads standard pagination. Older eligible history remains reachable while focused.

## Rationale

Bubble-count pagination across all visual content can let dense diagnostic/tool output consume a focused page before it reaches user-visible conversation text. Filtering solely after pagination can consequently show an empty or incomplete focused transcript even when eligible history exists. Applying the same eligibility rule before pagination makes focused cursors and page boundaries useful while retaining the complete standard transcript as the default audit surface.

## Consequences

- `focus_only` is an opt-in query parameter. Existing API consumers and standard-mode pagination are unchanged.
- Focus pagination counts assistant text parts individually, excludes blank content and both hidden text prefixes, and produces no cursors for histories without eligible bubbles.
- Focus toggles replace history/cursor state without reconnecting SSE. Standard mode remains available to inspect diagnostic and platform content.
- The client-side focus projection remains necessary for live stream updates.

## Supersedes

- [0127-03-SUPERSEDED-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md), specifically its projection-only pagination choice.

## Related

- [0129-02-chat-focus-mode-preference-and-header.md](./0129-02-chat-focus-mode-preference-and-header.md)
- [0130-focus-header-and-paused-resume.md](./0130-focus-header-and-paused-resume.md)
- [REQ-008](../knowledge/requirements.md#req-008-web-ui-with-navigation-tree-real-time-streaming--json-config-editor)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
