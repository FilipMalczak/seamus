# 0129-02: Chat Focus Mode Preference and Single-Row Header

## Decision

Extend the focus presentation introduced in [0127-03-SUPERSEDED-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md) with a browser-local preference and a compact single-row header. Store the focus toggle under `seamus.chat.focusMode` using the existing safe boolean-storage behavior. The preference defaults to off when unset; storage read or write failures must not prevent the UI from rendering or toggling. This preference is global to the browser and is not SQL/entity state or URL state.

In focus mode, keep coordinates on the left and the mode, budget, cost, and activity controls on the right of the same header row. Coordinates take the available flex space while action controls retain their intrinsic sizing and can scroll horizontally at constrained widths rather than overlap or wrap beneath the coordinates. Standard-mode header layout is unchanged.

## Rationale

Focus mode should survive reloads as a user presentation preference, without coupling it to persisted conversation entities. Keeping the header controls adjacent to coordinates preserves useful execution context while avoiding an extra header row.

## Consequences

- New browsers and inaccessible storage use focus-off as the safe default.
- Focus preference changes do not alter selected tab, URL state, Chat/Terminal mounts, transcript projection, or activity semantics.
- The focus header remains one row; constrained widths may require horizontal scrolling of its action group.

## Related

- [0127-03-SUPERSEDED-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md)
- [REQ-008](../knowledge/requirements.md#req-008-web-ui-with-navigation-tree-real-time-streaming--json-config-editor)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
