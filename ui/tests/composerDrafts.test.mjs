/**
 * Component tests for per-entity composer drafts (`REQ-068` / `INV-083`).
 *
 * `ChatArea` used to keep one global `inputText`, so text typed for session A
 * leaked into session B and was lost on the way back. Drafts now live in
 * browser `sessionStorage`, keyed by a "draft space": the session view and the
 * session's open thread share `session:<id>`, closed threads get
 * `thread:<id>`.
 *
 * The component is driven through a stubbed `fetch` exactly like
 * `chatArea.test.mjs`, so the real `useThreadStream` hook runs.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ChatArea;
let composerDraft;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const SESSION_B_ID = "55555555-5555-4555-8555-555555555555";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";
const THREAD_B_ID = "44444444-4444-4444-8444-444444444444";

/** A silent SSE endpoint: drafts do not depend on streamed events. */
function installFetchStub(options = {}) {
  const calls = [];

  globalThis.fetch = async (url, init) => {
    const href = String(url);
    calls.push({ url: href, init });

    if (href.includes("/messages")) {
      return new Response(
        JSON.stringify({ messages: [], has_more_before: false }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (href.includes("/artifact")) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href.includes("/input")) {
      if (options.inputStatus && options.inputStatus !== 200) {
        return new Response(JSON.stringify({ detail: "dispatch failed" }), {
          status: options.inputStatus,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({ status: "AWAITING_LLM", thread_id: THREAD_ID }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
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

    return new Response("{}", {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  return { calls };
}

/** Flush pending promises and effects inside `act`. */
async function settle() {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
}

/** Build the `ChatArea` element for the given thread context. */
function chatAreaElement(options = {}) {
  return React.createElement(ChatArea, {
    agentId: AGENT_ID,
    agentName: "agent",
    sessionId: options.sessionId ?? SESSION_ID,
    sessionName: "session",
    sessionStatus: "ACTIVE",
    thread: {
      id: options.threadId ?? THREAD_ID,
      name: "thread",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      is_open: options.isOpen ?? true,
      status: "AWAITING_USER",
      mode: "chat",
      phase: null,
    },
    isSessionView: options.isSessionView ?? false,
    showReasoning: true,
    showToolCalls: true,
  });
}

/** The composer textarea. */
function composer(container) {
  return container.querySelector(".composer-textarea");
}

/** The send button. */
function sendButton(container) {
  return container.querySelector(".composer-send-btn");
}

/** The storage key the session view and its open thread share. */
const SESSION_KEY = `seamus.draft.session:${SESSION_ID}`;

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
  composerDraft = await loadModule("utils/composerDraft.ts");
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  globalThis.alert = () => {};
});

test("INV-083: the draft space is session-scoped for session views and open threads", () => {
  const base = {
    sessionId: SESSION_ID,
    threadId: THREAD_ID,
    threadIsOpen: true,
    isSessionView: false,
  };

  assert.equal(composerDraft.composerDraftKey(base), SESSION_KEY);
  assert.equal(
    composerDraft.composerDraftKey({ ...base, isSessionView: true }),
    SESSION_KEY,
    "the session view shares the open thread's draft space"
  );
  assert.equal(
    composerDraft.composerDraftKey({ ...base, threadId: null }),
    SESSION_KEY,
    "a session without threads still has a space"
  );
  assert.equal(
    composerDraft.composerDraftKey({ ...base, threadIsOpen: false }),
    `seamus.draft.thread:${THREAD_ID}`,
    "a closed thread gets its own space"
  );
  assert.equal(
    composerDraft.composerDraftKey({ ...base, isSessionView: true, threadIsOpen: false }),
    SESSION_KEY,
    "the session view never leaks into a historical thread's space"
  );
  assert.equal(
    composerDraft.composerDraftKey({ ...base, sessionId: null }),
    null,
    "there is nothing to key a draft against without a session"
  );
});

test("INV-083: the session view and its open thread share one draft", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(
    chatAreaElement({ isSessionView: true })
  );

  await type(composer(container), "shared draft");
  assert.equal(sessionStorage.getItem(SESSION_KEY), "shared draft");

  await rerender(chatAreaElement({ isSessionView: false }));
  assert.equal(composer(container).value, "shared draft");

  await unmount();
});

test("INV-083: navigating away clears the composer and returning restores the draft", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "text for session A");
  assert.equal(sessionStorage.getItem(SESSION_KEY), "text for session A");

  await rerender(chatAreaElement({ sessionId: SESSION_B_ID }));
  assert.equal(composer(container).value, "", "another session must start empty");

  await type(composer(container), "text for session B");
  assert.equal(
    sessionStorage.getItem(`seamus.draft.session:${SESSION_B_ID}`),
    "text for session B"
  );

  await rerender(chatAreaElement());
  assert.equal(
    composer(container).value,
    "text for session A",
    "returning to session A must restore its draft"
  );

  await unmount();
});

test("INV-083: closed threads keep their drafts isolated", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(
    chatAreaElement({ isOpen: false })
  );

  await type(composer(container), "closed A");
  assert.equal(sessionStorage.getItem(`seamus.draft.thread:${THREAD_ID}`), "closed A");

  await rerender(chatAreaElement({ isOpen: false, threadId: THREAD_B_ID }));
  assert.equal(composer(container).value, "", "the other thread starts empty");

  await type(composer(container), "closed B");
  assert.equal(
    sessionStorage.getItem(`seamus.draft.thread:${THREAD_B_ID}`),
    "closed B"
  );
  assert.equal(
    sessionStorage.getItem(`seamus.draft.thread:${THREAD_ID}`),
    "closed A",
    "the first thread keeps its draft"
  );

  await rerender(chatAreaElement({ isOpen: false }));
  assert.equal(composer(container).value, "closed A");

  await unmount();
});

test("INV-083: a successful send removes the stored draft", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "send me");
  assert.equal(sessionStorage.getItem(SESSION_KEY), "send me");

  await click(sendButton(container));
  await settle();

  assert.equal(composer(container).value, "");
  assert.equal(
    sessionStorage.getItem(SESSION_KEY),
    null,
    "a sent draft must not be restored later"
  );

  await unmount();
});

test("INV-083: a failed send keeps the draft in the composer and in storage", async () => {
  installFetchStub({ inputStatus: 500 });
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "keep me");
  await click(sendButton(container));
  await settle();

  assert.equal(composer(container).value, "keep me");
  assert.equal(sessionStorage.getItem(SESSION_KEY), "keep me");

  await unmount();
});

test("INV-083: clearing the composer removes the storage entry", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "temporary");
  assert.equal(sessionStorage.getItem(SESSION_KEY), "temporary");

  await type(composer(container), "");
  assert.equal(sessionStorage.getItem(SESSION_KEY), null);

  await unmount();
});

