/**
 * Component tests for `ChatStreamToggles` — the `[...] | [R] [T]` cluster in
 * the main-panel tab bar.
 *
 * Contracts verified here (see `decisions/0094-compact-stream-mode.md` and
 * REQ-063 / INV-078):
 *
 *   - The cluster renders the ellipsis (compact) toggle plus the remembered
 *     `[R]` / `[T]` toggles, separated by a divider;
 *   - The ellipsis reflects and flips `compact`;
 *   - While compact, the remembered `[R]` / `[T]` state is visually suppressed
 *     (forced inactive) but remains clickable;
 *   - A `[R]` / `[T]` click while compact flips that category AND turns compact
 *     off, because compact already forces the effective visibility off;
 *   - Outside compact, `[R]` / `[T]` clicks touch only their own callback.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ChatStreamToggles;

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ChatStreamToggles } = await loadModule("components/ChatStreamToggles.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

/** Lazily resolve `React.createElement` — React is loaded in the `before` hook. */
function h(...args) {
  return React.createElement(...args);
}

/**
 * Render the toggle cluster with recorded callback invocations.
 *
 * @param {object} props Component props.
 * @returns {Promise<object>} The render handle plus the recorded calls.
 */
async function renderToggles(props) {
  const calls = [];
  const handle = await renderComponent(
    h(ChatStreamToggles, {
      showReasoning: true,
      showToolCalls: true,
      compact: false,
      onToggleReasoning: (next) => calls.push(["reasoning", next]),
      onToggleTools: (next) => calls.push(["tools", next]),
      onToggleCompact: (next) => calls.push(["compact", next]),
      ...props,
    })
  );
  return { ...handle, calls };
}

function ellipsis(container) {
  return container.querySelector(".chat-stream-toggle.toggle-compact");
}

function reasoningButton(container) {
  return container.querySelector(".chat-stream-toggle.toggle-reasoning");
}

function toolsButton(container) {
  return container.querySelector(".chat-stream-toggle.toggle-tools");
}

test("renders the ellipsis, divider, and the remembered R/T toggles", async () => {
  const { container, unmount } = await renderToggles({
    showReasoning: true,
    showToolCalls: false,
    compact: false,
  });

  assert.ok(ellipsis(container));
  assert.ok(container.querySelector(".main-panel-tab-toggles-divider"));
  assert.ok(reasoningButton(container));
  assert.ok(toolsButton(container));

  assert.match(reasoningButton(container).className, /active/);
  assert.match(toolsButton(container).className, /inactive/);

  await unmount();
});

test("ellipsis click toggles compact via onToggleCompact and reflects active state", async () => {
  const { container, calls, unmount } = await renderToggles({ compact: false });
  await click(ellipsis(container));
  assert.deepEqual(calls, [["compact", true]]);

  await unmount();

  const active = await renderToggles({ compact: true });
  assert.match(ellipsis(active.container).className, /active/);
  await active.unmount();
});

test("while compact, R/T are forced inactive but stay clickable", async () => {
  const { container, unmount } = await renderToggles({
    showReasoning: true,
    showToolCalls: true,
    compact: true,
  });

  for (const btn of [reasoningButton(container), toolsButton(container)]) {
    assert.match(btn.className, /\binactive\b/);
    assert.doesNotMatch(btn.className, /(?<!in)active/);
    assert.equal(btn.getAttribute("aria-pressed"), "false");
    assert.equal(btn.hasAttribute("disabled"), false);
  }

  await unmount();
});

test("while compact, clicking R/T flips the category and turns compact off", async () => {
  const { container, calls, unmount } = await renderToggles({
    showReasoning: true,
    showToolCalls: true,
    compact: true,
  });

  await click(reasoningButton(container));
  assert.ok(calls.some((c) => c[0] === "reasoning" && c[1] === false));
  assert.ok(calls.some((c) => c[0] === "compact" && c[1] === false));

  await click(toolsButton(container));
  assert.ok(calls.some((c) => c[0] === "tools" && c[1] === false));
  assert.ok(calls.filter((c) => c[0] === "compact" && c[1] === false).length >= 1);

  await unmount();
});

test("outside compact, clicking R/T touches only its own callback", async () => {
  const { container, calls, unmount } = await renderToggles({ compact: false });

  await click(reasoningButton(container));
  await click(toolsButton(container));
  assert.deepEqual(calls, [
    ["reasoning", false],
    ["tools", false],
  ]);

  await unmount();
});

test("titles describe the compact state", async () => {
  const { container, unmount } = await renderToggles({ compact: true });
  assert.match(ellipsis(container).getAttribute("title"), /Compact stream mode on/);
  assert.match(
    reasoningButton(container).getAttribute("title"),
    /Compact mode is on/
  );
  await unmount();

  const off = await renderToggles({ compact: false });
  assert.match(ellipsis(off.container).getAttribute("title"), /Compact stream mode off/);
  await off.unmount();
});


test("REQ-068: the subagent toggle flips only its own callback", async () => {
  const { container, calls, unmount } = await renderToggles({
    showSubagents: true,
    onToggleSubagents: (next) => calls.push(["subagents", next]),
  });

  const btn = container.querySelector(".toggle-subagents");
  assert.ok(btn);
  assert.ok(btn.classList.contains("active"));

  await click(btn);
  assert.deepEqual(calls, [["subagents", false]]);
  await unmount();
});


test("REQ-068: the subagent toggle is absent without a handler", async () => {
  const { container, unmount } = await renderToggles({});
  assert.equal(container.querySelector(".toggle-subagents"), null);
  await unmount();
});


test("REQ-073: the daemon toggle reflects state and flips only its own callback", async () => {
  const { container, calls, unmount } = await renderToggles({
    showDaemons: true,
    onToggleDaemons: (next) => calls.push(["daemons", next]),
  });
  const button = container.querySelector(".chat-stream-toggle.toggle-daemons");
  assert.ok(button);
  assert.match(button.className, /active/);
  assert.equal(button.getAttribute("aria-pressed"), "true");
  assert.match(button.getAttribute("title"), /visible/);

  await click(button);
  assert.deepEqual(calls, [["daemons", false]]);
  await unmount();

  const hidden = await renderToggles({
    showDaemons: false,
    onToggleDaemons: (next) => calls.push(["daemons", next]),
  });
  const hiddenButton = hidden.container.querySelector(".chat-stream-toggle.toggle-daemons");
  assert.match(hiddenButton.className, /inactive/);
  assert.equal(hiddenButton.getAttribute("aria-pressed"), "false");
  assert.match(hiddenButton.getAttribute("title"), /hidden/);
  await hidden.unmount();
});


test("REQ-073: the daemon toggle is absent without a handler", async () => {
  const { container, unmount } = await renderToggles({});
  assert.equal(container.querySelector(".chat-stream-toggle.toggle-daemons"), null);
  await unmount();
});
