/**
 * Tests for the auto-growing chat composer.
 *
 * The composer used to be a fixed two-row box, so a long draft scrolled inside
 * two lines. It now grows with the draft up to a readable cap and only then
 * scrolls, and an explicit expand toggle raises that cap further.
 *
 * Two layers are covered:
 *
 *   - `REQ-059` — the pure geometry in `ui/src/utils/composer.ts`, which turns
 *     measurements into a border-box height and keeps the grow/scroll decision
 *     out of CSS;
 *   - `REQ-059` / `INV-072` — the wired-up `ChatArea` composer and its expand
 *     toggle, driven through a stubbed `fetch` exactly like
 *     `chatArea.test.mjs`.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ChatArea;
let composerUtils;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";

/** A silent SSE endpoint: these tests never need scripted AG-UI events. */
function installFetchStub() {
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    if (href.includes("/thread/") || href.includes("/stream")) {
      const body = new ReadableStream({
        start: (controller) => {
          init?.signal?.addEventListener("abort", () => {
            try {
              controller.close();
            } catch {
              // The stream may already be closed.
            }
          });
        },
      });
      return new Response(body, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    }
    if (href.includes("/artifact")) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
}

/**
 * Render the chat area with an open, idle thread.
 *
 * @param {object} [options] Render options.
 * @param {boolean} [options.isOpen] Whether the thread accepts new messages.
 * @returns {Promise<object>} The render handle.
 */
async function renderChatArea(options = {}) {
  installFetchStub();
  return renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "agent",
      sessionId: SESSION_ID,
      sessionName: "session",
      sessionStatus: "ACTIVE",
      thread: {
        id: THREAD_ID,
        name: "thread",
        created_at: "2026-01-01T00:00:00Z",
        last_touched_at: "2026-01-01T00:00:00Z",
        is_open: options.isOpen ?? true,
        status: "AWAITING_USER",
        mode: "chat",
        phase: null,
      },
    })
  );
}

/** The composer textarea. */
function composer(container) {
  return container.querySelector(".composer-textarea");
}

/** The expand toggle. */
function expandButton(container) {
  return container.querySelector(".composer-expand-btn");
}

/** Feed a fixed `scrollHeight` to the composer, as a real layout pass would. */
function setScrollHeight(element, height) {
  Object.defineProperty(element, "scrollHeight", {
    configurable: true,
    get: () => height,
  });
}

/** Give the composer an explicit, resolvable line box so measurements are stable. */
function fixMetrics(element) {
  element.style.fontSize = "14px";
  element.style.lineHeight = "20px";
  element.style.paddingTop = "6px";
  element.style.paddingBottom = "6px";
}

/**
 * Give the window enough height that the row caps, not the viewport ceiling,
 * decide the size. The ceiling itself is covered by the pure-geometry tests.
 */
function useTallWindow() {
  Object.defineProperty(window, "innerHeight", {
    configurable: true,
    value: 8000,
  });
}

/** The inline height the hook applied, in px. */
function appliedHeight(element) {
  assert.match(element.style.height, /^\d+(\.\d+)?px$/, "expected an inline height");
  return Number.parseFloat(element.style.height);
}

/** One row of text plus the field's vertical padding. */
const ROW = 20;
const VERTICAL_PADDING = 12;

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
  composerUtils = await loadModule("utils/composer.ts");
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  // Composer drafts are persisted in jsdom's shared sessionStorage.
  sessionStorage.clear();
});

// ---------------------------------------------------------------------------
// Pure geometry
// ---------------------------------------------------------------------------

test("REQ-059: parseCssPixels accepts absolute px lengths and rejects everything else", () => {
  const { parseCssPixels } = composerUtils;

  assert.equal(parseCssPixels("12px"), 12);
  assert.equal(parseCssPixels("0px"), 0);
  assert.equal(parseCssPixels("-3.5px"), -3.5);
  assert.equal(parseCssPixels(" 8px "), 8);

  // Unitless multipliers, keywords, and other units must not be read as px.
  assert.equal(parseCssPixels("1.4"), null);
  assert.equal(parseCssPixels("normal"), null);
  assert.equal(parseCssPixels("medium"), null);
  assert.equal(parseCssPixels("1rem"), null);
  assert.equal(parseCssPixels(""), null);
  assert.equal(parseCssPixels(null), null);
  assert.equal(parseCssPixels(undefined), null);
});

