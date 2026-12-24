> **SUPERSEDED** by [0143: Portable Session Export and Import](./0143-session-export-import.md). Markdown transcript export was removed in favor of full `.seamus.tar.gz` session archive export and import.

# 0111: Session Transcript Export as PR-Pasteable Markdown


## Context


Seamus is dogfooded: merges labelled `dogfood` are the repository's success stories, and every such
PR currently needs a hand-written summary of what the agent did. The event stream
(`ChatMessageResponse` plus `Attempt`/`Thread` boundaries) already contains everything needed to
reconstruct that story, but no surface renders it as a portable document.

Three constraints shaped the design:

1. **The browser cannot assemble it.** `useThreadStream` keeps only a bubble window
   (`memory_batch_size` = 300, `pruneMemory`), so any client-side transcript would be silently
   truncated for exactly the long sessions worth publishing ([0071](./0071-paginated-chat-scroll-and-memory-limits.md)).
2. **Consecutive Attempts duplicate the conversation.** Each Attempt's own render re-emits the events
   it inherited through zero-copy prefix slicing, so concatenation, id-diffing, and naive
   message-level splicing all repeat the shared prefix (empirically checked against real 4-Attempt
   fixtures).
3. **The target surface is a GitHub PR body,** which renders Markdown and a specific subset of
   embedded HTML but no JavaScript.

A related surface split matters: `/thread/{id}/messages` and `/session/{id}/messages` exist for
*paginated viewing*. Reusing them for export would inherit their page limits, their visibility
filters, and the client's memory window, and would make the export depend on how far the operator
happened to scroll.


## Decision


1. **One session-wide merged timeline, rendered server-side.** `build_session_timeline`
   (`src/seamus/export/transcript.py`) walks the head Attempt's `parent_attempt_id` chain and splices
   each child into its parent. The child's own render is authoritative for *what it inherited*: the
   bubbles preceding its `ATTEMPT_TRANSITION` marker (`toAttemptId == child.id`) are the shared
   prefix. Their last member becomes the anchor in the parent's already-merged output, and everything
   after it becomes a `Rewound` block. The user's example therefore renders as
   `A11 A12 [A13] A21 A22 A23` with the shared prefix appearing exactly once.

2. **Bubble granularity, not message granularity.** A fork can land mid-turn (after
   `TOOL_CALL_RESULT`, before `TEXT_MESSAGE_START`), so the child's inherited copy of a message can
   hold fewer parts than the parent's. Merging at the `extract_typed_bubbles` level both avoids
   inconsistent messages and matches what a reader saw in the UI. Shared bubbles keep the *parent's*
   copy — the parent is the fuller rendering of the same turn.

3. **Unresolvable forks degrade, never raise.** When the marker bubble, the shared prefix, or the
   anchor is missing, the child's post-marker bubbles are appended to the parent timeline. This
   mirrors `resolve_attempt_threads_from_map`'s existing fallback philosophy and guarantees that a
   malformed or partially hydrated session still exports something complete rather than a 500.

4. **Discarded content is preserved but collapsed.** A `Rewound` block renders inside `<details>` with
   a `⤺ Rewound N messages before Attempt #M (trigger)` summary, so a PR body shows that something
   was cut without making the transcript unreadable. `include_rewound=False` (the `pr` and `minimal`
   presets) keeps only the italic summary line. Nested rewinds nest the same way.

5. **List order is authoritative; timestamps are never used for sorting.** Thread transitions carry
   the thread's creation time, which can precede the bubbles they follow. The renderer walks the list
   in order and treats timestamps as display-only.

6. **The renderer is pure.** `render_transcript(timeline, options, context)` takes only domain data
   and pre-formatted strings: no `Session`, no store, no FastAPI. Hydration, usage lookup, artifact
   title resolution, and lineage mapping live in the route
   (`GET /{session_identifier}/transcript` in `routes/sessions.py`). This keeps the Markdown contract
   unit-testable from plain fixtures while the merge is testable from hand-built `Attempt` chains.

7. **UI only.** The export exists as an **Export** button in the chat header that opens
   `TranscriptExportModal`: preset chips (PR / Showcase / Full audit / Minimal), a collapsible flag
   block, a `max_message_chars` field, a read-only result textarea, and Copy / Download `.md` actions.
   There is no CLI, nothing is written into the repository, and nothing is attached to a PR
   automatically. No attempt picker either: the session *is* the scope.

