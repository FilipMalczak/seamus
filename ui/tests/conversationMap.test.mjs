/**
 * Component tests for the focused-session ConversationMap.
 *
 * Verifies:
 *   - Strict gating: rendered ONLY when focusMode && isSessionView.
 *   - Editorial items: user/assistant messages, thread transitions, and comments.
 *   - Viewport synchronization: visible bubbles highlight matching map items.
 *   - Click & drag navigation across loaded and unloaded (around_id) targets.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ChatArea;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";

async function settleInAct(ms = 40) {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

class MockEventSource {
  constructor(url) {
    this.url = url;
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    queueMicrotask(() => this.onopen?.());
  }
  close() {}
}

function makeChatAreaProps(overrides = {}) {
  return {
    agentId: AGENT_ID,
    agentName: "Agent",
    sessionId: SESSION_ID,
    sessionName: "Session",
    sessionMode: "chat",
    sessionStatus: "AWAITING_USER",
    thread: { id: THREAD_ID, name: "Thread 1", is_open: true, mode: "chat" },
    isSessionView: true,
    focusMode: true,
    showReasoning: true,
    showToolCalls: true,
    showHealth: true,
    showDaemons: true,
    ...overrides,
  };
}

function stubFetch({ messagesPages, mapItems }) {
  const calls = [];
  globalThis.fetch = async (input) => {
    const url = String(input);
    calls.push(url);
    if (url.includes("/conversation-map")) {
      return new Response(JSON.stringify({ items: mapItems }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.includes("/messages")) {
      const parsed = new URL(url, "http://localhost");
      const aroundId = parsed.searchParams.get("around_id");
      const payload =
        aroundId && messagesPages.around?.[aroundId]
          ? messagesPages.around[aroundId]
          : messagesPages.initial;
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.includes("/artifact")) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  };
  return calls;
}

before(async () => {
  cleanupDom = setupClientDom();
  globalThis.EventSource = MockEventSource;
  React = (await import("react")).default;
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  document.body.innerHTML = "";
});

test("ConversationMap is hidden in non-focus mode and in single-thread focus view", async () => {
  const calls = stubFetch({
    messagesPages: {
      initial: {
        messages: [
          { id: "u1", role: "user", text: "Hello", timestamp: "2026-12-23T09:00:00Z" },
        ],
        total_bubbles: 1,
        has_more_before: false,
        has_more_after: false,
      },
    },
    mapItems: [
      {
        id: "u1",
        kind: "message",
        role: "user",
        label: "Hello",
        timestamp: "2026-12-23T09:00:00Z",
        target_bubble_id: "u1",
      },
    ],
  });

  // 1. Non-focus session view -> no map
  const standardView = await renderComponent(
    React.createElement(ChatArea, makeChatAreaProps({ focusMode: false, isSessionView: true }))
  );
  await settleInAct(180);
  assert.equal(standardView.container.querySelector('[data-testid="conversation-map"]'), null);
  await standardView.unmount();

  // 2. Focus single-thread view -> no map
  const threadView = await renderComponent(
    React.createElement(
      ChatArea,
      makeChatAreaProps({
        focusMode: true,
        isSessionView: false,
        thread: { id: THREAD_ID, name: "Thread 1", is_open: true, mode: "chat" },
      })
    )
  );
  await settleInAct(180);
  assert.equal(threadView.container.querySelector('[data-testid="conversation-map"]'), null);
  await threadView.unmount();

  assert.equal(calls.some((u) => u.includes("/conversation-map")), false);
});

test("ConversationMap renders in focus session view with messages, transitions, comments, and navigates across unloaded pages", async () => {
  const calls = stubFetch({
    messagesPages: {
      initial: {
        messages: [
          {
            id: "transition-t2",
            role: "system",
            text: "",
            timestamp: "2026-12-23T09:04:00Z",
            threadTransition: {
              threadId: "t2",
              threadName: "Implement map",
              mode: "act",
              modeLabel: "act",
            },
          },
          { id: "u2", role: "user", text: "Recent question", timestamp: "2026-12-23T09:05:00Z" },
          {
            id: "a2",
            role: "assistant",
            text: "Recent answer",
            timestamp: "2026-12-23T09:06:00Z",
            parts: [{ type: "text", id: "a2-text", content: "Recent answer" }],
          },
        ],
        total_bubbles: 4,
        has_more_before: true,
        has_more_after: false,
        oldest_bubble_id: "u2",
        newest_bubble_id: "a2-text",
      },
      around: {
        u1: {
          messages: [
            { id: "u1", role: "user", text: "Earlier question", timestamp: "2026-12-23T09:00:00Z" },
          ],
          total_bubbles: 4,
          has_more_before: false,
          has_more_after: true,
          oldest_bubble_id: "u1",
          newest_bubble_id: "u1",
        },
      },
    },
    mapItems: [
      {
        id: "u1",
        kind: "message",
        role: "user",
        label: "Earlier question",
        timestamp: "2026-12-23T09:00:00Z",
        target_bubble_id: "u1",
      },
      {
        id: "comment-c1",
        kind: "comment",
        label: "Check this step",
        timestamp: "2026-12-23T09:01:00Z",
        target_bubble_id: "u1",
      },
      {
        id: "transition-t2",
        kind: "thread_transition",
        label: "plan / execute",
        thread_id: "t2",
        thread_name: "Implement map",
        mode_label: "plan / execute",
        timestamp: "2026-12-23T09:04:00Z",
        target_bubble_id: "transition-t2",
      },
      {
        id: "u2",
        kind: "message",
        role: "user",
        label: "Recent question",
        timestamp: "2026-12-23T09:05:00Z",
        target_bubble_id: "u2",
      },
      {
        id: "a2-text",
        kind: "message",
        role: "assistant",
        label: "Recent answer",
        timestamp: "2026-12-23T09:06:00Z",
        target_bubble_id: "a2-text",
      },
    ],
  });

  const view = await renderComponent(
    React.createElement(ChatArea, makeChatAreaProps({ focusMode: true, isSessionView: true }))
  );
  await settleInAct(200);

  const mapEl = view.container.querySelector('[data-testid="conversation-map"]');
  assert.ok(mapEl, "Expected ConversationMap in focus session view");

  const buttons = Array.from(mapEl.querySelectorAll("button.conversation-map-item"));
  assert.equal(buttons.length, 5);
  assert.equal(buttons[0].getAttribute("data-map-kind"), "message");
  assert.equal(buttons[1].getAttribute("data-map-kind"), "comment");
  assert.equal(buttons[2].getAttribute("data-map-kind"), "thread_transition");
  assert.match(buttons[1].getAttribute("aria-label") || "", /Check this step/);
  assert.match(buttons[2].getAttribute("aria-label") || "", /plan \/ execute/);
  assert.doesNotMatch(buttons[2].getAttribute("aria-label") || "", /Implement map/);

  // Thread-switch separator is rendered in focus chat area without thread name/link
  const transitionSep = view.container.querySelector('[data-bubble-id="transition-t2"].thread-transition-separator');
  assert.ok(transitionSep, "Expected thread-transition separator in focus chat area");
  assert.equal(transitionSep.querySelector(".separator-link-btn"), null);
  assert.equal(transitionSep.querySelector(".separator-name"), null);
  assert.ok(transitionSep.querySelector(".badge-mode"));

  // Map message items use User/Bot icons instead of bars
  assert.equal(mapEl.querySelector(".conversation-map-bar"), null);
  assert.ok(buttons[0].querySelector(".conversation-map-role-icon"));
  assert.ok(buttons[4].querySelector(".conversation-map-role-icon"));
  assert.ok(buttons[2].querySelector(".conversation-map-icon"));

  // Assistant text part without artifacts preserves its part.id data-bubble-id for map sync
  const partBubble = view.container.querySelector('[data-bubble-id="a2-text"]');
  assert.ok(partBubble, "Expected assistant part bubble with data-bubble-id=a2-text");

  // Simulate viewport intersection on a2-text and verify map item lights up
  const vp = view.container.querySelector(".chat-viewport");
  assert.ok(vp);
  const track = mapEl.querySelector(".conversation-map-track");
  assert.ok(track);
  track.scrollTop = 0;
  track.getBoundingClientRect = () => ({ top: 0, bottom: 100, left: 0, right: 150, width: 150, height: 100 });
  buttons[4].getBoundingClientRect = () => ({ top: 240, bottom: 264, left: 0, right: 150, width: 150, height: 24 });

  vp.getBoundingClientRect = () => ({ top: 0, bottom: 500, left: 0, right: 500, width: 500, height: 500 });
  partBubble.getBoundingClientRect = () => ({ top: 100, bottom: 200, left: 0, right: 400, width: 400, height: 100 });
  vp.dispatchEvent(new window.Event("scroll"));
  await settleInAct(20);
  assert.ok(buttons[4].classList.contains("is-in-viewport"), "Expected a2-text map item to light up");
  assert.ok(track.scrollTop > 0, "Expected map track to auto-scroll to keep lit item visible");

  // Loaded item click scrolls into view without fetching around_id
  let scrolledId = null;
  const loadedNode = view.container.querySelector('[data-bubble-id="u2"]');
  assert.ok(loadedNode);
  loadedNode.scrollIntoView = () => {
    scrolledId = "u2";
  };
  await click(buttons[3]);
  assert.equal(scrolledId, "u2");

  // Clicking thread-switch item in map scrolls directly to the separator
  transitionSep.scrollIntoView = () => {
    scrolledId = "transition-t2";
  };
  await click(buttons[2]);
  assert.equal(scrolledId, "transition-t2");

  // Unloaded item click triggers around_id=u1 fetch and renders u1
  await click(buttons[0]);
  await settleInAct(80);
  assert.ok(
    calls.some((u) => u.includes("around_id=u1")),
    "Expected clicking unloaded map item to request around_id=u1"
  );
  assert.ok(view.container.querySelector('[data-bubble-id="u1"]'));

  // Map caption is removed and show/hide toggle collapses/expands the map
  assert.equal(mapEl.querySelector(".conversation-map-title"), null);
  const toggleBtn = mapEl.querySelector("button.conversation-map-toggle");
  assert.ok(toggleBtn, "Expected conversation map toggle button");
  assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");
  assert.equal(mapEl.classList.contains("is-open"), true);

  await click(toggleBtn);
  assert.equal(toggleBtn.getAttribute("aria-expanded"), "false");
  assert.equal(mapEl.classList.contains("is-closed"), true);
  assert.ok(mapEl.querySelector(".conversation-map-track"));
  assert.ok(mapEl.querySelector(".conversation-map-count"));
  assert.equal(mapEl.querySelector(".conversation-map-label"), null);
  assert.equal(localStorage.getItem("seamus.chat.conversationMapOpen"), "false");

  await click(toggleBtn);
  assert.equal(toggleBtn.getAttribute("aria-expanded"), "true");
  assert.equal(mapEl.classList.contains("is-open"), true);
  assert.ok(mapEl.querySelector(".conversation-map-track"));
  assert.equal(localStorage.getItem("seamus.chat.conversationMapOpen"), "true");

  // Border resize handle updates flexBasis via click-and-drag and hides when collapsed
  const resizeHandle = mapEl.querySelector(".panel-resize-handle");
  assert.ok(resizeHandle, "Expected map panel resize handle when open");
  assert.equal(mapEl.style.flexBasis, "156px");
  assert.equal(toggleBtn.querySelector(".panel-toggle-label")?.textContent, "MAP");

  await React.act(async () => {
    resizeHandle.dispatchEvent(new window.MouseEvent("mousedown", { bubbles: true, clientX: 500 }));
  });
  await React.act(async () => {
    window.dispatchEvent(new window.MouseEvent("mousemove", { bubbles: true, clientX: 550 }));
  });
  await React.act(async () => {
    window.dispatchEvent(new window.MouseEvent("mouseup", { bubbles: true, clientX: 550 }));
  });
  assert.equal(mapEl.style.flexBasis, "106px");
  assert.equal(toggleBtn.querySelector(".panel-toggle-label"), null);

  await React.act(async () => {
    resizeHandle.dispatchEvent(new window.MouseEvent("mousedown", { bubbles: true, clientX: 500 }));
  });
  await React.act(async () => {
    window.dispatchEvent(new window.MouseEvent("mousemove", { bubbles: true, clientX: 440 }));
  });
  await React.act(async () => {
    window.dispatchEvent(new window.MouseEvent("mouseup", { bubbles: true, clientX: 440 }));
  });
  assert.equal(mapEl.style.flexBasis, "166px");
  assert.equal(toggleBtn.querySelector(".panel-toggle-label")?.textContent, "MAP");
  assert.equal(localStorage.getItem("seamus.chat.conversationMapWidth"), "166");

  await React.act(async () => {
    resizeHandle.dispatchEvent(new window.MouseEvent("dblclick", { bubbles: true }));
  });
  assert.equal(mapEl.style.flexBasis, "156px");

  await click(toggleBtn);
  assert.equal(mapEl.querySelector(".panel-resize-handle"), null);
  assert.equal(mapEl.style.flexBasis, "");
  assert.ok(mapEl.querySelector(".conversation-map-count"), "Expected map entry count when collapsed");
  assert.ok(mapEl.querySelector(".conversation-map-track"), "Expected icon-only track when collapsed");
  assert.equal(mapEl.querySelector(".conversation-map-label"), null);
  const collapsedButtons = Array.from(mapEl.querySelectorAll("button.conversation-map-item"));
  assert.equal(collapsedButtons.length, 5);
  const u1Node = view.container.querySelector('[data-bubble-id="u1"]');
  assert.ok(u1Node);
  u1Node.getBoundingClientRect = () => ({ top: 100, bottom: 200, left: 0, right: 400, width: 400, height: 100 });
  vp.dispatchEvent(new window.Event("scroll"));
  await settleInAct(20);
  assert.ok(collapsedButtons[0].classList.contains("is-in-viewport"), "Expected lit-up icon when collapsed");

  await view.unmount();
});
