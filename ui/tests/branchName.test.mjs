/**
 * Contracts for the shared branch-name renderer (`BranchName` /
 * `CopyBranchButton`), which `knowledge/design.md` (`UI-001`, `UI-004`)
 * makes authoritative for every branch-name token in the GIT details tab.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, flush, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let BranchName;

function stubClipboard(writeText) {
  Object.defineProperty(globalThis.navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ BranchName } = await loadModule("components/BranchName.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  delete globalThis.navigator.clipboard;
});

test("plain variant renders the icon, monospace name and a copy action", async () => {
  const { container, unmount } = await renderComponent(
    React.createElement(BranchName, { name: "feature/ui-design-rules", title: "tooltip" })
  );

  const token = container.querySelector(".git-branch-token");
  assert.ok(token);
  assert.ok(token.querySelector("svg.git-branch-icon"));

  const name = token.querySelector(".git-branch-name");
  assert.equal(name?.textContent, "feature/ui-design-rules");
  assert.equal(name?.getAttribute("title"), "tooltip");

  const copyBtn = token.querySelector(".git-branch-copy-btn");
  assert.ok(copyBtn);
  assert.equal(copyBtn.getAttribute("type"), "button");
  assert.equal(copyBtn.getAttribute("aria-label"), "Copy branch name: feature/ui-design-rules");
  assert.equal(copyBtn.classList.contains("copied"), false);

  await unmount();
});

test("pill variant keeps the pill markup and supplied accessible name", async () => {
  const { container, unmount } = await renderComponent(
    React.createElement(BranchName, {
      name: "master",
      tone: "initial",
      label: "initial",
      title: "Initial branch configured when mounting this repository: master",
      ariaLabel: "Initial branch: master",
    })
  );

  const pill = container.querySelector(".git-branch-pill-initial");
  assert.ok(pill);
  assert.match(pill.textContent ?? "", /initial/);
  assert.match(pill.textContent ?? "", /master/);
  assert.equal(
    pill.getAttribute("title"),
    "Initial branch configured when mounting this repository: master"
  );
  assert.equal(pill.getAttribute("aria-label"), "Initial branch: master");
  assert.ok(pill.querySelector(".git-branch-pill-label"));
  assert.ok(pill.querySelector(".git-branch-pill-value"));
  assert.ok(pill.querySelector(".git-branch-copy-btn"));

  await unmount();
});

test("copy action writes the branch name and flips to the copied state", async () => {
  const copied = [];
  stubClipboard(async (text) => {
    copied.push(text);
  });

  const { container, unmount } = await renderComponent(
    React.createElement(BranchName, { name: "0077-ui-green-accent-color-scheme" })
  );

  const copyBtn = container.querySelector(".git-branch-copy-btn");
  assert.ok(copyBtn);
  await click(copyBtn);
  await flush(() => {});

  assert.deepEqual(copied, ["0077-ui-green-accent-color-scheme"]);
  assert.ok(copyBtn.classList.contains("copied"));
  assert.equal(copyBtn.getAttribute("title"), "Copied!");
  assert.equal(copyBtn.getAttribute("aria-label"), "Copied!");

  await unmount();
});

test("copy click inside a label does not activate the wrapped checkbox", async () => {
  const copied = [];
  stubClipboard(async (text) => {
    copied.push(text);
  });

  const { container, unmount } = await renderComponent(
    React.createElement(
      "label",
      { className: "git-push-branch-row" },
      React.createElement("input", { type: "checkbox" }),
      React.createElement(BranchName, { name: "feature/one" })
    )
  );

  const checkbox = container.querySelector("input[type=checkbox]");
  assert.equal(checkbox.checked, false);

  await click(container.querySelector(".git-branch-copy-btn"));
  await flush(() => {});

  assert.deepEqual(copied, ["feature/one"]);
  assert.equal(checkbox.checked, false);

  await unmount();
});

test("a blocked clipboard surfaces the failed state instead of failing silently", async () => {
  stubClipboard(async () => {
    throw new Error("clipboard unavailable");
  });

  const { container, unmount } = await renderComponent(
    React.createElement(BranchName, { name: "master" })
  );

  const copyBtn = container.querySelector(".git-branch-copy-btn");
  assert.ok(copyBtn);
  await click(copyBtn);
  await flush(() => {});

  assert.ok(copyBtn.classList.contains("failed"));
  assert.equal(copyBtn.classList.contains("copied"), false);
  assert.equal(copyBtn.getAttribute("title"), "Copy failed");
  assert.equal(copyBtn.getAttribute("aria-label"), "Copy failed");

  await unmount();
});
