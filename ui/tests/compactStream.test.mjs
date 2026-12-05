/**
 * Component tests for the compact-mode `CompactStreamSeparator` rendered by
 * `MessageItem`.
 *
 * Contracts verified here (see `decisions/0091-compact-stream-mode.md` and
 * REQ-062 / INV-076):
 *
 *   - Fetched messages (hidden counts set by the backend, parts already
 *     pruned) get a separator with the backend counts;
 *   - Live/in-memory messages (full parts, no backend counts) get a separator
 *     with locally derived counts in true stream order;
 *   - A message whose content is entirely hidden still renders as a
 *     standalone separator row instead of `null` (only reachable for
 *     in-memory messages, e.g. a live-streaming turn);
 *   - Separators disappear when compact is off or the counts are zero;
 *   - Separators never carry a `data-bubble-id`, so they never participate in
 *     anchoring, bubble-sequence, or virtualization logic (INV-076);
 *   - The pixel trace is capped at 12 slots with gray middle pixels.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { installDomShim } from "./helpers/domShim.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let restoreDom;
let React;
let renderToStaticMarkup;
let MessageItem;

before(async () => {
  restoreDom = installDomShim();
  React = (await import("react")).default;
  ({ renderToStaticMarkup } = await import("react-dom/server"));

  const mod = await loadModule("components/MessageItem.tsx");
  MessageItem = mod.MessageItem;
});

after(async () => {
  await cleanupModules();
  restoreDom?.();
});

/** Lazily resolve `React.createElement` — React is loaded in the `before` hook. */
function h(...args) {
  return React.createElement(...args);
}

function render(element) {
  return renderToStaticMarkup(element);
}

function baseMessage(overrides = {}) {
  return {
    id: "msg-1",
    role: "assistant",
    text: "",
    timestamp: "2026-01-02T03:04:05.000Z",
    ...overrides,
  };
}

function renderMessage(message, props = {}) {
  return render(h(MessageItem, { message, ...props }));
}