test("INV-083: a draft stored by an earlier page load is restored on mount", async () => {
  installFetchStub();
  sessionStorage.setItem(SESSION_KEY, "restored from reload");

  const { container, unmount } = await renderComponent(chatAreaElement());

  assert.equal(composer(container).value, "restored from reload");

  await unmount();
});

test("INV-083: corrupt or missing storage renders an empty composer", async () => {
  installFetchStub();

  const empty = await renderComponent(chatAreaElement());
  assert.equal(composer(empty.container).value, "");
  await empty.unmount();

  const direct = composerDraft.readComposerDraft(SESSION_KEY);
  assert.equal(direct, "", "an absent key yields the empty draft");
  assert.equal(composerDraft.readComposerDraft(null), "", "no key yields the empty draft");
});

test("INV-083: blocked storage degrades to a working composer", async () => {
  installFetchStub();
  const originalSetItem = sessionStorage.setItem.bind(sessionStorage);
  sessionStorage.setItem = () => {
    throw new Error("storage blocked");
  };

  try {
    const { container, unmount } = await renderComponent(chatAreaElement());
    await type(composer(container), "typed anyway");
    assert.equal(composer(container).value, "typed anyway");
    await unmount();
  } finally {
    sessionStorage.setItem = originalSetItem;
  }
});
