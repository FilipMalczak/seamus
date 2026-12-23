/**
 * Component tests for `Sidebar` — the navigation tree.
 *
 * These drive the real production component (loaded from `ui/src` via
 * esbuild) inside a jsdom document, so the interactional contracts can be
 * observed: inline renaming, the accept button, and the session status icon.
 *
 * They cover:
 *   - REQ-011 / INV-013 — inline tree node renaming and session status visibility
 *   - INV-010          — entity display name fallback to the full UUID
 */

import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import {
  click,
  pressKey,
  renderComponent,
  setupClientDom,
  type,
} from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let Sidebar;
let treeExpansion;

const CONFIG = {
  inference: { format: "steerable", base_url: "https://example.test", model_name: "m" },
};

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";

function thread(overrides = {}) {
  return {
    id: THREAD_ID,
    name: null,
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    is_open: true,
    status: "AWAITING_USER",
    mode: "chat",
    phase: null,
    ...overrides,
  };
}

function session(overrides = {}) {
  return {
    id: SESSION_ID,
    agent_id: AGENT_ID,
    name: null,
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    config: CONFIG,
    status: "ACTIVE",
    threads: [thread()],
    ...overrides,
  };
}

function agent(overrides = {}) {
  return {
    id: AGENT_ID,
    name: null,
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    config: CONFIG,
    sessionsMap: { [SESSION_ID]: session() },
    ...overrides,
  };
}

/**
 * Render the sidebar with the given agents and selection.
 *
 * @param {object} options Render options.
 * @returns {Promise<object>} The render handle plus the recorded callbacks.
 */
async function renderSidebar(options = {}) {
  const calls = {
    updateAgentName: [],
    updateSessionName: [],
    updateThreadName: [],
    createAgent: [],
    createSession: [],
    selectAgent: [],
    selectSession: [],
    selectThread: [],
    moveSession: [],
    reorderSessions: [],
    reorderAgents: [],
    togglePin: [],
  };

  const handle = await renderComponent(
    React.createElement(Sidebar, {
      agents: options.agents ?? [agent()],
      selectedAgentId: options.selectedAgentId ?? AGENT_ID,
      selectedSessionId: options.selectedSessionId ?? SESSION_ID,
      selectedThreadId: options.selectedThreadId ?? null,
      focusMode: options.focusMode ?? false,
      activeStatus: options.activeStatus,
      mode: options.mode ?? "active",
      onChangeMode: options.onChangeMode,
      readOnly: options.readOnly,
      systemInfo: options.systemInfo,
      readOnly: options.readOnly ?? false,
      enableDelete: options.enableDelete ?? false,
      onSelectAgent: (id) => calls.selectAgent.push(id),
      onSelectSession: (agentId, sessionId) =>
        calls.selectSession.push([agentId, sessionId]),
      onSelectThread: (agentId, sessionId, threadId) =>
        calls.selectThread.push([agentId, sessionId, threadId]),
      onCreateAgent: async (name) => {
        calls.createAgent.push(name);
      },
      onCreateSession: async (agentId, name) => {
        calls.createSession.push([agentId, name]);
      },
      onUpdateAgentName: async (agentId, newName) => {
        calls.updateAgentName.push([agentId, newName]);
      },
      onUpdateSessionName: async (agentId, sessionId, newName) => {
        calls.updateSessionName.push([agentId, sessionId, newName]);
      },
      onUpdateThreadName: async (agentId, sessionId, threadId, newName) => {
        calls.updateThreadName.push([agentId, sessionId, threadId, newName]);
      },
      onEditConfig: () => {},
      onMoveSession: options.onMoveSession
        ? options.onMoveSession
        : async (...args) => {
            calls.moveSession.push(args);
          },
      onReorderSessions: options.onReorderSessions
        ? options.onReorderSessions
        : async (...args) => {
            calls.reorderSessions.push(args);
          },
      onReorderAgents: options.onReorderAgents
        ? options.onReorderAgents
        : async (...args) => {
            calls.reorderAgents.push(args);
          },
      onTogglePin: options.onTogglePin
        ? options.onTogglePin
        : async (agentId, sessionId, pinned) => {
            calls.togglePin.push([agentId, sessionId, pinned]);
          },
    })
  );

  return { ...handle, calls };
}

/** Find a button by its `title` attribute. */
function buttonByTitle(container, title) {
  return container.querySelector(`button[title="${title}"]`);
}

/** The collapsible heading button of the group whose label is `group`. */
function statusGroupHeadingButton(container, group) {
  return statusGroupHeadingButtons(container, group)[0] ?? null;
}

/** Every heading button labelled `group`, in tree order (one per agent). */
function statusGroupHeadingButtons(container, group) {
  return Array.from(container.querySelectorAll(".tree-session-group-heading"))
    .filter((heading) => heading.textContent === group)
    .map((heading) => heading.querySelector(".tree-group-expand-btn"));
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ Sidebar } = await loadModule("components/Sidebar.tsx"));
  treeExpansion = await loadModule("utils/treeExpansion.ts");
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  // jsdom storage is process-shared across tests in this file, so persisted
  // tree expansion would otherwise leak between cases.
  localStorage.clear();
  sessionStorage.clear();
  // The tree must never open a browser modal prompt. Any call is a failure.
  globalThis.window.prompt = () => {
    throw new Error("Sidebar must not call window.prompt()");
  };
});

test("REQ-077: grouping toggle defaults off and persists across remounts", async () => {
  const options = { agents: [agent({ sessionsMap: groupedSessions() })] };
  const first = await renderSidebar(options);
  const toggle = buttonByTitle(first.container, "Group sessions by status");

  assert.equal(toggle.getAttribute("aria-pressed"), "false");
  assert.equal(first.container.querySelector(".tree-session-group-heading"), null);
  await click(toggle);
  assert.equal(toggle.getAttribute("aria-pressed"), "true");
  assert.equal(first.container.querySelector(".tree-session-group-heading")?.textContent, "IDLE");
  await first.unmount();

  const second = await renderSidebar(options);
  assert.equal(
    buttonByTitle(second.container, "Group sessions by status").getAttribute("aria-pressed"),
    "true"
  );
  assert.equal(second.container.querySelector(".tree-session-group-heading")?.textContent, "IDLE");
  await second.unmount();
});

test("Sidebar preferences fall back to defaults for malformed stored values", async () => {
  localStorage.setItem("seamus.sidebar.groupSessionsByStatus", "not-json");
  localStorage.setItem("seamus.sidebar.hiddenStatusGroups", JSON.stringify(["UNKNOWN"]));

  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  assert.equal(buttonByTitle(container, "Group sessions by status").getAttribute("aria-pressed"), "false");
  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-second",
    "error-first",
  ]);
  await click(statusFilterTrigger(container));
  assert.ok(
    Array.from(container.querySelectorAll('[role="menuitemcheckbox"]')).every(
      (item) => item.getAttribute("aria-checked") === "true"
    )
  );
  await unmount();
});

test("Sidebar renders the agent, session and thread nodes", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  assert.match(container.textContent, /my-agent/);
  assert.match(container.textContent, /Agent Tree/);
  assert.ok(container.querySelector(".tree-agent-node"));
  const avatar = container.querySelector(".tree-agent-node .agent-node-avatar");
  assert.ok(avatar, "agent node should include an avatar image");
  assert.equal(avatar.getAttribute("src"), `/api/v-alpha/agent/${AGENT_ID}/avatar.svg`);
  assert.ok(container.querySelector(".tree-session-node"));
  assert.ok(container.querySelector(".tree-thread-node"));

  await unmount();
});

test("INV-010: an unnamed agent falls back to its full UUID", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: null })],
  });

  const label = container.querySelector(".tree-agent-node .node-label");
  assert.equal(label.textContent, AGENT_ID);
  assert.equal(label.getAttribute("title"), `Agent: ${AGENT_ID}`);

  await unmount();
});

test("INV-010: an unnamed session falls back to its full UUID", async () => {
  const { container, unmount } = await renderSidebar();

  const label = container.querySelector(".tree-session-node .node-label");
  assert.equal(label.textContent, SESSION_ID);

  await unmount();
});

