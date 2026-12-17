import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let MessageItem;
let useInteractionNotifications;

before(async () => {
  ({ cleanup: cleanupDom } = setupClientDom());
  React = (await import("react")).default;
  ({ MessageItem } = await loadModule("components/MessageItem.tsx"));
  ({ useInteractionNotifications } = await loadModule(
    "hooks/useInteractionNotifications.ts"
  ));
});

after(() => {
  cleanupModules();
  cleanupDom?.();
});

beforeEach(() => {
  document.title = "Seamus";
});

test("MessageItem renders conversational anchor chip for tabbed artifact and opens it on click", async () => {
  let opened = null;
  const msg = {
    id: "assistant-1",
    role: "assistant",
    text: "",
    timestamp: "2026-01-15T10:20:30.000Z",
    parts: [
      {
        type: "tool_call",
        id: "tc-1",
        toolCall: {
          id: "call-1",
          name: "make_plan",
          args: {},
          result: '{"plan_id": "plan-1"}',
          status: "completed",
        },
      },
    ],
  };

  const sessionArtifacts = [
    {
      kind: "plans",
      name: "plan-1",
      title: "My Plan",
      is_closed: false,
      manifest: { exposition: "tabbed", blocking: false, title: "My Plan" },
    },
  ];

  const view = await renderComponent(
    React.createElement(MessageItem, {
      message: msg,
      sessionArtifacts,
      onOpenArtifactTab: (kind, name) => {
        opened = { kind, name };
      },
    })
  );

  const chip = view.container.querySelector(".artifact-anchor-chip");
  assert.ok(chip, "expected conversational anchor chip");
  assert.match(chip.textContent || "", /Open Plan: My Plan/);

  await click(chip);
  assert.deepEqual(opened, { kind: "plans", name: "plan-1" });
});

test("useInteractionNotifications updates document.title when hidden and awaiting user", async () => {
  const originalHidden = Object.getOwnPropertyDescriptor(document, "hidden");
  Object.defineProperty(document, "hidden", { configurable: true, get: () => true });

  try {
    function Probe({ status, blocking }) {
      useInteractionNotifications({
        status,
        hasOpenBlockingArtifact: blocking,
        sessionName: "demo",
      });
      return null;
    }

    const view = await renderComponent(
      React.createElement(Probe, { status: "AWAITING_LLM", blocking: false })
    );
    await view.rerender(React.createElement(Probe, { status: "AWAITING_USER", blocking: false }));
    await new Promise((resolve) => setTimeout(resolve, 0));

    assert.match(document.title, /Action Needed/);
  } finally {
    if (originalHidden) {
      Object.defineProperty(document, "hidden", originalHidden);
    }
  }
});

test("MessageItem keeps conversational anchor visible for closed tabbed artifact", async () => {
  let opened = null;
  const msg = {
    id: "assistant-2",
    role: "assistant",
    text: "",
    timestamp: "2026-01-15T10:20:30.000Z",
    parts: [
      {
        type: "tool_call",
        id: "tc-2",
        toolCall: {
          id: "call-2",
          name: "make_plan",
          args: {},
          result: '{"plan_id": "plan-2"}',
          status: "completed",
        },
      },
    ],
  };

  const sessionArtifacts = [
    {
      kind: "plans",
      name: "plan-2",
      title: "Closed Plan",
      is_closed: true,
      manifest: { exposition: "tabbed", blocking: false, title: "Closed Plan" },
    },
  ];

  const view = await renderComponent(
    React.createElement(MessageItem, {
      message: msg,
      sessionArtifacts,
      onOpenArtifactTab: (kind, name) => {
        opened = { kind, name };
      },
    })
  );

  const chip = view.container.querySelector(".artifact-anchor-chip");
  assert.ok(chip, "expected anchor chip for closed artifact");
  assert.match(chip.textContent || "", /View Plan: Closed Plan \(Read-only\)/);

  await click(chip);
  assert.deepEqual(opened, { kind: "plans", name: "plan-2" });
});

test("MessageItem omits inline ArtifactRenderer for stubbed tabbed artifact parts", async () => {
  const msg = {
    id: "assistant-3",
    role: "assistant",
    text: "",
    timestamp: "2026-01-15T10:20:30.000Z",
    parts: [
      {
        type: "tool_call",
        id: "tc-3",
        toolCall: {
          id: "call-3",
          name: "make_plan",
          args: {},
          result: '{"plan_id": "plan-3"}',
          status: "completed",
        },
      },
      {
        type: "artifact",
        id: "artifact-plan-3",
        artifact: {
          uuid: "plan-3",
          name: "plan-3",
          kind: "plans",
        },
      },
    ],
  };

  const sessionArtifacts = [
    {
      kind: "plans",
      family: "plans",
      uuid: "plan-3",
      name: "plan-3",
      title: "Tabbed Plan",
      is_closed: false,
      manifest: { exposition: "tabbed", blocking: false, title: "Tabbed Plan" },
      body: [{ id: "root", component: "Text", text: "Hello" }],
    },
  ];

  const view = await renderComponent(
    React.createElement(MessageItem, {
      message: msg,
      sessionArtifacts,
      onOpenArtifactTab: () => {},
    })
  );

  assert.equal(view.container.querySelector(".artifact-card"), null);
  assert.equal(view.container.querySelector(".artifact-error-banner"), null);
  const chip = view.container.querySelector(".artifact-anchor-chip");
  assert.ok(chip, "expected anchor chip for tabbed artifact");
});

test("MessageItem hydrates stubbed embedded artifact part from sessionArtifacts", async () => {
  const msg = {
    id: "assistant-4",
    role: "assistant",
    text: "",
    timestamp: "2026-01-15T10:20:30.000Z",
    parts: [
      {
        type: "artifact",
        id: "artifact-q-1",
        artifact: {
          uuid: "q-1",
          name: "q-1",
          kind: "questionnaires",
        },
      },
    ],
  };

  const sessionArtifacts = [
    {
      kind: "questionnaires",
      family: "questionnaires",
      uuid: "q-1",
      name: "q-1",
      title: "Hydrated Questionnaire",
      is_closed: false,
      manifest: { name: "Hydrated Questionnaire", exposition: "embedded", blocking: true, buttons: [] },
      body: [{ id: "root", component: "Text", text: "Question 1" }],
      state: { dataModel: {}, clicksLeft: {}, last_event: null },
    },
  ];

  const view = await renderComponent(
    React.createElement(MessageItem, {
      message: msg,
      sessionArtifacts,
    })
  );

  const card = view.container.querySelector(".artifact-card");
  assert.ok(card, "expected hydrated embedded artifact card");
  assert.equal(view.container.querySelector(".artifact-error-banner"), null);
  assert.match(
    view.container.querySelector(".artifact-header-title")?.textContent || "",
    /Hydrated Questionnaire/
  );
});

test("MessageItem skips unhydrated artifact stub when no components are available", async () => {
  const msg = {
    id: "assistant-5",
    role: "assistant",
    text: "",
    timestamp: "2026-01-15T10:20:30.000Z",
    parts: [
      {
        type: "artifact",
        id: "artifact-missing",
        artifact: {
          uuid: "missing-1",
          name: "missing-1",
          kind: "plans",
        },
      },
    ],
  };

  const view = await renderComponent(
    React.createElement(MessageItem, {
      message: msg,
      sessionArtifacts: [],
    })
  );

  assert.equal(view.container.querySelector(".artifact-card"), null);
  assert.equal(view.container.querySelector(".artifact-error-banner"), null);
});