7a. **Speakers are level-1 headings.** `# User`, `# Assistant`, `# Supervisor` and
    `# Synthetic event` open each message block, so a pasted transcript is navigable in a PR body's
    outline and visually separated without relying on bold inline labels. Continued assistant output
    stays under the heading that opened the run rather than repeating it, preserving the "one reply =
    one block" reading. Only speaker blocks are headings: transition separators, health notes, run
    errors and hidden-gap summaries stay inline so they never compete with the conversation outline.

7b. **`pr` is the default preset.** Flag set: `include_errors`, `include_synthetic`,
    `include_supervisory`, `include_inference_stopped` on; header, artifacts, hidden-gap summaries,
    rewound expansion, reasoning, tool-call names, timestamps and health *signal rows* off, with
    `max_message_chars=1000`. Health is split deliberately: `include_health` governs the
    `HEALTH_SIGNAL`/`HEALTH_INTERVENTION` diagnostic rows, which are harness telemetry, while the
    guidance the harness *injects* in response arrives as a supervisory user message and is governed
    by `include_supervisory` — so a PR shows "the agent was steered" without showing the detector
    internals. The presets answer different questions — PR wants the conversation plus the events
    that explain its shape and not metadata the reviewer already has; `showcase` stays the
    metadata-rich demo, and `audit` adds reasoning, tool names, timestamps and health rows. Because
    presets are complete flag sets rather than sparse overrides, the UI is a client of the same
    enumeration.

8. **Gap wording is reused, not reimplemented.** `buildHiddenLabel`'s exact phrasing ("N reasoning
   sections, M tool calls") must match the UI, so `harness/messages.py` gained two additive public
   wrappers (`extract_typed_bubbles`, `compute_hidden_before_map`) over the existing private helpers.
   `paginate_chat_messages` and its call sites are untouched.

9. **Truncation is explicit and keeps both ends.** The default cap is 1000 characters. A collapsed
   message keeps `floor(max_chars / 2)` leading characters, then an `_[… elided N characters]_`
   marker, then the `ceil(max_chars / 2)` trailing characters — exactly `max_chars` of content. Both
   ends matter because a long message's conclusion is usually its payload (a verdict, a command, a
   failing assertion), while its opening establishes what it is about. The daemon formatter's silent
   cut is the explicit anti-pattern; nothing here is ever silently dropped or invented.

10. **No redaction and no tracebacks in v1.** The operator reviews the text before pasting. Run
    errors render as type plus message; a traceback would leak absolute host paths and is not part of
    the option model.

11. **Deliberate wording simplification.** The attempt marker line omits the destination thread's
    mode label. The following `Thread:` line already carries `modeLabel`, and a same-thread fork
    would have been labelled with a phase it never entered. The trailing hidden-gap summary is
    likewise not rendered; gap summaries appear only before their anchor bubble.


## Consequences


- Publishing a dogfooded PR no longer requires retyping what the agent did: the export is one click,
  and the Markdown is stable enough to paste unreviewed once the operator skims it.
- `GET /{session}/transcript` hydrates **every** thread in the session (`ensure_thread_events_loaded`)
  because the merge walks ancestors. That is a real cost on long sessions, accepted for a
  user-initiated, on-demand export.
- Cost correctness depends on the SQL usage report being available; when it is not, the header
  degrades to `— (unavailable)` rather than omitting the line.
- Artifact titles come from a best-effort `ArtifactResolver.list_artifacts()` pass; failures fall back
  to the artifact's own `name` field and then to its uuid.
- The export is a *derived read-only view*: it never mutates session state, never writes to the
  workspace, and cannot change what a later inference sees. That property is recorded as
  [INV-087](../knowledge/invariants.md#inv-087-transcript-derivation-from-the-authoritative-event-stream).
- Redaction of host paths and secrets, and automated PR-body attachment, are recorded in the backlog
  as deferred rather than quietly omitted.
- Covered by `tests/test_transcript_export.py` (renderer strings, merge cases including the
  shared-prefix example and nested rewinds, and route behaviour) and
  `ui/tests/transcriptExportModal.test.mjs` (presets, flags, Copy, Download, error surfacing).