test("INV-010: an unnamed thread falls back to its full UUID", async () => {
  const { container, unmount } = await renderSidebar();

  const label = container.querySelector(".tree-thread-node .thread-name");
  assert.equal(label.textContent, THREAD_ID);

  await unmount();
});

test("INV-010: a blank name is treated as unnamed", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "   " })],
  });

  const label = container.querySelector(".tree-agent-node .node-label");
  assert.equal(label.textContent, AGENT_ID);

  await unmount();
});

test("REQ-011: clicking edit turns the agent label into an inline input", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  assert.equal(container.querySelector(".tree-agent-node .inline-edit-input"), null);

  await click(buttonByTitle(container, "Edit Agent Name"));

  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  assert.ok(input, "expected an inline edit input");
  assert.equal(input.value, "my-agent");
  assert.equal(input.getAttribute("placeholder"), AGENT_ID);

  await unmount();
});

test("REQ-011: the edit button becomes a tick-box accept button", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));

  const accept = buttonByTitle(container, "Accept Name");
  assert.ok(accept, "expected the accept button");
  assert.ok(
    accept.querySelector("svg.lucide-check"),
    "expected the accept button to render a Check icon"
  );

  await unmount();
});

test("REQ-011: accepting a new agent name calls the rename handler", async () => {
  const { container, unmount, calls } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));
  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  await type(input, "  renamed-agent  ");
  await click(buttonByTitle(container, "Accept Name"));

  assert.deepEqual(calls.updateAgentName, [[AGENT_ID, "renamed-agent"]]);
  assert.equal(container.querySelector(".tree-agent-node .inline-edit-input"), null);

  await unmount();
});

test("REQ-011: clearing the name passes null to the rename handler", async () => {
  const { container, unmount, calls } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));
  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  await type(input, "   ");
  await click(buttonByTitle(container, "Accept Name"));

  assert.deepEqual(calls.updateAgentName, [[AGENT_ID, null]]);

  await unmount();
});

test("REQ-011: Enter accepts the inline edit", async () => {
  const { container, unmount, calls } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));
  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  await type(input, "keyboard-agent");
  await pressKey(input, "Enter");

  assert.deepEqual(calls.updateAgentName, [[AGENT_ID, "keyboard-agent"]]);

  await unmount();
});

test("REQ-011: Escape cancels the inline edit without renaming", async () => {
  const { container, unmount, calls } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));
  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  await type(input, "discarded");
  await pressKey(input, "Escape");

  assert.deepEqual(calls.updateAgentName, []);
  assert.equal(container.querySelector(".tree-agent-node .inline-edit-input"), null);
  assert.match(container.textContent, /my-agent/);

  await unmount();
});

test("REQ-011: sessions and threads are renamed inline as well", async () => {
  const { container, unmount, calls } = await renderSidebar();

  await click(buttonByTitle(container, "Edit Session Name"));
  const sessionInput = container.querySelector(".tree-session-node .inline-edit-input");
  assert.ok(sessionInput, "expected a session inline edit input");
  await type(sessionInput, "session-renamed");
  await click(buttonByTitle(container, "Accept Name"));
  assert.deepEqual(calls.updateSessionName, [
    [AGENT_ID, SESSION_ID, "session-renamed"],
  ]);

  await click(buttonByTitle(container, "Edit Thread Name"));
  const threadInput = container.querySelector(".tree-thread-node .inline-edit-input");
  assert.ok(threadInput, "expected a thread inline edit input");
  await type(threadInput, "thread-renamed");
  await click(buttonByTitle(container, "Accept Name"));
  assert.deepEqual(calls.updateThreadName, [
    [AGENT_ID, SESSION_ID, THREAD_ID, "thread-renamed"],
  ]);

  await unmount();
});

test("REQ-011: renaming never opens a browser prompt dialog", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  // `window.prompt` throws in the beforeEach hook; reaching this point means
  // no modal dialog was opened during the whole rename interaction.
  await click(buttonByTitle(container, "Edit Agent Name"));
  await click(buttonByTitle(container, "Accept Name"));

  await unmount();
});

test("INV-013: the session node surfaces the open thread status", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [thread({ status: "AWAITING_LLM" })],
          }),
        },
      }),
    ],
  });

  const badge = container.querySelector(".tree-session-node .session-status-badge");
  assert.ok(badge);
  assert.match(badge.getAttribute("class"), /status-awaiting-llm/);
  assert.equal(badge.getAttribute("title"), "Session Status: Thinking...");
  assert.ok(badge.querySelector("svg.status-icon-thinking"));

  await unmount();
});

test("INV-013: each operational status renders its own icon", async () => {
  const cases = [
    ["AWAITING_USER", "status-awaiting-user", "status-icon-ready", "Ready"],
    ["AWAITING_LLM", "status-awaiting-llm", "status-icon-thinking", "Thinking..."],
    ["EXECUTING_TOOL", "status-executing-tool", "status-icon-tool", "Executing Tool..."],
    ["ERROR", "status-error", "status-icon-error", "Error"],
  ];

  for (const [status, cssClass, iconClass, label] of cases) {
    const { container, unmount } = await renderSidebar({
      agents: [
        agent({
          sessionsMap: {
            [SESSION_ID]: session({ threads: [thread({ status })] }),
          },
        }),
      ],
    });

    const badge = container.querySelector(".tree-session-node .session-status-badge");
    assert.match(badge.getAttribute("class"), new RegExp(cssClass));
    assert.ok(badge.querySelector(`svg.${iconClass}`), `expected ${iconClass}`);
    assert.equal(badge.getAttribute("title"), `Session Status: ${label}`);

    await unmount();
  }
});

test("INV-013: a killed session overrides the thread status icon", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            status: "KILLED",
            threads: [thread({ status: "AWAITING_USER" })],
          }),
        },
      }),
    ],
  });

  const badge = container.querySelector(".tree-session-node .session-status-badge");
  assert.match(badge.getAttribute("class"), /status-killed/);
  assert.equal(badge.getAttribute("title"), "Session Status: Killed");

  await unmount();
});

test("INV-013: a failed session overrides the thread status icon", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            status: "FAILED",
            threads: [thread({ status: "AWAITING_USER" })],
          }),
        },
      }),
    ],
  });

  const badge = container.querySelector(".tree-session-node .session-status-badge");
  assert.match(badge.getAttribute("class"), /status-failed/);
  assert.equal(badge.getAttribute("title"), "Session Status: Failed");

  await unmount();
});

test("the active status overrides the stored thread status for the selected session", async () => {
  const { container, unmount } = await renderSidebar({
    activeStatus: "EXECUTING_TOOL",
  });

  const badge = container.querySelector(".tree-session-node .session-status-badge");
  assert.match(badge.getAttribute("class"), /status-executing-tool/);

  await unmount();
});

test("the thread node shows its open/closed state and mode badge", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [
              thread({ is_open: false, mode: "plan", phase: "discuss" }),
            ],
          }),
        },
      }),
    ],
  });

  assert.match(container.textContent, /Closed/);
  assert.match(container.textContent, /plan\/discuss/);
  assert.ok(container.querySelector(".thread-dot.dot-closed"));

  await unmount();
});

test("an open thread awaiting user interaction emphasises its open pill", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [thread({ is_open: true, status: "AWAITING_USER" })],
          }),
        },
      }),
    ],
  });

  const pills = container.querySelectorAll(".tree-thread-node .badge-status");
  assert.equal(pills.length, 1);
  const pill = pills[0];
  assert.match(pill.getAttribute("class"), /badge-open/);
  assert.match(pill.getAttribute("class"), /badge-open-awaiting/);
  assert.equal(pill.textContent, "Open");
  assert.match(
    container.querySelector(".tree-thread-node .thread-left-btn").getAttribute("title"),
    /\(Open\)$/
  );

  await unmount();
});

