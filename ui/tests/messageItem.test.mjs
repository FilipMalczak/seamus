/**
 * Component tests for `MessageItem` and its branching affordances.
 *
 * These tests render the real production components (loaded from `ui/src`
 * via esbuild) to static markup and assert on the observable output:
 * branch action buttons, provenance separators, tool-group indicators,
 * sequence indices, and bubble timestamps.
 *
 * They cover the UI half of the granular bidirectional branching contract
 * described in `decisions/0054-granular-bidirectional-session-branching.md`
 * and the technical-debt entry "Rigorous and Detailed Automated Testing
 * Matrix for Granular Bidirectional Session Branching" in
 * `knowledge/backlog.md`.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { installDomShim } from "./helpers/domShim.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let restoreDom;
let React;
let renderToStaticMarkup;
let MessageItem;
let AttemptTransitionSeparator;
let RunErrorCard;
let InferenceStoppedSeparator;
let BubbleBranchActions;
let BranchProvenanceSeparator;
let ToolGroupProvenanceIndicator;
let SyntheticMessageBlock;
let ReasoningBlock;
let daemonBlock;

before(async () => {
  restoreDom = installDomShim();
  React = (await import("react")).default;
  ({ renderToStaticMarkup } = await import("react-dom/server"));

  const mod = await loadModule("components/MessageItem.tsx");
  MessageItem = mod.MessageItem;
  AttemptTransitionSeparator = mod.AttemptTransitionSeparator;
  RunErrorCard = mod.RunErrorCard;
  InferenceStoppedSeparator = mod.InferenceStoppedSeparator;
  BubbleBranchActions = mod.BubbleBranchActions;
  BranchProvenanceSeparator = mod.BranchProvenanceSeparator;
  ToolGroupProvenanceIndicator = mod.ToolGroupProvenanceIndicator;
  SyntheticMessageBlock = mod.SyntheticMessageBlock;
  ReasoningBlock = mod.ReasoningBlock;
  daemonBlock = mod.DaemonMessageBlock;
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

function provenance(overrides = {}) {
  return {
    parent_session_id: "parent-session-abcdef123456",
    parent_message_id: "msg-1",
    parent_session_name: "Parent Session",
    branched_at: "2026-01-02T03:04:05.000Z",
    branch_position: "after",
    ...overrides,
  };
}

test("BubbleBranchActions renders nothing without an onBranch handler", () => {
  const markup = render(
    h(BubbleBranchActions, { targetId: "msg-1", itemType: "bot_message" })
  );
  assert.equal(markup, "");
});

test("BubbleBranchActions renders both before and after buttons by default", () => {
  const markup = render(
    h(BubbleBranchActions, {
      targetId: "msg-1",
      itemType: "bot_message",
      onBranch: () => {},
    })
  );
  assert.match(markup, /branch-before-btn/);
  assert.match(markup, /branch-after-btn/);
  assert.match(markup, /branch-dir-right/);
});

test("BubbleBranchActions honours onlyPosition=before", () => {
  const markup = render(
    h(BubbleBranchActions, {
      targetId: "msg-1",
      itemType: "bot_message",
      onBranch: () => {},
      onlyPosition: "before",
    })
  );
  assert.match(markup, /branch-before-btn/);
  assert.doesNotMatch(markup, /branch-after-btn/);
  assert.match(markup, /branch-only-before/);
});

test("BubbleBranchActions honours onlyPosition=after", () => {
  const markup = render(
    h(BubbleBranchActions, {
      targetId: "msg-1",
      itemType: "bot_message",
      onBranch: () => {},
      onlyPosition: "after",
    })
  );
  assert.doesNotMatch(markup, /branch-before-btn/);
  assert.match(markup, /branch-after-btn/);
  assert.match(markup, /branch-only-after/);
});

test("BubbleBranchActions distinguishes tool group from single tool call", () => {
  const groupMarkup = render(
    h(BubbleBranchActions, {
      targetId: "call-1",
      itemType: "tool_call",
      isGroup: true,
      onBranch: () => {},
    })
  );
  assert.match(groupMarkup, /Branch before tool group/);
  assert.match(groupMarkup, /Branch after tool group/);

  const singleMarkup = render(
    h(BubbleBranchActions, {
      targetId: "call-1",
      itemType: "tool_call",
      onBranch: () => {},
    })
  );
  assert.match(singleMarkup, /Branch before tool execution/);
  assert.match(singleMarkup, /Branch after tool execution/);
});

test("BubbleBranchActions uses item-type specific tooltips", () => {
  const userMarkup = render(
    h(BubbleBranchActions, {
      targetId: "msg-1",
      itemType: "user_message",
      onBranch: () => {},
    })
  );
  assert.match(userMarkup, /get back to waiting for user input/);

  const thinkingMarkup = render(
    h(BubbleBranchActions, {
      targetId: "msg-1",
      itemType: "bot_thinking",
      onBranch: () => {},
    })
  );
  assert.match(thinkingMarkup, /re-generate reasoning/);
});

test("BranchProvenanceSeparator renders the branch position label", () => {
  for (const [position, label] of [
    ["before", "branched before"],
    ["after", "branched after"],
    [undefined, "branched from"],
  ]) {
    const markup = render(
      h(BranchProvenanceSeparator, {
        provenance: provenance({ branch_position: position }),
      })
    );
    assert.match(markup, new RegExp(label));
    assert.match(markup, /data-testid="branch-provenance-separator"/);
  }
});

test("BranchProvenanceSeparator prefers the commit sha over the session name", () => {
  const markup = render(
    h(BranchProvenanceSeparator, {
      provenance: provenance({ commit_sha: "abcdef1234567890" }),
    })
  );
  assert.match(markup, /abcdef12/);
  assert.doesNotMatch(markup, /Parent Session/);
});

test("BranchProvenanceSeparator renders a navigation button when a handler is given", () => {
  const markup = render(
    h(BranchProvenanceSeparator, {
      provenance: provenance(),
      onNavigateToSession: () => {},
    })
  );
  assert.match(markup, /separator-link-btn/);
  assert.match(markup, /Navigate to parent session/);
});

test("ToolGroupProvenanceIndicator renders the branch position and target", () => {
  const markup = render(
    h(ToolGroupProvenanceIndicator, {
      provenance: provenance({ branch_position: "before" }),
    })
  );
  assert.match(markup, /data-testid="tool-group-indicator-row"/);
  assert.match(markup, /branched before/);
  assert.match(markup, /Parent Session/);
});

test("MessageItem uses static user and Seamus avatars and the supplied agent avatar for assistant messages", () => {
  const user = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-avatar", role: "user", text: "hello" }),
    })
  );
  assert.match(user, /src="\/avatars\/user\.svg"/);
  assert.match(user, /message-avatar-image/);

  const assistant = render(
    h(MessageItem, {
      message: baseMessage({ id: "a-avatar", role: "assistant", text: "hello" }),
      agentAvatarUrl: "/api/v-alpha/agent/agent-uuid/avatar.svg",
    })
  );
  assert.match(assistant, /src="\/api\/v-alpha\/agent\/agent-uuid\/avatar\.svg"/);
  assert.match(assistant, /data-agent-avatar-url="\/api\/v-alpha\/agent\/agent-uuid\/avatar\.svg"/);

  const assistantFallback = render(
    h(MessageItem, {
      message: baseMessage({ id: "a-fallback", role: "assistant", text: "hello" }),
    })
  );
  assert.match(assistantFallback, /src="\/avatars\/seamus\.svg"/);
});

test("MessageItem renders a user bubble with its text", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-1", role: "user", text: "hello there" }),
    })
  );
  assert.match(markup, /hello there/);
  assert.match(markup, /message-row/);
});

test("MessageItem renders the bubble timestamp and full-date tooltip", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-1", role: "user", text: "hi" }),
    })
  );
  assert.match(markup, /bubble-timestamp/);
  assert.match(markup, /2026-01-02T03:04:05\.000Z/);
});

test("MessageItem renders a sequence index badge when one is supplied", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-1", role: "user", text: "hi" }),
      sequenceIndex: 3,
    })
  );
  assert.match(markup, /bubble-sequence-badge/);
  assert.match(markup, /Step #3 in sequence/);
  assert.match(markup, />#3</);
});

test("MessageItem resolves per-part sequence indices from the map", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-1",
        parts: [
          { type: "text", id: "p-text", content: "answer" },
          { type: "reasoning", id: "p-reason", content: "thinking" },
        ],
      }),
      sequenceIndices: new Map([
        ["p-text", 7],
        ["p-reason", 8],
      ]),
    })
  );
  assert.match(markup, /Step #7 in sequence/);
  assert.match(markup, /Step #8 in sequence/);
});

test("MessageItem renders branch actions for a user message", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-1", role: "user", text: "hi" }),
      onBranch: () => {},
    })
  );
  assert.match(markup, /bubble-branch-actions/);
  assert.match(markup, /branch-before-btn/);
  assert.match(markup, /branch-after-btn/);
});

test("MessageItem renders a provenance separator for a matching parent message", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "msg-1", role: "user", text: "hi" }),
      provenanceList: [provenance({ parent_message_id: "msg-1" })],
    })
  );
  assert.match(markup, /data-testid="branch-provenance-separator"/);
});

test("MessageItem does not render a separator for an unrelated parent message", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({ id: "msg-1", role: "user", text: "hi" }),
      provenanceList: [provenance({ parent_message_id: "some-other-id" })],
    })
  );
  assert.doesNotMatch(markup, /data-testid="branch-provenance-separator"/);
});

test("MessageItem renders a synthetic message block for synthetic markers", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "s-1",
        role: "user",
        text: "<SYNTHETIC MESSAGE INDICATOR> please continue",
      }),
    })
  );
  assert.match(markup, /synthetic-message/);
});

test("MessageItem renders tool call parts with their tool name", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-1",
        parts: [
          {
            type: "tool_call",
            id: "p-call",
            toolCall: {
              id: "call-1",
              name: "read_file",
              args: { path: "/workspace/a.txt" },
              status: "success",
            },
          },
        ],
      }),
    })
  );
  assert.match(markup, /read_file/);
});

test("MessageItem renders a collapsed reasoning card for reasoning parts", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-1",
        parts: [
          { type: "reasoning", id: "p-reason", content: "considering options" },
        ],
      }),
    })
  );
  assert.match(markup, /reasoning-card/);
  assert.match(markup, /Thought process/);
  // The reasoning body is collapsed behind a toggle, so it is not in the
  // server-rendered markup.
  assert.doesNotMatch(markup, /considering options/);
});

test("SyntheticMessageBlock renders the event badge and a summary", () => {
  const markup = render(
    h(SyntheticMessageBlock, { text: "<SYNTHETIC MESSAGE INDICATOR> go on" })
  );
  assert.match(markup, /synthetic-message-card/);
  assert.match(markup, /synthetic-badge/);
  // The marker prefix is stripped from the summary shown to the user.
  assert.match(markup, /go on/);
  assert.doesNotMatch(markup, /SYNTHETIC MESSAGE INDICATOR/);
});

test("ReasoningBlock renders a collapsed card with a timestamp when present", () => {
  const markup = render(
    h(ReasoningBlock, {
      content: "deep thought",
      timestamp: "2026-01-02T03:04:05.000Z",
    })
  );
  assert.match(markup, /reasoning-card/);
  assert.match(markup, /Thought process/);
  assert.match(markup, /part-timestamp/);
  assert.match(markup, /2026-01-02T03:04:05\.000Z/);
});

test("MessageItem renders copy button on text and reasoning bubbles, but not on tool calls or system events", () => {
  const userMarkup = render(
    h(MessageItem, {
      message: baseMessage({ id: "u-1", role: "user", text: "**hello**" }),
      onBranch: () => {},
    })
  );
  assert.match(userMarkup, /bubble-copy-btn/);

  const assistantPartsMarkup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-1",
        parts: [
          { type: "reasoning", id: "r-1", content: "thinking *hard*" },
          { type: "text", id: "t-1", content: "# Answer\n\nSome **markdown**." },
        ],
      }),
      onBranch: () => {},
    })
  );
  const copyMatches = assistantPartsMarkup.match(/bubble-copy-btn/g) || [];
  assert.equal(copyMatches.length, 2);

  const toolMarkup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-2",
        parts: [
          {
            type: "tool_call",
            id: "tc-1",
            toolCall: { id: "call-1", name: "read_file", args: {}, status: "success" },
          },
        ],
      }),
      onBranch: () => {},
    })
  );
  assert.doesNotMatch(toolMarkup, /bubble-copy-btn/);

  const synthMarkup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "s-1",
        role: "user",
        text: "<SYNTHETIC MESSAGE INDICATOR> resume",
      }),
      onBranch: () => {},
    })
  );
  assert.doesNotMatch(synthMarkup, /bubble-copy-btn/);
});

test("MessageItem does not render orphaned branch actions for empty non-streaming reasoning or whitespace text", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "a-empty",
        parts: [
          {
            type: "tool_call",
            id: "tc-1",
            toolCall: { id: "call-1", name: "execute", args: {}, status: "done" },
          },
          { type: "reasoning", id: "r-empty", content: "   ", isStreaming: false },
          { type: "text", id: "t-empty", content: "   " },
        ],
      }),
      onBranch: () => {},
    })
  );
  const branchActionMatches = markup.match(/bubble-branch-actions/g) || [];
  assert.equal(branchActionMatches.length, 1);
  assert.doesNotMatch(markup, /data-bubble-id="r-empty"/);
  assert.doesNotMatch(markup, /data-bubble-id="t-empty"/);
});

test("MessageItem respects showReasoning and showToolCalls toggles and returns empty when no visible parts remain", () => {
  const msg = baseMessage({
    id: "a-vis",
    parts: [
      { type: "reasoning", id: "r-1", content: "hidden thought", isStreaming: false },
      {
        type: "tool_call",
        id: "tc-1",
        toolCall: { id: "call-1", name: "execute", args: {}, status: "done", groupId: "g1" },
      },
      { type: "text", id: "t-1", content: "Visible answer" },
    ],
  });

  const noReasoning = render(h(MessageItem, { message: msg, showReasoning: false, showToolCalls: true }));
  assert.doesNotMatch(noReasoning, /Thought process/);
  assert.match(noReasoning, /execute/);
  assert.match(noReasoning, /Visible answer/);

  const noTools = render(h(MessageItem, { message: msg, showReasoning: true, showToolCalls: false }));
  assert.match(noTools, /Thought process/);
  assert.doesNotMatch(noTools, /execute/);
  assert.match(noTools, /Visible answer/);

  const onlyHidden = baseMessage({
    id: "a-only-hidden",
    parts: [
      { type: "reasoning", id: "r-2", content: "thought" },
      { type: "tool_call", id: "tc-2", toolCall: { id: "call-2", name: "execute", args: {}, status: "done" } },
    ],
  });
  const emptyMarkup = render(
    h(MessageItem, { message: onlyHidden, showReasoning: false, showToolCalls: false })
  );
  assert.equal(emptyMarkup, "");
});

test("MessageItem keeps sequential tool calls separate when groupIds differ even if reasoning is hidden", () => {
  const msg = baseMessage({
    id: "a-seq-tools",
    parts: [
      {
        type: "tool_call",
        id: "tc-a",
        toolCall: { id: "tc-a", name: "read_file", args: {}, status: "done", groupId: "g-a" },
      },
      { type: "reasoning", id: "r-mid", content: "next step" },
      {
        type: "tool_call",
        id: "tc-b",
        toolCall: { id: "tc-b", name: "execute", args: {}, status: "done", groupId: "g-b" },
      },
    ],
  });

  const markup = render(
    h(MessageItem, { message: msg, showReasoning: false, showToolCalls: true })
  );
  assert.doesNotMatch(markup, /tool-group-wrapper/);
  assert.match(markup, /read_file/);
  assert.match(markup, /execute/);
});

test("AttemptTransitionSeparator renders F3 inline marker with failure reason and [View #N]", () => {
  const markup = render(
    h(AttemptTransitionSeparator, {
      transition: {
        fromAttemptId: "att-1",
        fromAttemptIndex: 1,
        toAttemptId: "att-2",
        toAttemptIndex: 2,
        trigger: "recovery",
        fromAttemptStatus: "FAILED",
        failureReason: "TimeoutError waiting for model",
      },
      onSelectAttempt: () => {},
    })
  );
  assert.match(markup, /attempt-transition-separator/);
  assert.match(markup, /Attempt #1 failed here/);
  assert.match(markup, /TimeoutError waiting for model/);
  assert.match(markup, /View #1/);

  const reconfMarkup = render(
    h(AttemptTransitionSeparator, {
      transition: {
        fromAttemptId: "att-1",
        fromAttemptIndex: 1,
        toAttemptId: "att-2",
        toAttemptIndex: 2,
        trigger: "reconfigure",
        triggerReason: "Execution configuration updated",
      },
    })
  );
  assert.match(reconfMarkup, /Reconfigured → Attempt #2/);
});

test("BubbleBranchActions renders Retry button when onRetry is provided", () => {
  const markup = render(
    h(BubbleBranchActions, {
      targetId: "u-1",
      itemType: "user_message",
      text: "hello",
      onBranch: () => {},
      onRetry: () => {},
    })
  );
  assert.match(markup, /branch-before-btn/);
  assert.match(markup, /branch-after-btn/);
  assert.match(markup, /branch-retry-btn/);
});

test("RunErrorCard renders inline diagnostics with copy/traceback controls and hides traceback initially", () => {
  const markup = render(
    h(RunErrorCard, {
      error: {
        message: "Error code: 403 - Key limit exceeded",
        errorType: "OpenAIPermissionDeniedError",
        traceback: "Traceback...\nOpenAIPermissionDeniedError: 403",
      },
      timestamp: "2026-12-04T08:04:11Z",
    })
  );
  assert.match(markup, /chat-error-panel/);
  assert.match(markup, /inline-run-error-panel/);
  assert.match(markup, /OpenAIPermissionDeniedError/);
  assert.match(markup, /Key limit exceeded/);
  assert.match(markup, /Copy full error diagnostics/);
  assert.match(markup, /Show full stack trace/);
  assert.doesNotMatch(markup, /chat-error-traceback/);
});

test("InferenceStoppedSeparator renders context hint and continue guidance", () => {
  const markup = render(
    h(InferenceStoppedSeparator, {
      info: { reason: "empty_response", lastPartKind: "tool_call", runId: "run-123" },
      timestamp: "2026-12-04T00:24:04Z",
    })
  );
  assert.match(markup, /inference-stopped-separator/);
  assert.match(markup, /Inference stopped here after tool execution without a text response/);
  assert.match(markup, /send a message to continue/);
});

test("AttemptTransitionSeparator renders failureErrorType and retry/recovery follow-up story", () => {
  const retryMarkup = render(
    h(AttemptTransitionSeparator, {
      transition: {
        fromAttemptId: "att-1",
        fromAttemptIndex: 1,
        toAttemptId: "att-2",
        toAttemptIndex: 2,
        trigger: "retry",
        fromAttemptStatus: "FAILED",
        failureReason: "Key limit exceeded",
        failureErrorType: "PermissionDeniedError",
      },
      onSelectAttempt: () => {},
    })
  );
  assert.match(retryMarkup, /is-failed/);
  assert.match(retryMarkup, /Attempt #1 failed here/);
  assert.match(retryMarkup, /PermissionDeniedError/);
  assert.match(retryMarkup, /Key limit exceeded/);
  assert.match(retryMarkup, /Retried as Attempt #2/);
  assert.match(retryMarkup, /View #1/);
});


test("DaemonMessageBlock renders a collapsed emerald card with label and meta", () => {
  const DaemonMessageBlock = daemonBlock;
  const markup = render(
    h(DaemonMessageBlock, {
      info: { kind: "naming", label: "Thread Naming", scope: "thread", name: "thread-slug", model: "openai/gpt-oss-120b" },
      text: "the raw daemon answer",
    })
  );
  assert.match(markup, /daemon-message-card/);
  assert.match(markup, /daemon-badge/);
  assert.match(markup, /Thread Naming/);
  assert.match(markup, /thread-slug/);
  assert.match(markup, /openai\/gpt-oss-120b/);
  // Collapsed by default: the body is not in the first render at all.
  assert.doesNotMatch(markup, /daemon-card-body/);
  assert.doesNotMatch(markup, /the raw daemon answer/);
});


test("MessageItem uses agent, user, and static avatars while preserving system icons", () => {
  const assistant = render(
    h(MessageItem, {
      message: baseMessage({ text: "assistant reply" }),
      agentAvatarUrl: "/api/v-alpha/agent/agent-id/avatar.svg",
    })
  );
  assert.ok(assistant.includes('src="/api/v-alpha/agent/agent-id/avatar.svg"'));

  const user = render(h(MessageItem, { message: baseMessage({ role: "user", text: "hello" }) }));
  assert.ok(user.includes('src="/avatars/user.svg"'));

  const assistantFallback = render(
    h(MessageItem, { message: baseMessage({ role: "assistant", text: "hello" }) })
  );
  assert.ok(assistantFallback.includes('src="/avatars/seamus.svg"'));

  const daemon = render(
    h(MessageItem, {
      message: baseMessage({ role: "system", daemon: { kind: "health_judge", label: "Health" } }),
    })
  );
  assert.match(daemon, /daemon-avatar/);
  assert.ok(!daemon.includes('src="/api/v-alpha/agent'));
});


test("DaemonMessageBlock omits absent reasoning and renders present-empty reasoning", async () => {
  const { click, renderComponent, setupClientDom } = await import("./helpers/clientDom.mjs");
  const dom = setupClientDom();
  try {
    const absent = render(h(daemonBlock, {
      info: { kind: "naming", label: "Thread Naming" },
      text: "answer",
    }));
    assert.doesNotMatch(absent, /daemon-reasoning-card/);

    const view = await renderComponent(h(daemonBlock, {
      info: { kind: "naming", label: "Thread Naming", reasoning: "" },
      text: "answer",
    }));
    await click(view.container.querySelector(".daemon-card-header"));
    const reasoningCard = view.container.querySelector(".daemon-reasoning-card");
    assert.ok(reasoningCard, "empty reasoning should still render its section");
    assert.equal(view.container.querySelector(".daemon-reasoning-text"), null);
    await click(view.container.querySelector(".daemon-reasoning-header"));
    assert.ok(view.container.querySelector(".daemon-reasoning-text"));
    assert.equal(view.container.querySelector(".daemon-reasoning-text").textContent, "");
    view.unmount();
  } finally {
    dom.cleanup();
  }
});


test("DaemonMessageBlock keeps reasoning and prefill controls independent", async () => {
  const { click, renderComponent, setupClientDom } = await import("./helpers/clientDom.mjs");
  const dom = setupClientDom();
  try {
    const view = await renderComponent(h(daemonBlock, {
      info: {
        kind: "naming",
        label: "Thread Naming",
        reasoning: "I should choose a clear slug.",
        prompt: "Instructions:\nName it.",
      },
      text: "answer",
    }));
    await click(view.container.querySelector(".daemon-card-header"));
    assert.equal(view.container.querySelector(".daemon-prompt-text"), null);
    assert.equal(view.container.querySelector(".daemon-reasoning-text"), null);
    await click(view.container.querySelector(".daemon-reasoning-header"));
    assert.match(view.container.querySelector(".daemon-reasoning-text").textContent, /clear slug/);
    assert.equal(view.container.querySelector(".daemon-prompt-text"), null);
    await click(view.container.querySelector(".daemon-prompt-header"));
    assert.match(view.container.querySelector(".daemon-prompt-text").textContent, /Instructions/);
    assert.match(view.container.querySelector(".daemon-reasoning-text").textContent, /clear slug/);
    view.unmount();
  } finally {
    dom.cleanup();
  }
});


test("MessageItem renders a daemon row without branch or retry actions", () => {
  const markup = render(
    h(MessageItem, {
      message: baseMessage({
        id: "d1",
        role: "system",
        text: "raw answer",
        daemon: { kind: "health_judge", label: "Health Judge", scope: "thread", model: "m" },
      }),
      onBranch: () => {},
      onRetry: () => {},
      sequenceIndex: 4,
    })
  );
  assert.match(markup, /daemon-row/);
  assert.match(markup, /daemon-avatar/);
  assert.match(markup, /Health Judge/);
  assert.match(markup, /daemon-message-card/);
  assert.doesNotMatch(markup, /branch-before-btn/);
  assert.doesNotMatch(markup, /branch-after-btn/);
  assert.doesNotMatch(markup, /retry-btn/);
});


test("MessageItem renders daemon JSON answers as formatted pre blocks on expand", () => {
  const markup = render(
    h(daemonBlock, {
      info: { kind: "health_judge", label: "Health Judge" },
      text: '{"action":"pause_consult"}',
    })
  );
  // Collapsed markup must not leak the payload.
  assert.doesNotMatch(markup, /pause_consult/);
});


test("DaemonMessageBlock expands to reveal a formatted JSON payload", async () => {
  const { click, renderComponent, setupClientDom } = await import("./helpers/clientDom.mjs");
  const dom = setupClientDom();
  try {
    const view = await renderComponent(
      h(daemonBlock, {
        info: { kind: "health_judge", label: "Health Judge" },
        text: '{"action":"pause_consult","reason":"needs info"}',
      })
    );
    assert.equal(view.container.querySelector(".daemon-card-body"), null);
    await click(view.container.querySelector(".daemon-card-header"));
    const body = view.container.querySelector(".daemon-card-body");
    assert.ok(body, "expanded body should render");
    assert.match(body.textContent || "", /pause_consult/);
    assert.match(body.innerHTML, /daemon-json/);
    view.unmount();
  } finally {
    dom.cleanup();
  }
});

test("DaemonMessageBlock renders daemon prompt collapsed by default inside expanded bubble", async () => {
  const { click, renderComponent, setupClientDom } = await import("./helpers/clientDom.mjs");
  const dom = setupClientDom();
  try {
    const view = await renderComponent(
      h(daemonBlock, {
        info: {
          kind: "naming",
          label: "Thread Naming",
          prompt: "Instructions:\nName it.\n\nInput:\nhello\n\nOutput:\n",
        },
        text: "my-thread-slug",
      })
    );
    await click(view.container.querySelector(".daemon-card-header"));
    const body = view.container.querySelector(".daemon-card-body");
    const promptCard = body.querySelector(".daemon-prompt-card");
    assert.ok(promptCard, "prompt card should render inside expanded daemon bubble");
    assert.equal(body.firstElementChild, promptCard, "prompt card should appear before response");
    assert.equal(view.container.querySelector(".daemon-prompt-text"), null);
    await click(view.container.querySelector(".daemon-prompt-header"));
    const promptText = view.container.querySelector(".daemon-prompt-text");
    assert.ok(promptText, "prompt text should render after clicking prompt header");
    assert.match(promptText.textContent || "", /Instructions:/);
    view.unmount();
  } finally {
    dom.cleanup();
  }
});


// ---------------------------------------------------------------------------
// Inline user comments (REQ-080 / INV-094)
// ---------------------------------------------------------------------------

/** A comment message as produced by the backend COMMENT pseudo-event. */
function commentMessage(overrides = {}) {
  return baseMessage({
    id: "comment-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    role: "system",
    text: "please revisit this",
    comment: {
      id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      thread_id: "33333333-3333-4333-8333-333333333333",
      text: "please revisit this",
      anchor_seq: 3,
      sort_order: 1024,
      created_at: "2026-01-02T03:04:05.000Z",
      updated_at: "2026-01-02T03:04:05.000Z",
    },
    ...overrides,
  });
}