test("REQ-059: a short draft holds the composer at its two-row minimum", () => {
  const { planComposerHeight } = composerUtils;

  const height = planComposerHeight(
    {
      scrollHeight: ROW + VERTICAL_PADDING,
      lineHeight: ROW,
      paddingTop: 6,
      paddingBottom: 6,
      borderTop: 0,
      borderBottom: 0,
    },
    { min: 2, max: 10 }
  );

  assert.equal(height, 2 * ROW + VERTICAL_PADDING);
});

test("REQ-059: a growing draft raises the composer one row at a time", () => {
  const { planComposerHeight } = composerUtils;
  // `scrollHeight` includes the vertical padding, exactly as browsers report it.
  const metrics = (rows) => ({
    scrollHeight: scrollHeightForLines(rows),
    lineHeight: ROW,
    paddingTop: 6,
    paddingBottom: 6,
    borderTop: 0,
    borderBottom: 0,
  });

  // 4 lines of content → 4 rows worth of border-box height.
  assert.equal(planComposerHeight(metrics(4), { min: 2, max: 10 }), 4 * ROW + VERTICAL_PADDING);
  assert.equal(planComposerHeight(metrics(9), { min: 2, max: 10 }), 9 * ROW + VERTICAL_PADDING);
});

test("REQ-059: content past the row cap stops growing so the field scrolls", () => {
  const { planComposerHeight } = composerUtils;

  const height = planComposerHeight(
    {
      // Far taller than the cap, as `scrollHeight` reports for a long draft.
      scrollHeight: 400,
      lineHeight: ROW,
      paddingTop: 6,
      paddingBottom: 6,
      borderTop: 0,
      borderBottom: 0,
    },
    { min: 2, max: 10 }
  );

  assert.equal(height, 10 * ROW + VERTICAL_PADDING);
});

test("REQ-059: the expanded bounds raise both the floor and the cap", () => {
  const { planComposerHeight, COMPOSER_COLLAPSED_ROWS, COMPOSER_EXPANDED_ROWS } =
    composerUtils;
  const metrics = (rows) => ({
    scrollHeight: scrollHeightForLines(rows),
    lineHeight: ROW,
    paddingTop: 6,
    paddingBottom: 6,
    borderTop: 0,
    borderBottom: 0,
  });

  assert.ok(COMPOSER_EXPANDED_ROWS.min > COMPOSER_COLLAPSED_ROWS.min);
  assert.ok(COMPOSER_EXPANDED_ROWS.max > COMPOSER_COLLAPSED_ROWS.max);

  // A single-line draft still fills the expanded floor, so toggling is visible.
  assert.equal(
    planComposerHeight(metrics(1), COMPOSER_EXPANDED_ROWS),
    COMPOSER_EXPANDED_ROWS.min * ROW + VERTICAL_PADDING
  );
  // The expanded cap is genuinely larger than the collapsed cap.
  assert.equal(
    planComposerHeight(metrics(400), COMPOSER_EXPANDED_ROWS),
    COMPOSER_EXPANDED_ROWS.max * ROW + VERTICAL_PADDING
  );
});

test("REQ-059: the window-height ceiling wins over a taller row cap", () => {
  const { planComposerHeight, COMPOSER_EXPANDED_ROWS } = composerUtils;

  const height = planComposerHeight(
    {
      scrollHeight: 900,
      lineHeight: ROW,
      paddingTop: 6,
      paddingBottom: 6,
      borderTop: 0,
      borderBottom: 0,
    },
    COMPOSER_EXPANDED_ROWS,
    { availableHeight: 300 }
  );

  assert.equal(height, 300);
});

test("REQ-059: the window-height ceiling never collapses the composer below its floor", () => {
  const { planComposerHeight } = composerUtils;

  const height = planComposerHeight(
    {
      scrollHeight: 900,
      lineHeight: ROW,
      paddingTop: 6,
      paddingBottom: 6,
      borderTop: 0,
      borderBottom: 0,
    },
    { min: 10, max: 24 },
    { availableHeight: 20 }
  );

  assert.equal(height, 10 * ROW + VERTICAL_PADDING);
});

test("REQ-059: unusable metrics defer to the stylesheet instead of guessing a height", () => {
  const { planComposerHeight } = composerUtils;
  const base = {
    scrollHeight: 100,
    lineHeight: ROW,
    paddingTop: 6,
    paddingBottom: 6,
    borderTop: 0,
    borderBottom: 0,
  };

  // No layout engine: `scrollHeight` is 0 for a detached or hidden textarea.
  assert.equal(planComposerHeight({ ...base, scrollHeight: 0 }, { min: 2, max: 10 }), null);
  // No resolvable line height.
  assert.equal(planComposerHeight({ ...base, lineHeight: 0 }, { min: 2, max: 10 }), null);
  // Inverted bounds are a programming error, not a size.
  assert.equal(planComposerHeight(base, { min: 10, max: 2 }), null);
});