test("an open thread executing a tool keeps the normal open pill weight", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [thread({ is_open: true, status: "EXECUTING_TOOL" })],
          }),
        },
      }),
    ],
  });

  const pill = container.querySelector(".tree-thread-node .badge-status");
  assert.match(pill.getAttribute("class"), /badge-open/);
  assert.doesNotMatch(pill.getAttribute("class"), /badge-open-awaiting/);

  await unmount();
});

test("an open thread in error state keeps the normal open pill weight", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [thread({ is_open: true, status: "ERROR" })],
          }),
        },
      }),
    ],
  });

  const pill = container.querySelector(".tree-thread-node .badge-status");
  assert.match(pill.getAttribute("class"), /badge-open/);
  assert.doesNotMatch(pill.getAttribute("class"), /badge-open-awaiting/);

  await unmount();
});

test("a closed thread awaiting user interaction stays a plain closed pill", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [thread({ is_open: false, status: "AWAITING_USER" })],
          }),
        },
      }),
    ],
  });

  const pill = container.querySelector(".tree-thread-node .badge-status");
  assert.match(pill.getAttribute("class"), /badge-closed/);
  assert.doesNotMatch(pill.getAttribute("class"), /badge-open/);
  assert.doesNotMatch(pill.getAttribute("class"), /badge-open-awaiting/);
  assert.equal(pill.textContent, "Closed");

  await unmount();
});

test("only awaiting-user open threads get the emphasised open pill", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [
              thread({ id: THREAD_ID, is_open: true, status: "AWAITING_USER" }),
              thread({
                id: "44444444-4444-4444-8444-444444444444",
                is_open: true,
                status: "EXECUTING_TOOL",
              }),
            ],
          }),
        },
      }),
    ],
  });

  assert.equal(
    container.querySelectorAll(".tree-thread-node .badge-open-awaiting").length,
    1
  );
  assert.equal(
    container.querySelectorAll(".tree-thread-node .badge-open").length,
    2
  );

  await unmount();
});

test("creating an agent and a session never prompts for a name", async () => {
  const { container, unmount, calls } = await renderSidebar();

  await click(container.querySelector(".btn-create-agent"));
  await click(buttonByTitle(container, "New Session"));

  assert.deepEqual(calls.createAgent, [null]);
  assert.deepEqual(calls.createSession, [[AGENT_ID, null]]);

  await unmount();
});

test("the empty state offers a first-agent creation button", async () => {
  const { container, unmount, calls } = await renderSidebar({ agents: [] });

  assert.match(container.textContent, /No agents created yet/);
  await click(container.querySelector(".tree-empty button"));
  assert.deepEqual(calls.createAgent, [null]);

  await unmount();
});

test("selecting a thread reports the full agent/session/thread triple", async () => {
  const { container, unmount, calls } = await renderSidebar();

  await click(container.querySelector(".tree-thread-node .thread-left-btn"));

  assert.deepEqual(calls.selectThread, [[AGENT_ID, SESSION_ID, THREAD_ID]]);

  await unmount();
});

test("Sidebar displays compact attempt count badge when session has multiple attempts", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            attempt_count: 3,
          }),
        },
      }),
    ],
  });

  const attBadge = container.querySelector(".tree-session-node .session-attempts-badge");
  assert.ok(attBadge, "expected attempt badge when attempt_count > 1");
  assert.match(attBadge.textContent, /3 att/);

  await unmount();
});

test("Sidebar displays per-thread attempt badge only when attempt_count > 1", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            threads: [
              thread({ id: THREAD_ID, attempt_count: 2 }),
              thread({
                id: "44444444-4444-4444-8444-444444444444",
                attempt_count: 1,
                is_open: false,
              }),
            ],
          }),
        },
      }),
    ],
  });

  const badges = container.querySelectorAll(".tree-thread-node .thread-attempts-badge");
  assert.equal(badges.length, 1, "expected exactly one per-thread attempt badge");
  assert.match(badges[0].textContent, /2 attempts/);

  await unmount();
});

test("Sidebar displays blue paused status badge for active paused sessions", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent({
        sessionsMap: {
          [SESSION_ID]: session({
            status: "ACTIVE",
            paused: true,
          }),
        },
      }),
    ],
  });

  const badge = container.querySelector(".tree-session-node .session-status-badge.status-paused");
  assert.ok(badge, "expected .session-status-badge.status-paused");
  assert.equal(badge.getAttribute("title"), "Session Status: Paused");
  assert.ok(badge.querySelector("svg"), "expected Pause icon inside badge");

  await unmount();
});

const SESSION_B_ID = "66666666-6666-4666-8666-666666666666";

/** Query the agent-level expand toggle. */
function agentExpandButton(container) {
  return container.querySelector(".tree-agent-node .tree-expand-btn");
}

/**
 * The node wrapper holding both the session row and its thread rows.
 *
 * Addressed by position because a named session renders its name rather than
 * its id, and the tree preserves `sessionsMap` insertion order.
 */
function sessionGroup(container, index) {
  return Array.from(container.querySelectorAll(".tree-session-group"))[index];
}

/** Query the session-level expand toggle for the session at `index`. */
function sessionExpandButton(container, index) {
  return sessionGroup(container, index)?.querySelector(".tree-expand-btn") ?? null;
}

test("REQ-070: a collapsed agent stays collapsed after a remount", async () => {
  const first = await renderSidebar();
  assert.ok(first.container.querySelector(".tree-session-node"));

  await click(agentExpandButton(first.container));
  assert.equal(first.container.querySelector(".tree-session-node"), null);
  assert.equal(agentExpandButton(first.container).getAttribute("title"), "Expand");

  await first.unmount();

  const second = await renderSidebar();
  assert.equal(
    second.container.querySelector(".tree-session-node"),
    null,
    "expected the collapsed agent to stay collapsed after a reload"
  );
  assert.equal(agentExpandButton(second.container).getAttribute("title"), "Expand");

  await second.unmount();
});

test("REQ-070: a collapsed session stays collapsed after a remount", async () => {
  const first = await renderSidebar();
  assert.ok(first.container.querySelector(".tree-thread-node"));

  await click(sessionExpandButton(first.container, 0));
  assert.equal(first.container.querySelector(".tree-thread-node"), null);

  await first.unmount();

  const second = await renderSidebar();
  assert.equal(
    second.container.querySelector(".tree-thread-node"),
    null,
    "expected the collapsed session to stay collapsed after a reload"
  );

  await second.unmount();
});

test("REQ-070: session expansion state is isolated per session id", async () => {
  const agents = [
    agent({
      sessionsMap: {
        [SESSION_ID]: session(),
        [SESSION_B_ID]: session({ id: SESSION_B_ID, name: "session-b" }),
      },
    }),
  ];

  const { container, unmount } = await renderSidebar({ agents });

  await click(sessionExpandButton(container, 0));

  assert.equal(
    sessionGroup(container, 0).querySelectorAll(".tree-thread-node").length,
    0
  );
  assert.ok(
    sessionGroup(container, 1).querySelectorAll(".tree-thread-node").length > 0,
    "collapsing one session must not collapse another"
  );

  await unmount();
});

test("REQ-070: agents and sessions absent from stored state render expanded", async () => {
  localStorage.setItem(
    treeExpansion.TREE_EXPANDED_AGENTS_KEY,
    JSON.stringify({ "some-other-agent": false })
  );
  localStorage.setItem(
    treeExpansion.TREE_EXPANDED_SESSIONS_KEY,
    JSON.stringify({ "some-other-session": false })
  );

  const { container, unmount } = await renderSidebar();

  assert.ok(container.querySelector(".tree-session-node"));
  assert.ok(container.querySelector(".tree-thread-node"));

  await unmount();
});

test("REQ-070: corrupt stored expansion JSON is ignored", async () => {
  localStorage.setItem(treeExpansion.TREE_EXPANDED_AGENTS_KEY, "not-json");
  localStorage.setItem(treeExpansion.TREE_EXPANDED_SESSIONS_KEY, "[1,2,3]");

  const { container, unmount } = await renderSidebar();

  assert.ok(container.querySelector(".tree-session-node"));
  assert.ok(container.querySelector(".tree-thread-node"));
  assert.equal(agentExpandButton(container).getAttribute("title"), "Collapse");

  await unmount();
});