test("a comment message renders as a comment card, not a chat bubble", () => {
  const markup = render(h(MessageItem, { message: commentMessage() }));
  assert.match(markup, /comment-row/);
  assert.match(markup, /comment-card/);
  assert.match(markup, /please revisit this/);
  assert.doesNotMatch(markup, /assistant-bubble/);
});


test("comment edit and delete controls are hidden when read-only", () => {
  const withHandlers = render(
    h(MessageItem, {
      message: commentMessage(),
      onEditComment: () => {},
      onDeleteComment: () => {},
    })
  );
  assert.match(withHandlers, /Edit comment/);
  assert.match(withHandlers, /Delete comment/);

  const readOnly = render(
    h(MessageItem, {
      message: commentMessage(),
      readOnly: true,
      onEditComment: () => {},
      onDeleteComment: () => {},
    })
  );
  assert.doesNotMatch(readOnly, /Edit comment/);
  assert.doesNotMatch(readOnly, /Delete comment/);
});


test("a comment offers a follow-up comment affordance unless read-only", () => {
  const markup = render(
    h(MessageItem, { message: commentMessage(), onAddComment: () => {} })
  );
  assert.match(markup, /comment-add-btn/);
  assert.match(markup, /\+ comment/);

  const readOnly = render(
    h(MessageItem, {
      message: commentMessage(),
      readOnly: true,
      onAddComment: () => {},
    })
  );
  assert.doesNotMatch(readOnly, /comment-add-btn/);
});