test("fetched message: separator uses backend counts above the visible bubbles", () => {
  const message = baseMessage({
    parts: [
      { type: "text", id: "p-text", content: "Hello world", isStreaming: false },
    ],
    hiddenReasoningCount: 2,
    hiddenToolCallCount: 3,
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /compact-stream-separator/);
  assert.match(markup, /2 reasoning sections/);
  assert.match(markup, /3 tool calls/);
  // Canonical pixel ordering when derived from backend counts.
  const pixels = markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
  assert.deepEqual(pixels, [
    "compact-pixel reasoning",
    "compact-pixel reasoning",
    "compact-pixel tool",
    "compact-pixel tool",
    "compact-pixel tool",
  ]);
  // Separator sits inside the parts container, before the bubbles.
  const partsIdx = markup.indexOf("message-parts-container");
  const sepIdx = markup.indexOf("compact-stream-separator");
  const textIdx = markup.indexOf("Hello world");
  assert.ok(partsIdx !== -1 && sepIdx > partsIdx && textIdx > sepIdx);
});

test("live message: counts and pixel order derived from local stream parts", () => {
  const message = baseMessage({
    parts: [
      { type: "reasoning", id: "p-r1", content: "thinking...", isStreaming: false },
      { type: "tool_call", id: "p-t1", isStreaming: false, toolCall: { id: "tc-1", name: "run", status: "done" } },
      { type: "reasoning", id: "p-r2", content: "more thinking", isStreaming: false },
      { type: "text", id: "p-text", content: "Done.", isStreaming: false },
    ],
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /compact-stream-separator/);
  assert.match(markup, /2 reasoning sections/);
  assert.match(markup, /1 tool call/);
  assert.doesNotMatch(markup, /1 tool calls/);
  const pixels = markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
  assert.deepEqual(pixels, [
    "compact-pixel reasoning",
    "compact-pixel tool",
    "compact-pixel reasoning",
  ]);
});

test("hidden-only in-memory message renders a standalone separator row", () => {
  const message = baseMessage({
    parts: [
      { type: "reasoning", id: "p-r1", content: "secret thoughts", isStreaming: false },
      { type: "tool_call", id: "p-t1", isStreaming: false, toolCall: { id: "tc-1", name: "run", status: "done" } },
    ],
  });
  // Mirrors the App contract: compact mode always passes show* = false.
  const markup = renderMessage(message, {
    compactMode: true,
    showReasoning: false,
    showToolCalls: false,
  });

  assert.match(markup, /compact-stream-separator/);
  assert.match(markup, /message-row/);
  assert.doesNotMatch(markup, /reasoning-card/);
  assert.doesNotMatch(markup, /tool-card/);
});

test("no separator when compact is off", () => {
  const message = baseMessage({
    parts: [
      { type: "reasoning", id: "p-r1", content: "thinking", isStreaming: false },
      { type: "text", id: "p-text", content: "Hello", isStreaming: false },
    ],
    hiddenReasoningCount: 4,
    hiddenToolCallCount: 4,
  });
  const markup = renderMessage(message, { compactMode: false });

  assert.doesNotMatch(markup, /compact-stream-separator/);
  // Regressions guard: the message itself renders normally.
  assert.match(markup, /reasoning-card/);
  assert.match(markup, /Hello/);
});

test("no separator when counts are zero", () => {
  const message = baseMessage({
    parts: [
      { type: "text", id: "p-text", content: "Hello", isStreaming: false },
    ],
    hiddenReasoningCount: 0,
    hiddenToolCallCount: 0,
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.doesNotMatch(markup, /compact-stream-separator/);
  assert.match(markup, /Hello/);
});

test("legacy (no-parts) message: counts derived from reasoning/toolCalls fields", () => {
  const message = baseMessage({
    text: "Answer",
    reasoning: "Legacy reasoning",
    toolCalls: [
      { id: "tc-1", name: "run", status: "done" },
      { id: "tc-2", name: "run", status: "done" },
    ],
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /compact-stream-separator/);
  assert.match(markup, /1 reasoning section/);
  assert.match(markup, /2 tool calls/);
  // Legacy derivation has no interleaving info: canonical order, no omitting.
  const pixels = markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
  assert.deepEqual(pixels, ["compact-pixel reasoning", "compact-pixel tool", "compact-pixel tool"]);
});

test("pixel trace caps at 12 slots with a gray omitted middle", () => {
  const message = baseMessage({
    parts: [
      { type: "text", id: "p-text", content: "Hello", isStreaming: false },
    ],
    hiddenReasoningCount: 8,
    hiddenToolCallCount: 7,
  });
  const markup = renderMessage(message, { compactMode: true });

  const pixels = markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
  assert.equal(pixels.length, 12);
  assert.deepEqual(pixels.slice(0, 4), [
    "compact-pixel reasoning",
    "compact-pixel reasoning",
    "compact-pixel reasoning",
    "compact-pixel reasoning",
  ]);
  assert.deepEqual(pixels.slice(4, 8), [
    "compact-pixel omitted",
    "compact-pixel omitted",
    "compact-pixel omitted",
    "compact-pixel omitted",
  ]);
  assert.match(markup, /8 reasoning sections/);
  assert.match(markup, /7 tool calls/);
});

test("separator never carries a data-bubble-id", () => {
  const message = baseMessage({
    parts: [
      { type: "reasoning", id: "p-r1", content: "thinking", isStreaming: false },
      { type: "text", id: "p-text", content: "Hello", isStreaming: false },
    ],
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /compact-stream-separator/);
  // The only data-bubble-id attributes belong to real bubbles.
  const bubbleIds = markup.match(/data-bubble-id="[^"]*"/g) || [];
  for (const id of bubbleIds) {
    assert.match(id, /p-r1|p-text/);
  }
});

test("empty non-streaming reasoning parts are never counted", () => {
  const message = baseMessage({
    parts: [
      { type: "reasoning", id: "p-r0", content: "", isStreaming: false },
      { type: "reasoning", id: "p-r1", content: "  ", isStreaming: false },
      { type: "reasoning", id: "p-r2", content: "real", isStreaming: false },
      { type: "text", id: "p-text", content: "Hello", isStreaming: false },
    ],
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /1 reasoning section/);
  const pixels = markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
  assert.deepEqual(pixels, ["compact-pixel reasoning"]);
});
