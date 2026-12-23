# Embedded Artifacts in Focus Mode and Daemon-Interrupted Aggregation

## Decision

1. **Preserve `ARTIFACT_CREATED` / `ARTIFACT_UPDATED` across system/daemon events**: When aggregating raw AG-UI events into chat messages (`aggregate_events_to_chat_messages`), attach `ARTIFACT_CREATED` / `ARTIFACT_UPDATED` parts to the most recent `assistant` message in the current turn (stopping at a `user` message or thread/attempt transition), rather than requiring `messages[-1].role == "assistant"`.
2. **Surface embedded artifacts in Chat Focus Mode**: Include `artifact` bubbles in `paginate_chat_messages(..., focus_only=True)` and retain non-tabbed (`exposition !== "tabbed"`) artifact parts in `ChatArea::focusMessages` so interactive embedded artifacts (such as blocking questionnaires and embedded forms) render inline in Focus Mode. Tabbed artifacts remain excluded from inline chat in both modes.
3. **Reconcile un-stubbed embedded artifacts on mount**: In `useThreadStream.ts`, when `artifacts` and `messages` are both present, attach any embedded artifact not yet represented in `messages` via `attachArtifactToMessages`, eliminating the race when `refreshArtifacts()` resolves before `fetchInitial()`.

## Rationale

- Naming daemons and other `system` events can be appended to a thread between an assistant message's tool call and `ARTIFACT_CREATED`, causing `messages[-1]` to have `role == "system"` and dropping the artifact part from history.
- Blocking embedded questionnaires disable text input until submitted; hiding them in Focus Mode or on initial load leaves the user unable to respond without switching modes or guessing.

## Consequences

- Focus Mode continues to exclude reasoning, tool calls, daemon/health/system bubbles, and tabbed artifacts, while rendering embedded questionnaires/forms inline.
- Standard mode and Focus mode both reliably display embedded artifacts regardless of daemon interleaving or initial fetch ordering.

## Related

- [0132-03-chat-focus-aware-pagination.md](./0132-03-chat-focus-aware-pagination.md)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