test("toggleExpansion returns a new map and defaults absent ids to expanded", () => {
  const empty = {};
  const collapsed = treeExpansion.toggleExpansion(empty, AGENT_ID);

  assert.deepEqual(empty, {}, "the input map must not be mutated");
  assert.deepEqual(collapsed, { [AGENT_ID]: false });
  assert.deepEqual(treeExpansion.toggleExpansion(collapsed, AGENT_ID), {
    [AGENT_ID]: true,
  });
});


const AGENT_B_ID = "44444444-4444-4444-8444-444444444444";
const AGENT_C_ID = "99999999-9999-4999-8999-999999999999";
const SESSION_A_ID = "55555555-5555-4555-8555-555555555555";
const SESSION_B_ID_2 = "77777777-7777-4777-8777-777777777777";
const SESSION_C_ID = "88888888-8888-4888-8888-888888888888";

/** One IDLE, two WORKING and one ERROR session, in map order. */
function groupedSessions() {
  return {
    [SESSION_A_ID]: session({
      id: SESSION_A_ID,
      name: "idle-first",
      position: 0,
      threads: [thread({ status: "AWAITING_USER" })],
    }),
    [SESSION_B_ID_2]: session({
      id: SESSION_B_ID_2,
      name: "working-first",
      position: 1,
      threads: [thread({ status: "AWAITING_LLM" })],
    }),
    [SESSION_C_ID]: session({
      id: SESSION_C_ID,
      name: "working-second",
      position: 2,
      threads: [thread({ status: "EXECUTING_TOOL" })],
    }),
    ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"]: session({
      id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      name: "error-first",
      position: 3,
      threads: [thread({ status: "ERROR" })],
    }),
  };
}

/** Render the tree with grouping enabled and the given agents. */
async function renderGrouped(options = {}) {
  const handle = await renderSidebar(options);
  const toggle = buttonByTitle(handle.container, "Group sessions by status");
  if (toggle.getAttribute("aria-pressed") !== "true") await click(toggle);
  return handle;
}

test("collapsible groups: headings start expanded and collapse only their own sessions", async () => {
  const { container, unmount } = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });

  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-second",
    "error-first",
  ]);
  assert.equal(statusGroupHeadingButton(container, "IDLE").getAttribute("aria-expanded"), "true");
  assert.equal(statusGroupHeadingButton(container, "IDLE").getAttribute("title"), "Collapse IDLE group");

  await click(statusGroupHeadingButton(container, "IDLE"));
  assert.equal(statusGroupHeadingButton(container, "IDLE").getAttribute("aria-expanded"), "false");
  assert.equal(statusGroupHeadingButton(container, "IDLE").getAttribute("title"), "Expand IDLE group");
  assert.deepEqual(sessionLabels(container), ["working-first", "working-second", "error-first"]);
  assert.deepEqual(
    Array.from(container.querySelectorAll(".tree-session-group-heading"), (h) => h.textContent),
    ["IDLE", "WORKING", "ERROR"]
  );

  await click(statusGroupHeadingButton(container, "IDLE"));
  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-second",
    "error-first",
  ]);

  await unmount();
});

test("collapsible groups: a collapsed group stays collapsed after a remount", async () => {
  const first = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  await click(statusGroupHeadingButton(first.container, "IDLE"));
  await first.unmount();

  assert.deepEqual(
    JSON.parse(localStorage.getItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY)),
    { [treeExpansion.statusGroupExpansionId(AGENT_ID, "IDLE")]: false }
  );

  const second = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  assert.equal(statusGroupHeadingButton(second.container, "IDLE").getAttribute("aria-expanded"), "false");
  assert.deepEqual(sessionLabels(second.container), [
    "working-first",
    "working-second",
    "error-first",
  ]);

  await second.unmount();
});

test("collapsible groups: collapse state is scoped per agent", async () => {
  const { container, unmount } = await renderGrouped({
    agents: [
      agent({ sessionsMap: groupedSessions() }),
      agent({
        id: AGENT_B_ID,
        name: "writer",
        sessionsMap: {
          [SESSION_B_ID]: session({
            id: SESSION_B_ID,
            agent_id: AGENT_B_ID,
            name: "writer-idle",
            threads: [thread({ status: "AWAITING_USER" })],
          }),
        },
      }),
    ],
  });

  await click(statusGroupHeadingButton(container, "IDLE"));
  assert.deepEqual(sessionLabels(container), [
    "working-first",
    "working-second",
    "error-first",
    "writer-idle",
  ]);

  const secondIdle = statusGroupHeadingButtons(container, "IDLE")[1];
  await click(secondIdle);

  assert.deepEqual(sessionLabels(container), [
    "working-first",
    "working-second",
    "error-first",
  ]);

  await unmount();
});

test("collapsible groups: the archived tree keeps its own collapse map", async () => {
  const archived = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
    mode: "archived",
  });
  await click(statusGroupHeadingButton(archived.container, "IDLE"));

  assert.deepEqual(
    JSON.parse(localStorage.getItem(`${treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY}.archived`)),
    { [treeExpansion.statusGroupExpansionId(AGENT_ID, "IDLE")]: false }
  );
  assert.deepEqual(
    JSON.parse(localStorage.getItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY) ?? "{}"),
    {}
  );
  await archived.unmount();

  const active = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  assert.equal(statusGroupHeadingButton(active.container, "IDLE").getAttribute("aria-expanded"), "true");
  assert.ok(sessionLabels(active.container).includes("idle-first"));

  await active.unmount();
});

test("collapsible groups: group and session collapse state stay independent", async () => {
  const agents = [
    agent({
      sessionsMap: {
        [SESSION_A_ID]: session({
          id: SESSION_A_ID,
          name: "idle-first",
          position: 0,
          threads: [thread({ status: "AWAITING_USER" })],
        }),
      },
    }),
  ];

  const { container, unmount } = await renderGrouped({ agents });

  await click(statusGroupHeadingButton(container, "IDLE"));
  assert.deepEqual(
    JSON.parse(localStorage.getItem(treeExpansion.TREE_EXPANDED_SESSIONS_KEY) ?? "{}"),
    {},
    "collapsing a group must not touch the session expansion map"
  );

  await click(statusGroupHeadingButton(container, "IDLE"));
  await click(sessionExpandButton(container, 0));

  assert.equal(container.querySelector(".tree-thread-node"), null);
  assert.equal(statusGroupHeadingButton(container, "IDLE").getAttribute("aria-expanded"), "true");

  await unmount();
});

test("collapsible groups: corrupt stored group state is ignored", async () => {
  localStorage.setItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY, "[1,2,3]");

  let handle = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  assert.equal(statusGroupHeadingButton(handle.container, "IDLE").getAttribute("aria-expanded"), "true");
  assert.equal(sessionLabels(handle.container).length, 4);
  await handle.unmount();

  localStorage.setItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY, "not-json");
  handle = await renderGrouped({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });
  assert.equal(statusGroupHeadingButton(handle.container, "IDLE").getAttribute("aria-expanded"), "true");
  assert.equal(sessionLabels(handle.container).length, 4);
  await handle.unmount();
});

test("collapsible groups: the flat tree renders no group headings", async () => {
  localStorage.setItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY, "not-json");

  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });

  assert.equal(container.querySelector(".tree-session-group-heading"), null);
  assert.equal(sessionLabels(container).length, 4);

  await unmount();
});


/** Flush promise-driven React updates. */
async function settle(ms = 20) {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}


/** Dispatch a plain drag event; jsdom has no `DragEvent` constructor. */
async function drag(element, type, clientY = 0) {
  const { act } = await import("react");
  await act(async () => {
    const event = new window.Event(type, { bubbles: true });
    Object.defineProperty(event, "clientY", { value: clientY });
    element.dispatchEvent(event);
  });
}


/** Dispatch a mouseover/mouseout event like a pointer crossing the row. */
async function mouse(element, type, relatedTarget = null) {
  const { act } = await import("react");
  await act(async () => {
    element.dispatchEvent(
      new window.MouseEvent(type, { bubbles: true, relatedTarget })
    );
  });
}


