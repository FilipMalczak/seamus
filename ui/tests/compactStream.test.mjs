/**
 * Component tests for compact-mode gap separators (`CompactStreamSeparator`).
 *
 * Contracts verified here (see `decisions/0094-compact-stream-mode.md` and
 * REQ-063 / INV-078, as reworked for per-gap semantics):
 *
 *   - One separator between any two consecutive visible text bubbles
 *     (user or assistant), reporting exactly the hidden content in that gap;
 *   - Gaps fold across message boundaries — hidden items between two text
 *     bubbles of *different* messages are reported on the next text bubble;
 *   - Fetched-pruned messages (backend `hiddenBefore` maps) use the backend
 *     summaries verbatim; live messages compute gaps from full local parts,
 *     seeded once with the fetch's trailing summary;
 *   - Hidden-only live messages contribute only to the per-gap map; the open
 *     gap renders once at the tail or above its next visible text anchor;
 *   - Separators never carry a `data-bubble-id` (INV-078);
 *   - The pixel trace is capped at 25 slots with exactly 3 gray omitted
 *     middle squares when truncated.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { installDomShim } from "./helpers/domShim.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let restoreDom;
let React;
let renderToStaticMarkup;
let MessageItem;
let sequenceMod;

before(async () => {
  restoreDom = installDomShim();
  React = (await import("react")).default;
  ({ renderToStaticMarkup } = await import("react-dom/server"));

  const mod = await loadModule("components/MessageItem.tsx");
  MessageItem = mod.MessageItem;
  sequenceMod = await loadModule("utils/sequence.ts");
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

function textPart(id, content) {
  return { type: "text", id, content, isStreaming: false };
}

function reasoningPart(id, content) {
  return { type: "reasoning", id, content, isStreaming: false };
}

function toolPart(id, toolCallId) {
  return {
    type: "tool_call",
    id,
    isStreaming: false,
    toolCall: { id: toolCallId, name: "run", status: "done" },
  };
}

function pixelsIn(markup) {
  return markup.match(/compact-pixel (reasoning|tool|omitted)/g) || [];
}

function countSeparators(markup) {
  // Static markup renders `class="compact-stream-separator"` exactly once per separator.
  return (markup.match(/class="compact-stream-separator"/g) || []).length;
}

test("fetched message: one separator per text part, each with its own gap summary", () => {
  const message = baseMessage({
    parts: [
      textPart("p-t1", "First answer"),
      reasoningPart("p-r1", "thinking"),
      textPart("p-t2", "Second answer"),
    ],
    hiddenBefore: {
      "p-t1": { reasoningCount: 2, toolCallCount: 1, pixelKinds: ["reasoning", "reasoning", "tool"] },
      "p-t2": { reasoningCount: 1, toolCallCount: 0, pixelKinds: ["reasoning"] },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.equal(countSeparators(markup), 2);
  assert.match(markup, /2 reasoning sections/);
  assert.match(markup, /1 tool call/);
  assert.doesNotMatch(markup, /2 tool calls/);
  assert.match(markup, /1 reasoning section/);
  // First gap sits above the first text bubble; second above the second.
  const sep1 = markup.indexOf("2 reasoning sections");
  const text1 = markup.indexOf("First answer");
  const sep2 = markup.indexOf("1 reasoning section");
  const text2 = markup.indexOf("Second answer");
  assert.ok(sep1 !== -1 && sep1 < text1);
  assert.ok(sep2 > text1 && sep2 < text2);
  assert.deepEqual(pixelsIn(markup), [
    "compact-pixel reasoning",
    "compact-pixel reasoning",
    "compact-pixel tool",
    "compact-pixel reasoning",
  ]);
});

test("live message: gaps derived from local parts in true stream order", () => {
  const gaps = new Map([
    ["p-t1", { reasoningCount: 1, toolCount: 1, pixels: ["reasoning", "tool"] }],
    ["p-t2", { reasoningCount: 1, toolCount: 0, pixels: ["reasoning"] }],
  ]);
  const message = baseMessage({
    parts: [
      reasoningPart("p-r1", "thinking"),
      toolPart("p-c1", "tc-1"),
      textPart("p-t1", "First"),
      reasoningPart("p-r2", "more"),
      textPart("p-t2", "Second"),
    ],
  });
  const markup = renderMessage(message, { compactMode: true, compactGaps: gaps });

  assert.equal(countSeparators(markup), 2);
  assert.match(markup, /1 reasoning section, 1 tool call/);
  assert.match(markup, /1 reasoning section(?! content)/);
  const pixels = pixelsIn(markup);
  assert.deepEqual(pixels.slice(0, 2), ["compact-pixel reasoning", "compact-pixel tool"]);
});

test("gap folding across messages: hidden items land on the next text bubble's gap", () => {
  // Backend view: message 1 ends with hidden reasoning after its text part;
  // message 2 opens with a tool call before its text part.
  const msg1 = baseMessage({
    id: "asst-1",
    parts: [textPart("t1", "One"), reasoningPart("r1", "mid thought")],
    hiddenBefore: {
      t1: { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] },
    },
  });
  const msg2 = baseMessage({
    id: "asst-2",
    parts: [
      toolPart("c1", "tc-1"),
      textPart("t2", "Two"),
    ],
    hiddenBefore: {
      t2: { reasoningCount: 1, toolCallCount: 1, pixelKinds: ["reasoning", "tool"] },
    },
  });
  const markup1 = renderMessage(msg1, { compactMode: true });
  const markup2 = renderMessage(msg2, { compactMode: true });

  assert.equal(countSeparators(markup1), 0, "zero-count gaps render no separator");
  assert.equal(countSeparators(markup2), 1);
  assert.match(markup2, /1 reasoning section, 1 tool call/);
  assert.deepEqual(pixelsIn(markup2), ["compact-pixel reasoning", "compact-pixel tool"]);
});

test("user bubble anchors a gap too: separator renders above the user row", () => {
  const message = baseMessage({
    role: "user",
    text: "go on",
    hiddenBefore: {
      "msg-1": { reasoningCount: 2, toolCallCount: 0, pixelKinds: ["reasoning", "reasoning"] },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.equal(countSeparators(markup), 1);
  assert.match(markup, /2 reasoning sections/);
  const sepIdx = markup.indexOf("compact-stream-separator");
  const userBubble = markup.indexOf("user-bubble");
  const textIdx = markup.indexOf("go on");
  assert.ok(sepIdx !== -1 && sepIdx < userBubble && userBubble < textIdx);
});

test("hidden-only live message renders no standalone separator row", () => {
  const message = baseMessage({
    parts: [
      reasoningPart("p-r1", "secret thoughts"),
      toolPart("p-c1", "tc-1"),
    ],
  });
  const markup = renderMessage(message, {
    compactMode: true,
    showReasoning: false,
    showToolCalls: false,
    compactGaps: new Map([
      ["__trailing__", { reasoningCount: 1, toolCount: 1, pixels: ["reasoning", "tool"] }],
    ]),
  });

  assert.equal(countSeparators(markup), 0);
  assert.doesNotMatch(markup, /reasoning-card/);
});

test("no separator when compact is off", () => {
  const message = baseMessage({
    parts: [
      reasoningPart("p-r1", "thinking"),
      textPart("p-text", "Hello"),
    ],
    hiddenBefore: {
      "p-text": { reasoningCount: 4, toolCallCount: 4, pixelKinds: [] },
    },
  });
  const markup = renderMessage(message, { compactMode: false });

  assert.doesNotMatch(markup, /compact-stream-separator/);
  assert.match(markup, /reasoning-card/);
  assert.match(markup, /Hello/);
});

test("no separator for a gap with zero counts", () => {
  const message = baseMessage({
    parts: [textPart("p-text", "Hello")],
    hiddenBefore: {
      "p-text": { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.doesNotMatch(markup, /compact-stream-separator/);
  assert.match(markup, /Hello/);
});

test("legacy (no-parts) message: gap anchored on the synthetic text key", () => {
  const message = baseMessage({
    text: "Answer",
    hiddenBefore: {
      "msg-1-text": { reasoningCount: 1, toolCallCount: 2, pixelKinds: ["reasoning", "tool", "tool"] },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.equal(countSeparators(markup), 1);
  assert.match(markup, /1 reasoning section/);
  assert.match(markup, /2 tool calls/);
});

test("pixel trace caps at 25 slots with 3 gray omitted middle squares", () => {
  const message = baseMessage({
    parts: [textPart("p-text", "Hello")],
    hiddenBefore: {
      "p-text": {
        reasoningCount: 14,
        toolCallCount: 14,
        pixelKinds: [
          "reasoning", "reasoning", "reasoning", "reasoning", "reasoning",
          "reasoning", "reasoning", "reasoning", "reasoning", "reasoning",
          "reasoning", "reasoning", "reasoning", "reasoning",
          "tool", "tool", "tool", "tool", "tool",
          "tool", "tool", "tool", "tool", "tool",
          "tool", "tool", "tool", "tool",
        ],
      },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  const pixels = pixelsIn(markup);
  assert.equal(pixels.length, 25);
  assert.deepEqual(pixels.slice(0, 11), Array.from({ length: 11 }, () => "compact-pixel reasoning"));
  assert.deepEqual(pixels.slice(11, 14), [
    "compact-pixel omitted",
    "compact-pixel omitted",
    "compact-pixel omitted",
  ]);
  assert.deepEqual(pixels.slice(14), Array.from({ length: 11 }, () => "compact-pixel tool"));
  assert.match(markup, /14 reasoning sections/);
  assert.match(markup, /14 tool calls/);
});

test("pixel trace renders all 25 squares at the cap boundary without omitted squares", () => {
  const message = baseMessage({
    parts: [textPart("p-text", "Hello")],
    hiddenBefore: {
      "p-text": {
        reasoningCount: 15,
        toolCallCount: 10,
        pixelKinds: [
          ...Array.from({ length: 15 }, () => "reasoning"),
          ...Array.from({ length: 10 }, () => "tool"),
        ],
      },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  const pixels = pixelsIn(markup);
  assert.equal(pixels.length, 25);
  assert.equal(pixels.filter((p) => p.includes("omitted")).length, 0);
});



test("separator never carries a data-bubble-id", () => {
  const message = baseMessage({
    parts: [
      reasoningPart("p-r1", "thinking"),
      textPart("p-text", "Hello"),
    ],
    hiddenBefore: {
      "p-text": { reasoningCount: 1, toolCallCount: 0, pixelKinds: ["reasoning"] },
    },
  });
  const markup = renderMessage(message, { compactMode: true });

  assert.match(markup, /compact-stream-separator/);
  const bubbleIds = markup.match(/data-bubble-id="[^"]*"/g) || [];
  for (const id of bubbleIds) {
    assert.match(id, /p-r1|p-text/);
  }
});

test("empty non-streaming reasoning parts are never counted", () => {
  const gaps = new Map([
    ["p-text", { reasoningCount: 1, toolCount: 0, pixels: ["reasoning"] }],
  ]);
  const message = baseMessage({
    parts: [
      reasoningPart("p-r0", ""),
      reasoningPart("p-r1", "   "),
      reasoningPart("p-r2", "real"),
      textPart("p-text", "Hello"),
    ],
  });
  const markup = renderMessage(message, { compactMode: true, compactGaps: gaps });

  assert.match(markup, /1 reasoning section/);
  assert.deepEqual(pixelsIn(markup), ["compact-pixel reasoning"]);
});

test("computeCompactGaps: backend region uses maps verbatim; live region seeds once", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;

  const fetched = baseMessage({
    id: "asst-f",
    parts: [textPart("t-f", "Fetched text")],
    hiddenBefore: {
      "t-f": { reasoningCount: 3, toolCallCount: 1, pixelKinds: ["reasoning", "tool", "reasoning", "reasoning"] },
    },
  });
  const live = baseMessage({
    id: "asst-live",
    parts: [
      reasoningPart("r-live", "live thinking"),
      toolPart("c-live", "tc-live"),
      textPart("t-live", "Live text"),
    ],
  });

  const gaps = computeCompactGaps(
    [fetched, live],
    { reasoningCount: 2, toolCallCount: 0, pixelKinds: ["reasoning", "reasoning"] }
  );

  // Backend map copied verbatim.
  const fetchedGap = gaps.get("t-f");
  assert.ok(fetchedGap);
  assert.equal(fetchedGap.reasoningCount, 3);
  assert.equal(fetchedGap.toolCount, 1);
  assert.deepEqual(fetchedGap.pixels, ["reasoning", "tool", "reasoning", "reasoning"]);
  // Live gap seeded with the fetch's trailing summary (2 hidden reasoning).
  const liveGap = gaps.get("t-live");
  assert.ok(liveGap);
  assert.equal(liveGap.reasoningCount, 3);
  assert.equal(liveGap.toolCount, 1);
  assert.deepEqual(liveGap.pixels, ["reasoning", "reasoning", "reasoning", "tool"]);
  // The trailing gap is empty: the last text bubble is the live one.
  const trailing = gaps.get(TRAILING_GAP_KEY);
  assert.ok(trailing);
  assert.equal(trailing.reasoningCount, 0);
  assert.equal(trailing.toolCount, 0);
});

test("computeCompactGaps: fetched-only trailing seed is shown once, including zero suppression", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;
  const fetched = baseMessage({
    id: "fetched",
    parts: [textPart("fetched-text", "Fetched")],
    hiddenBefore: { "fetched-text": { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] } },
  });

  const nonzero = computeCompactGaps([fetched], {
    reasoningCount: 2,
    toolCallCount: 1,
    pixelKinds: ["reasoning", "tool", "reasoning"],
  }).get(TRAILING_GAP_KEY);
  assert.deepEqual(nonzero, {
    reasoningCount: 2,
    toolCount: 1,
    pixels: ["reasoning", "tool", "reasoning"],
  });

  const zero = computeCompactGaps([fetched], {
    reasoningCount: 0,
    toolCallCount: 0,
    pixelKinds: [],
  }).get(TRAILING_GAP_KEY);
  assert.deepEqual(zero, { reasoningCount: 0, toolCount: 0, pixels: [] });
});

test("computeCompactGaps: live hidden-only activity joins fetched seed once", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;
  const fetched = baseMessage({
    id: "fetched",
    parts: [textPart("fetched-text", "Fetched")],
    hiddenBefore: { "fetched-text": { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] } },
  });
  const hiddenOnly = baseMessage({
    id: "live-hidden",
    parts: [reasoningPart("live-reasoning", "hidden"), toolPart("live-tool", "tc")],
  });
  const seed = { reasoningCount: 2, toolCallCount: 1, pixelKinds: ["reasoning", "tool", "reasoning"] };

  const trailing = computeCompactGaps([fetched, hiddenOnly], seed).get(TRAILING_GAP_KEY);
  assert.deepEqual(trailing, {
    reasoningCount: 3,
    toolCount: 2,
    pixels: ["reasoning", "tool", "reasoning", "reasoning", "tool"],
  });

  const following = baseMessage({
    id: "live-text",
    parts: [textPart("live-visible", "Visible")],
  });
  const anchored = computeCompactGaps([fetched, hiddenOnly, following], seed);
  assert.deepEqual(anchored.get("live-visible"), {
    reasoningCount: 3,
    toolCount: 2,
    pixels: ["reasoning", "tool", "reasoning", "reasoning", "tool"],
  });
  assert.deepEqual(anchored.get(TRAILING_GAP_KEY), {
    reasoningCount: 0,
    toolCount: 0,
    pixels: [],
  });
});

test("computeCompactGaps: a structural boundary discards an unapplied fetched seed", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;
  const fetched = baseMessage({
    id: "fetched",
    parts: [textPart("fetched-text", "Fetched")],
    hiddenBefore: { "fetched-text": { reasoningCount: 0, toolCallCount: 0, pixelKinds: [] } },
  });
  const live = baseMessage({ id: "live", parts: [textPart("live-text", "Live")] });
  const seed = { reasoningCount: 2, toolCallCount: 1, pixelKinds: ["reasoning", "tool", "reasoning"] };
  const boundaries = [
    { threadTransition: { threadId: "next" } },
    { attemptTransition: { toAttemptId: "next" } },
    { runError: { message: "failed" } },
    { inferenceStopped: {} },
    { daemon: {} },
    { text: "<SYNTHETIC MESSAGE INDICATOR> event" },
    { text: "<SUPERVISORY MESSAGE INDICATOR> directive" },
  ];

  for (const boundary of boundaries) {
    const tail = computeCompactGaps([fetched, baseMessage(boundary), live], seed).get(TRAILING_GAP_KEY);
    assert.deepEqual(tail, { reasoningCount: 0, toolCount: 0, pixels: [] });
  }
});

test("computeCompactGaps: hidden-only live turn lands in the trailing gap", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;

  const text = baseMessage({ id: "asst-1", parts: [textPart("t1", "Done")] });
  const hiddenOnly = baseMessage({
    id: "asst-2",
    parts: [reasoningPart("r2", "hmm"), toolPart("c2", "tc-2")],
  });

  const gaps = computeCompactGaps([text, hiddenOnly], null);
  const trailing = gaps.get(TRAILING_GAP_KEY);
  assert.ok(trailing);
  assert.equal(trailing.reasoningCount, 1);
  assert.equal(trailing.toolCount, 1);
  assert.deepEqual(trailing.pixels, ["reasoning", "tool"]);
});

test("computeCompactGaps: boundaries (transitions, errors, synthetic) reset gaps", () => {
  const { computeCompactGaps, TRAILING_GAP_KEY } = sequenceMod;

  const before = baseMessage({
    id: "asst-1",
    parts: [toolPart("c1", "tc-1"), textPart("t1", "One")],
  });
  const boundary = baseMessage({ id: "err-1", runError: { message: "boom" } });
  const after = baseMessage({
    id: "asst-2",
    parts: [textPart("t2", "Two")],
  });
  const hiddenBeforeBoundary = baseMessage({
    id: "asst-3",
    parts: [reasoningPart("r3", "stray"), textPart("t3", "Three")],
  });

  const gaps = computeCompactGaps([before, boundary, after, hiddenBeforeBoundary], null);
  // t1's gap holds c1.
  assert.equal(gaps.get("t1")?.toolCount, 1);
  // The boundary reset: t2's gap is empty despite the tool call before it.
  const t2 = gaps.get("t2");
  assert.ok(t2);
  assert.equal(t2.toolCount, 0);
  assert.equal(t2.reasoningCount, 0);
  // r3 is counted for t3; trailing is empty.
  assert.equal(gaps.get("t3")?.reasoningCount, 1);
  assert.equal(gaps.get(TRAILING_GAP_KEY)?.reasoningCount, 0);
});
