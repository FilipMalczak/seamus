# Image Attachments for User Input

## Context

Chat input was text-only despite provider model catalogs already exposing input modalities. Image input must be explicit-model-capability gated, preserve original uploads in conversation history, and pass a normalized representation to inference without changing the archived original.

## Decision

- The composer exposes image attachments only when the active session's selected model appears in the provider catalog and advertises `image` input. Unknown, custom, and failed catalog lookups remain disabled.
- User input accepts up to the configured `AgentConfig.max_image_attachments` (default 5) and `max_image_attachment_bytes` aggregate size (default 20 MiB). Text may be empty only when an image is attached.
- Persist each original image's filename, MIME type, and base64 bytes in one `USER_MESSAGE` thread event sharing the text message ID. This event is the durable attachment record; normal event SQL/archive serialization and branch slicing retain the message as one indivisible bubble.
- Convert validated still images to PNG for model input. Reject animated or invalid images before dispatch changes thread/session state; report a client error. Do not replace original bytes with converted inference data.
- No separate blob store or URL endpoint is introduced. Event embedding is the smallest design consistent with event replay, branching, and portable session archive requirements; the configured aggregate size bounds each message's event expansion.
- Audio, video, custom files, non-text assistant output, and non-text tool-result routing remain out of scope.

## Consequences

- SQL event persistence, replay, chat projection, branch slicing, and session archive/import must retain the full `USER_MESSAGE` event payload.
- LangGraph checkpoint reconciliation treats a canonical `USER_MESSAGE` event as a complete human message and must not fabricate duplicate text events for the same user message.
- The UI sends multipart data for user input, renders originals in optimistic and reloaded messages, and keeps attachments staged when dispatch fails.
- Catalog metadata identifies modality categories, not exact formats; provider/model errors remain authoritative for inference compatibility.

## Related

- [0148-provider-abstraction.md](./0148-provider-abstraction.md)
- [requirements.md](../knowledge/requirements.md)
- [invariants.md](../knowledge/invariants.md)
- [architecture.md](../knowledge/architecture.md)
- [abstractions.md](../knowledge/abstractions.md)