test("REQ-059: measureComposerMetrics reports null when the element has no layout", () => {
  const { measureComposerMetrics } = composerUtils;

  const element = document.createElement("textarea");
  fixMetrics(element);
  setScrollHeight(element, 0);

  assert.equal(measureComposerMetrics(element), null);
});

test("REQ-059: measureComposerMetrics reads the resolved line box and padding", () => {
  const { measureComposerMetrics } = composerUtils;

  const element = document.createElement("textarea");
  fixMetrics(element);
  setScrollHeight(element, 65);

  const metrics = measureComposerMetrics(element);
  assert.ok(metrics, "expected metrics for a laid-out textarea");
  assert.equal(metrics.lineHeight, ROW);
  assert.equal(metrics.paddingTop, 6);
  assert.equal(metrics.paddingBottom, 6);
  assert.equal(metrics.scrollHeight, 65);
});

// ---------------------------------------------------------------------------
// Wired-up composer
// ---------------------------------------------------------------------------

/**
 * The `scrollHeight` a browser reports for a draft of `lines` wrapped rows:
 * the content box plus the vertical padding.
 */
function scrollHeightForLines(lines) {
  return lines * ROW + VERTICAL_PADDING;
}

test("REQ-059: the composer grows in place instead of staying at two rows", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();

  // A draft long enough to need more than the two-row minimum.
  setScrollHeight(field, scrollHeightForLines(6));
  await type(field, "line 1\nline 2\nline 3\nline 4\nline 5\nline 6");

  assert.equal(appliedHeight(field), scrollHeightForLines(6));

  await unmount();
});

test("INV-072: the composer stops growing at its row cap and scrolls the rest", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();

  // 40 lines of content: far past the collapsed cap.
  setScrollHeight(field, scrollHeightForLines(40));
  await type(field, "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\nk\nl\nm\nn\no\np");

  const { COMPOSER_COLLAPSED_ROWS } = composerUtils;
  assert.equal(
    appliedHeight(field),
    COMPOSER_COLLAPSED_ROWS.max * ROW + VERTICAL_PADDING,
    "the field must cap out instead of pushing the transcript off screen"
  );

  await unmount();
});

test("INV-072: the composer shrinks back when the draft is cleared", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();

  setScrollHeight(field, scrollHeightForLines(8));
  await type(field, "a\nb\nc\nd\ne\nf\ng\nh");
  assert.equal(appliedHeight(field), scrollHeightForLines(8));

  // Everything is deleted: the field must release the height, not stay tall.
  setScrollHeight(field, scrollHeightForLines(1));
  await type(field, "");

  assert.equal(appliedHeight(field), 2 * ROW + VERTICAL_PADDING);

  await unmount();
});

test("REQ-059: without a layout engine the composer leaves sizing to the stylesheet", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();
  // jsdom has no layout pass, so `scrollHeight` is 0 for every element.
  setScrollHeight(field, 0);

  await type(field, "hello");

  assert.equal(field.style.height, "", "no inline height is invented without measurements");

  await unmount();
});

test("REQ-059: the expand toggle is offered for an open thread", async () => {
  const { container, unmount } = await renderChatArea();

  const toggle = expandButton(container);
  assert.ok(toggle, "expected an expand toggle in the composer");
  assert.equal(toggle.disabled, false);
  assert.equal(toggle.getAttribute("aria-pressed"), "false");
  assert.equal(toggle.getAttribute("title"), "Expand the composer for a long draft");

  await unmount();
});

test("REQ-059: the expand toggle follows the composer's own disabled state", async () => {
  const { container, unmount } = await renderChatArea({ isOpen: false });

  assert.equal(composer(container).disabled, true);
  assert.equal(
    expandButton(container).disabled,
    true,
    "a closed thread cannot be resized around a disabled draft field"
  );

  await unmount();
});

