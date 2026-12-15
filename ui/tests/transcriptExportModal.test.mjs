/**
 * Component tests for `TranscriptExportModal` — the session transcript export.
 *
 * The modal is the only surface for REQ-072: the transcript is rendered by the
 * backend (the client keeps only a bubble window, so it cannot assemble a full
 * session), which makes the client contract purely:
 *
 *   - the selected preset and flags are sent as query parameters;
 *   - the returned Markdown is shown verbatim in a read-only textarea;
 *   - Copy writes exactly that text and confirms it;
 *   - Download writes a `.md` file;
 *   - a failed request surfaces the backend's detail instead of an empty box.
 */


import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";


import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";


let cleanupDom;
let React;
let TranscriptExportModal;


const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const MARKDOWN = "# User\n\nhello\n";


/**
 * Install a `fetch` stub that serves the transcript endpoint.
 *
 * @param {object} options Stub options.
 * @returns {object} Recorded calls plus the clipboard writes.
 */
function installFetchStub(options = {}) {
  const calls = [];
  const clipboard = [];
  globalThis.fetch = async (url) => {
    calls.push(String(url));
    if (options.status && options.status !== 200) {
      return new Response(JSON.stringify({ detail: options.detail ?? "boom" }), {
        status: options.status,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(options.markdown ?? MARKDOWN, {
      status: 200,
      headers: { "Content-Type": "text/markdown; charset=utf-8" },
    });
  };
  Object.defineProperty(globalThis.navigator, "clipboard", {
    value: {
      writeText: async (text) => {
        clipboard.push(text);
      },
    },
    configurable: true,
    writable: true,
  });
  return { calls, clipboard };
}


/**
 * Render the modal.
 *
 * @param {object} options Render options.
 * @returns {Promise<object>} The render handle plus stubs.
 */
async function renderModal(options = {}) {
  const stub = installFetchStub(options);
  const handle = await renderComponent(
    React.createElement(TranscriptExportModal, {
      agentId: AGENT_ID,
      sessionId: SESSION_ID,
      sessionName: options.sessionName ?? "demo-session",
      onClose: options.onClose ?? (() => {}),
    })
  );
  return { ...handle, ...stub };
}


/** Flush the promise-driven render updates. */
async function settle() {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
}


before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ TranscriptExportModal } = await loadModule("components/TranscriptExportModal.tsx"));
});


after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});


beforeEach(() => {
  globalThis.localStorage.clear();
  globalThis.fetch = async () => new Response("", { status: 200 });
});


test("REQ-072: the modal offers the four presets and renders returned Markdown", async () => {
  const { container, unmount, calls } = await renderModal();

  const triggers = container.querySelectorAll("[data-testid^='transcript-preset-']");
  assert.deepEqual(
    Array.from(triggers).map((node) => node.dataset.testid),
    [
      "transcript-preset-pr",
      "transcript-preset-showcase",
      "transcript-preset-audit",
      "transcript-preset-minimal",
    ]
  );

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();

  const output = container.querySelector("[data-testid='transcript-output']");
  assert.equal(output.value, MARKDOWN);
  assert.equal(output.getAttribute("readonly"), "");
  assert.equal(calls.length, 1);
  assert.match(calls[0], /\/session\/.*\/transcript\?/);
  // PR is the default preset, with its own 1k length cap.
  assert.match(calls[0], /preset=pr/);
  assert.match(calls[0], /max_message_chars=1000/);

  await unmount();
});


test("REQ-072: the PR default disables metadata and keeps event categories", async () => {
  const { container, unmount, calls } = await renderModal();

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();

  assert.match(calls[0], /include_errors=true/);
  assert.match(calls[0], /include_synthetic=true/);
  assert.match(calls[0], /include_inference_stopped=true/);
  assert.match(calls[0], /include_supervisory=true/);
  assert.match(calls[0], /include_health=false/);
  assert.match(calls[0], /include_header=false/);
  assert.match(calls[0], /include_artifacts=false/);
  assert.match(calls[0], /include_hidden_summaries=false/);
  assert.match(calls[0], /include_rewound=false/);
  assert.match(calls[0], /include_reasoning=false/);
  assert.match(calls[0], /include_tool_calls=false/);
  assert.match(calls[0], /include_timestamps=false/);

  await unmount();
});


test("REQ-072: switching to Full audit requests the audit preset and lifts the length cap", async () => {
  const { container, unmount, calls } = await renderModal();


  await click(container.querySelector("[data-testid='transcript-preset-audit']"));
  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();


  assert.match(calls[0], /preset=audit/);
  assert.match(calls[0], /max_message_chars=0/);
  assert.match(calls[0], /include_reasoning=true/);
  assert.match(calls[0], /include_health=true/);


  await unmount();
});


test("REQ-072: switching presets resets every flag instead of merging", async () => {
  const { container, unmount, calls } = await renderModal();


  await click(container.querySelector("[data-testid='transcript-preset-audit']"));
  await click(container.querySelector("[data-testid='transcript-preset-pr']"));
  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();


  // `pr` disables what `audit` turned on, so the switch must clear it.
  assert.match(calls[0], /preset=pr/);
  assert.match(calls[0], /include_reasoning=false/);
  assert.match(calls[0], /include_timestamps=false/);
  assert.match(calls[0], /include_health=false/);


  await unmount();
});


