# 0132: Focused Session Conversation Map

## Decision

The focused, merged session conversation gains a narrow editorial map alongside the existing ChatArea. It is rendered only when focus mode is active and the selection is the session-wide view; developer view, ordinary session presentation, and isolated threads retain their existing layout. ChatArea remains the sole scroll owner. The map reports its visible bubble interval and navigates by stable bubble ID through the existing `around_id` page fetch, preserving the stream's paging and virtual-window model.

A dedicated live and archive `conversation-map` API projects the selected attempt's complete merged timeline into stable bubble IDs, structural thread/attempt transition markers, and comment markers. It returns no transcript bodies. The projection is assembled from the same event aggregation and bubble extraction used by transcript pagination, so omitted chat categories do not remove the map's thread boundaries or comments. The data response is complete for the selected attempt and can be reloaded for archive/head-attempt/selected-attempt changes.

The map's viewport overlay is derived from visible DOM bubble IDs. Click and pointer-drag on the map navigate to a bubble's stable target ID; transition and comment markers target an adjacent message bubble where possible. Marker labels describe only their structural kind; transcript text and comment content are not sent for map display. Positional comment-anchor persistence is not introduced.

## Rationale

The currently loaded client window is intentionally bounded and cannot truthfully represent full history. Reusing it would produce an incomplete map. Loading all message bodies would be unnecessary and expensive for a navigation affordance. The lightweight projection establishes a full-history overview while reusing established bubble identity and ordering semantics.

## Consequences

- Live and archived session views use the same projection semantics; selected attempts are explicit in the request.
- The server hydrates the selected attempt's persisted events and passes them through the existing full-message aggregation in memory before projecting the body-free response. This avoids transferring transcript bodies to the browser, but memory and CPU remain proportional to the selected attempt's event/message history; a future SQL/event-level projection may be warranted if session scale makes that cost material.
- Map navigation does not manipulate scroll ratios or replace ChatArea's scroll ownership.
- Thread/comment items remain extensible; no positional-anchor persistence or writes are part of this feature.

## Related

- [0127-03-chat-focus-mode.md](./0127-03-chat-focus-mode.md)
- [0124-user-metadata-and-comments.md](./0124-user-metadata-and-comments.md)
- [Paginated chat scroll and memory limits](./0071-paginated-chat-scroll-and-memory-limits.md)