/** The row action trigger for the agent, session or thread node. */
function rowTrigger(container, rowSelector) {
  return container.querySelector(`${rowSelector} button[title="Row actions"]`);
}


/** Build three sessions in map order `c, a, b` with explicit positions. */
function threeSessions() {
  return {
    [SESSION_C_ID]: session({ id: SESSION_C_ID, name: "third", position: 2 }),
    [SESSION_A_ID]: session({ id: SESSION_A_ID, name: "first", position: 0 }),
    [SESSION_B_ID_2]: session({ id: SESSION_B_ID_2, name: "second", position: 1 }),
  };
}


/** The session rows in render order. */
function sessionRows(container) {
  return Array.from(container.querySelectorAll(".tree-session-node"));
}


/** The session labels in render order. */
function sessionLabels(container) {
  return sessionRows(container).map(
    (row) => row.querySelector(".node-label")?.textContent?.trim() ?? ""
  );
}


test("REQ-077: status groups use canonical order, lifecycle precedence, and preserve manual order", async () => {
  const sessions = {
    [SESSION_C_ID]: session({
      id: SESSION_C_ID,
      name: "working-late",
      position: 5,
      threads: [thread({ status: "EXECUTING_TOOL" })],
      paused: true,
    }),
    [SESSION_A_ID]: session({
      id: SESSION_A_ID,
      name: "idle-first",
      position: 0,
      threads: [thread({ status: "AWAITING_USER" })],
    }),
    [SESSION_B_ID_2]: session({
      id: SESSION_B_ID_2,
      name: "working-first",
      position: 1,
      threads: [thread({ status: "AWAITING_LLM" })],
    }),
    ["99999999-9999-4999-8999-999999999999"]: session({
      id: "99999999-9999-4999-8999-999999999999",
      name: "finished-killed",
      position: 2,
      status: "KILLED",
      threads: [thread({ status: "ERROR" })],
    }),
    ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"]: session({
      id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      name: "error",
      position: 3,
      threads: [thread({ status: "ERROR" })],
    }),
    ["bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"]: session({
      id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
      name: "finished-failed",
      position: 4,
      status: "FAILED",
      threads: [thread({ status: "AWAITING_USER" })],
    }),
  };
  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: sessions })],
  });

  await click(buttonByTitle(container, "Group sessions by status"));
  assert.deepEqual(
    Array.from(container.querySelectorAll(".tree-session-group-heading"), (heading) => heading.textContent),
    ["IDLE", "WORKING", "FINISHED", "ERROR"]
  );
  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-late",
    "finished-killed",
    "finished-failed",
    "error",
  ]);

  await unmount();
});

test("REQ-077: selected active status override classifies the selected session", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: threeSessions() })],
    selectedSessionId: SESSION_A_ID,
    activeStatus: "EXECUTING_TOOL",
  });

  await click(buttonByTitle(container, "Group sessions by status"));
  assert.deepEqual(
    Array.from(container.querySelectorAll(".tree-session-group-heading"), (heading) => heading.textContent),
    ["IDLE", "WORKING"]
  );
  assert.deepEqual(sessionLabels(container), ["second", "third", "first"]);

  await unmount();
});

test("REQ-076: sessions render in persisted position order", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: threeSessions() })],
  });

  assert.deepEqual(sessionLabels(container), ["first", "second", "third"]);

  await unmount();
});


test("persisted agent order supports dropping above or below an agent", async () => {
  const agentB = agent({ id: AGENT_B_ID, name: "writer", sessionsMap: {} });
  const agentC = agent({ id: AGENT_C_ID, name: "reviewer", sessionsMap: {} });
  const { container, calls, unmount } = await renderSidebar({ agents: [agent(), agentB, agentC] });
  const agentRows = () => Array.from(container.querySelectorAll(".tree-agent-node"));
  agentRows().forEach((row) => {
    row.getBoundingClientRect = () => ({ top: 0, height: 20 });
  });

  await drag(agentRows()[2], "dragstart");
  await drag(agentRows()[0], "dragover", 1);
  await drag(agentRows()[0], "drop", 1);
  await settle();
  assert.deepEqual(calls.reorderAgents, [[[AGENT_C_ID, AGENT_ID, AGENT_B_ID]]]);

  await drag(agentRows()[0], "dragstart");
  await drag(agentRows()[2], "dragover", 19);
  await drag(agentRows()[2], "drop", 19);
  await settle();
  assert.deepEqual(calls.reorderAgents[1], [[AGENT_B_ID, AGENT_C_ID, AGENT_ID]]);

  await unmount();
});

test("agent reordering is disabled in read-only mode", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent()],
    readOnly: true,
    onReorderAgents: async () => {},
  });
  const row = container.querySelector(".tree-agent-node");
  assert.equal(row.getAttribute("draggable"), "false");
  await unmount();
});

test("REQ-075: the move action lists only the other agents and moves the session", async () => {
  const { container, calls, unmount } = await renderSidebar({
    agents: [
      agent(),
      agent({ id: AGENT_B_ID, name: "writer", sessionsMap: {} }),
    ],
  });

  await click(buttonByTitle(container, "Move to agent…"));

  const options = Array.from(container.querySelectorAll(".move-agent-option"));
  assert.equal(options.length, 1);
  assert.match(options[0].textContent, /writer/);

  await click(options[0]);
  await settle();

  assert.deepEqual(calls.moveSession, [[AGENT_ID, SESSION_ID, AGENT_B_ID]]);

  await unmount();
});


test("REQ-075: a refused move surfaces the server message", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent(),
      agent({ id: AGENT_B_ID, name: "writer", sessionsMap: {} }),
    ],
    onMoveSession: async () => {
      throw new Error("Session is busy — pause or kill it first.");
    },
  });

  await click(buttonByTitle(container, "Move to agent…"));
  await click(container.querySelector(".move-agent-option"));
  await settle();

  assert.match(container.textContent, /Session is busy — pause or kill it first\./);

  await unmount();
});


test("REQ-076: dropping a session on a sibling reorders that agent", async () => {
  const { container, calls, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: threeSessions() })],
    selectedSessionId: SESSION_A_ID,
  });

  await drag(sessionRows(container)[2], "dragstart");
  await drag(sessionRows(container)[0], "dragover");
  await drag(sessionRows(container)[0], "drop");
  await settle();

  assert.deepEqual(calls.reorderSessions, [
    [AGENT_ID, [SESSION_A_ID, SESSION_C_ID, SESSION_B_ID_2]],
  ]);

  await unmount();
});


test("REQ-077: grouped sessions cannot be reordered within the same agent", async () => {
  const { container, calls, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: threeSessions() })],
  });

  await click(buttonByTitle(container, "Group sessions by status"));
  await drag(sessionRows(container)[2], "dragstart");
  await drag(sessionRows(container)[0], "dragover");
  await drag(sessionRows(container)[0], "drop");
  await settle();

  assert.deepEqual(calls.reorderSessions, []);

  await unmount();
});

test("REQ-075: dropping a session on another agent moves it there", async () => {
  const { container, calls, unmount } = await renderSidebar({
    agents: [
      agent(),
      agent({ id: AGENT_B_ID, name: "writer", sessionsMap: {} }),
    ],
  });

  await drag(sessionRows(container)[0], "dragstart");
  const targetAgentRow = Array.from(container.querySelectorAll(".tree-agent-node")).find(
    (row) => row.textContent.includes("writer")
  );
  await drag(targetAgentRow, "dragover");
  await drag(targetAgentRow, "drop");
  await settle();

  assert.deepEqual(calls.moveSession, [[AGENT_ID, SESSION_ID, AGENT_B_ID]]);

  await unmount();
});


