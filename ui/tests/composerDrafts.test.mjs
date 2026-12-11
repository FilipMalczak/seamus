/**
 * Component tests for per-entity composer drafts (`REQ-070` / `INV-085`).
 *
 * `ChatArea` used to keep one global `inputText`, so text typed for session A
 * leaked into session B and was lost on the way back. Drafts now live in
 * browser `localStorage` as `{ text, expiresAt }` envelopes, keyed by a "draft
 * space": the session view and the session's open thread share `session:<id>`,
 * closed threads get `thread:<id>`. A draft expires 72h after its last text
 * edit; expired or corrupt records read as absent and are swept.
 *
 * The component is driven through a stubbed `fetch` exactly like
 * `chatArea.test.mjs`, so the real `useThreadStream` hook runs.
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, flush, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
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

const TTL = 72 * 60 * 60 * 1000;
const HOUR = 60 * 60 * 1000;

/** The storage key the session view and its open thread share. */
const SESSION_KEY = `seamus.draft.session:${SESSION_ID}`;
const SESSION_B_KEY = `seamus.draft.session:${SESSION_B_ID}`;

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

/** The parsed draft envelope stored under `key`, or `null`. */
function storedDraft(key) {
  const raw = localStorage.getItem(key);
  return raw === null ? null : JSON.parse(raw);
}

/** Seed a draft envelope as another page load or tab would have left it. */
function seedDraft(key, text, expiresAt = Date.now() + TTL) {
  localStorage.setItem(key, JSON.stringify({ text, expiresAt }));
}

/** Dispatch a cross-tab `storage` event. */
function dispatchStorage(key, newValue) {
  return flush(() => {
    window.dispatchEvent(new window.StorageEvent("storage", { key, newValue }));
  });
}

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

// ---------------------------------------------------------------------------
// Draft spaces and TTL envelopes
// ---------------------------------------------------------------------------

