/**
 * Interactive clipboard copy tests for text and reasoning bubbles in `MessageItem`.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { click, flush, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let MessageItem;

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ MessageItem } = await loadModule("components/MessageItem.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

test("clicking copy button copies raw markdown for text and reasoning bubbles", async () => {
  const copied = [];
  Object.defineProperty(globalThis.navigator, "clipboard", {
    configurable: true,
    value: {
      writeText: async (text) => {
        copied.push(text);
      },
    },
  });

  const rawReasoning = "## Plan\n- step *one*\n- step `two`";
  const rawText = "# Result\n\n**Bold** and [link](https://example.com).";

  const { container, unmount } = await renderComponent(
    React.createElement(MessageItem, {
      message: {
        id: "a-copy-1",
        role: "assistant",
        text: "",
        timestamp: "2026-01-02T03:04:05.000Z",
        parts: [
          { type: "reasoning", id: "r-1", content: rawReasoning },
          { type: "text", id: "t-1", content: rawText },
        ],
      },
      onBranch: () => {},
    })
  );

  const buttons = container.querySelectorAll(".bubble-copy-btn");
  assert.equal(buttons.length, 2);

  // Copy button is placed immediately to the left of each timestamp
  assert.equal(buttons[0].nextElementSibling?.className, "part-timestamp");
  assert.equal(buttons[1].nextElementSibling?.className, "bubble-timestamp");

  await click(buttons[0]);
  await flush(() => {});
  assert.equal(copied[0], rawReasoning);
  assert.ok(buttons[0].classList.contains("copied"));
  // Clicking copy in the reasoning header must not toggle the reasoning card open
  assert.equal(container.querySelector(".reasoning-card-body"), null);

  await click(buttons[1]);
  await flush(() => {});
  assert.equal(copied[1], rawText);
  assert.ok(buttons[1].classList.contains("copied"));

  await unmount();
});
