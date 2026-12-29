/**
 * Component tests for `ChatArea` — the conversation surface.
 *
 * `ChatArea` owns three contracts that are invisible to a static-markup
 * snapshot and that no other test covers:
 *
 *   - INV-008  — the client-side busy guard (submission is disabled while the
 *                thread is not `AWAITING_USER`, or when the thread is closed);
 *   - INV-011  — the composer is focused automatically when a thread opens;
 *   - REQ-032 / INV-039 — the error panel surfaces the `RUN_ERROR` diagnostics
 *                (`error_type` and `traceback`) delivered over the SSE stream.
 *
 * The component is driven through a stubbed `fetch`, so the real
 * `useThreadStream` hook runs its production event-reduction logic against a
 * scripted event stream. No network and no inference are involved.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

/**
 * Wait inside `act` so a timer-driven React update is flushed, not orphaned.
 *
 * @param {number} ms Milliseconds to wait.
 */
async function settleInAct(ms) {

  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

/**
 * Deliver an AG-UI event to the stream and flush the resulting updates.
 *
 * The delivery happens inside `act` so the hook's state updates are applied
 * before the assertions run.
 *
 * @param {ScriptedStream} stream The scripted stream.
 * @param {object} event The event payload.
 */
async function pushEvent(stream, event) {
  const { act } = await import("react");
  await act(async () => {
    stream.push(event);
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
}




let cleanupDom;
let React;
let ChatArea;
let supportsImageInput;
let booleanStorage;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";

/**
 * A controllable SSE endpoint.
 *
 * The stubbed `fetch` returns this for the stream URL; tests push AG-UI events
 * into it and the hook reduces them exactly as it would in the browser.
 */
class ScriptedStream {
  constructor() {
    this.events = [];
    this.listeners = [];
    this.closed = false;
  }

  /**
   * Deliver an AG-UI event to the subscriber.
   *
   * @param {object} event The event payload.
   */
  push(event) {
    if (this.closed) return;
    this.events.push(event);
    for (const listener of this.listeners) listener(event);
  }

  /**
   * The `Response` handed back to the API client.
   *
   * @param {AbortSignal} [signal] The abort signal of the originating fetch.
   * @returns {Response} The streaming response.
   */
  response(signal) {
    const encoder = new TextEncoder();
    const body = new ReadableStream({
      start: (controller) => {
        this.listeners.push((event) => {
          if (this.closed) return;
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
        });
        // The API client aborts the request when the subscriber unsubscribes.
        // Honouring the signal lets the reader loop terminate, so the test
        // process is not kept alive by a dangling stream.
        signal?.addEventListener("abort", () => {
          this.closed = true;
          try {
            controller.close();
          } catch {
            // The stream may already be closed.
          }
        });
      },
      cancel: () => {
        this.closed = true;
      },
    });
    return new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });
  }
}


/**
 * Install a `fetch` stub that serves the endpoints `useThreadStream` uses.
 *
 * @param {object} options Stub options.
 * @returns {{stream: ScriptedStream, calls: Array<object>}} The stub handles.
 */
function installFetchStub(options = {}) {
  const stream = new ScriptedStream();
  const calls = [];

  globalThis.fetch = async (url, init) => {
    const href = String(url);
    calls.push({ url: href, init });

    if (href.includes("/messages") && options.onMessages) {
      return options.onMessages(href, init);
    }
    if (href.includes("/artifact")) {
      return new Response(JSON.stringify(options.artifacts ?? []), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href.includes("/status")) {
      return new Response(
        JSON.stringify({ status: options.status ?? "AWAITING_USER" }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (href.includes("/input")) {
      return new Response(
        JSON.stringify({ status: "AWAITING_LLM", thread_id: THREAD_ID }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    // The thread stream is `.../thread/{id}`; the session stream is
    // `.../session/{id}/stream`. Both are SSE endpoints.
    if (href.includes("/thread/") || href.includes("/stream")) {
      return stream.response(init?.signal);
    }

    return new Response("{}", {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });

  };

  return { stream, calls };
}

/**
 * Render the chat area with the given thread state.
 *
 * @param {object} options Render options.
 * @returns {Promise<object>} The render handle plus the stub handles.
 */
async function renderChatArea(options = {}) {
  const stub = installFetchStub(options);

  const handle = await renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      imageCapability: options.imageCapability ?? false,
      sessionConfig: options.sessionConfig ?? null,
      focusMode: options.focusMode ?? false,
      sessionStatus: options.sessionStatus ?? "ACTIVE",
      sessionPaused: options.sessionPaused ?? false,
      onKillSession: options.onKillSession,
      onTogglePauseSession: options.onTogglePauseSession,
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-01-01T00:00:00Z",
        last_touched_at: "2026-01-01T00:00:00Z",
        is_open: options.isOpen ?? true,
        status: options.status ?? "AWAITING_USER",
        mode: "chat",
        phase: null,
      },
      isSessionView: options.isSessionView ?? false,
      archived: options.archived ?? false,
      showReasoning: options.showReasoning ?? true,
      showToolCalls: options.showToolCalls ?? true,
      compactMode: options.compactMode ?? false,
    })
  );

  return { ...handle, ...stub };
}

/** The composer textarea. */
function composer(container) {
  return container.querySelector(".composer-textarea");
}

/** The send button. */
function sendButton(container) {
  return container.querySelector(".composer-send-btn");
}

function attachButton(container) {
  return container.querySelector("[aria-label='Attach images']");
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
  ({ supportsImageInput } = await loadModule("utils/modelCapabilities.ts"));
  booleanStorage = await loadModule("utils/booleanStorage.ts");
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  // jsdom storage is shared across tests in this file; composer drafts are
  // persisted in localStorage, so state would otherwise leak between cases.
  localStorage.clear();
  globalThis.alert = () => {};
});

test("tree model metadata resolves advertised capability and renders the image picker", async () => {
  const treeSession = {
    model_name: "gpt-6-luna",
    inference_provider: "openrouter",
    config: null,
  };
  const models = [
    { name: "openai/gpt-6-luna", modalities: { input: ["text", "image"] } },
  ];
  const capability = supportsImageInput(
    treeSession.inference_provider,
    treeSession.model_name,
    models
  );
  const handle = await renderChatArea({ imageCapability: capability });

  assert.ok(attachButton(handle.container));
  await handle.unmount();
});

test("image picker is capability-gated and staged files can be removed", async () => {
  const hidden = await renderChatArea();
  assert.equal(attachButton(hidden.container), null);
  await hidden.unmount();

  const shown = await renderChatArea({ imageCapability: true });
  assert.ok(attachButton(shown.container));
  const fileInput = shown.container.querySelector("input[type='file'][accept='image/*']");
  assert.ok(fileInput);
  const image = new File([new Uint8Array([1, 2, 3])], "photo.png", { type: "image/png" });
  Object.defineProperty(fileInput, "files", { configurable: true, value: [image] });
  const { act } = await import("react");
  await act(() => fileInput.dispatchEvent(new Event("change", { bubbles: true })));
  const stagedPreview = shown.container.querySelector("[aria-label='Staged images'] img");
  assert.ok(stagedPreview);
  assert.equal(stagedPreview.parentElement.className, "composer-staged-image");
  assert.equal(
    shown.container.querySelector("[aria-label='Staged images']").className,
    "composer-staged-images"
  );
  const remove = shown.container.querySelector("button[aria-label='Remove photo.png']");
  assert.ok(remove);
  await act(() => remove.click());
  assert.equal(shown.container.querySelectorAll("[aria-label='Staged images'] img").length, 0);
  await shown.unmount();
});

test("image picker enforces the configured image count and aggregate byte limit", async () => {
  const handle = await renderChatArea({
    imageCapability: true,
    sessionConfig: { max_image_attachments: 1, max_image_attachment_bytes: 2 },
  });
  const fileInput = handle.container.querySelector("input[type='file'][accept='image/*']");
  const { act } = await import("react");
  const first = new File([new Uint8Array([1, 2])], "first.png", { type: "image/png" });
  const extra = new File([new Uint8Array([3])], "extra.png", { type: "image/png" });
  Object.defineProperty(fileInput, "files", { configurable: true, value: [first] });
  await act(() => fileInput.dispatchEvent(new Event("change", { bubbles: true })));
  Object.defineProperty(fileInput, "files", { configurable: true, value: [extra] });
  await act(() => fileInput.dispatchEvent(new Event("change", { bubbles: true })));
  assert.equal(handle.container.querySelectorAll("[aria-label='Staged images'] img").length, 1);
  assert.equal(sendButton(handle.container).disabled, false);
  await act(() => handle.container.querySelector("button[aria-label='Remove first.png']").click());
  const oversized = new File([new Uint8Array([1, 2, 3])], "large.png", { type: "image/png" });
  Object.defineProperty(fileInput, "files", { configurable: true, value: [oversized] });
  await act(() => fileInput.dispatchEvent(new Event("change", { bubbles: true })));
  assert.equal(handle.container.querySelectorAll("[aria-label='Staged images'] img").length, 0);
  await handle.unmount();
});

test("compact stream shows a fetched trailing summary immediately", async () => {
  const fetchedSummary = {
    reasoningCount: 2,
    toolCallCount: 1,
    pixelKinds: ["reasoning", "tool", "reasoning"],
  };
  const stub = installFetchStub({
    onMessages: () => new Response(JSON.stringify({
      messages: [{
        id: "fetched",
        role: "assistant",
        text: "Fetched text",
        parts: [{ type: "text", id: "fetched-text", content: "Fetched text" }],
        hiddenBefore: { "fetched-text": { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] } },
        timestamp: "2026-01-01T00:00:00Z",
      }],
      total_bubbles: 1,
      has_more_before: false,
      has_more_after: false,
      oldest_bubble_id: "fetched-text",
      newest_bubble_id: "fetched-text",
      trailingHidden: fetchedSummary,
    }), { status: 200, headers: { "Content-Type": "application/json" } }),
  });
  const handle = await renderComponent(React.createElement(ChatArea, {
    agentId: AGENT_ID,
    agentName: "agent",
    sessionId: SESSION_ID,
    sessionName: "session",
    sessionStatus: "ACTIVE",
    compactMode: true,
    showReasoning: false,
    showToolCalls: false,
    thread: {
      id: THREAD_ID,
      name: "thread",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      is_open: true,
      status: "AWAITING_USER",
    },
  }));

  await settleInAct(50);
  for (let attempt = 0; attempt < 20 && stub.stream.listeners.length === 0; attempt += 1) {
    await settleInAct(25);
  }
  assert.equal(handle.container.querySelectorAll(".compact-stream-separator").length, 1);
  assert.match(handle.container.textContent, /2 reasoning sections, 1 tool call/);

  await handle.unmount();
});

test("focus mode presents a minimal header and distinguishes ready, working, and error states", async () => {
  let pauseCount = 0;
  const ready = await renderChatArea({ focusMode: true, onTogglePauseSession: () => { pauseCount += 1; } });
  assert.equal(ready.container.querySelector(".thread-mode-badge"), null);
  assert.equal(ready.container.querySelector(".thread-state-badge"), null);
  assert.equal(ready.container.querySelector(".status-pill"), null);
  const readyButton = ready.container.querySelector(".focus-activity-ready");
  assert.ok(readyButton?.disabled);
  assert.equal(ready.container.querySelector("[data-testid='focus-wip-indicator']"), null);
  await click(readyButton);
  assert.equal(pauseCount, 0);
  await ready.unmount();

  const working = await renderChatArea({
    focusMode: true,
    status: "EXECUTING_TOOL",
    onTogglePauseSession: () => { pauseCount += 1; },
  });
  const workingButton = working.container.querySelector(".focus-activity-working");
  assert.ok(workingButton);
  const workingIndicator = working.container.querySelector("[data-testid='focus-wip-indicator']");
  assert.equal(workingIndicator?.textContent.trim(), "Session working");
  assert.equal(workingIndicator?.querySelectorAll(".focus-wip-dots span").length, 3);
  assert.equal(workingIndicator?.querySelector(".focus-wip-arrow"), null);
  assert.equal(workingIndicator?.querySelector(".focus-wip-pause"), null);
  await click(workingButton);
  assert.equal(pauseCount, 1);
  await working.unmount();

  const paused = await renderChatArea({
    focusMode: true,
    sessionPaused: true,
    onTogglePauseSession: () => { pauseCount += 1; },
  });
  const resumeButton = paused.container.querySelector('[aria-label="Resume session"]');
  assert.ok(resumeButton);
  assert.equal(resumeButton.tagName, "BUTTON");
  await click(resumeButton);
  assert.equal(pauseCount, 2);
  await paused.unmount();

  const pausingWhileBusy = await renderChatArea({
    focusMode: true,
    status: "EXECUTING_TOOL",
    sessionPaused: true,
    onTogglePauseSession: () => { pauseCount += 1; },
  });
  const drainingIndicator = pausingWhileBusy.container.querySelector("[data-testid='focus-wip-indicator']");
  assert.equal(drainingIndicator?.textContent.trim(), "Pausing session");
  assert.equal(drainingIndicator?.querySelectorAll(".focus-wip-dots span").length, 3);
  assert.ok(drainingIndicator?.querySelector(".focus-wip-arrow"));
  assert.ok(drainingIndicator?.querySelector(".focus-wip-pause"));
  const drainingResumeButton = pausingWhileBusy.container.querySelector('[aria-label="Resume session"]');
  assert.ok(drainingResumeButton);
  assert.equal(drainingResumeButton.tagName, "BUTTON");
  assert.ok(drainingResumeButton.classList.contains("focus-activity-resume"));
  await click(drainingResumeButton);
  assert.equal(pauseCount, 3);
  await pausingWhileBusy.unmount();

  const pausedWithoutCallback = await renderChatArea({ focusMode: true, sessionPaused: true, isOpen: false });
  const pausedIndicator = pausedWithoutCallback.container.querySelector("[data-testid='focus-wip-indicator']");
  assert.equal(pausedIndicator?.textContent.trim(), "Session paused");
  assert.equal(pausedIndicator?.querySelector(".focus-wip-dots"), null);
  assert.equal(pausedIndicator?.querySelector(".focus-wip-arrow"), null);
  assert.ok(pausedIndicator?.querySelector(".focus-wip-pause"));
  assert.equal(pausedWithoutCallback.container.querySelector('[aria-label="Resume session"]'), null);
  assert.ok(pausedWithoutCallback.container.querySelector('[aria-label="Session paused"]'));
  await pausedWithoutCallback.unmount();

  const awaitingInputPaused = await renderChatArea({
    focusMode: true,
    status: "AWAITING_USER",
    sessionPaused: true,
    onTogglePauseSession: () => {},
  });
  const awaitingPausedIndicator = awaitingInputPaused.container.querySelector("[data-testid='focus-wip-indicator']");
  assert.equal(awaitingPausedIndicator?.textContent.trim(), "Session paused");
  assert.equal(awaitingPausedIndicator?.querySelector(".focus-wip-dots"), null);
  assert.ok(awaitingPausedIndicator?.querySelector(".focus-wip-pause"));
  assert.equal(awaitingInputPaused.container.querySelector(".focus-activity-ready"), null);
  assert.ok(awaitingInputPaused.container.querySelector('[aria-label="Resume session"]'));
  await awaitingInputPaused.unmount();

  const ended = await renderChatArea({
    focusMode: true,
    sessionStatus: "KILLED",
    sessionPaused: true,
    onTogglePauseSession: () => { pauseCount += 1; },
  });
  assert.equal(ended.container.querySelector('[aria-label="Resume session"]'), null);
  assert.equal(ended.container.querySelector("[data-testid='focus-wip-indicator']"), null);
  assert.ok(ended.container.querySelector('[aria-label="Session ended"]'));
  await ended.unmount();

  const failed = await renderChatArea({
    focusMode: true,
    sessionStatus: "FAILED",
    sessionPaused: true,
    onTogglePauseSession: () => { pauseCount += 1; },
  });
  assert.equal(failed.container.querySelector('[aria-label="Resume session"]'), null);
  assert.equal(failed.container.querySelector("[data-testid='focus-wip-indicator']"), null);
  assert.ok(failed.container.querySelector('[aria-label="Session ended"]'));
  await failed.unmount();

  const error = await renderChatArea({ focusMode: true, status: "ERROR", sessionPaused: true, onTogglePauseSession: () => { pauseCount += 1; } });
  assert.equal(error.container.querySelector(".focus-activity-working"), null);
  assert.equal(error.container.querySelector(".focus-activity-ready"), null);
  assert.equal(error.container.querySelector("[data-testid='focus-wip-indicator']"), null);
  assert.equal(error.container.querySelector('[aria-label="Resume session"]'), null);
  assert.ok(error.container.querySelector('[aria-label="Execution error"]'));
  assert.equal(pauseCount, 3);
  await error.unmount();
});

test("focus toggles reload history without reconnecting the shared SSE stream", async () => {
  const handle = await renderChatArea({ focusMode: false, onMessages: async () => new Response(JSON.stringify({
    messages: [],
    total_bubbles: 0,
    has_more_before: false,
    has_more_after: false,
  }), { status: 200, headers: { "Content-Type": "application/json" } }) });
  await settleInAct(50);

  const initialMessageCalls = handle.calls.filter((call) => call.url.includes("/messages"));
  const isThreadStream = (call) => new RegExp(`/thread/${THREAD_ID}(?:\\?|$)`).test(call.url);
  const initialStreamCalls = handle.calls.filter((call) => call.url.includes("/stream") || isThreadStream(call));
  assert.equal(initialMessageCalls.length, 1);
  assert.equal(initialStreamCalls.length, 1);
  assert.doesNotMatch(initialMessageCalls[0].url, /focus_only=true/);

  await handle.rerender(React.createElement(ChatArea, {
    agentId: AGENT_ID,
    agentName: "agent",
    sessionId: SESSION_ID,
    sessionName: "session",
    focusMode: true,
    thread: {
      id: THREAD_ID,
      name: "thread",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      is_open: true,
      status: "AWAITING_USER",
      mode: "chat",
      phase: null,
    },
  }));
  await settleInAct(50);

  const focusedMessageCalls = handle.calls.filter((call) => call.url.includes("/messages"));
  const streamCalls = handle.calls.filter((call) => call.url.includes("/stream") || isThreadStream(call));
  assert.equal(focusedMessageCalls.length, 2);
  assert.match(focusedMessageCalls[1].url, /focus_only=true/);
  assert.equal(streamCalls.length, 1, "focus toggle preserves the active SSE connection");

  await handle.rerender(React.createElement(ChatArea, {
    agentId: AGENT_ID,
    agentName: "agent",
    sessionId: SESSION_ID,
    sessionName: "session",
    focusMode: false,
    thread: {
      id: THREAD_ID,
      name: "thread",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      is_open: true,
      status: "AWAITING_USER",
      mode: "chat",
      phase: null,
    },
  }));
  await settleInAct(50);
  const allMessageCalls = handle.calls.filter((call) => call.url.includes("/messages"));
  assert.equal(allMessageCalls.length, 3);
  assert.doesNotMatch(allMessageCalls[2].url, /focus_only=true/);
  assert.equal(handle.calls.filter((call) => call.url.includes("/stream") || isThreadStream(call)).length, 1);
  await handle.unmount();
});

test("focus transcript includes user and assistant response text but excludes diagnostics", async () => {
  const handle = await renderChatArea({
    focusMode: true,
    onMessages: async () => new Response(JSON.stringify({
      messages: [
        { id: "user-ordinary", role: "user", text: "User prompt", timestamp: "2026-01-01T00:00:00Z" },
        { id: "assistant-ordinary", role: "assistant", text: "Assistant answer", timestamp: "2026-01-01T00:00:01Z" },
        { id: "assistant-parts", role: "assistant", text: "", parts: [{ id: "p-text", type: "text", content: "Parts answer" }, { id: "p-reasoning", type: "reasoning", content: "Private reasoning" }, { id: "p-tool", type: "tool_call", toolCall: { id: "tc", name: "private tool", args: {}, status: "done" } }], timestamp: "2026-01-01T00:00:02Z" },
        { id: "supervisor", role: "assistant", text: "<SUPERVISORY MESSAGE INDICATOR>Directive only", timestamp: "2026-01-01T00:00:03Z" },
        { id: "synthetic", role: "assistant", text: "<SYNTHETIC MESSAGE INDICATOR>Platform note", timestamp: "2026-01-01T00:00:04Z" },
        { id: "daemon", role: "assistant", text: "Daemon answer", daemon: { kind: "naming" }, timestamp: "2026-01-01T00:00:05Z" },
        { id: "system", role: "system", text: "System diagnostic", timestamp: "2026-01-01T00:00:06Z" },
      ],
      total_bubbles: 7,
      has_more_before: false,
      has_more_after: false,
    }), { status: 200, headers: { "Content-Type": "application/json" } }),
  });
  await settleInAct(60);
  const text = handle.container.querySelector(".chat-viewport").textContent;
  assert.match(text, /User prompt/);
  assert.match(text, /Assistant answer/);
  assert.match(text, /Parts answer/);
  assert.doesNotMatch(text, /Private reasoning|private tool|Directive only|Platform note|Daemon answer|System diagnostic/);
  await handle.unmount();
});

test("INV-008: the composer is enabled for an open, idle thread", async () => {
  const { container, unmount } = await renderChatArea({ status: "AWAITING_USER" });

  assert.equal(composer(container).disabled, false);
  assert.equal(sendButton(container).disabled, true, "an empty composer cannot send");

  await unmount();
});

test("INV-008: the send button is disabled while the thread is busy", async () => {
  const { container, unmount } = await renderChatArea({ status: "AWAITING_LLM" });

  await type(composer(container), "hello");
  assert.equal(sendButton(container).disabled, true);
  assert.equal(sendButton(container).getAttribute("title"), "Agent is busy");

  await unmount();
});

test("INV-008: the composer is disabled for a closed thread", async () => {
  const { container, unmount } = await renderChatArea({ isOpen: false });

  assert.equal(composer(container).disabled, true);
  assert.match(container.textContent, /This thread is closed/);

  await unmount();
});

test("INV-008: a busy thread never posts the user input", async () => {
  const { container, unmount, calls } = await renderChatArea({ status: "AWAITING_LLM" });

  await type(composer(container), "hello");
  await click(sendButton(container));

  assert.equal(
    calls.filter((call) => call.url.includes("/input")).length,
    0,
    "a busy thread must not issue a POST /input"
  );

  await unmount();
});

test("INV-008: an ERROR status is not treated as busy", async () => {
  const { container, unmount } = await renderChatArea({ status: "ERROR" });

  await type(composer(container), "retry please");
  assert.equal(sendButton(container).disabled, false);

  await unmount();
});

test("INV-011: the composer is focused automatically when the thread opens", async () => {
  const { container, unmount } = await renderChatArea({ status: "AWAITING_USER" });

  // The component focuses the composer on a 50ms timer.
  await settleInAct(120);

  assert.equal(document.activeElement, composer(container));

  await unmount();
});

test("INV-011: the composer is focused again after the thread becomes idle", async () => {
  const { container, unmount, stream } = await renderChatArea({ status: "AWAITING_LLM" });

  // The thread is busy, so the auto-focus effect does not run. Drop focus
  // explicitly so the assertion observes the effect, not the `autoFocus`
  // attribute that React applies on mount.
  await settleInAct(120);
  composer(container).blur();
  assert.notEqual(document.activeElement, composer(container));

  // Once the run finishes, the composer is focused again.
  await pushEvent(stream, { type: "RUN_FINISHED" });
  await settleInAct(120);

  assert.equal(document.activeElement, composer(container));

  await unmount();
});



test("REQ-032: the error panel is hidden while the stream is healthy", async () => {
  const { container, unmount } = await renderChatArea();

  assert.equal(container.querySelector(".chat-error-panel"), null);

  await unmount();
});

test("REQ-032: a RUN_ERROR event surfaces the message and the error type", async () => {
  const { container, unmount, stream } = await renderChatArea();

  await pushEvent(stream, {
    type: "RUN_ERROR",
    message: "Simulated upstream provider failure (402 Payment Required)",
    error_type: "RuntimeError",
    traceback: "RuntimeError: Simulated upstream provider failure",
  });

  const panel = container.querySelector(".chat-error-panel");
  assert.ok(panel, "expected the error panel");
  assert.match(panel.textContent, /Simulated upstream provider failure/);
  assert.equal(
    container.querySelector(".chat-error-type-badge").textContent,
    "RuntimeError"
  );

  await unmount();
});

test("REQ-032: the traceback is hidden until it is explicitly expanded", async () => {
  const { container, unmount, stream } = await renderChatArea();

  await pushEvent(stream, {
    type: "RUN_ERROR",
    message: "boom",
    error_type: "RuntimeError",
    traceback: "RuntimeError: boom\n  at <module>",
  });

  assert.equal(container.querySelector(".chat-error-traceback"), null);

  const toggle = container.querySelector('button[title="Show full stack trace"]');
  assert.ok(toggle, "expected a traceback toggle");
  await click(toggle);

  const traceback = container.querySelector(".chat-error-traceback");
  assert.ok(traceback);
  assert.match(traceback.textContent, /RuntimeError: boom/);

  await unmount();
});

test("REQ-032: the error panel offers to copy the full diagnostics", async () => {
  const written = [];
  globalThis.navigator.clipboard = {
    writeText: async (value) => {
      written.push(value);
    },
  };

  const { container, unmount, stream } = await renderChatArea();

  await pushEvent(stream, {
    type: "RUN_ERROR",
    message: "boom",
    error_type: "RuntimeError",
    traceback: "RuntimeError: boom",
  });

  await click(container.querySelector('button[title="Copy full error diagnostics"]'));
  // The button resets its "Copied" label on a 1.8s timer; wait for it so the
  // state update does not land after the test has torn down the DOM.
  await settleInAct(1900);

  assert.equal(written.length, 1);
  assert.match(written[0], /\[RuntimeError\] boom/);
  assert.match(written[0], /RuntimeError: boom/);

  await unmount();
});

test("REQ-032: a RUN_ERROR event moves the thread into the ERROR status", async () => {
  const { container, unmount, stream } = await renderChatArea();

  await pushEvent(stream, {
    type: "RUN_ERROR",
    message: "boom",
    error_type: "RuntimeError",
  });

  // The composer becomes usable again once the thread is in ERROR.
  await type(composer(container), "retry");
  assert.equal(sendButton(container).disabled, false);

  await unmount();
});

test("visibility toggles keep hidden bubbles in memory (zero refetch) and upfetch only when omitted", async () => {
  const makeStub = () =>
    installFetchStub({
      onMessages: (href) => {
        const url = new URL(href, "http://localhost");
        const incReasoning = url.searchParams.get("include_reasoning") !== "false";
        const incTools = url.searchParams.get("include_tool_calls") !== "false";
        const parts = [];
        if (incReasoning) parts.push({ type: "reasoning", id: "r-1", content: "Thought" });
        if (incTools) {
          parts.push({
            type: "tool_call",
            id: "c-1",
            toolCall: { id: "c-1", name: "execute", args: {}, status: "done" },
          });
        }
        parts.push({ type: "text", id: "t-1", content: "Final reply" });
        return new Response(
          JSON.stringify({
            messages: [
              {
                id: "asst-1",
                role: "assistant",
                text: "Final reply",
                parts,
                timestamp: "2026-01-01T00:00:00Z",
              },
            ],
            total_bubbles: parts.length,
            has_more_before: false,
            has_more_after: false,
            oldest_bubble_id: parts[0].id,
            newest_bubble_id: parts[parts.length - 1].id,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      },
    });

  const makeEl = (showReasoning, showToolCalls) =>
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "ACTIVE",
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-01-01T00:00:00Z",
        last_touched_at: "2026-01-01T00:00:00Z",
        is_open: true,
        status: "AWAITING_USER",
      },
      showReasoning,
      showToolCalls,
    });

  // 1. Start visible -> hide -> re-enable: zero extra /messages fetches, rendered from memory
  const stub1 = makeStub();
  const handle1 = await renderComponent(makeEl(true, true));
  await settleInAct(40);
  assert.match(handle1.container.textContent, /Thought process/);
  assert.match(handle1.container.textContent, /execute/);
  const initialMsgCount = stub1.calls.filter((c) => c.url.includes("/messages")).length;

  await handle1.rerender(makeEl(false, false));
  await settleInAct(40);
  assert.doesNotMatch(handle1.container.textContent, /Thought process/);
  assert.doesNotMatch(handle1.container.textContent, /execute/);
  assert.equal(
    stub1.calls.filter((c) => c.url.includes("/messages")).length,
    initialMsgCount,
    "hiding visible bubbles must not refetch"
  );

  await handle1.rerender(makeEl(true, true));
  await settleInAct(40);
  assert.match(handle1.container.textContent, /Thought process/);
  assert.match(handle1.container.textContent, /execute/);
  assert.equal(
    stub1.calls.filter((c) => c.url.includes("/messages")).length,
    initialMsgCount,
    "re-enabling already-buffered bubbles must render from memory without refetching"
  );
  assert.equal(stub1.stream.closed, false);
  await handle1.unmount();

  // 2. Start with toggles OFF -> initial fetch omits them -> re-enable triggers upfetch
  const stub2 = makeStub();
  const handle2 = await renderComponent(makeEl(false, false));
  await settleInAct(40);
  const callsOff = stub2.calls.filter((c) => c.url.includes("/messages"));
  assert.ok(
    callsOff.some(
      (c) =>
        c.url.includes("include_reasoning=false") &&
        c.url.includes("include_tool_calls=false")
    ),
    "initial filtered fetch should pass include_reasoning=false and include_tool_calls=false"
  );
  assert.doesNotMatch(handle2.container.textContent, /Thought process/);
  assert.doesNotMatch(handle2.container.textContent, /execute/);

  await handle2.rerender(makeEl(true, true));
  await settleInAct(40);
  const callsOn = stub2.calls.filter((c) => c.url.includes("/messages"));
  assert.ok(callsOn.length > callsOff.length, "expected upfetch when omitted bubbles are re-enabled");
  assert.match(handle2.container.textContent, /Thought process/);
  assert.match(handle2.container.textContent, /execute/);
  assert.equal(stub2.stream.closed, false);
  await handle2.unmount();
});

test("REQ-008: focus preference persists locally and focused header keeps toggle before coordinates", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const appSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/App.tsx"),
    "utf8"
  );
  const storageSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/utils/booleanStorage.ts"),
    "utf8"
  );
  const chatAreaSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/components/ChatArea.tsx"),
    "utf8"
  );
  const appCss = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/App.css"),
    "utf8"
  );

  assert.ok(appSource.includes('const FOCUS_MODE_STORAGE_KEY = "seamus.chat.focusMode";'));
  assert.ok(appSource.includes("readBooleanStorage(FOCUS_MODE_STORAGE_KEY, false)"));
  assert.ok(appSource.includes("writeBooleanStorage(FOCUS_MODE_STORAGE_KEY, next)"));
  assert.ok(appSource.includes('const FOCUS_PANEL_OPEN_STORAGE_KEY = "seamus.chat.focusPanelOpen";'));
  assert.ok(appSource.includes("readBooleanStorage(FOCUS_PANEL_OPEN_STORAGE_KEY, true)"));
  assert.ok(appSource.includes("writeBooleanStorage(FOCUS_PANEL_OPEN_STORAGE_KEY, next)"));
  assert.match(appSource, /\{focusMode && \([\s\S]*?className=\{`focus-side-panel/);
  assert.doesNotMatch(appSource, /\{!focusMode && \([\s\S]*?focus-side-panel/);
  assert.match(appSource, /readBooleanStorage\(FOCUS_PANEL_OPEN_STORAGE_KEY, true\)/);
  assert.match(appSource, /aria-expanded=\{focusPanelOpen\}[\s\S]*?onClick=\{toggleFocusPanel\}/);
  assert.match(appSource, /focusPanelOpen && \([\s\S]*?Under construction/);
  assert.ok(appSource.includes('className={focusMode ? "focused-chat-layout" : "chat-main-content"}'));
  assert.ok(appCss.includes(".focus-side-panel {\n  display: none;"));
  assert.ok(appCss.includes(".focus-mode .focus-side-panel {\n  display: flex;\n  flex: 0 0 300px;"));
  assert.ok(appCss.includes(".focus-mode .focus-side-panel.is-closed {\n  flex: 0 0 auto;\n  width: fit-content;"));
  assert.ok(appCss.includes(".conversation-map.is-closed {\n  flex: 0 0 auto;\n  width: fit-content;"));
  assert.ok(appCss.includes(".focus-mode .focus-side-panel.is-open .focus-side-panel-toggle {\n  width: 100%;"));
  assert.ok(appCss.includes(".conversation-map.is-open .conversation-map-toggle {\n  width: 100%;"));
  assert.ok(appSource.includes("useResizablePanel"));
  assert.ok(appSource.includes('aria-label="Resize side panel"'));
  assert.ok(appSource.includes("DETAILS_LABEL_MIN_WIDTH_PX"));
  assert.ok(appSource.includes('>DETAILS<'));
  assert.ok(storageSource.includes("return fallback;"));
  assert.ok(storageSource.includes("catch {\n    // Ignore storage errors in restricted environments"));
  assert.equal(booleanStorage.readBooleanStorage("seamus.chat.focusMode", false), false);
  assert.equal(booleanStorage.readBooleanStorage("seamus.chat.focusPanelOpen", true), true);
  localStorage.setItem("seamus.chat.focusMode", "true");
  assert.equal(booleanStorage.readBooleanStorage("seamus.chat.focusMode", false), true);
  booleanStorage.writeBooleanStorage("seamus.chat.focusMode", false);
  assert.equal(localStorage.getItem("seamus.chat.focusMode"), "false");
  booleanStorage.writeBooleanStorage("seamus.chat.focusPanelOpen", false);
  assert.equal(booleanStorage.readBooleanStorage("seamus.chat.focusPanelOpen", true), false);
  booleanStorage.writeBooleanStorage("seamus.chat.focusPanelOpen", true);
  assert.equal(localStorage.getItem("seamus.chat.focusPanelOpen"), "true");

  const storageDescriptor = Object.getOwnPropertyDescriptor(window, "localStorage");
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    get() {
      throw new Error("storage unavailable");
    },
  });
  try {
    assert.equal(booleanStorage.readBooleanStorage("seamus.chat.focusMode", false), false);
    assert.doesNotThrow(() => booleanStorage.writeBooleanStorage("seamus.chat.focusMode", true));
  } finally {
    Object.defineProperty(window, "localStorage", storageDescriptor);
  }

  const breadcrumbsIndex = chatAreaSource.indexOf('className="chat-breadcrumbs"');
  const actionsIndex = chatAreaSource.indexOf('className="chat-top-actions"');
  assert.ok(breadcrumbsIndex >= 0 && actionsIndex > breadcrumbsIndex);
  assert.ok(appCss.includes(".chat-focus-mode .chat-breadcrumbs {\n  flex: 1 1 0%;\n  min-width: 0;\n  flex-wrap: nowrap;\n  overflow-x: auto;\n  white-space: nowrap;"));
  assert.ok(appCss.includes(".chat-focus-mode .chat-top-bar {\n  align-items: center;\n  flex-wrap: nowrap;"));
  assert.ok(appCss.includes("  overflow-x: auto;\n  flex-wrap: nowrap;"));
  assert.ok(appCss.includes(".focus-mode .main-panel-tabs {\n  display: none;"));
  assert.match(appSource, /<Header[\s\S]*?focusMode=\{focusMode\}[\s\S]*?onToggleFocusMode=\{toggleFocusMode\}/);
  assert.ok(!chatAreaSource.includes("onToggleFocusMode"));

  const focused = await renderChatArea({ focusMode: true });
  assert.equal(focused.container.querySelector(".chat-breadcrumbs .focus-mode-toggle"), null);
  await focused.unmount();

  const standard = await renderChatArea({ focusMode: false });
  assert.equal(standard.container.querySelector(".focus-mode-toggle"), null);
  await standard.unmount();
});

test("ChatArea hides Session View breadcrumb in focus mode while keeping it in developer view and keeping thread details", async () => {
  const focusedSession = await renderChatArea({ focusMode: true, isSessionView: true });
  const focusedCrumbs = focusedSession.container.querySelector(".chat-breadcrumbs");
  assert.ok(focusedCrumbs);
  assert.equal(focusedCrumbs.querySelector(".crumb-item-session-view"), null);
  assert.equal(focusedCrumbs.querySelectorAll(".crumb-sep").length, 1);
  assert.ok(!focusedCrumbs.textContent.includes("Session View"));
  await focusedSession.unmount();

  const developerSession = await renderChatArea({ focusMode: false, isSessionView: true });
  const developerCrumbs = developerSession.container.querySelector(".chat-breadcrumbs");
  assert.ok(developerCrumbs);
  assert.ok(developerCrumbs.querySelector(".crumb-item-session-view"));
  assert.equal(developerCrumbs.querySelectorAll(".crumb-sep").length, 2);
  assert.ok(developerCrumbs.textContent.includes("Session View"));
  await developerSession.unmount();

  const focusedThread = await renderChatArea({ focusMode: true, isSessionView: false });
  const threadCrumbs = focusedThread.container.querySelector(".chat-breadcrumbs");
  assert.ok(threadCrumbs);
  assert.equal(threadCrumbs.querySelectorAll(".crumb-sep").length, 2);
  assert.equal(threadCrumbs.querySelector(".crumb-thread")?.textContent, "thread");
  await focusedThread.unmount();
});

test("ChatArea renders initial THREAD_TRANSITION (is_first: true) from SSE stream in both focus and developer modes", async () => {
  for (const focusMode of [true, false]) {
    const handle = await renderChatArea({ focusMode, isSessionView: true });
    await pushEvent(handle.stream, {
      type: "THREAD_TRANSITION",
      thread_id: THREAD_ID,
      thread_name: "Initial Thread",
      mode: "plan",
      phase: "discuss",
      mode_label: "plan/discuss",
      is_first: true,
      timestamp: "2026-01-01T00:00:00Z",
    });

    const sep = handle.container.querySelector(
      `[data-bubble-id="transition-${THREAD_ID}"].thread-transition-separator`
    );
    assert.ok(sep, `Expected initial thread transition separator for focusMode=${focusMode}`);
    assert.ok(sep.textContent.includes("plan/discuss"));
    await handle.unmount();
  }
});

test("ChatArea suppresses compact stream separators in focus mode even when compactMode is enabled", async () => {
  const messagesPayload = {
    messages: [
      {
        id: "transition-t1",
        role: "system",
        text: "",
        timestamp: "2026-01-01T00:00:00Z",
        threadTransition: {
          threadId: THREAD_ID,
          threadName: "Initial",
          mode: "plan",
          phase: "discuss",
          modeLabel: "plan/discuss",
        },
      },
      {
        id: "u1",
        role: "user",
        text: "Hello",
        timestamp: "2026-01-01T00:00:01Z",
      },
      {
        id: "a1",
        role: "assistant",
        text: "Answer",
        timestamp: "2026-01-01T00:00:02Z",
        hiddenBefore: {
          "a1-text": {
            reasoningCount: 1,
            toolCallCount: 2,
            pixelKinds: ["reasoning", "tool", "tool"],
          },
        },
        parts: [{ id: "a1-text", type: "text", content: "Answer" }],
      },
    ],
    total_bubbles: 3,
    has_more_before: false,
    has_more_after: false,
    trailingHidden: {
      reasoningCount: 1,
      toolCallCount: 1,
      pixelKinds: ["reasoning", "tool"],
    },
  };

  const focused = await renderChatArea({
    focusMode: true,
    isSessionView: true,
    compactMode: true,
    showReasoning: false,
    showToolCalls: false,
    onMessages: async () =>
      new Response(JSON.stringify(messagesPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  });
  assert.equal(focused.container.querySelector(".compact-stream-separator"), null);
  assert.ok(focused.container.querySelector(".thread-transition-separator"));
  await focused.unmount();

  const developer = await renderChatArea({
    focusMode: false,
    isSessionView: true,
    compactMode: true,
    showReasoning: false,
    showToolCalls: false,
    onMessages: async () =>
      new Response(JSON.stringify(messagesPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  });
  assert.ok(developer.container.querySelector(".compact-stream-separator"));
  await developer.unmount();
});

test("App renders reasoning and tool toggles once inside the top main-panel-tabs bar", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const appSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/App.tsx"),
    "utf8"
  );
  const toggleContainers = appSource.match(/className="main-panel-tab-toggles"/g) || [];
  assert.equal(toggleContainers.length, 1);
  const tabsIdx = appSource.indexOf('className="main-panel-tabs"');
  const contentIdx = appSource.indexOf('className="main-panel-content"');
  const toggleIdx = appSource.indexOf('className="main-panel-tab-toggles"');
  assert.ok(tabsIdx >= 0 && contentIdx > tabsIdx);
  assert.ok(toggleIdx > tabsIdx && toggleIdx < contentIdx);
});

test("ChatArea renders attempts strip, switches read-only historical attempt, and handles live ATTEMPT_TRANSITION", async () => {
  const attempts = [
    {
      id: "att-1",
      session_id: SESSION_ID,
      index: 1,
      parent_attempt_id: null,
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:10Z",
      status: "FAILED",
      trigger: "initial",
      failure_reason: "TimeoutError",
      thread_count: 1,
      exchange_count: 1,
    },
    {
      id: "att-2",
      session_id: SESSION_ID,
      index: 2,
      parent_attempt_id: "att-1",
      created_at: "2026-01-01T00:00:11Z",
      last_touched_at: "2026-01-01T00:00:20Z",
      status: "ACTIVE",
      trigger: "recovery",
      thread_count: 1,
      exchange_count: 1,
    },
  ];

  const fetchedUrls = [];
  installFetchStub({
    onMessages: (href) => {
      fetchedUrls.push(href);
      return new Response(
        JSON.stringify({
          messages: [
            {
              id: "attempt-transition-att-2",
              role: "system",
              text: "",
              timestamp: "2026-01-01T00:00:11Z",
              attemptTransition: {
                fromAttemptId: "att-1",
                fromAttemptIndex: 1,
                toAttemptId: "att-2",
                toAttemptIndex: 2,
                trigger: "recovery",
                fromAttemptStatus: "FAILED",
                failureReason: "TimeoutError",
              },
            },
          ],
          total_bubbles: 1,
          has_more_before: false,
          has_more_after: false,
          attempt_id: href.includes("attempt_id=att-1") ? "att-1" : "att-2",
          attempt_index: href.includes("attempt_id=att-1") ? 1 : 2,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    },
  });

  let selectedAttempt = null;
  let transitionedEvents = 0;
  const makeEl = (attId) =>
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "ACTIVE",
      isSessionView: true,
      sessionAttempts: attempts,
      headAttemptId: "att-2",
      selectedAttemptId: attId,
      onSelectAttempt: (id) => {
        selectedAttempt = id;
      },
      onAttemptTransition: () => {
        transitionedEvents += 1;
      },
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-01-01T00:00:11Z",
        last_touched_at: "2026-01-01T00:00:20Z",
        is_open: true,
        status: "AWAITING_USER",
      },
    });

  const handle = await renderComponent(makeEl(null));
  await settleInAct(40);
  const strip = handle.container.querySelector(".attempt-strip");
  assert.ok(strip, "expected compact attempts strip when multiple attempts exist");
  assert.match(handle.container.textContent, /Attempt #1 failed here/);
  assert.equal(composer(handle.container).disabled, false);

  // Clicking View #1 requests historical selection via callback
  const viewBtn = handle.container.querySelector(".attempt-view-btn");
  assert.ok(viewBtn);
  await click(viewBtn);
  assert.equal(selectedAttempt, "att-1");

  // Re-render in read-only historical inspection mode (selectedAttemptId = "att-1")
  await handle.rerender(makeEl("att-1"));
  await settleInAct(40);
  assert.ok(
    fetchedUrls.some((u) => u.includes("attempt_id=att-1")),
    "expected getSessionMessages to query ?attempt_id=att-1"
  );
  assert.ok(handle.container.querySelector(".historical-attempt-notice"));
  assert.match(handle.container.textContent, /Viewing Attempt #1 \(FAILED\) read-only/);
  assert.equal(composer(handle.container).disabled, true);

  await handle.unmount();
});

test("ChatArea renders reloaded inline RUN_ERROR and failed-then-retried story across attempts", async () => {
  const written = [];
  globalThis.navigator.clipboard = {
    writeText: async (value) => {
      written.push(value);
    },
  };

  installFetchStub({
    onMessages: () =>
      new Response(
        JSON.stringify({
          messages: [
            {
              id: "attempt-transition-att-2",
              role: "system",
              text: "",
              timestamp: "2026-12-04T08:14:09Z",
              attemptTransition: {
                fromAttemptId: "att-1",
                fromAttemptIndex: 1,
                toAttemptId: "att-2",
                toAttemptIndex: 2,
                trigger: "retry",
                fromAttemptStatus: "FAILED",
                failureReason: "403 Key limit exceeded",
                failureErrorType: "OpenAIPermissionDeniedError",
              },
            },
            {
              id: "run-error-0",
              role: "system",
              text: "",
              timestamp: "2026-12-04T08:16:13Z",
              runError: {
                message: "403 Key limit exceeded ($20.03/$20.00)",
                errorType: "OpenAIPermissionDeniedError",
                traceback: "Traceback...\nOpenAIPermissionDeniedError: 403",
              },
            },
          ],
          total_bubbles: 2,
          has_more_before: false,
          has_more_after: false,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      ),
  });

  const handle = await renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "FAILED",
      isSessionView: true,
      sessionAttempts: [
        {
          id: "att-1",
          session_id: SESSION_ID,
          index: 1,
          created_at: "2026-12-04T08:00:00Z",
          last_touched_at: "2026-12-04T08:04:11Z",
          status: "FAILED",
          trigger: "initial",
          failure_reason: "403 Key limit exceeded",
          thread_count: 1,
          exchange_count: 1,
        },
        {
          id: "att-2",
          session_id: SESSION_ID,
          index: 2,
          parent_attempt_id: "att-1",
          created_at: "2026-12-04T08:14:09Z",
          last_touched_at: "2026-12-04T08:16:13Z",
          status: "FAILED",
          trigger: "retry",
          failure_reason: "403 Key limit exceeded ($20.03/$20.00)",
          thread_count: 1,
          exchange_count: 1,
        },
      ],
      headAttemptId: "att-2",
      showReasoning: false,
      showToolCalls: false,
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-12-04T08:14:09Z",
        last_touched_at: "2026-12-04T08:16:13Z",
        is_open: true,
        status: "ERROR",
      },
    })
  );
  await settleInAct(40);

  assert.match(handle.container.textContent, /Attempt #1 failed here/);
  assert.match(handle.container.textContent, /Retried as Attempt #2/);
  assert.match(handle.container.textContent, /403 Key limit exceeded \(\$20\.03\/\$20\.00\)/);
  assert.ok(handle.container.querySelector(".inline-run-error-panel"));

  await click(handle.container.querySelector('button[title="Show full stack trace"]'));
  assert.match(
    handle.container.querySelector(".chat-error-traceback").textContent,
    /OpenAIPermissionDeniedError: 403/
  );

  await click(handle.container.querySelector('button[title="Copy full error diagnostics"]'));
  await settleInAct(1900);
  assert.equal(written.length, 1);
  assert.match(written[0], /\[OpenAIPermissionDeniedError\]/);

  await handle.unmount();
});

test("execute output chunks append to separate streams while WIP and final results remain canonical", async () => {
  const { container, unmount, stream } = await renderChatArea();
  await pushEvent(stream, { type: "RUN_STARTED", run_id: "execute-progress" });
  await pushEvent(stream, { type: "TOOL_CALL_START", tool_call_id: "tc-progress", tool_call_name: "execute" });
  await pushEvent(stream, { type: "TOOL_CALL_END", tool_call_id: "tc-progress" });
  await pushEvent(stream, { type: "CUSTOM", name: "SeamusToolOutputChunk", value: { tool_call_id: "tc-progress", stream: "stdout", text: "out " } });
  await pushEvent(stream, { type: "CUSTOM", name: "SeamusToolOutputChunk", value: { tool_call_id: "tc-progress", stream: "stderr", text: "err" } });
  await pushEvent(stream, { type: "CUSTOM", name: "SeamusToolOutputChunk", value: { tool_call_id: "tc-progress", stream: "stdout", text: "done" } });

  const card = container.querySelector(".tool-card");
  assert.match(card.querySelector(".badge-tool-running").textContent, /WIP/);
  assert.match(card.textContent, /Live stdout:/);
  assert.match(card.textContent, /out done/);
  assert.match(card.textContent, /Live stderr:/);
  assert.match(card.textContent, /err/);

  await pushEvent(stream, { type: "TOOL_CALL_RESULT", tool_call_id: "tc-progress", content: "canonical output" });
  await click(card.querySelector(".tool-card-header"));
  assert.match(card.textContent, /canonical output/);
  assert.doesNotMatch(card.textContent, /Live stdout|Live stderr/);
  await unmount();
});

test("early tool result CUSTOM event updates the existing tool card and canonical result converges", async () => {
  const { container, unmount, stream } = await renderChatArea();
  await pushEvent(stream, { type: "RUN_STARTED", run_id: "early-tool-result" });
  await pushEvent(stream, {
    type: "TOOL_CALL_START",
    tool_call_id: "tc-early",
    tool_call_name: "read_file",
  });
  await pushEvent(stream, { type: "TOOL_CALL_END", tool_call_id: "tc-early" });
  await pushEvent(stream, {
    type: "CUSTOM",
    name: "SeamusEarlyToolResult",
    value: { tool_call_id: "tc-early", result: "early output", is_error: false },
  });

  assert.equal(container.querySelectorAll(".tool-card").length, 1);
  await click(container.querySelector(".tool-card-header"));
  assert.match(container.textContent, /early output/);

  await pushEvent(stream, {
    type: "TOOL_CALL_RESULT",
    tool_call_id: "tc-early",
    content: "canonical output",
  });
  assert.match(container.textContent, /canonical output/);
  assert.equal(container.querySelectorAll(".tool-card").length, 1);
  await unmount();
});

test("ChatArea renders InferenceStoppedSeparator on live empty RUN_FINISHED and reloaded messages, not when text is emitted", async () => {
  // 1. Live empty RUN_FINISHED after tool call
  const { container, unmount, stream } = await renderChatArea();
  await pushEvent(stream, { type: "RUN_STARTED", run_id: "live-empty-1" });
  await pushEvent(stream, {
    type: "TOOL_CALL_START",
    tool_call_id: "tc-1",
    tool_call_name: "execute",
  });
  await pushEvent(stream, { type: "TOOL_CALL_END", tool_call_id: "tc-1" });
  await pushEvent(stream, { type: "TOOL_CALL_RESULT", tool_call_id: "tc-1", result: "ok" });
  await pushEvent(stream, { type: "RUN_FINISHED", run_id: "live-empty-1" });

  assert.ok(
    container.querySelector(".inference-stopped-separator"),
    "expected inline InferenceStoppedSeparator after empty RUN_FINISHED"
  );

  // 2. Normal turn with assistant text does NOT emit another separator
  await pushEvent(stream, { type: "RUN_STARTED", run_id: "live-ok-2" });
  await pushEvent(stream, { type: "TEXT_MESSAGE_START", message_id: "m-ok", role: "assistant" });
  await pushEvent(stream, {
    type: "TEXT_MESSAGE_CONTENT",
    message_id: "m-ok",
    delta: "Finished cleanly.",
  });
  await pushEvent(stream, { type: "TEXT_MESSAGE_END", message_id: "m-ok" });
  await pushEvent(stream, { type: "RUN_FINISHED", run_id: "live-ok-2" });

  assert.equal(
    container.querySelectorAll(".inference-stopped-separator").length,
    1,
    "expected no second InferenceStoppedSeparator when assistant text was emitted"
  );
  await unmount();

  // 3. Reloaded inferenceStopped marker from /messages
  installFetchStub({
    onMessages: () =>
      new Response(
        JSON.stringify({
          messages: [
            {
              id: "inference-stopped-run-reloaded",
              role: "system",
              text: "",
              timestamp: "2026-12-04T00:24:04Z",
              inferenceStopped: {
                reason: "empty_response",
                lastPartKind: "tool_call",
                runId: "run-reloaded",
              },
            },
          ],
          total_bubbles: 1,
          has_more_before: false,
          has_more_after: false,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      ),
  });

  const handle = await renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "ACTIVE",
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-12-04T00:00:00Z",
        last_touched_at: "2026-12-04T00:24:04Z",
        is_open: true,
        status: "AWAITING_USER",
      },
    })
  );
  await settleInAct(40);
  assert.ok(handle.container.querySelector(".inference-stopped-separator"));
  assert.match(handle.container.textContent, /Inference stopped here after tool execution/);

  await handle.unmount();
});

test("REQ-061 / INV-075: Pause toggle sits left of Kill Session, renders paused tool calls, and allows steering user input once drained", async () => {
  let pauseToggles = 0;
  const { container, unmount } = await renderChatArea({
    sessionStatus: "ACTIVE",
    sessionPaused: false,
    onTogglePauseSession: () => {
      pauseToggles += 1;
    },
    onKillSession: () => {},
  });

  const actions = container.querySelector(".chat-top-actions");
  assert.ok(actions, "expected .chat-top-actions container");
  const pauseBtn = actions.querySelector(".btn-pause-session");
  const killBtn = actions.querySelector(".btn-kill-session");
  assert.ok(pauseBtn, "expected .btn-pause-session button");
  assert.ok(killBtn, "expected .btn-kill-session button");
  assert.equal(
    pauseBtn.nextElementSibling,
    killBtn,
    "Pause button must sit directly to the left of Kill Session"
  );
  assert.equal(pauseBtn.getAttribute("aria-pressed"), "false");
  assert.match(pauseBtn.textContent, /^Pause$/);
  assert.ok(pauseBtn.querySelector("svg"), "expected Pause icon SVG");

  await click(pauseBtn);
  assert.equal(pauseToggles, 1);
  await unmount();

  // Paused + draining state (while tool is still running): shows WIP badge and disables send
  const draining = await renderChatArea({
    sessionStatus: "ACTIVE",
    sessionPaused: true,
    status: "EXECUTING_TOOL",
    onTogglePauseSession: () => {},
    onKillSession: () => {},
  });
  await pushEvent(draining.stream, { type: "RUN_STARTED", run_id: "pause-drain-live" });
  await pushEvent(draining.stream, {
    type: "TOOL_CALL_START",
    tool_call_id: "tc-draining",
    tool_call_name: "execute",
  });
  await pushEvent(draining.stream, { type: "TOOL_CALL_END", tool_call_id: "tc-draining" });

  const drainingBtn = draining.container.querySelector(".btn-pause-session");
  assert.equal(drainingBtn.getAttribute("aria-pressed"), "true");
  assert.ok(drainingBtn.classList.contains("active"));
  assert.match(drainingBtn.textContent, /Pausing\.\.\./);
  assert.ok(draining.container.querySelector(".status-pill.status-paused"));
  assert.match(draining.container.querySelector(".status-pill.status-paused").textContent, /Pausing\.\.\./);
  assert.ok(draining.container.querySelector(".badge-tool-running"), "active tool still shows WIP while draining");
  assert.equal(draining.container.querySelector(".badge-tool-paused"), null);

  await type(composer(draining.container), "message while draining");
  assert.equal(sendButton(draining.container).disabled, true);
  assert.equal(sendButton(draining.container).getAttribute("title"), "Agent is busy");
  await unmount();

  // Paused + idle state with preloaded snapshot containing unfinished tool calls:
  // renders blue .badge-tool-paused instead of WIP, allows send, and cancels on TOOL_CALL_RESULT
  const pausedHandle = await renderChatArea({
    sessionStatus: "ACTIVE",
    sessionPaused: true,
    status: "AWAITING_USER",
    onTogglePauseSession: () => {},
    onKillSession: () => {},
    onMessages: async () =>
      new Response(
        JSON.stringify({
          messages: [
            {
              id: "asst-queued-1",
              role: "assistant",
              text: "",
              toolCalls: [
                {
                  id: "tc-queued-1",
                  name: "write_file",
                  args: { file_path: "/workspace/a.txt", content: "hi" },
                  status: "wip",
                },
              ],
              parts: [
                {
                  type: "tool_call",
                  id: "tc-queued-1",
                  toolCall: {
                    id: "tc-queued-1",
                    name: "write_file",
                    args: { file_path: "/workspace/a.txt", content: "hi" },
                    status: "wip",
                  },
                },
              ],
              timestamp: "2026-12-04T00:00:01Z",
            },
          ],
          has_more_before: false,
          has_more_after: false,
          total_bubbles: 1,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      ),
  });
  await settleInAct(40);

  const activePauseBtn = pausedHandle.container.querySelector(".btn-pause-session");
  assert.equal(activePauseBtn.getAttribute("aria-pressed"), "true");
  assert.ok(activePauseBtn.classList.contains("active"));
  assert.match(activePauseBtn.textContent, /^Paused$/);
  assert.ok(pausedHandle.container.querySelector(".paused-session-notice"));
  assert.ok(pausedHandle.container.querySelector(".status-pill.status-paused"));

  const pausedToolBadge = pausedHandle.container.querySelector(".badge-tool-paused");
  assert.ok(pausedToolBadge, "expected .badge-tool-paused for queued unfinished tool while paused & idle");
  assert.match(pausedToolBadge.textContent, /Paused/);
  assert.ok(pausedToolBadge.querySelector("svg"), "expected Pause icon SVG on tool badge");
  assert.equal(pausedHandle.container.querySelector(".badge-tool-running"), null);

  // Composer send is enabled while paused & idle and sends POST /input
  await type(composer(pausedHandle.container), "steer instead of running write_file");
  assert.equal(sendButton(pausedHandle.container).disabled, false);
  assert.match(
    sendButton(pausedHandle.container).getAttribute("title") || "",
    /cancels pending tools and resumes/i
  );
  await click(sendButton(pausedHandle.container));
  assert.equal(
    pausedHandle.calls.filter((call) => call.url.includes("/input")).length,
    1,
    "a paused & idle session must issue POST /input when user sends a steering message"
  );

  // Live SSE cancellation transitions paused tool badge to Done with synthetic cancellation text
  await pushEvent(pausedHandle.stream, {
    type: "TOOL_CALL_RESULT",
    tool_call_id: "tc-queued-1",
    content: "<SYNTHETIC MESSAGE INDICATOR> Cancelled due to user interruption",
  });
  await pushEvent(pausedHandle.stream, {
    type: "SESSION_PAUSED",
    paused: false,
    draining: false,
  });
  await settleInAct(20);
  assert.equal(pausedHandle.container.querySelector(".badge-tool-paused"), null);
  assert.ok(pausedHandle.container.querySelector(".badge-tool-complete"));

  // Receiving SESSION_PAUSED + STATUS_CHANGED(AWAITING_USER) after draining does not emit InferenceStoppedSeparator
  await pushEvent(pausedHandle.stream, { type: "RUN_STARTED", run_id: "pause-drain-1" });
  await pushEvent(pausedHandle.stream, { type: "TOOL_CALL_START", tool_call_id: "tc-p", tool_call_name: "execute" });
  await pushEvent(pausedHandle.stream, { type: "TOOL_CALL_RESULT", tool_call_id: "tc-p", result: "ok" });
  await pushEvent(pausedHandle.stream, { type: "SESSION_PAUSED", paused: true, draining: false });
  await pushEvent(pausedHandle.stream, { type: "STATUS_CHANGED", status: "AWAITING_USER" });
  assert.equal(pausedHandle.container.querySelector(".inference-stopped-separator"), null);

  await pausedHandle.unmount();
});


test("REQ-073: hiding daemon answers leaves bubble counts and sequence untouched", async () => {
  const onMessages = () =>
    new Response(
      JSON.stringify({
        messages: [
          {
            id: "u-1",
            role: "user",
            text: "name it",
            timestamp: "2026-01-01T00:00:00Z",
          },
          {
            id: "d-1",
            role: "system",
            text: "daemon-answer-text",
            timestamp: "2026-01-01T00:00:01Z",
            daemon: { kind: "naming", label: "Thread Naming", scope: "thread" },
          },
        ],
        total_bubbles: 2,
        has_more_before: false,
        has_more_after: false,
        oldest_bubble_id: "u-1",
        newest_bubble_id: "d-1",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );

  const stub = installFetchStub({ onMessages });
  const makeEl = (showDaemons) =>
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "ACTIVE",
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-01-01T00:00:00Z",
        last_touched_at: "2026-01-01T00:00:00Z",
        is_open: true,
        status: "AWAITING_USER",
      },
      showDaemons,
    });

  const handle = await renderComponent(makeEl(true));
  await settleInAct(40);
  assert.match(handle.container.textContent, /Thread Naming/);

  const daemonBubblesVisible = handle.container.querySelectorAll(".daemon-row").length;
  assert.equal(daemonBubblesVisible, 1);

  await handle.rerender(makeEl(false));
  await settleInAct(40);
  // The daemon row disappears, but the user bubble stays and, crucially, the
  // toggle never refetches: daemon bubbles remain in memory and in the sequence.
  assert.equal(handle.container.querySelectorAll(".daemon-row").length, 0);
  assert.match(handle.container.textContent, /name it/);
  assert.equal(
    stub.calls.filter((c) => c.url.includes("/messages")).length,
    1,
    "the daemon toggle is presentation-only and must not refetch"
  );

  await handle.rerender(makeEl(true));
  await settleInAct(40);
  assert.equal(handle.container.querySelectorAll(".daemon-row").length, 1);
  assert.equal(
    stub.calls.filter((c) => c.url.includes("/messages")).length,
    1,
    "re-showing must render from memory"
  );

  await handle.unmount();
});

test("REQ-073: App persists showDaemons and wires it to both toggle surfaces", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const appSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/App.tsx"),
    "utf8"
  );

  // Persisted, defaulting to visible: hiding daemon answers is the opt-in action.
  assert.match(appSource, /const SHOW_DAEMONS_STORAGE_KEY = "seamus\.chat\.showDaemons";/);
  assert.match(appSource, /readBooleanStorage\(SHOW_DAEMONS_STORAGE_KEY, true\)/);
  assert.match(appSource, /writeBooleanStorage\(SHOW_DAEMONS_STORAGE_KEY, next\)/);

  // Both surfaces are wired: the toggle that flips it and the stream that honours it.
  assert.match(appSource, /onToggleDaemons=\{applyShowDaemons\}/);
  assert.match(appSource, /showDaemons=\{showDaemons\}/);
  assert.ok(
    (appSource.match(/showDaemons=\{showDaemons\}/g) || []).length >= 2,
    "ChatArea and ChatStreamToggles must both receive showDaemons"
  );
});


// ---------------------------------------------------------------------------
// Inline thread comments (REQ-080 / INV-094)
// ---------------------------------------------------------------------------

const COMMENT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";


/** A messages response carrying one user bubble and one anchored comment. */
function commentMessagesResponse() {
  return new Response(
    JSON.stringify({
      messages: [
        {
          id: "u-1",
          role: "user",
          text: "hello",
          timestamp: "2026-01-01T00:00:00Z",
        },
        {
          id: `comment-${COMMENT_ID}`,
          role: "system",
          text: "existing note",
          timestamp: "2026-01-01T00:00:05Z",
          comment: {
            id: COMMENT_ID,
            thread_id: THREAD_ID,
            text: "existing note",
            anchor_seq: 1,
            sort_order: 1024,
            created_at: "2026-01-01T00:00:05Z",
            updated_at: "2026-01-01T00:00:05Z",
          },
        },
      ],
      total_bubbles: 2,
      has_more_before: false,
      has_more_after: false,
      oldest_bubble_id: "u-1",
      newest_bubble_id: `comment-${COMMENT_ID}`,
    }),
    { status: 200, headers: { "Content-Type": "application/json" } }
  );
}


test("REQ-080: a resolved comment renders inline in the chat stream", async () => {
  const { container, unmount } = await renderChatArea({
    onMessages: () => commentMessagesResponse(),
  });

  const card = container.querySelector(".comment-card");
  assert.ok(card, "expected an inline comment card");
  assert.match(card.textContent, /existing note/);

  await unmount();
});


test("REQ-080: adding a comment posts to the thread comment endpoint", async () => {
  const { container, unmount, calls } = await renderChatArea({
    onMessages: () => commentMessagesResponse(),
  });

  const addButton = container.querySelector(".message-comment-btn");
  assert.ok(addButton, "expected a per-message comment affordance");
  await click(addButton);

  const textarea = container.querySelector(".comment-composer .comment-textarea");
  assert.ok(textarea, "expected an inline comment composer");
  await type(textarea, "brand new note");

  await click(container.querySelector(".comment-composer .comment-save-btn"));

  const post = calls.find(
    (call) => call.url.includes("/comments") && call.init?.method === "POST"
  );
  assert.ok(post, "expected a POST to the comment endpoint");
  assert.match(post.url, new RegExp(`/thread/${THREAD_ID}/comments$`));
  assert.deepEqual(JSON.parse(post.init.body), {
    text: "brand new note",
    after_bubble_id: "u-1",
  });

  await unmount();
});


test("REQ-080: archived chat offers no comment affordances or controls", async () => {
  const { container, unmount } = await renderChatArea({
    onMessages: () => commentMessagesResponse(),
    archived: true,
  });

  assert.equal(container.querySelector(".message-comment-btn"), null);
  assert.equal(container.querySelector(".comment-add-btn"), null);
  assert.equal(container.querySelector("[aria-label='Edit comment']"), null);
  assert.equal(container.querySelector("[aria-label='Delete comment']"), null);

  await unmount();
});


test("embedded questionnaire renders inline in focus mode and when artifacts resolve before messages", async () => {
  const questionnaire = {
    family: "questionnaires",
    kind: "questionnaires",
    uuid: "q-embedded-1",
    name: "q-embedded-1",
    title: "Decisions",
    is_closed: false,
    manifest: {
      name: "Decisions",
      exposition: "embedded",
      blocking: true,
      commentable: false,
      buttons: [{ id: "submit_btn", clicks: "*", unblocking: true, closing: true }],
    },
    body: [
      { id: "root", component: "Column", children: ["q_text", "submit_btn"] },
      { id: "q_text", component: "Text", text: "Pick one option", variant: "body" },
      { id: "submit_btn", component: "Button", child: "submit_lbl", variant: "primary" },
      { id: "submit_lbl", component: "Text", text: "Submit" },
    ],
  };

  // Standard mode: artifacts resolve before messages, and message has no artifact part yet
  const standard = await renderChatArea({
    artifacts: [questionnaire],
    onMessages: async () => {
      await new Promise((r) => setTimeout(r, 20));
      return new Response(
        JSON.stringify({
          messages: [
            {
              id: "asst-q-1",
              role: "assistant",
              text: "Please choose:",
              toolCalls: [
                {
                  id: "tc-q-1",
                  name: "make_questionnaire",
                  status: "done",
                  result: "q-embedded-1",
                },
              ],
              parts: [
                { type: "text", id: "asst-q-1-text", content: "Please choose:" },
                {
                  type: "tool_call",
                  id: "tc-q-1",
                  toolCall: {
                    id: "tc-q-1",
                    name: "make_questionnaire",
                    status: "done",
                    result: "q-embedded-1",
                  },
                },
              ],
              timestamp: "2026-12-19T12:00:00Z",
            },
          ],
          total_bubbles: 2,
          has_more_before: false,
          has_more_after: false,
          oldest_bubble_id: "asst-q-1-text",
          newest_bubble_id: "tc-q-1",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    },
  });
  const waitForText = async (el, pattern, timeoutMs = 2000) => {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (pattern.test(el.textContent || "")) return;
      await settleInAct(20);
    }
    assert.match(el.textContent, pattern);
  };

  await waitForText(standard.container, /Pick one option/);
  await standard.unmount();

  // Focus mode: embedded questionnaire renders inline
  const focused = await renderChatArea({
    focusMode: true,
    artifacts: [questionnaire],
    onMessages: () =>
      new Response(
        JSON.stringify({
          messages: [
            {
              id: "asst-q-2",
              role: "assistant",
              text: "",
              parts: [
                {
                  type: "artifact",
                  id: "artifact-q-embedded-1",
                  artifact: { uuid: "q-embedded-1", name: "q-embedded-1", kind: "questionnaires" },
                },
              ],
              timestamp: "2026-12-19T12:00:00Z",
            },
          ],
          total_bubbles: 1,
          has_more_before: false,
          has_more_after: false,
          oldest_bubble_id: "artifact-q-embedded-1",
          newest_bubble_id: "artifact-q-embedded-1",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      ),
  });
  await waitForText(focused.container, /Pick one option/);
  await focused.unmount();
});