test("row action groups start collapsed behind a sliders trigger", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  const agentRow = container.querySelector(".tree-agent-node");
  const sessionRow = container.querySelector(".tree-session-node");
  const threadRow = container.querySelector(".tree-thread-node");

  for (const [row, selector] of [
    [agentRow, ".tree-agent-node"],
    [sessionRow, ".tree-session-node"],
    [threadRow, ".tree-thread-node"],
  ]) {
    const trigger = rowTrigger(container, selector);
    assert.ok(trigger, `expected a row actions trigger in ${selector}`);
    assert.equal(trigger.getAttribute("aria-expanded"), "false");
    assert.equal(trigger.getAttribute("aria-label"), "Row actions");
    assert.ok(trigger.querySelector("svg.lucide-sliders"));
    const group = trigger.closest(".row-action-group");
    assert.ok(group);
    assert.equal(group.classList.contains("is-open"), false);
  }

  // The action buttons remain mounted (collapsed visually, not unmounted).
  assert.ok(buttonByTitle(container, "Edit Agent Name"));
  assert.ok(buttonByTitle(container, "Archive Agent"));
  assert.ok(buttonByTitle(container, "View / Edit Agent Config"));
  assert.ok(buttonByTitle(container, "Edit Session Name"));
  assert.ok(buttonByTitle(container, "Edit Thread Name"));

  // New Session stays outside the group, to the left of the rightmost trigger.
  const newSession = buttonByTitle(container, "New Session");
  assert.ok(newSession);
  assert.equal(newSession.closest(".row-action-group"), null);
  const agentActions = agentRow.querySelector(".node-actions");
  const children = Array.from(agentActions.children);
  assert.ok(
    children[children.length - 1].querySelector('button[title="Row actions"]'),
    "expected the trigger group to be the last action in the agent row"
  );
  assert.ok(
    children.indexOf(newSession) < children.indexOf(agentActions.lastElementChild),
    "expected New Session to the left of the trigger group"
  );

  // Session status and thread pill/badges sit to the left of each row's trigger.
  const sessionRowEl = container.querySelector(".tree-session-node");
  const sessionKids = Array.from(sessionRowEl.children);
  assert.ok(
    sessionKids[sessionKids.length - 1].querySelector('button[title="Row actions"]'),
    "expected the trigger to be rightmost in the session row"
  );
  const threadRowEl = container.querySelector(".tree-thread-node");
  const threadKids = Array.from(threadRowEl.children);
  assert.ok(
    threadKids[threadKids.length - 1].querySelector('button[title="Row actions"]'),
    "expected the trigger to be rightmost in the thread row"
  );
  const threadRight = threadRowEl.querySelector(".thread-right-actions");
  const pill = threadRight.querySelector(".badge-status");
  assert.ok(
    Array.from(threadRight.children).indexOf(pill) <
      Array.from(threadRight.children).indexOf(threadRight.lastElementChild),
    "expected the Open/Closed pill to the left of the trigger group"
  );

  const items = agentRow.querySelector(".row-action-group-items");
  assert.equal(items.getAttribute("aria-hidden"), "true");

  await unmount();
});


test("row action group unfolds on hover and folds after leaving", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  const trigger = rowTrigger(container, ".tree-agent-node");
  const group = trigger.closest(".row-action-group");

  await mouse(group, "mouseover");
  assert.equal(group.classList.contains("is-open"), true);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.equal(
    group.querySelector(".row-action-group-items").getAttribute("aria-hidden"),
    "false"
  );

  await mouse(group, "mouseout");
  await settle(150);
  assert.equal(group.classList.contains("is-open"), false);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");

  await unmount();
});


test("clicking a gray action folds the group immediately", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  const trigger = rowTrigger(container, ".tree-agent-node");
  const group = trigger.closest(".row-action-group");

  await mouse(group, "mouseover");
  assert.equal(group.classList.contains("is-open"), true);

  await click(buttonByTitle(container, "Edit Agent Name"));
  assert.equal(group.classList.contains("is-open"), false);

  // The pointer is still inside the group; it must not immediately reopen.
  await mouse(group, "mouseover");
  assert.equal(group.classList.contains("is-open"), false);

  // Leaving clears the suppression so a fresh hover opens again.
  await mouse(group, "mouseout");
  await settle(150);
  await mouse(group, "mouseover");
  assert.equal(group.classList.contains("is-open"), true);

  await unmount();
});


test("clicking a modal-opening gray action also folds the group", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  const trigger = rowTrigger(container, ".tree-agent-node");
  const group = trigger.closest(".row-action-group");

  await mouse(group, "mouseover");
  await click(buttonByTitle(container, "Archive Agent"));

  assert.equal(group.classList.contains("is-open"), false);
  // Archive opens its confirmation dialog; the row group stays collapsed.
  assert.match(container.textContent, /Archive/);

  await unmount();
});


test("the accept tick stays pinned outside the collapsed items while editing", async () => {
  const { container, unmount, calls } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  await click(buttonByTitle(container, "Edit Agent Name"));

  const accept = buttonByTitle(container, "Accept Name");
  assert.ok(accept);
  assert.equal(accept.closest(".row-action-group-items"), null);
  assert.ok(accept.closest(".row-action-group-pinned"));
  assert.ok(accept.closest(".row-action-group"));

  // Accepting via the pinned tick still saves the rename.
  const input = container.querySelector(".tree-agent-node .inline-edit-input");
  await type(input, "renamed");
  await click(accept);
  assert.deepEqual(calls.updateAgentName, [[AGENT_ID, "renamed"]]);

  await unmount();
});


test("the trigger toggles the group on click and Escape closes it", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
  });

  const trigger = rowTrigger(container, ".tree-agent-node");
  const group = trigger.closest(".row-action-group");

  await click(trigger);
  assert.equal(group.classList.contains("is-open"), true);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");

  await pressKey(trigger, "Escape");
  assert.equal(group.classList.contains("is-open"), false);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");

  await click(trigger);
  assert.equal(group.classList.contains("is-open"), true);
  await click(trigger);
  assert.equal(group.classList.contains("is-open"), false);

  await unmount();
});


test("session and thread rows collapse their gray actions too", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [
      agent(),
      agent({ id: AGENT_B_ID, name: "writer", sessionsMap: {} }),
    ],
    enableDelete: true,
  });

  const sessionGroup = rowTrigger(container, ".tree-session-node").closest(
    ".row-action-group"
  );
  assert.ok(sessionGroup);
  // Session actions include move/delete/config when enabled.
  for (const title of [
    "Edit Session Name",
    "Archive Session",
    "Delete Session",
    "Move to agent…",
    "View / Edit Session Config",
  ]) {
    const button = buttonByTitle(container, title);
    assert.ok(button, `expected ${title}`);
    assert.ok(button.closest(".row-action-group-items"));
  }

  const threadTrigger = rowTrigger(container, ".tree-thread-node");
  assert.ok(threadTrigger);
  const threadGroup = threadTrigger.closest(".row-action-group");
  assert.ok(threadGroup.classList.contains("row-action-group--compact"));
  assert.ok(
    buttonByTitle(container, "Edit Thread Name").closest(".row-action-group-items")
  );

  await mouse(threadGroup, "mouseover");
  await click(buttonByTitle(container, "Edit Thread Name"));
  assert.equal(threadGroup.classList.contains("is-open"), false);
  const accept = buttonByTitle(container, "Accept Name");
  assert.ok(container.querySelector(".tree-thread-node .row-action-group-pinned"));
  assert.ok(accept);

  await unmount();
});


test("read-only rows keep non-mutating groups without edit affordances", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ name: "my-agent" })],
    readOnly: true,
  });

  assert.equal(buttonByTitle(container, "Edit Agent Name"), null);
  assert.equal(buttonByTitle(container, "Archive Agent"), null);
  assert.equal(buttonByTitle(container, "New Session"), null);
  assert.equal(buttonByTitle(container, "Edit Session Name"), null);
  assert.equal(buttonByTitle(container, "Edit Thread Name"), null);

  // Config remains available and sits behind its row's trigger.
  const config = buttonByTitle(container, "View / Edit Agent Config");
  assert.ok(config);
  assert.ok(config.closest(".row-action-group-items"));

  await unmount();
});


// User metadata indicators (REQ-080 / INV-094)
// ---------------------------------------------------------------------------

