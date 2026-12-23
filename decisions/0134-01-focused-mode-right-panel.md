# 0134-01. Focused-Mode Right Panel

## Decision

Chat focus mode includes a hideable right-side panel alongside the existing ChatArea. The panel is open by default and initially contains only “Under construction”. Its visibility is persisted safely in browser-local storage under a preference independent from the focus-mode toggle. The panel and its toggle are only present in focus mode; hiding the panel does not alter the selected tab, URL, or ChatArea mount.

## Rationale

The focused Chat view needs a right-side extension surface without taking space in standard mode or disrupting the existing chat stream. Persisting visibility independently lets users keep their preferred focus layout while retaining the default open state for first use.

## Consequences

- Focus mode composes ChatArea and the panel in a horizontal layout; standard mode remains unchanged.
- The placeholder is intentionally the panel's only content; future tabs and functionality are out of scope.
- A semantic button provides accessible hide/show actions, and restricted-storage failures remain safe through the existing boolean-storage helpers.

## Related

- [0127-03-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md)
- [0129-02-chat-focus-mode-preference-and-header.md](./0129-02-chat-focus-mode-preference-and-header.md)
- [REQ-008](../knowledge/requirements.md#req-008-web-ui-with-navigation-tree-real-time-streaming--json-config-editor)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
