/** @fileoverview Interaction tests for the focused conversation map. */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ConversationMap;
let shouldShowConversationMap;

const items = [
  { id: "u1", targetId: "u1", kind: "message", label: "User message 1" },
  { id: "transition-t2", targetId: "u2", kind: "transition", label: "Thread switch: Follow-up" },
  { id: "comment-c1", targetId: "u1", kind: "comment", label: "Comment marker" },
  { id: "u2", targetId: "u2", kind: "message", label: "User message 2" },
];

before(async () => {
  ({ cleanup: cleanupDom } = setupClientDom());
  React = (await import("react")).default;
  globalThis.fetch = async () => new Response(JSON.stringify({ items, total_bubbles: 4 }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
  ({ ConversationMap, shouldShowConversationMap } = await loadModule("components/ConversationMap.tsx"));
});

after(async () => {
  cleanupDom?.();
  await cleanupModules();
});

test("conversation map gating is limited to focused session chat", () => {
  assert.equal(shouldShowConversationMap(true, true, "chat"), true);
  assert.equal(shouldShowConversationMap(false, true, "chat"), false);
  assert.equal(shouldShowConversationMap(true, false, "chat"), false);
  assert.equal(shouldShowConversationMap(true, true, "inspector"), false);
});

test("conversation map renders markers, tracks viewport, and navigates by stable bubble ID", async () => {
  const navigated = [];
  const view = await renderComponent(React.createElement(ConversationMap, {
    agentId: "agent",
    sessionId: "session",
    viewport: { firstBubbleId: "u1", lastBubbleId: "u2" },
    onNavigate: (targetId) => navigated.push(targetId),
  }));
  try {
    await new Promise((resolve) => setTimeout(resolve, 0));
    const buttons = [...view.container.querySelectorAll("button")];
    assert.equal(buttons.length, 4);
    assert.match(buttons[1].getAttribute("aria-label"), /Thread switch/);
    assert.match(buttons[2].getAttribute("aria-label"), /Comment marker/);
    buttons[1].click();
    assert.deepEqual(navigated, ["u2"]);
    buttons[2].click();
    assert.deepEqual(navigated, ["u2", "u1"]);

    const track = view.container.querySelector(".conversation-map-track");
    track.getBoundingClientRect = () => ({ top: 0, height: 100, bottom: 100, left: 0, right: 10, width: 10, x: 0, y: 0, toJSON() {} });
    track.setPointerCapture = () => {};
    track.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, button: 0, clientY: 90 }));
    assert.equal(navigated.at(-1), "u2");
    assert.ok(view.container.querySelector(".conversation-map-viewport"));
  } finally {
    await view.unmount();
  }
});