function metadata(overrides = {}) {
  return {
    notes: "",
    labels: [],
    properties: {},
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}


test("agent, session and thread node actions open the metadata editor", async () => {
  const calls = [];
  const { container, unmount } = await renderComponent(
    React.createElement(Sidebar, {
      agents: [agent()],
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: null,
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
      onOpenMetadata: (...args) => calls.push(args),
    })
  );

  await click(buttonByTitle(container, "Agent Metadata"));
  await click(buttonByTitle(container, "Session Metadata"));
  await click(buttonByTitle(container, "Thread Metadata"));

  assert.deepEqual(calls, [
    ["agent", AGENT_ID],
    ["session", AGENT_ID, SESSION_ID],
    ["thread", AGENT_ID, SESSION_ID, THREAD_ID],
  ]);

  await unmount();
});


test("metadata indicators and label pills reflect non-empty metadata", async () => {
  const flaggedAgent = agent({
    metadata: metadata({ notes: "keep an eye on this", labels: ["infra"] }),
  });
  const { container, unmount } = await renderSidebar({ agents: [flaggedAgent] });

  const icons = container.querySelectorAll(".tree-agent-node .node-metadata-icons");
  assert.equal(icons.length, 1);

  const pills = [...container.querySelectorAll(".metadata-tree-labels .metadata-label-pill")].map(
    (node) => node.textContent
  );
  assert.deepEqual(pills, ["infra"]);

  await unmount();
});


test("empty metadata renders no indicators, pills, or read-only edit action", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ metadata: metadata() })],
  });
  assert.equal(container.querySelectorAll(".node-metadata-icons").length, 0);
  assert.equal(container.querySelectorAll(".metadata-tree-labels").length, 0);

  const calls = [];
  const archived = await renderComponent(
    React.createElement(Sidebar, {
      agents: [agent({ metadata: metadata({ notes: "archived note", labels: ["done"] }) })],
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: null,
      readOnly: true,
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
      onOpenMetadata: (...args) => calls.push(args),
    })
  );

  // Read-only archive mode keeps the indicators but removes the edit entry points.
  assert.equal(archived.container.querySelectorAll(".node-metadata-icons").length, 1);
  assert.equal(buttonByTitle(archived.container, "Agent Metadata"), null);
  assert.deepEqual(calls, []);

  await unmount();
  await archived.unmount();
});
/** The status-filter dropdown trigger button. */
function statusFilterTrigger(container) {
  return container.querySelector('[aria-haspopup="menu"]');
}


/** The dropdown item labelled `group`. */
function statusFilterItem(container, group) {
  return Array.from(container.querySelectorAll('[role="menuitemcheckbox"]')).find(
    (item) => item.textContent.trim() === group
  );
}


test("focus mode renders selectable session leaves in every sidebar mode", async () => {
  const secondThreadId = "44444444-4444-4444-8444-444444444444";
  const focusSession = session({
    name: "focus-session",
    pinned: true,
    threads: [thread(), thread({ id: secondThreadId, name: "other-thread", is_open: false })],
  });
  const focusAgent = agent({
    sessionsMap: { [SESSION_ID]: focusSession },
  });

  for (const mode of ["active", "pinned", "archived"]) {
    const { container, calls, unmount } = await renderSidebar({
      agents: [focusAgent],
      focusMode: true,
      mode,
      readOnly: mode === "archived",
      selectedSessionId: SESSION_ID,
      selectedThreadId: THREAD_ID,
    });
    const row = container.querySelector(".tree-session-node");
    assert.ok(row, `${mode} mode should render a session row`);
    assert.equal(row.classList.contains("selected-session"), true);
    assert.equal(row.classList.contains("session-active-parent"), false);
    assert.equal(row.querySelector(".tree-expand-btn"), null);
    assert.equal(container.querySelector(".tree-threads-container"), null);
    assert.equal(container.querySelector(".tree-thread-node"), null);

    await click(row);
    assert.deepEqual(calls.selectSession, [[AGENT_ID, SESSION_ID]]);
    await unmount();
  }
});


test("focus mode preserves session expansion preferences for standard mode", async () => {
  const storedExpansion = { [SESSION_ID]: false };
  localStorage.setItem(
    treeExpansion.TREE_EXPANDED_SESSIONS_KEY,
    JSON.stringify(storedExpansion)
  );
  const options = {
    agents: [agent()],
    focusMode: true,
    selectedSessionId: SESSION_ID,
    selectedThreadId: THREAD_ID,
  };

  const focused = await renderSidebar(options);
  const focusedRow = focused.container.querySelector(".tree-session-node");
  assert.ok(focusedRow);
  assert.equal(focusedRow.querySelector(".tree-expand-btn"), null);
  assert.equal(focused.container.querySelector(".tree-threads-container"), null);
  assert.deepEqual(
    JSON.parse(localStorage.getItem(treeExpansion.TREE_EXPANDED_SESSIONS_KEY)),
    storedExpansion
  );
  await focused.unmount();

  const standard = await renderSidebar({ ...options, focusMode: false });
  const standardRow = standard.container.querySelector(".tree-session-node");
  assert.ok(standardRow?.querySelector(".tree-expand-btn"));
  assert.equal(standardRow?.querySelector(".tree-threads-container"), null);
  await click(standardRow.querySelector(".tree-expand-btn"));
  assert.ok(standard.container.querySelector(".tree-threads-container"));
  await standard.unmount();
});


test("REQ-081: sidebar exposes Pinned first in [Pinned | Active | Archived]", async () => {
  const modes = [];
  const { container, unmount } = await renderSidebar({
    onChangeMode: (mode) => modes.push(mode),
  });


  const tabs = Array.from(container.querySelectorAll('.sidebar-mode-toggle [role="tab"]'));
  assert.deepEqual(tabs.map((tab) => tab.textContent), ["Pinned", "Active", "Archived"]);
  assert.equal(tabs[1].getAttribute("aria-selected"), "true");


  await click(tabs[0]);
  assert.deepEqual(modes, ["pinned"]);


  await unmount();
});


test("REQ-081: pinned mode renders a flat cross-agent roster of pinned sessions only", async () => {
  const agentsList = [
    agent({
      name: "alpha",
      sessionsMap: {
        [SESSION_A_ID]: session({
          id: SESSION_A_ID,
          name: "keep-me",
          agent_id: AGENT_ID,
          pinned: true,
          position: 1,
        }),
        [SESSION_B_ID_2]: session({
          id: SESSION_B_ID_2,
          name: "not-pinned",
          agent_id: AGENT_ID,
          position: 0,
        }),
      },
    }),
    agent({
      id: AGENT_B_ID,
      name: "beta",
      sessionsMap: {
        [SESSION_B_ID]: session({
          id: SESSION_B_ID,
          name: "beta-pinned",
          agent_id: AGENT_B_ID,
          pinned: true,
        }),
      },
    }),
    agent({
      id: "55555555-5555-4555-8555-555555555555",
      name: "gamma",
      sessionsMap: {
        [SESSION_C_ID]: session({
          id: SESSION_C_ID,
          name: "gamma-none",
          agent_id: "55555555-5555-4555-8555-555555555555",
        }),
      },
    }),
  ];


  const { container, unmount } = await renderSidebar({
    agents: agentsList,
    mode: "pinned",
  });


  // Flat: pinned sessions only, in agent order, no agent headers, no unpinned rows.
  assert.deepEqual(sessionLabels(container), ["keep-me", "beta-pinned"]);
  assert.equal(container.querySelector(".tree-agent-node"), null);
  assert.equal(container.querySelector(".tree-pinned-list") != null, true);


  // Every row carries an agent-context chip.
  const chips = container.querySelectorAll(".tree-session-agent-chip");
  assert.equal(chips.length, 2);
  assert.equal(chips[0].textContent, "alpha");
  assert.equal(chips[1].textContent, "beta");


  // Header badge counts pinned rows, not agents.
  assert.equal(container.querySelector(".badge-count").textContent, "2");


  await unmount();
});