test("INV-085: the draft space is session-scoped for session views and open threads", () => {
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

test("INV-085: drafts expire 72h after the last edit", () => {
  assert.equal(composerDraft.COMPOSER_DRAFT_TTL_MS, TTL);

  const now = Date.now();
  composerDraft.writeComposerDraft(SESSION_KEY, "x", now);
  assert.deepEqual(storedDraft(SESSION_KEY), { text: "x", expiresAt: now + TTL });
});

test("INV-085: viewing or restoring a draft never extends its expiry", () => {
  const now = Date.now();
  composerDraft.writeComposerDraft(SESSION_KEY, "x", now);
  const expiresAt = storedDraft(SESSION_KEY).expiresAt;

  composerDraft.writeComposerDraft(SESSION_KEY, "x", now + HOUR);
  assert.equal(
    storedDraft(SESSION_KEY).expiresAt,
    expiresAt,
    "rewriting identical text must leave the original expiry alone"
  );
});

test("INV-085: editing a draft restarts the expiry window", () => {
  const now = Date.now();
  composerDraft.writeComposerDraft(SESSION_KEY, "x", now);

  composerDraft.writeComposerDraft(SESSION_KEY, "y", now + HOUR);
  assert.deepEqual(storedDraft(SESSION_KEY), {
    text: "y",
    expiresAt: now + HOUR + TTL,
  });
});

test("INV-085: a draft is readable until its expiry instant and not after", () => {
  const now = Date.now();
  composerDraft.writeComposerDraft(SESSION_KEY, "boundary", now);
  const { expiresAt } = storedDraft(SESSION_KEY);

  assert.equal(composerDraft.readComposerDraft(SESSION_KEY, expiresAt - 1), "boundary");
  assert.equal(composerDraft.readComposerDraft(SESSION_KEY, expiresAt), "");
  assert.equal(composerDraft.readComposerDraft(SESSION_KEY, expiresAt + 1), "");
});

test("INV-085: corrupt or legacy stored values read as an empty draft", () => {
  const values = [
    "not-json",
    "plain legacy text",
    '{"text":5,"expiresAt":1}',
    '{"text":"x","expiresAt":"soon"}',
    "[]",
    "null",
  ];

  for (const value of values) {
    localStorage.setItem(SESSION_KEY, value);
    assert.equal(
      composerDraft.readComposerDraft(SESSION_KEY),
      "",
      `expected ${JSON.stringify(value)} to be treated as absent`
    );
  }

  localStorage.clear();
  assert.equal(composerDraft.readComposerDraft(SESSION_KEY, 0), "", "an absent key");
  assert.equal(composerDraft.readComposerDraft(null), "", "no key yields the empty draft");
});

test("INV-085: writing empty text clears the entry and there is no keyless draft", () => {
  const now = Date.now();
  composerDraft.writeComposerDraft(SESSION_KEY, "temporary", now);
  assert.ok(localStorage.getItem(SESSION_KEY));

  composerDraft.writeComposerDraft(SESSION_KEY, "", now);
  assert.equal(localStorage.getItem(SESSION_KEY), null);

  composerDraft.writeComposerDraft(null, "x", now);
  assert.equal(localStorage.length, 0, "a keyless write stores nothing");
});

test("INV-085: pruning removes only expired or corrupt draft keys", () => {
  const now = Date.now();
  seedDraft(SESSION_KEY, "valid");
  seedDraft(`seamus.draft.session:${SESSION_B_ID}`, "expired", now - 1);
  localStorage.setItem(`seamus.draft.thread:${THREAD_ID}`, "legacy raw string");
  localStorage.setItem("seamus.tree.expandedSessions", "{}");
  localStorage.setItem("unrelated", "keep me");

  assert.equal(composerDraft.pruneExpiredDrafts(now), 2);

  assert.equal(storedDraft(SESSION_KEY).text, "valid");
  assert.equal(localStorage.getItem(`seamus.draft.session:${SESSION_B_ID}`), null);
  assert.equal(localStorage.getItem(`seamus.draft.thread:${THREAD_ID}`), null);
  assert.equal(localStorage.getItem("seamus.tree.expandedSessions"), "{}");
  assert.equal(localStorage.getItem("unrelated"), "keep me");
});

// ---------------------------------------------------------------------------
// Component behaviour
// ---------------------------------------------------------------------------

test("INV-085: the session view and its open thread share one draft", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(
    chatAreaElement({ isSessionView: true })
  );

  await type(composer(container), "shared draft");
  assert.equal(storedDraft(SESSION_KEY).text, "shared draft");

  await rerender(chatAreaElement({ isSessionView: false }));
  assert.equal(composer(container).value, "shared draft");

  await unmount();
});

test("INV-085: navigating away clears the composer, returning restores without refreshing the TTL", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "text for session A");
  assert.equal(storedDraft(SESSION_KEY).text, "text for session A");
  const originalExpiry = storedDraft(SESSION_KEY).expiresAt;

  await rerender(chatAreaElement({ sessionId: SESSION_B_ID }));
  assert.equal(composer(container).value, "", "another session must start empty");

  await type(composer(container), "text for session B");
  assert.equal(storedDraft(SESSION_B_KEY).text, "text for session B");

  await rerender(chatAreaElement());
  assert.equal(
    composer(container).value,
    "text for session A",
    "returning to session A must restore its draft"
  );
  assert.equal(
    storedDraft(SESSION_KEY).expiresAt,
    originalExpiry,
    "restoring a draft must not extend its lifetime"
  );

  await unmount();
});

test("INV-085: closed threads keep their drafts isolated", async () => {
  installFetchStub();
  const { container, rerender, unmount } = await renderComponent(
    chatAreaElement({ isOpen: false })
  );

  await type(composer(container), "closed A");
  assert.equal(storedDraft(`seamus.draft.thread:${THREAD_ID}`).text, "closed A");

  await rerender(chatAreaElement({ isOpen: false, threadId: THREAD_B_ID }));
  assert.equal(composer(container).value, "", "the other thread starts empty");

  await type(composer(container), "closed B");
  assert.equal(
    storedDraft(`seamus.draft.thread:${THREAD_B_ID}`).text,
    "closed B"
  );
  assert.equal(
    storedDraft(`seamus.draft.thread:${THREAD_ID}`).text,
    "closed A",
    "the first thread keeps its draft"
  );

  await rerender(chatAreaElement({ isOpen: false }));
  assert.equal(composer(container).value, "closed A");

  await unmount();
});

