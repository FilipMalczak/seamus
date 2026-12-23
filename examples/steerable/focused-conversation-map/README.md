# Focused Session Conversation Map — Steerable Scenarios

Ready-to-import `steerable` provider queues for manually testing the focused-view conversation map across five scenarios.

## General Setup

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open **Inspector → Steerable**, click **Import Queue (JSON)**, select one of the files below (**replace**), and send prompts in the Chat view.
3. Enable **Focus Mode** and select the **Session** row (session view) to inspect the conversation map.

## Scenarios

### 1. `01-two-bubble-hi-hello.json` — Minimal 2-bubble session
- Send `"Hi"` once.
- **Verify**: 2 entries in the map (user `"Hi"`, assistant `"Hello! ..."`), both highlighted in the viewport.

### 2. `02-single-thread-switch.json` — Single thread switch
- Send a prompt in **Chat** mode (consumes the tool call + first text response).
- Switch mode (e.g., to **Plan**) to open a second thread, then send a second prompt.
- **Verify**: The thread-switch separator renders both **between the bubbles** in the chat stream and **in the map**, and hidden reasoning/tool calls are omitted from both.

### 3. `03-multi-thread-switches.json` — Multiple thread switches
- Send 4 prompts, switching session mode between prompts (e.g., `Chat → Plan → Chat → Plan`).
- Optionally switch to standard view, add an inline `+ comment` on a bubble, and return to Focus Mode.
- **Verify**: All thread-switch boundaries (and any comments) appear in order in the map; clicking any transition or bubble scrolls the chat stream directly to it.

### 4. `04-overflow-viewport.json` — Partial viewport highlight
- Send 14 short prompts (e.g. `"1"` .. `"14"`) to generate 28 multi-line bubbles.
- **Verify**: The chat stream overflows vertically while the map still fits on screen; scrolling the chat lights up **only** the subset of map entries currently visible in the chat viewport.

### 5. `05-scrollable-map.json` — Scrollable conversation map
- Send 60 short prompts (or replay/script via API) to generate 120 bubbles.
- **Verify**: The conversation map rail itself overflows vertically and scrolls independently; clicking/dragging across the map navigates smoothly to the target bubbles.
