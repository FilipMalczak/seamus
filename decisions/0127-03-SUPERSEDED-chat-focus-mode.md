> Superseded by [0132-chat-focus-aware-pagination.md](./0132-chat-focus-aware-pagination.md).

# 0127-03: Transient Chat Focus Mode

> Superseded in part by [0132-focused-thread-transition-separator.md](./0132-focused-thread-transition-separator.md), which changes focus-mode transcript projection to retain and render thread-mode transitions.

## Decision

Add a local, transient focus presentation to the Chat surface. The focus toggle is positioned immediately left of the Chat tab and uses `ScanBox` when inactive and `Focus` when active. Its accessible name and tooltip describe the action that activation will take.

Focus mode visually presents Chat without changing `activeMainTab` or URL history. It hides the normal tab/navigation controls while keeping the same `ChatArea` and `TerminalView` instances mounted; the Terminal continues to receive its ordinary selected-tab `isActive` state. Exiting focus therefore reveals the surface that was already selected, without restoring state or reconnecting components.

The focused transcript is a presentation-only projection of ordinary user bubbles and assistant response text (including text parts). It omits platform/supervisory and synthetic messages, daemon answers, comments, transitions, health/run/inference diagnostics, reasoning, tool calls, and artifacts. The normal transcript pipeline and shared stream message collection remain unchanged.

In the focused header, coordinates omit mode/phase and thread open/closed details. Mode, budget, cost, and activity are presented in that order without the regular status row or diagnostic actions. Activity is inert and ready only while the active session is awaiting user input; working states reuse the existing pause action, while error, paused, and terminal states remain non-interactive and are not presented as ready.

## Rationale

A focused reading and writing surface should reduce operational detail without altering execution state, URL state, or the user's selected workspace destination. Filtering only the rendered projection preserves the normal transcript's pagination, anchors, and diagnostic visibility when focus mode is exited.

## Consequences

- Focus mode is not persisted and does not affect URL/tab synchronization.
- The existing Chat composer and Terminal view retain their mounted state.
- Focus transcript content is intentionally not a complete audit view; users can exit focus to restore the standard diagnostic transcript.
- The compact activity control reflects existing session status and pause semantics rather than defining new backend status behavior.

## Related

- [UI-002 Icon-only controls](../knowledge/design.md#ui-002-icon-only-controls)
- [UI-003 Styling](../knowledge/design.md#ui-003-styling)
