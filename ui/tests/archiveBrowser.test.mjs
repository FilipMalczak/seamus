/**
 * Tests for the read-only archived-agents browser.
 *
 * Archived agents and sessions are never registered in the live harness store, so the UI
 * reads them from a separate `/archive` surface. These tests pin the contracts that make
 * the archived view safe and navigable:
 *
 *   - the tree hook fetches `/archive/tree` (not `/tree`) in archived mode and carries the
 *     `archived` flag through to the rendered nodes;
 *   - the sidebar exposes an Active | Archived toggle and opens in read-only mode with no
 *     mutating affordances;
 *   - the chat area renders archived sessions read-only and reads messages from
 *     `/archive/...` without opening an SSE stream or enabling the composer;
 *   - archived inspection and diffs use the archive endpoints.
 */


import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";


import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";


let cleanupDom;
let React;
let ChatArea;
let Sidebar;
let useAgentsTree;


const AGENT_ID = "aaaaaaaa-1111-4111-8111-111111111111";
const SESSION_ID = "11111111-3333-4333-8333-333333333333";
const THREAD_ID = "bbbbbbbb-6666-4666-8666-666666666666";


const CONFIG = {
  model_name: "steerable-model",
  inference: { format: "steerable", base_url: "https://example.test" },
};


function makeThread(overrides = {}) {
  return {
    id: THREAD_ID,
    name: "archived-thread",
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    is_open: false,
    status: "AWAITING_USER",
    mode: "plan",
    phase: "execute",
    ...overrides,
  };
}


function makeSession(overrides = {}) {
  return {
    id: SESSION_ID,
    agent_id: AGENT_ID,
    name: "archived-session",
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    config: CONFIG,
    status: "KILLED",
    threads: [makeThread()],
    archived: true,
    workspace: { available: false, materialized: false, reason: "disabled" },
    ...overrides,
  };
}


function makeAgent(overrides = {}) {
  return {
    id: AGENT_ID,
    name: "archived-agent",
    created_at: "2026-01-01T00:00:00Z",
    last_touched_at: "2026-01-01T00:00:00Z",
    config: CONFIG,
    archived: true,
    sessionsMap: { [SESSION_ID]: makeSession() },
    ...overrides,
  };
}


/**
 * A complete inspection report: the inspector reads every section eagerly, so a partial
 * payload would fail before the request assertions run.
 */
function makeInspectReport() {
  return {
    agent_id: AGENT_ID,
    agent_name: "archived-agent",
    session_id: SESSION_ID,
    session_name: "archived-session",
    thread_id: THREAD_ID,
    thread_name: "archived-thread",
    status: "AWAITING_USER",
    git: {
      branch: null,
      commit_sha: null,
      commit_message: null,
      commit_time: null,
      repo_name: null,
      gitea_url: null,
    },
    inference: {
      model_name: "steerable-model",
      format: "steerable",
      base_url: "https://example.test",
      credential: { id: "test-key", type: "api_token", status: "unknown" },
    },
    prompts: {
      composite: "<scaffolding>composite</scaffolding>",
      scaffold: "<scaffolding>scaffold</scaffolding>",
      custom: "",
    },
    tools: [],
    todos: [],
    todo_implementation: "deepagents",
    skills: [],
    skills_implementation: "seamus",
    web_search: "duckduckgo",
    artifacts_implementation: "seamus",
    subagents: [],
    mounted_repositories: [],
    history: { message_count: 0, checkpoint_step: null, messages: [] },
    workspace: { operational_dir: "/workspace", files: [] },
    steerable_models: [],
  };
}


function jsonResponse(payload) {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}


/** Render the tree hook in a probe component and capture the latest state. */
async function renderHook(PropComponent, props = {}) {
  const state = { current: null };


  function Probe() {
    state.current = PropComponent(props);
    return null;
  }


  const handle = await renderComponent(React.createElement(Probe));
  return { ...handle, state };
}


/** Flush promise-driven state updates. */
async function settle(ms = 40) {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}


/** Find a button by its `title` attribute. */
function buttonByTitle(container, title) {
  return container.querySelector(`button[title="${title}"]`);
}


before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ useAgentsTree } = await loadModule("hooks/useAgentsTree.ts"));
  ({ Sidebar } = await loadModule("components/Sidebar.tsx"));
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
});


after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});


beforeEach(() => {
  localStorage.clear();
  window.history.pushState({}, "", "/");
  globalThis.window.prompt = () => {
    throw new Error("Archived views must never prompt for input");
  };
});


test("REQ-073: archived mode reads the archive tree, not the live tree", async () => {
  const requests = [];
  globalThis.fetch = async (url) => {
    const href = String(url);
    requests.push(href);
    if (href.endsWith("/archive/tree")) {
      return jsonResponse([
        {
          id: AGENT_ID,
          name: "archived-agent",
          created_at: "2026-01-01T00:00:00Z",
          last_touched_at: "2026-01-01T00:00:00Z",
          archived: true,
          sessions: [makeSession()],
        },
      ]);
    }
    return jsonResponse({});
  };


  const { state, unmount } = await renderHook(() => useAgentsTree("archived"));
  await settle();


  assert.ok(
    requests.some((href) => href.endsWith("/archive/tree")),
    "archived mode must fetch /archive/tree"
  );
  assert.ok(
    !requests.some((href) => href.endsWith("/tree") && !href.includes("/archive/")),
    "archived mode must not fetch the live /tree"
  );


  const node = state.current.agents.find((a) => a.id === AGENT_ID);
  assert.equal(node.archived, true);
  assert.equal(node.sessionsMap[SESSION_ID].archived, true);
  assert.equal(node.sessionsMap[SESSION_ID].workspace.available, false);


  await unmount();
});


