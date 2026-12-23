# 0141. Focused-Session Conversation Map

## Decision

Add a session-wide conversation map (`ConversationMap`, `ui/src/components/ConversationMap.tsx`) in Chat focus mode when viewing the merged session (`focusMode && isSessionView`). The map is placed immediately to the right of the chat viewport and to the left of the focus-mode right panel (`.focus-side-panel`), and is hidden in standard view and single-thread view.

A dedicated lightweight endpoint (`GET /api/v-alpha/agent/{agent}/session/{session}/conversation-map`, with an archive mirror under `/archive/.../conversation-map`) projects the full session's assembled attempt stream (`build_conversation_map` in `src/seamus/harness/messages.py`) into:

- Normal user and assistant text messages (omitting reasoning, tool calls, supervisory/synthetic cards, daemons, and health/budgeting events),
- Thread-switch boundaries (`thread_transition`),
- Positional inline comments (`comment`),
- An extensible `anchor` item kind for future positional anchors (without anchor persistence).

Each map item carries a `target_bubble_id` pointing to its corresponding or nearest visible focus-mode bubble. Clicking or dragging on the map scrolls to loaded bubbles directly and loads unloaded/memory-pruned regions via `around_id` (`loadAroundBubble` in `useThreadStream`), while tracking and highlighting the currently visible viewport range.

## Rationale

- `focusMessages` in `ChatArea` only covers the currently loaded/pruned memory window and omits thread transitions and comments; a dedicated lightweight projection endpoint gives an accurate full-session overview without eagerly transferring full transcript bodies or creating a second transcript owner.
- Keeping `ConversationMap` beside `.chat-viewport` inside `ChatArea` preserves existing `ChatArea` mount, pagination, scroll compensation, selected-attempt, and archive semantics.

## Consequences

- Focus session view renders `[Chat viewport | ConversationMap] | [focus-side-panel]` horizontally.
- Custom positional anchors can be added later as `kind: "anchor"` items without changing the map navigation contract.
- Standard view and single-thread focus view remain unchanged.

## Related

- [0134-01-focused-mode-right-panel.md](./0134-01-focused-mode-right-panel.md)
- [0134-focused-session-navigation.md](./0134-focused-session-navigation.md)
- [0124-user-metadata-and-comments.md](./0124-user-metadata-and-comments.md)
- [abstractions.md](../knowledge/abstractions.md)
- [architecture.md](../knowledge/architecture.md)
