# User Metadata & Inline Comments — Steerable Showcase Queue


A ready-to-import `steerable` provider queue that produces a short conversation with clearly separated bubbles, so the metadata editor and the inline comment layer can be exercised by hand without LLM costs.


The queue only creates the conversation. Annotations are deliberately **not** scripted: metadata and comments are operator-only, so they are added through the UI (or the REST API) after the turn lands. That is also why this demo cannot be automated by the queue — it exists to give you something worth annotating.


## How to Run in the Web UI


1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and pick `01-annotated-conversation.json`. Use **replace**, not extend, when replaying.
4. Send any prompt (for example, `"Run demo"`) and wait for the four scripted turns: a `write_file` call, a text bubble, a `read_file` call, and a final text bubble.


## Exercising Entity Metadata


Metadata is available on agents, sessions, and threads — never on attempts, and never visible to the model.

1. Hover any agent, session, or thread row in the sidebar and click the metadata (tag) button.
2. Add a note (for example `Parked — waiting on archiving rework`).
3. Add labels such as `needs-review` and `archive-path`. Labels are validated slugs; a value with spaces or punctuation is rejected inline.
4. Add a property such as key `review_state`, type `string`, value `blocked` (boolean, number, and null rows work the same way; collections are rejected).
5. Save, then confirm the sidebar row shows a note icon plus the label pills, and that reopening the modal shows the same values.

Split-view check: metadata edited on a *thread* stays on that thread, while session and agent metadata are independent. Branching a session or forking an attempt copies the source thread's metadata to the new one, so a branch does not start bare.


## Exercising Inline Comments


1. Hover a bubble in the chat stream and click **+ comment** to open the inline composer right after that bubble (on the first bubble, **+ comment before** opens it before the first bubble); type a note and submit.
2. The comment appears as its own card between bubbles, not as part of the message text. Edit and delete controls live on the card.
3. Anchor a second comment to the **same** bubble or to the first comment itself (+ comment on the first comment's context, or via the API with `after_comment_id`) and confirm both are kept with a stable relative order (the ordering is `(anchor_seq, sort_order)` with a sparse midpoint, so inserting between two comments does not renumber them; a collision renumbers in the same transaction).
4. Comment on the first bubble (before the conversation) and on the last one (after it) to confirm anchors at `0` and `N` both work.
5. Open the session's merged view (attempt-level chat including several threads) and add a comment there — the backend resolves the owning thread from the anchoring bubble or comment, so the comment lands on the right thread rather than on the merged view; an anchor that resolves nowhere returns a 400 error instead of landing on the wrong thread.
6. Switch the mode or accept the thread, then re-open the transcript export. Comments are included by default in the `pr`, `showcase`, and `audit` presets and excluded in `minimal`; toggle `include_comments` to see the difference.
7. Archive the session and open it from the **Archived** tab: metadata icons and label pills still render and comments still appear in the stream, but every edit affordance is gone — the archived surface is read-only.


## What to Verify in the Data


- Comments never appear in `thread.events`, checkpoints, `format_thread_history`, or the branchable-bubble extraction, so retrying/branching from a bubble ignores them entirely.
- Only comments are deletable via `DELETE .../comments/{comment_id}` — the scoped exception to [INV-007](../../../knowledge/invariants.md#inv-007-scoped-resource-deletion-invariant). Everything else under a thread keeps the no-delete rule.
- Archived routes expose no metadata or comment mutation at all.


## Caveats


- **Annotations are not scripted.** The steerable queue cannot create metadata or comments; that is the point of the split, not a limitation to work around.
- **Replaying replaces the conversation.** Re-importing the queue with *replace* starts a new turn whose bubbles have new ids, so comments anchored to the previous turn stay behind in the old thread/attempt.
- **The second bubble is text, not a tool result.** Comment anchoring maps rendered bubble ids to event spans, so attach comments to both the tool bubbles and the text bubbles to cover both mapping paths.