test("REQ-081: pinned mode with no pinned sessions shows a dedicated empty state", async () => {
  const { container, unmount } = await renderSidebar({ mode: "pinned" });


  assert.match(container.textContent, /No pinned sessions yet\./);
  assert.ok(!container.textContent.includes("Create First Agent"));


  await unmount();
});


test("REQ-081: the pin action toggles with a flipped value and is absent when read-only", async () => {
  const first = await renderSidebar();
  const pinBtn = buttonByTitle(first.container, "Pin session");
  assert.ok(pinBtn, "expected a pin action in Active mode");
  assert.equal(pinBtn.getAttribute("aria-label"), "Pin session");
  assert.equal(pinBtn.classList.contains("session-pin-btn"), true);
  await click(pinBtn);
  assert.deepEqual(first.calls.togglePin, [[AGENT_ID, SESSION_ID, true]]);
  // The toggle reflects the click once the store feeds the flipped flag back.
  await first.rerender(
    React.createElement(Sidebar, {
      agents: [agent({ sessionsMap: { [SESSION_ID]: session({ pinned: true }) } })],
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: null,
      mode: "active",
      onChangeMode: () => {},
      readOnly: false,
      enableDelete: false,
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
      onTogglePin: async (agentId, sessionId, pinned) => {
        first.calls.togglePin.push([agentId, sessionId, pinned]);
      },
    })
  );
  const unpinBtn = buttonByTitle(first.container, "Unpin session");
  assert.ok(unpinBtn, "expected the label to flip to Unpin session");
  assert.equal(unpinBtn.getAttribute("aria-label"), "Unpin session");
  assert.equal(unpinBtn.classList.contains("pinned"), true);
  await first.unmount();




  const archived = await renderSidebar({ mode: "archived", readOnly: true });
  assert.equal(buttonByTitle(archived.container, "Pin session"), null);
  assert.equal(buttonByTitle(archived.container, "Unpin session"), null);
  await archived.unmount();
});


test("REQ-081: pinned mode disables drag reordering and hides Move to agent", async () => {
  const agentsList = [
    agent({ name: "alpha" }),
    agent({
      id: AGENT_B_ID,
      name: "beta",
      sessionsMap: {
        [SESSION_B_ID]: session({
          id: SESSION_B_ID,
          agent_id: AGENT_B_ID,
          pinned: true,
        }),
      },
    }),
  ];


  const pinned = await renderSidebar({ agents: agentsList, mode: "pinned" });
  const row = pinned.container.querySelector(".tree-session-node");
  assert.equal(row.draggable, false);
  assert.equal(buttonByTitle(pinned.container, "Move to agent…"), null);
  await pinned.unmount();


  const active = await renderSidebar({ agents: agentsList, mode: "active" });
  assert.ok(buttonByTitle(active.container, "Move to agent…"));
  const activeRow = active.container.querySelector(".tree-session-node");
  assert.equal(activeRow.draggable, true);
  await active.unmount();
});


test("REQ-081: group-by-status works in pinned mode with its own collapse scope", async () => {
  const pinnedSessions = {};
  for (const [id, s] of Object.entries(groupedSessions())) {
    pinnedSessions[id] = { ...s, agent_id: AGENT_ID, pinned: true };
  }


  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: pinnedSessions })],
    mode: "pinned",
  });


  await click(buttonByTitle(container, "Group sessions by status"));
  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-second",
    "error-first",
  ]);
  assert.equal(
    container.querySelectorAll(".tree-pinned-list .tree-session-group-heading").length,
    3
  );


  await click(statusGroupHeadingButton(container, "IDLE"));
  const idleBtn = statusGroupHeadingButton(container, "IDLE");
  assert.equal(idleBtn.getAttribute("aria-expanded"), "false");
  assert.deepEqual(sessionLabels(container), ["working-first", "working-second", "error-first"]);


  const collapseKey = treeExpansion.statusGroupExpansionId("__pinned__", "IDLE");
  assert.equal(
    JSON.parse(localStorage.getItem(treeExpansion.TREE_EXPANDED_STATUS_GROUPS_KEY))[
      collapseKey
    ],
    false
  );


  await unmount();
});


test("REQ-081: status filter defaults to all shown and hides unchecked groups", async () => {
  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: groupedSessions() })],
  });


  const trigger = statusFilterTrigger(container);
  assert.ok(trigger, "expected a status filter trigger");
  assert.equal(trigger.getAttribute("aria-expanded"), "false");


  await click(trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  const items = Array.from(container.querySelectorAll('[role="menuitemcheckbox"]'));
  assert.deepEqual(
    items.map((item) => item.textContent.trim()),
    ["IDLE", "WORKING", "FINISHED", "ERROR"]
  );
  assert.ok(items.every((item) => item.getAttribute("aria-checked") === "true"));


  // Ungrouped: unchecking WORKING hides only working sessions.
  await click(statusFilterItem(container, "WORKING"));
  assert.equal(statusFilterItem(container, "WORKING").getAttribute("aria-checked"), "false");
  assert.deepEqual(sessionLabels(container), ["idle-first", "error-first"]);


  // Grouped: only groups with visible sessions render headings.
  await click(buttonByTitle(container, "Group sessions by status"));
  assert.deepEqual(sessionLabels(container), ["idle-first", "error-first"]);
  assert.deepEqual(
    Array.from(
      container.querySelectorAll(".tree-session-group-heading"),
      (h) => h.textContent
    ),
    ["IDLE", "ERROR"]
  );


  // Re-checking restores the hidden rows (the menu stays open between item clicks).
  await click(statusFilterItem(container, "WORKING"));
  assert.deepEqual(sessionLabels(container), [
    "idle-first",
    "working-first",
    "working-second",
    "error-first",
  ]);


  await unmount();
});


test("REQ-081: the status filter composes on top of the pinned filter", async () => {
  const sessions = {
    [SESSION_A_ID]: session({
      id: SESSION_A_ID,
      name: "pinned-working",
      pinned: true,
      threads: [thread({ status: "AWAITING_LLM" })],
    }),
    [SESSION_B_ID_2]: session({
      id: SESSION_B_ID_2,
      name: "pinned-idle",
      pinned: true,
      threads: [thread({ status: "AWAITING_USER" })],
    }),
    [SESSION_C_ID]: session({
      id: SESSION_C_ID,
      name: "unpinned-error",
      threads: [thread({ status: "ERROR" })],
    }),
  };


  const { container, unmount } = await renderSidebar({
    agents: [agent({ sessionsMap: sessions })],
    mode: "pinned",
  });


  // The pin filter alone already drops the unpinned session.
  assert.deepEqual(sessionLabels(container), ["pinned-working", "pinned-idle"]);


  // The status filter narrows the pinned rows further.
  await click(statusFilterTrigger(container));
  await click(statusFilterItem(container, "WORKING"));
  assert.deepEqual(sessionLabels(container), ["pinned-idle"]);


  await click(statusFilterItem(container, "WORKING"));
  assert.deepEqual(sessionLabels(container), ["pinned-working", "pinned-idle"]);


  await unmount();
});


test("REQ-081: status filter preference persists across remounts", async () => {
  const options = { agents: [agent({ sessionsMap: groupedSessions() })] };


  const first = await renderSidebar(options);
  await click(statusFilterTrigger(first.container));
  await click(statusFilterItem(first.container, "ERROR"));
  assert.deepEqual(sessionLabels(first.container), [
    "idle-first",
    "working-first",
    "working-second",
  ]);
  await first.unmount();


  const second = await renderSidebar(options);
  assert.deepEqual(sessionLabels(second.container), [
    "idle-first",
    "working-first",
    "working-second",
  ]);
  await click(statusFilterTrigger(second.container));
  const items = Array.from(second.container.querySelectorAll('[role="menuitemcheckbox"]'));
  assert.equal(statusFilterItem(second.container, "ERROR").getAttribute("aria-checked"), "false");
  assert.ok(
    items.filter((item) => item.textContent.trim() !== "ERROR").every(
      (item) => item.getAttribute("aria-checked") === "true"
    )
  );
  await second.unmount();
});