test("REQ-072: the length cap is editable and overrides the preset value", async () => {
  const { container, unmount, calls } = await renderModal();


  const presetRow = container.querySelector(".transcript-preset-row");
  await click(presetRow.querySelector("button:last-child"));
  await settle();
  const field = container.querySelector(".transcript-max-chars");
  assert.equal(field.value, "1000");


  const { act } = await import("react");
  const setValue = Object.getOwnPropertyDescriptor(
    globalThis.window.HTMLInputElement.prototype,
    "value"
  ).set;
  await act(async () => {
    setValue.call(field, "250");
    field.dispatchEvent(new globalThis.window.Event("input", { bubbles: true }));
  });


  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  assert.match(calls[0], /max_message_chars=250/);


  await unmount();
});


test("REQ-072: Copy writes the transcript and confirms it", async () => {
  const { container, unmount, clipboard } = await renderModal();


  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  await click(container.querySelector("[data-testid='transcript-copy']"));
  await settle();


  assert.deepEqual(clipboard, [MARKDOWN]);
  assert.match(
    container.querySelector("[data-testid='transcript-copy']").textContent,
    /Copied/
  );


  await unmount();
});


test("REQ-072: Download writes the Markdown as a .md file", async () => {
  const { container, unmount } = await renderModal();


  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();


  const downloads = [];
  const anchorProto = globalThis.window.HTMLAnchorElement.prototype;
  const originalClick = anchorProto.click;
  const originalCreate = globalThis.URL.createObjectURL;
  globalThis.URL.createObjectURL = () => "blob:transcript";
  anchorProto.click = function click() {
    downloads.push({ download: this.download, href: this.href });
  };
  try {
    await click(container.querySelector("[data-testid='transcript-download']"));
  } finally {
    anchorProto.click = originalClick;
    globalThis.URL.createObjectURL = originalCreate;
  }


  assert.equal(downloads.length, 1);
  assert.equal(downloads[0].download, "demo-session-transcript.md");
  assert.equal(downloads[0].href, "blob:transcript");


  await unmount();
});


test("REQ-072: a failed request surfaces the backend detail", async () => {
  const { container, unmount } = await renderModal({
    status: 400,
    detail: "Unknown transcript preset: nope",
  });


  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();


  const error = container.querySelector("[data-testid='transcript-error']");
  assert.ok(error, "expected an error line");
  assert.match(error.textContent, /Unknown transcript preset: nope/);
  assert.equal(container.querySelector("[data-testid='transcript-copy']").disabled, true);


  await unmount();
});


test("REQ-072: the modal closes on backdrop click but not on panel click", async () => {
  let closed = 0;
  const { container, unmount } = await renderModal({ onClose: () => (closed += 1) });


  const panel = container.querySelector("[data-testid='transcript-modal']");
  await click(panel);
  assert.equal(closed, 0);


  await click(panel.parentElement);
  assert.equal(closed, 1);


  await unmount();
});


/**
 * Find a transcript flag checkbox by its visible label.
 *
 * @param {object} container Render container.
 * @param {string} label Flag label text.
 * @returns {object|undefined} The matching checkbox input.
 */
function flagCheckbox(container, label) {
  const rows = Array.from(container.querySelectorAll(".transcript-option-row"));
  const row = rows.find((node) => node.textContent.trim() === label);
  return row?.querySelector("input");
}


test("REQ-073: daemon answers are an exportable flag, off in PR and Minimal", async () => {
  const { container, unmount, calls } = await renderModal();

  const optionsToggle = Array.from(container.querySelectorAll("button")).find(
    (node) => node.textContent.trim() === "Options"
  );
  await click(optionsToggle);
  await settle();

  // PR is the default preset and excludes daemon answers.
  const daemonFlag = flagCheckbox(container, "Daemon answers");
  assert.ok(daemonFlag, "expected a Daemon answers flag");
  assert.equal(daemonFlag.checked, false);

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  assert.match(calls[0], /include_daemons=false/);

  // Showcase keeps them and the flag round-trips as a query parameter.
  await click(container.querySelector("[data-testid='transcript-preset-showcase']"));
  await settle();
  assert.equal(flagCheckbox(container, "Daemon answers").checked, true);

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  assert.match(calls[1], /preset=showcase/);
  assert.match(calls[1], /include_daemons=true/);

  await click(container.querySelector("[data-testid='transcript-preset-minimal']"));
  await settle();
  assert.equal(flagCheckbox(container, "Daemon answers").checked, false);

  await unmount();
});


test("REQ-080: user comments are an exportable flag, off in Minimal only", async () => {
  const { container, unmount, calls } = await renderModal();

  const optionsToggle = Array.from(container.querySelectorAll("button")).find(
    (node) => node.textContent.trim() === "Options"
  );
  await click(optionsToggle);
  await settle();

  // PR is the default preset and keeps user comments.
  const commentFlag = flagCheckbox(container, "User comments");
  assert.ok(commentFlag, "expected a User comments flag");
  assert.equal(commentFlag.checked, true);

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  assert.match(calls[0], /include_comments=true/);

  await click(container.querySelector("[data-testid='transcript-preset-minimal']"));
  await settle();
  assert.equal(flagCheckbox(container, "User comments").checked, false);

  await click(container.querySelector("[data-testid='transcript-generate']"));
  await settle();
  assert.match(calls[1], /preset=minimal/);
  assert.match(calls[1], /include_comments=false/);

  await unmount();
});
