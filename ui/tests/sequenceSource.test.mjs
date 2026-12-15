/**
 * Tests for the production `ui/src/utils/sequence.ts` module.
 *
 * `ui/tests/sequence.test.mjs` re-implements the bubble-extraction and
 * sequence-indexing logic inline. That copy silently drifts from the
 * implementation, so these tests exercise the real module (loaded from
 * `ui/src` via esbuild) and pin the behaviour the UI actually relies on.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let sequence;

before(async () => {
  sequence = await loadModule("utils/sequence.ts");
});

after(async () => {
  await cleanupModules();
});

function userMessage(id, text = "hi") {
  return { id, role: "user", text, timestamp: "2026-01-02T03:04:05.000Z" };
}

function assistantTextMessage(id, content = "answer") {
  return {
    id,
    role: "assistant",
    text: "",
    timestamp: "2026-01-02T03:04:05.000Z",
    parts: [{ type: "text", id: `${id}-text`, content }],
  };
}

test("extractBubblesFromMessages returns one bubble per user message", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    userMessage("u-1"),
    userMessage("u-2"),
  ]);
  assert.equal(bubbles.length, 2);
  assert.deepEqual(
    bubbles.map((b) => b.key),
    ["u-1", "u-2"]
  );
  assert.ok(bubbles.every((b) => b.role === "user"));
});

test("extractBubblesFromMessages expands assistant parts into separate bubbles", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    {
      id: "a-1",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "reasoning", id: "p-reason", content: "thinking" },
        { type: "text", id: "p-text", content: "answer" },
        {
          type: "tool_call",
          id: "p-call",
          toolCall: { id: "call-1", name: "read_file", args: {}, status: "success" },
        },
      ],
    },
  ]);
  assert.deepEqual(
    bubbles.map((b) => b.key),
    ["p-reason", "p-text", "p-call"]
  );
  assert.equal(bubbles[2].toolCallId, "call-1");
});

test("extractBubblesFromMessages skips empty text parts", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    {
      id: "a-1",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "text", id: "p-empty", content: "   " },
        { type: "text", id: "p-text", content: "answer" },
      ],
    },
  ]);
  assert.deepEqual(
    bubbles.map((b) => b.key),
    ["p-text"]
  );
});

test("extractBubblesFromMessages treats thread transitions as boundaries", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    userMessage("u-1"),
    {
      id: "t-1",
      role: "system",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      threadTransition: { threadId: "thread-2", mode: "plan" },
    },
    userMessage("u-2"),
  ]);
  assert.equal(bubbles.length, 3);
  assert.equal(bubbles[1].role, "boundary");
});

test("extractBubblesFromMessages treats synthetic messages as boundaries", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    userMessage("u-1"),
    userMessage("s-1", "<SYNTHETIC MESSAGE INDICATOR> continue"),
  ]);
  assert.equal(bubbles.length, 2);
  assert.equal(bubbles[1].role, "boundary");
});

test("computeBubbleSequenceIndices leaves short streaks unindexed", () => {
  const messages = [
    assistantTextMessage("a-1"),
    assistantTextMessage("a-2"),
    assistantTextMessage("a-3"),
  ];
  const indices = sequence.computeBubbleSequenceIndices(messages);
  assert.equal(indices.size, 0);
});

test("computeBubbleSequenceIndices indexes streaks above the threshold", () => {
  const messages = [];
  for (let i = 1; i <= 6; i++) {
    messages.push(assistantTextMessage(`a-${i}`));
  }
  const indices = sequence.computeBubbleSequenceIndices(messages);
  assert.equal(indices.get("a-1-text"), 1);
  assert.equal(indices.get("a-6-text"), 6);
});

test("computeBubbleSequenceIndices resets the streak on a role change", () => {
  const messages = [
    assistantTextMessage("a-1"),
    assistantTextMessage("a-2"),
    assistantTextMessage("a-3"),
    userMessage("u-1"),
    assistantTextMessage("a-4"),
    assistantTextMessage("a-5"),
    assistantTextMessage("a-6"),
  ];
  const indices = sequence.computeBubbleSequenceIndices(messages);
  // The trailing assistant streak is 3 long — below the threshold.
  assert.equal(indices.get("a-4-text"), undefined);
  assert.equal(indices.get("a-6-text"), undefined);
});

test("computeBubbleSequenceIndices honours a custom threshold", () => {
  const messages = [
    assistantTextMessage("a-1"),
    assistantTextMessage("a-2"),
    assistantTextMessage("a-3"),
  ];
  const indices = sequence.computeBubbleSequenceIndices(messages, 2);
  assert.equal(indices.get("a-1-text"), 1);
  assert.equal(indices.get("a-3-text"), 3);
});

test("computeBubbleSequenceIndices aliases tool call ids to their part id", () => {
  const messages = [];
  for (let i = 1; i <= 6; i++) {
    messages.push({
      id: `a-${i}`,
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        {
          type: "tool_call",
          id: `p-call-${i}`,
          toolCall: {
            id: `call-${i}`,
            name: "read_file",
            args: {},
            status: "success",
          },
        },
      ],
    });
  }
  const indices = sequence.computeBubbleSequenceIndices(messages);
  assert.equal(indices.get("p-call-1"), 1);
  assert.equal(indices.get("call-1"), 1);
  assert.equal(indices.get("call-6"), 6);
});

test("formatBubbleTime renders an empty string for missing or invalid input", () => {
  assert.equal(sequence.formatBubbleTime(undefined), "");
  assert.equal(sequence.formatBubbleTime(null), "");
  assert.equal(sequence.formatBubbleTime("not-a-date"), "");
});

test("formatBubbleTime renders seconds precision for a valid ISO timestamp", () => {
  const formatted = sequence.formatBubbleTime("2026-01-02T03:04:05.000Z");
  assert.match(formatted, /\d{2}:\d{2}:\d{2}/);
});

test("formatFullDate includes the ISO timestamp", () => {
  const formatted = sequence.formatFullDate("2026-01-02T03:04:05.000Z");
  assert.match(formatted, /2026-01-02T03:04:05\.000Z/);
});

test("formatFullDate returns the raw input when it cannot be parsed", () => {
  assert.equal(sequence.formatFullDate("not-a-date"), "not-a-date");
});

test("extractBubblesFromMessages & computeBubbleSequenceIndices skip empty non-streaming reasoning parts", () => {
  const messages = [
    {
      id: "asst-1",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "reasoning", id: "r1", content: "Thinking 1", isStreaming: false },
        { type: "tool_call", id: "tc1-part", toolCall: { id: "tc1", name: "execute" } },
        { type: "reasoning", id: "r-empty", content: "   ", isStreaming: false },
        { type: "reasoning", id: "r2", content: "Thinking 2", isStreaming: false },
        { type: "tool_call", id: "tc2-part", toolCall: { id: "tc2", name: "execute" } },
      ],
    },
  ];
  const indices = sequence.computeBubbleSequenceIndices(messages, 2);
  assert.equal(indices.get("r1"), 1);
  assert.equal(indices.get("tc1-part"), 2);
  assert.equal(indices.get("r-empty"), undefined);
  assert.equal(indices.get("r2"), 3);
  assert.equal(indices.get("tc2-part"), 4);
});

test("extractBubblesFromMessages & computeBubbleSequenceIndices respect visibility filters", () => {
  const messages = [
    {
      id: "asst-vis",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "reasoning", id: "r1", content: "Thought 1" },
        { type: "tool_call", id: "tc1", toolCall: { id: "tc1", name: "execute" } },
        { type: "text", id: "t1", content: "Reply 1" },
        { type: "text", id: "t2", content: "Reply 2" },
      ],
    },
  ];
  const filtered = sequence.extractBubblesFromMessages(messages, {
    showReasoning: false,
    showToolCalls: false,
  });
  assert.deepEqual(
    filtered.map((b) => b.key),
    ["t1", "t2"]
  );
  const indices = sequence.computeBubbleSequenceIndices(messages, 1, {
    showReasoning: false,
    showToolCalls: false,
  });
  assert.equal(indices.get("r1"), undefined);
  assert.equal(indices.get("tc1"), undefined);
  assert.equal(indices.get("t1"), 1);
  assert.equal(indices.get("t2"), 2);
});

test("extractBubblesFromMessages treats runError and inferenceStopped as always-visible boundaries", () => {
  const messages = [
    { id: "a1", role: "assistant", text: "", parts: [{ type: "text", id: "t1", content: "step 1" }] },
    { id: "a2", role: "assistant", text: "", parts: [{ type: "text", id: "t2", content: "step 2" }] },
    {
      id: "err-1",
      role: "system",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      runError: { message: "403 Key limit exceeded", errorType: "PermissionDeniedError" },
    },
    { id: "a3", role: "assistant", text: "", parts: [{ type: "text", id: "t3", content: "step 3" }] },
    {
      id: "stop-1",
      role: "system",
      text: "",
      timestamp: "2026-01-02T03:04:06.000Z",
      inferenceStopped: { reason: "empty_response", lastPartKind: "tool_call", runId: "r1" },
    },
  ];
  const bubbles = sequence.extractBubblesFromMessages(messages, {
    showReasoning: false,
    showToolCalls: false,
  });
  assert.deepEqual(
    bubbles.map((b) => [b.key, b.role]),
    [
      ["t1", "assistant"],
      ["t2", "assistant"],
      ["err-1", "boundary"],
      ["t3", "assistant"],
      ["stop-1", "boundary"],
    ]
  );
  // Boundary resets assistant streak so t1/t2 (len 2) and t3 (len 1) stay unindexed at threshold=2
  const indices = sequence.computeBubbleSequenceIndices(messages, 2, {
    showReasoning: false,
    showToolCalls: false,
  });
  assert.equal(indices.size, 0);
});


function daemonMessage(id, label = "Thread Naming") {
  return {
    id,
    role: "system",
    text: "raw answer",
    timestamp: "2026-01-02T03:04:05.000Z",
    daemon: { kind: "naming", label, scope: "thread" },
  };
}


test("extractBubblesFromMessages treats a daemon answer as one boundary bubble", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    userMessage("u-1"),
    daemonMessage("d-1"),
    assistantTextMessage("a-1"),
  ]);
  assert.deepEqual(
    bubbles.map((b) => b.key),
    ["u-1", "d-1", "a-1-text"]
  );
  assert.equal(bubbles[1].role, "boundary");
});


test("a daemon answer breaks an indexed assistant streak", () => {
  const messages = [];
  for (let i = 0; i < 4; i++) {
    messages.push(assistantTextMessage(`a-${i}`));
  }
  messages.push(daemonMessage("d-1"));
  for (let i = 4; i < 8; i++) {
    messages.push(assistantTextMessage(`a-${i}`));
  }
  const indices = sequence.computeBubbleSequenceIndices(messages, 5);
  // The daemon boundary splits the run into two 4-bubble streaks, both below
  // the threshold; without it the same 8 assistant bubbles would be indexed.
  assert.equal(indices.size, 0);
  const control = messages.filter((m) => !m.daemon);
  assert.ok(
    sequence.computeBubbleSequenceIndices(control, 5).size > 0,
    "the unbroken streak must be indexed"
  );
});


test("computeCompactGaps resets hidden content at a daemon answer", () => {
  const messages = [
    {
      id: "a-1",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "reasoning", id: "r-1", content: "hidden thought" },
        { type: "text", id: "a-1-text", content: "before" },
      ],
    },
    daemonMessage("d-1"),
    {
      id: "a-2",
      role: "assistant",
      text: "",
      timestamp: "2026-01-02T03:04:05.000Z",
      parts: [
        { type: "reasoning", id: "r-2", content: "hidden thought" },
        { type: "text", id: "a-2-text", content: "after" },
      ],
    },
  ];
  const gaps = sequence.computeCompactGaps(messages, null);
  // Reasoning immediately before each text bubble belongs to that bubble's gap;
  // the daemon bubble is a visible boundary exactly like a synthetic card.
  assert.equal(gaps.get("a-1-text").reasoningCount, 1);
  assert.equal(gaps.get("a-2-text").reasoningCount, 1);
});


// ---------------------------------------------------------------------------
// Inline comments are boundaries (REQ-080 / INV-094)
// ---------------------------------------------------------------------------

function commentMessage(id, text = "note") {
  return {
    id: `comment-${id}`,
    role: "system",
    text,
    timestamp: "2026-01-02T03:04:05.000Z",
    comment: {
      id,
      thread_id: "33333333-3333-4333-8333-333333333333",
      text,
      anchor_seq: 0,
      sort_order: 1024,
      created_at: "2026-01-02T03:04:05.000Z",
      updated_at: "2026-01-02T03:04:05.000Z",
    },
  };
}


test("extractBubblesFromMessages treats comments as boundary bubbles", () => {
  const bubbles = sequence.extractBubblesFromMessages([
    userMessage("u-1"),
    commentMessage("c-1"),
    assistantTextMessage("a-1"),
  ]);
  assert.deepEqual(
    bubbles.map((b) => b.role),
    ["user", "boundary", "assistant"]
  );
  assert.equal(bubbles[1].key, "comment-c-1");
});


test("computeCompactGaps does not hide content behind a comment boundary", () => {
  const messages = [
    userMessage("u-1"),
    commentMessage("c-1"),
    assistantTextMessage("a-1"),
  ];
  const gaps = sequence.computeCompactGaps(messages, null);
  // The comment resets the pending counter, so nothing between it and the
  // following bubble can be summarized away.
  const afterComment = gaps.get("a-1-text");
  assert.equal(afterComment?.reasoningCount ?? 0, 0);
  assert.equal(afterComment?.toolCount ?? 0, 0);
});
