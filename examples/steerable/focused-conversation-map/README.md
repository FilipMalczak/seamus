# Focused Session Conversation Map — Steerable Demo

A `steerable` provider queue to populate a session with reasoning, tool calls, and normal assistant text bubbles so you can manually verify the focused-view conversation map across multiple threads and inline comments.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open **Inspector → Steerable**, import `01-multi-thread-conversation.json` (**replace**), and send a prompt in **Chat** mode.
3. Wait for the assistant's first text response, then switch the session mode (e.g., to **Plan** or a new thread) and send another prompt to create a thread transition boundary.
4. In standard view, add an inline comment on one of the bubbles (`+ comment`), then toggle **Focus Mode** on and select the session row (session view).

## What to Verify

- The conversation map appears to the right of the chat viewport and to the left of the focus-mode right panel (`focus-side-panel`).
- Only normal user/assistant text messages, thread-switch boundaries, and comment markers appear in the map (reasoning and tool calls are omitted).
- Scrolling the chat highlights the corresponding visible range in the map; clicking or dragging on the map navigates to the target message.
- Turning off Focus Mode or selecting an individual thread in standard view hides the map.