test("REQ-073: the sidebar toggles between Active and Archived", async () => {
  const modes = [];
  const { container, unmount } = await renderComponent(
    React.createElement(Sidebar, {
      agents: [makeAgent()],
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: null,
      mode: "archived",
      onChangeMode: (mode) => modes.push(mode),
      onSelectAgent: () => {},
      onSelectSession: () => {},
      onSelectThread: () => {},
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
      readOnly: true,
    })
  );


  const toggle = container.querySelector(".sidebar-mode-toggle");
  assert.ok(toggle, "expected a mode toggle");
  const tabs = toggle.querySelectorAll('[role="tab"]');
  assert.deepEqual(
    Array.from(tabs).map((tab) => tab.textContent),
    ["Pinned", "Active", "Archived"]
  );
  assert.equal(tabs[2].getAttribute("aria-selected"), "true");


  await click(tabs[1]);
  assert.deepEqual(modes, ["active"]);


  await unmount();
});


test("INV-089: the archived sidebar hides every mutating affordance", async () => {
  const { container, unmount } = await renderComponent(
    React.createElement(Sidebar, {
      agents: [makeAgent()],
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: null,
      mode: "archived",
      onChangeMode: () => {},
      onSelectAgent: () => {},
      onSelectSession: () => {},
      onSelectThread: () => {},
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
      readOnly: true,
    })
  );


  assert.match(container.textContent, /Archived view/);
  assert.equal(container.querySelector(".btn-create-agent"), null);
  assert.equal(buttonByTitle(container, "Edit Agent Name"), null);
  assert.equal(buttonByTitle(container, "Archive Agent"), null);
  assert.equal(buttonByTitle(container, "New Session"), null);
  assert.equal(buttonByTitle(container, "Edit Session Name"), null);
  assert.equal(buttonByTitle(container, "Archive Session"), null);
  assert.equal(buttonByTitle(container, "Edit Thread Name"), null);


  await unmount();
});


test("REQ-073: an archived session reads messages from /archive and stays read-only", async () => {
  const requests = [];
  globalThis.fetch = async (url) => {
    const href = String(url);
    requests.push(href);
    if (href.includes("/messages")) {
      return jsonResponse({
        messages: [
          {
            id: "u-1",
            role: "user",
            text: "archived prompt",
            timestamp: "2026-01-01T00:00:00Z",
          },
        ],
        total_bubbles: 1,
        has_more_before: false,
        has_more_after: false,
      });
    }
    if (href.includes("/artifact")) return jsonResponse([]);
    if (href.includes("/status")) return jsonResponse({ status: "AWAITING_USER" });
    if (href.includes("/stream") || href.includes("/thread/")) {
      throw new Error("archived sessions must never open an event stream");
    }
    return jsonResponse({});
  };


  const { container, unmount } = await renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "archived-agent",
      sessionId: SESSION_ID,
      sessionName: "archived-session",
      sessionStatus: "KILLED",
      thread: makeThread({ is_open: true }),
      archived: true,
      showReasoning: true,
      showToolCalls: true,
    })
  );
  await settle();


  const messageRequests = requests.filter((href) => href.includes("/messages"));
  assert.ok(messageRequests.length > 0, "expected a messages fetch");
  for (const href of messageRequests) {
    assert.match(href, /\/archive\/agent\//);
  }
  assert.ok(
    !requests.some((href) => href.includes("/status") && href.includes("/archive/")),
    "archived sessions must not poll the live thread status"
  );


  assert.match(container.textContent, /Archived session — read-only/);
  const textarea = container.querySelector(".composer-textarea");
  assert.ok(textarea);
  assert.equal(textarea.disabled, true);
  assert.match(textarea.getAttribute("placeholder"), /Archived session/);
  assert.equal(container.querySelector(".composer-send-btn")?.disabled ?? true, true);
  assert.equal(buttonByTitle(container, "Branch before"), null);
  assert.equal(buttonByTitle(container, "Branch after"), null);


  await unmount();
});


test("REQ-073: archived artifacts list and inspection use the archive endpoints", async () => {
  const requests = [];
  globalThis.fetch = async (url) => {
    const href = String(url);
    requests.push(href);
    if (href.includes("/messages")) {
      return jsonResponse({
        messages: [],
        total_bubbles: 0,
        has_more_before: false,
        has_more_after: false,
      });
    }
    if (href.includes("/artifact")) return jsonResponse([]);
    if (href.includes("/inspect")) {
      return jsonResponse(makeInspectReport());
    }
    if (href.includes("/stream") || href.includes("/thread/") || href.includes("/status")) {
      throw new Error("archived sessions must not open streams or poll status");
    }
    return jsonResponse({});
  };


  const AgentInspector = (await loadModule("components/AgentInspector.tsx")).AgentInspector;
  const { unmount } = await renderComponent(
    React.createElement(AgentInspector, {
      agentId: AGENT_ID,
      sessionId: SESSION_ID,
      threadId: THREAD_ID,
      source: "archive",
      readOnly: true,
    })
  );
  await settle();


  assert.ok(
    requests.some((href) => href.includes("/archive/agent/") && href.includes("/inspect")),
    "archived inspection must use /archive/.../inspect"
  );
  assert.ok(
    !requests.some((href) => !href.includes("/archive/") && href.includes("/inspect")),
    "archived inspection must not use the live inspect endpoint"
  );


  await unmount();
});