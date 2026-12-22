# Focus Header Toggle and Paused-Session Resume

## Decision

In focus mode, place the focus toggle immediately before the coordinates in the Chat header breadcrumbs. Remove its separate tabs-bar placement while focus mode is active. Keep the same browser-local preference and toggle action; standard mode continues to show the toggle beside the Chat tab.

For an active session paused after work has drained, render an enabled Resume action in the focus activity controls when the existing pause-toggle callback is available. Invoke that callback to resume. Keep ready state inert, allow working sessions to be paused through the same callback, and keep error, killed, failed, and paused-without-callback states non-interactive.

## Rationale

Keeping the focus toggle next to coordinates makes focus entry and exit available in the focused header without duplicating a separate navigation-bar control. A paused session is an actionable state: exposing the existing resume callback avoids requiring users to leave focus mode, without introducing a new session-control contract.

## Consequences

- The browser-local focus preference, selected tab, URL, mounted surfaces, and standard-mode presentation remain unchanged.
- The focused header keeps its toggle and coordinate content together; at constrained widths the breadcrumbs may scroll horizontally.
- Pause and resume continue to use the existing session callback and do not alter backend behavior.

## Related

- [0127-03-SUPERSEDED-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md)
- [0129-02-chat-focus-mode-preference-and-header.md](./0129-02-chat-focus-mode-preference-and-header.md)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
