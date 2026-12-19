# Focus-Mode Session-Only Sidebar Navigation

## Decision

When Chat focus mode is enabled, render each session in the sidebar as a selectable leaf. Hide the session disclosure control and all thread rows, regardless of the session's stored expansion preference. Selecting a session continues to open its session-level merged view. A session matching the selected session ID is highlighted even when a thread ID remains selected from before entering focus mode. Preserve the stored per-session expansion preferences so standard mode resumes with its previous tree state. Apply the same behavior to active, pinned, and archived session rows through the shared renderer; leave session actions, status/filter grouping, and all standard-mode behavior unchanged.

## Rationale

Thread navigation and expansion add detail that is not needed in focus mode. Keeping the underlying selection and expansion state intact ensures focus mode is a presentation-only change and that the standard tree remains unchanged when focus mode is exited.

## Consequences

- Focus mode sidebar navigation stays at session depth while session-level actions and organization remain available.
- Existing session expansion preferences are neither changed nor discarded.
- Standard mode retains thread navigation and the existing selection distinction between a selected session and its selected thread.

## Related

- [0129-02-chat-focus-mode-preference-and-header.md](./0129-02-chat-focus-mode-preference-and-header.md)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