test("INV-072: the expand toggle raises the composer floor and reports its state", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();
  const { COMPOSER_COLLAPSED_ROWS, COMPOSER_EXPANDED_ROWS } = composerUtils;

  // A short draft sits at the collapsed floor.
  setScrollHeight(field, scrollHeightForLines(1));
  await type(field, "short draft");
  assert.equal(appliedHeight(field), COMPOSER_COLLAPSED_ROWS.min * ROW + VERTICAL_PADDING);

  await click(expandButton(container));

  // Expanding enlarges the same short draft on its own.
  assert.equal(appliedHeight(field), COMPOSER_EXPANDED_ROWS.min * ROW + VERTICAL_PADDING);
  assert.equal(expandButton(container).getAttribute("aria-pressed"), "true");
  assert.equal(
    expandButton(container).getAttribute("title"),
    "Collapse the composer to its normal size"
  );

  // Collapsing restores the normal bounds.
  await click(expandButton(container));
  assert.equal(appliedHeight(field), COMPOSER_COLLAPSED_ROWS.min * ROW + VERTICAL_PADDING);
  assert.equal(expandButton(container).getAttribute("aria-pressed"), "false");

  await unmount();
});

test("INV-072: the expanded composer still caps out, and higher than the collapsed one", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();
  const { COMPOSER_COLLAPSED_ROWS, COMPOSER_EXPANDED_ROWS } = composerUtils;

  setScrollHeight(field, scrollHeightForLines(60));
  await type(field, "a\nb\nc");
  const collapsedCap = appliedHeight(field);
  assert.equal(collapsedCap, COMPOSER_COLLAPSED_ROWS.max * ROW + VERTICAL_PADDING);

  await click(expandButton(container));

  assert.equal(appliedHeight(field), COMPOSER_EXPANDED_ROWS.max * ROW + VERTICAL_PADDING);
  assert.ok(appliedHeight(field) > collapsedCap);

  await unmount();
});

test("REQ-059: the expand state survives a draft edit", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();
  const { COMPOSER_EXPANDED_ROWS } = composerUtils;

  await click(expandButton(container));

  setScrollHeight(field, scrollHeightForLines(3));
  await type(field, "still expanded");

  assert.equal(appliedHeight(field), COMPOSER_EXPANDED_ROWS.min * ROW + VERTICAL_PADDING);
  assert.equal(expandButton(container).getAttribute("aria-pressed"), "true");

  await unmount();
});

test("INV-072: a width change re-plans the height for the same draft", async () => {
  // The sidebar split is draggable, so a narrower field wraps the same draft
  // onto more rows without any window resize. The harness stub drops observer
  // callbacks, so a controllable observer is installed for this case.
  const originalResizeObserver = globalThis.ResizeObserver;
  const callbacks = [];
  globalThis.ResizeObserver = class {
    constructor(callback) {
      callbacks.push(callback);
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  };

  try {
    const { container, unmount } = await renderChatArea();
    const field = composer(container);
    fixMetrics(field);
    useTallWindow();

    let width = 600;
    Object.defineProperty(field, "clientWidth", {
      configurable: true,
      get: () => width,
    });
    setScrollHeight(field, scrollHeightForLines(2));
    await type(field, "a draft that wraps");
    assert.equal(appliedHeight(field), 2 * ROW + VERTICAL_PADDING);

    // The split is dragged: the field narrows and the draft needs two more rows.
    width = 300;
    setScrollHeight(field, scrollHeightForLines(4));
    const { act } = await import("react");
    await act(async () => {
      for (const callback of callbacks) callback();
    });

    assert.equal(
      appliedHeight(field),
      scrollHeightForLines(4),
      "the field must re-wrap and grow when the split narrows it"
    );

    await unmount();
  } finally {
    globalThis.ResizeObserver = originalResizeObserver;
  }
});

test("REQ-059: a sent message collapses the composer back to its two-row floor", async () => {
  const { container, unmount } = await renderChatArea();
  const field = composer(container);
  fixMetrics(field);
  useTallWindow();

  setScrollHeight(field, scrollHeightForLines(7));
  await type(field, "a\nb\nc\nd\ne\nf\ng");
  assert.equal(appliedHeight(field), scrollHeightForLines(7));

  // Submitting clears the draft; the field must return to its resting height.
  // `scrollHeight` is restubbed before the click so the layout effect that the
  // clearing render triggers already sees the collapsed content.
  setScrollHeight(field, scrollHeightForLines(1));
  await click(container.querySelector(".composer-send-btn"));

  assert.equal(field.value, "", "the draft is cleared on submit");
  assert.equal(appliedHeight(field), 2 * ROW + VERTICAL_PADDING);

  await unmount();
});