test("INV-085: a successful send removes the stored draft", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "send me");
  assert.equal(storedDraft(SESSION_KEY).text, "send me");

  await click(sendButton(container));
  await settle();

  assert.equal(composer(container).value, "");
  assert.equal(
    localStorage.getItem(SESSION_KEY),
    null,
    "a sent draft must not be restored later"
  );

  await unmount();
});

test("INV-085: a failed send keeps the draft in the composer and in storage", async () => {
  installFetchStub({ inputStatus: 500 });
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "keep me");
  await click(sendButton(container));
  await settle();

  assert.equal(composer(container).value, "keep me");
  assert.equal(storedDraft(SESSION_KEY).text, "keep me");

  await unmount();
});

test("INV-085: clearing the composer removes the storage entry", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "temporary");
  assert.ok(localStorage.getItem(SESSION_KEY));

  await type(composer(container), "");
  assert.equal(localStorage.getItem(SESSION_KEY), null);

  await unmount();
});

test("INV-085: a draft stored by an earlier page load is restored on mount", async () => {
  installFetchStub();
  seedDraft(SESSION_KEY, "restored from reload");

  const { container, unmount } = await renderComponent(chatAreaElement());

  assert.equal(composer(container).value, "restored from reload");

  await unmount();
});

test("INV-085: missing, expired, or corrupt storage renders an empty composer", async () => {
  installFetchStub();

  const missing = await renderComponent(chatAreaElement());
  assert.equal(composer(missing.container).value, "");
  await missing.unmount();

  seedDraft(SESSION_KEY, "stale", Date.now() - 1);
  const expired = await renderComponent(chatAreaElement());
  assert.equal(composer(expired.container).value, "");
  assert.equal(
    localStorage.getItem(SESSION_KEY),
    null,
    "the mount sweep removes the expired entry"
  );
  await expired.unmount();

  localStorage.setItem(SESSION_KEY, "not-json");
  const corrupt = await renderComponent(chatAreaElement());
  assert.equal(composer(corrupt.container).value, "");
  await corrupt.unmount();
});

test("INV-085: the mount sweep keeps valid drafts and removes expired siblings", async () => {
  installFetchStub();
  seedDraft(SESSION_B_KEY, "still valid");
  seedDraft(`seamus.draft.thread:${THREAD_B_ID}`, "expired", Date.now() - 1);

  const { container, unmount } = await renderComponent(chatAreaElement());
  await settle();

  assert.equal(composer(container).value, "");
  assert.equal(storedDraft(SESSION_B_KEY).text, "still valid");
  assert.equal(localStorage.getItem(`seamus.draft.thread:${THREAD_B_ID}`), null);

  await unmount();
});

test("INV-085: blocked storage degrades to a working composer", async () => {
  installFetchStub();
  const originalSetItem = localStorage.setItem.bind(localStorage);
  localStorage.setItem = () => {
    throw new Error("storage blocked");
  };

  try {
    const { container, unmount } = await renderComponent(chatAreaElement());
    await type(composer(container), "typed anyway");
    assert.equal(composer(container).value, "typed anyway");
    await unmount();
  } finally {
    localStorage.setItem = originalSetItem;
  }
});

test("INV-085: another tab's edit is adopted without extending the TTL", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "local draft");

  const remoteExpiry = Date.now() + 1000 * TTL;
  seedDraft(SESSION_KEY, "from another tab", remoteExpiry);
  await dispatchStorage(SESSION_KEY, localStorage.getItem(SESSION_KEY));

  assert.equal(composer(container).value, "from another tab");
  assert.equal(
    storedDraft(SESSION_KEY).expiresAt,
    remoteExpiry,
    "adopting remote text must not rewrite the record"
  );

  await unmount();
});

test("INV-085: storage events for other keys are ignored", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "my draft");
  seedDraft(SESSION_B_KEY, "someone else's draft");
  await dispatchStorage(SESSION_B_KEY, localStorage.getItem(SESSION_B_KEY));

  assert.equal(composer(container).value, "my draft");

  await unmount();
});

test("INV-085: a remote storage clear empties the composer", async () => {
  installFetchStub();
  const { container, unmount } = await renderComponent(chatAreaElement());

  await type(composer(container), "about to vanish");
  localStorage.clear();
  await dispatchStorage(null, null);

  assert.equal(composer(container).value, "");
  assert.equal(localStorage.getItem(SESSION_KEY), null);

  await unmount();
});
