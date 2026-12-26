import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let formatCost;
let computeFilteredScopeTotals;
let computeFilteredByModel;
let AgentInspector;
let Sidebar;
let ChatArea;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";
const THREAD_ID = "33333333-3333-4333-8333-333333333333";

class ScriptedStream {
  constructor() {
    this.listeners = [];
    this.closed = false;
  }

  push(event) {
    if (this.closed) return;
    for (const listener of this.listeners) listener(event);
  }

  toResponse(signal) {
    const encoder = new TextEncoder();
    const self = this;
    const body = new ReadableStream({
      start(controller) {
        const listener = (ev) => {
          if (self.closed) return;
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(ev)}\n\n`));
        };
        self.listeners.push(listener);
        signal?.addEventListener("abort", () => {
          self.closed = true;
          try {
            controller.close();
          } catch {}
        });
      },
      cancel() {
        self.closed = true;
      },
    });
    return new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });
  }
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ formatCost, computeFilteredScopeTotals, computeFilteredByModel } = await loadModule(
    "utils/formatCost.ts"
  ));
  ({ AgentInspector } = await loadModule("components/AgentInspector.tsx"));
  ({ Sidebar } = await loadModule("components/Sidebar.tsx"));
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
});

after(() => {
  cleanupDom?.cleanup();
  cleanupModules();
});

beforeEach(() => {
  // This file mounts both `Sidebar` (persisted expansion) and `ChatArea`
  // (persisted drafts); jsdom storage is shared across cases.
  localStorage.clear();
  sessionStorage.clear();
  globalThis.fetch = async (url) => {
    const s = String(url);
    if (s.includes("/messages")) {
      return new Response(JSON.stringify({ messages: [], has_more_before: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (s.includes("/artifact")) {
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
});

test("formatCost formats null, zero, sub-threshold, and standard USD amounts", () => {
  assert.equal(formatCost(null), "—");
  assert.equal(formatCost(undefined), "—");
  assert.equal(formatCost(NaN), "—");
  assert.equal(formatCost(0), "$0.00");
  assert.equal(formatCost(0.00004), "< $0.0001");
  assert.equal(formatCost(0.01234), "$0.0123");
});

test("computeFilteredScopeTotals & computeFilteredByModel handle all 4 toggle combinations", () => {
  const scope = {
    input_tokens: 160,
    output_tokens: 35,
    cached_input_tokens: 10,
    reasoning_tokens: 5,
    total_tokens: 195,
    cost_usd: 0.015,
    call_count: 3,
    cost_sources: ["provider", "estimated"],
    buckets: [
      {
        role: "agent",
        cost_source: "provider",
        input_tokens: 100,
        output_tokens: 20,
        cached_input_tokens: 10,
        reasoning_tokens: 5,
        cost_usd: 0.01,
        call_count: 1,
      },
      {
        role: "agent",
        cost_source: "estimated",
        input_tokens: 20,
        output_tokens: 5,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        cost_usd: 0.002,
        call_count: 1,
      },
      {
        role: "daemon",
        cost_source: "estimated",
        input_tokens: 40,
        output_tokens: 10,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        cost_usd: 0.003,
        call_count: 1,
      },
    ],
  };

  const allOn = computeFilteredScopeTotals(scope, { includeDaemons: true, includeEstimates: true });
  assert.equal(allOn.cost_usd, 0.015);
  assert.equal(allOn.call_count, 3);
  assert.equal(allOn.provenance, "mixed");

  const noDaemons = computeFilteredScopeTotals(scope, {
    includeDaemons: false,
    includeEstimates: true,
  });
  assert.equal(noDaemons.cost_usd, 0.012);
  assert.equal(noDaemons.call_count, 2);

  const noEstimates = computeFilteredScopeTotals(scope, {
    includeDaemons: true,
    includeEstimates: false,
  });
  assert.equal(noEstimates.cost_usd, 0.01);
  assert.equal(noEstimates.call_count, 3);
  assert.equal(noEstimates.provenance, "provider");

  const neither = computeFilteredScopeTotals(scope, {
    includeDaemons: false,
    includeEstimates: false,
  });
  assert.equal(neither.cost_usd, 0.01);
  assert.equal(neither.call_count, 2);
  assert.equal(neither.provenance, "provider");

  const rows = [
    {
      model: "claude",
      role: "agent",
      cost_source: "provider",
      input_tokens: 100,
      output_tokens: 20,
      cached_input_tokens: 0,
      reasoning_tokens: 0,
      cost_usd: 0.01,
      call_count: 1,
    },
    {
      model: "gpt-oss-20b",
      role: "daemon",
      cost_source: "estimated",
      input_tokens: 40,
      output_tokens: 10,
      cached_input_tokens: 0,
      reasoning_tokens: 0,
      cost_usd: 0.003,
      call_count: 1,
    },
  ];
  assert.equal(
    computeFilteredByModel(rows, { includeDaemons: true, includeEstimates: true }).length,
    2
  );
  assert.equal(
    computeFilteredByModel(rows, { includeDaemons: false, includeEstimates: true }).length,
    1
  );
});

test("AgentInspector renders Usage & Cost card and responds to ephemeral toggles", async () => {
  const report = {
    agent_id: AGENT_ID,
    agent_name: "coder",
    session_id: SESSION_ID,
    session_name: "cost-sess",
    thread_id: THREAD_ID,
    thread_name: "discuss",
    status: "AWAITING_USER",
    git: {
      branch: "main",
      commit_sha: "abc123",
      commit_message: "init",
      commit_time: "2026-01-01T00:00:00Z",
      repo_name: "agent-1111",
      gitea_url: null,
    },
    inference: {
      model_name: "anthropic/claude-sonnet-4",
      format: "openrouter",
      base_url: "https://openrouter.ai/api/v1",
      credential: { id: "openrouter", type: "api_token", status: "ok" },
    },
    prompts: { composite: "", scaffold: "", custom: "" },
    tools: [],
    todos: [],
    skills: [],
    subagents: [],
    mounted_repositories: [],
    history: { message_count: 0, checkpoint_step: 0, messages: [] },
    workspace: { operational_dir: "/workspace", files: [] },
    usage: {
      currency: "USD",
      thread: {
        input_tokens: 100,
        output_tokens: 20,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 120,
        cost_usd: 0.01,
        call_count: 1,
        cost_sources: ["provider"],
        buckets: [
          {
            role: "agent",
            cost_source: "provider",
            input_tokens: 100,
            output_tokens: 20,
            cached_input_tokens: 0,
            reasoning_tokens: 0,
            cost_usd: 0.01,
            call_count: 1,
          },
        ],
      },
      attempt: {
        input_tokens: 140,
        output_tokens: 30,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 170,
        cost_usd: 0.013,
        call_count: 2,
        cost_sources: ["provider", "estimated"],
        buckets: [],
      },
      attempt_chain: {
        input_tokens: 300,
        output_tokens: 60,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 360,
        cost_usd: 0.025,
        call_count: 3,
        cost_sources: ["provider", "estimated"],
        buckets: [
          {
            role: "agent",
            cost_source: "provider",
            input_tokens: 300,
            output_tokens: 60,
            cached_input_tokens: 0,
            reasoning_tokens: 0,
            cost_usd: 0.025,
            call_count: 3,
          },
        ],
      },
      session: {
        input_tokens: 140,
        output_tokens: 30,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 170,
        cost_usd: 0.013,
        call_count: 2,
        cost_sources: ["provider", "estimated"],
        buckets: [
          {
            role: "agent",
            cost_source: "provider",
            input_tokens: 100,
            output_tokens: 20,
            cached_input_tokens: 0,
            reasoning_tokens: 0,
            cost_usd: 0.01,
            call_count: 1,
          },
          {
            role: "daemon",
            cost_source: "estimated",
            input_tokens: 40,
            output_tokens: 10,
            cached_input_tokens: 0,
            reasoning_tokens: 0,
            cost_usd: 0.003,
            call_count: 1,
          },
        ],
      },
      session_excluding_daemons: {
        input_tokens: 100,
        output_tokens: 20,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 120,
        cost_usd: 0.01,
        call_count: 1,
        cost_sources: ["provider"],
        buckets: [],
      },
      daemons: {
        input_tokens: 40,
        output_tokens: 10,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 50,
        cost_usd: 0.003,
        call_count: 1,
        cost_sources: ["estimated"],
        buckets: [
          {
            role: "daemon",
            cost_source: "estimated",
            input_tokens: 40,
            output_tokens: 10,
            cached_input_tokens: 0,
            reasoning_tokens: 0,
            cost_usd: 0.003,
            call_count: 1,
          },
        ],
      },
      agent: {
        input_tokens: 140,
        output_tokens: 30,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 170,
        cost_usd: 0.013,
        call_count: 2,
        cost_sources: ["provider", "estimated"],
        buckets: [],
      },
      agent_including_archived: {
        input_tokens: 240,
        output_tokens: 50,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        total_tokens: 290,
        cost_usd: 0.053,
        call_count: 3,
        cost_sources: ["provider", "estimated"],
        buckets: [],
      },
      by_model: [
        {
          model: "anthropic/claude-sonnet-4",
          role: "agent",
          cost_source: "provider",
          input_tokens: 100,
          output_tokens: 20,
          cached_input_tokens: 0,
          reasoning_tokens: 0,
          cost_usd: 0.01,
          call_count: 1,
        },
        {
          model: "openai/gpt-oss-20b",
          role: "daemon",
          cost_source: "estimated",
          input_tokens: 40,
          output_tokens: 10,
          cached_input_tokens: 0,
          reasoning_tokens: 0,
          cost_usd: 0.003,
          call_count: 1,
        },
      ],
    },
  };

  globalThis.fetch = async () =>
    new Response(JSON.stringify(report), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });

  const handle = await renderComponent(
    React.createElement(AgentInspector, {
      agentId: AGENT_ID,
      sessionId: SESSION_ID,
      threadId: THREAD_ID,
      requestedSubTab: "inference",
    })
  );

  try {
    await new Promise((r) => setTimeout(r, 30));
    const card = handle.container.querySelector(".inspector-usage-card");
    assert.ok(card, "Usage & Cost card should render");
    assert.ok(card.textContent.includes("Attempt chain (all attempts)"));
    assert.ok(card.textContent.includes("$0.0250"));
    assert.ok(card.textContent.includes("$0.0130"));
    assert.ok(card.textContent.includes("$0.0530"));
    assert.ok(card.textContent.includes("openai/gpt-oss-20b"));

    const checkboxes = card.querySelectorAll('input[type="checkbox"]');
    assert.equal(checkboxes.length, 2);
    // Toggle Include daemons off -> session drops from $0.0130 to $0.0100 and daemon table row disappears.
    await click(checkboxes[0]);
    assert.ok(!card.querySelector(".usage-model-table").textContent.includes("openai/gpt-oss-20b"));
    assert.ok(card.textContent.includes("$0.0100"));
  } finally {
    await handle.unmount();
  }
});

test("Sidebar renders agent, session, and thread costs and omits suffixes when null", async () => {
  const baseConfig = {
    inference: { format: "openrouter", base_url: "https://openrouter.ai/api/v1" },
    model_name: "openai/gpt-4o-mini",
  };
  const SECOND_SESSION_ID = "55555555-5555-4555-8555-555555555555";
  const SECOND_THREAD_ID = "66666666-6666-4666-8666-666666666666";
  const agents = [
    {
      id: AGENT_ID,
      name: "billed-agent",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      cost_usd: 0.0123,
      total_cost_usd: 0.05,
      sessionsMap: {
        [SESSION_ID]: {
          id: SESSION_ID,
          agent_id: AGENT_ID,
          name: "billed-session",
          created_at: "2026-01-01T00:00:00Z",
          last_touched_at: "2026-01-01T00:00:00Z",
          config: baseConfig,
          status: "ACTIVE",
          cost_usd: 0.0123,
          threads: [
            {
              id: THREAD_ID,
              name: "billed-thread",
              created_at: "2026-01-01T00:00:00Z",
              last_touched_at: "2026-01-01T00:00:00Z",
              is_open: true,
              status: "AWAITING_USER",
              mode: "plan",
              phase: "discuss",
              cost_usd: 0.0045,
            },
            {
              id: SECOND_THREAD_ID,
              name: "free-thread",
              created_at: "2026-01-01T00:01:00Z",
              last_touched_at: "2026-01-01T00:01:00Z",
              is_open: false,
              status: "CLOSED",
              mode: "chat",
              phase: null,
              cost_usd: null,
            },
          ],
        },
        [SECOND_SESSION_ID]: {
          id: SECOND_SESSION_ID,
          agent_id: AGENT_ID,
          name: "free-session",
          created_at: "2026-01-01T00:02:00Z",
          last_touched_at: "2026-01-01T00:02:00Z",
          config: baseConfig,
          status: "ACTIVE",
          cost_usd: null,
          threads: [],
        },
      },
      isExpanded: true,
    },
    {
      id: "44444444-4444-4444-8444-444444444444",
      name: "free-or-empty-agent",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      cost_usd: null,
      total_cost_usd: null,
      sessionsMap: {},
      isExpanded: true,
    },
  ];

  const handle = await renderComponent(
    React.createElement(Sidebar, {
      agents,
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: THREAD_ID,
      onSelectThread: () => {},
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
    })
  );

  try {
    const agentNodes = handle.container.querySelectorAll(".tree-agent-node");
    assert.equal(agentNodes.length, 2);
    const billedText = agentNodes[0].textContent;
    assert.ok(billedText.includes("billed-agent"));
    assert.ok(billedText.includes("$0.0123 ($0.0500)"));

    const emptyText = agentNodes[1].textContent;
    assert.ok(emptyText.includes("free-or-empty-agent"));
    assert.equal(agentNodes[1].querySelector(".tree-agent-cost"), null);

    const sessionNodes = handle.container.querySelectorAll(".tree-session-node");
    assert.equal(sessionNodes.length, 2);
    const billedSession = Array.from(sessionNodes).find((n) =>
      n.textContent.includes("billed-session")
    );
    const freeSession = Array.from(sessionNodes).find((n) =>
      n.textContent.includes("free-session")
    );
    assert.ok(billedSession);
    assert.ok(freeSession);
    assert.equal(
      billedSession.querySelector(".tree-session-cost")?.textContent.trim(),
      "$0.0123"
    );
    assert.equal(freeSession.querySelector(".tree-session-cost"), null);

    const threadNodes = handle.container.querySelectorAll(".tree-thread-node");
    assert.equal(threadNodes.length, 2);
    const billedThread = Array.from(threadNodes).find((n) =>
      n.textContent.includes("billed-thread")
    );
    const freeThread = Array.from(threadNodes).find((n) =>
      n.textContent.includes("free-thread")
    );
    assert.ok(billedThread);
    assert.ok(freeThread);
    assert.equal(
      billedThread.querySelector(".tree-thread-cost")?.textContent.trim(),
      "$0.0045"
    );
    assert.equal(freeThread.querySelector(".tree-thread-cost"), null);
  } finally {
    await handle.unmount();
  }
});

test("Sidebar hides agent, session, and thread cost badges when showTreeCosts is false", async () => {
  const baseConfig = {
    inference: { format: "openrouter", base_url: "https://openrouter.ai/api/v1" },
    model_name: "openai/gpt-4o-mini",
  };
  const agents = [
    {
      id: AGENT_ID,
      name: "billed-agent",
      created_at: "2026-01-01T00:00:00Z",
      last_touched_at: "2026-01-01T00:00:00Z",
      cost_usd: 0.0123,
      total_cost_usd: 0.05,
      sessionsMap: {
        [SESSION_ID]: {
          id: SESSION_ID,
          agent_id: AGENT_ID,
          name: "billed-session",
          created_at: "2026-01-01T00:00:00Z",
          last_touched_at: "2026-01-01T00:00:00Z",
          config: baseConfig,
          status: "ACTIVE",
          cost_usd: 0.0123,
          threads: [
            {
              id: THREAD_ID,
              name: "billed-thread",
              created_at: "2026-01-01T00:00:00Z",
              last_touched_at: "2026-01-01T00:00:00Z",
              is_open: true,
              status: "AWAITING_USER",
              mode: "plan",
              phase: "discuss",
              cost_usd: 0.0045,
            },
          ],
        },
      },
      isExpanded: true,
    },
  ];

  const handle = await renderComponent(
    React.createElement(Sidebar, {
      agents,
      selectedAgentId: AGENT_ID,
      selectedSessionId: SESSION_ID,
      selectedThreadId: THREAD_ID,
      showTreeCosts: false,
      onSelectThread: () => {},
      onCreateAgent: async () => {},
      onCreateSession: async () => {},
      onUpdateAgentName: async () => {},
      onUpdateSessionName: async () => {},
      onUpdateThreadName: async () => {},
      onEditConfig: () => {},
    })
  );

  try {
    assert.ok(handle.container.textContent.includes("billed-agent"));
    assert.ok(handle.container.textContent.includes("billed-session"));
    assert.ok(handle.container.textContent.includes("billed-thread"));
    assert.equal(handle.container.querySelectorAll(".tree-agent-cost").length, 0);
    assert.equal(handle.container.querySelectorAll(".tree-session-cost").length, 0);
    assert.equal(handle.container.querySelectorAll(".tree-thread-cost").length, 0);
  } finally {
    await handle.unmount();
  }
});

test("ChatArea renders cost chip left of mode selector and forwards USAGE_UPDATED", async () => {
  const stream = new ScriptedStream();
  const usageEvents = [];

  globalThis.fetch = async (url, init) => {
    const s = String(url);
    if (s.includes("/messages")) {
      return new Response(JSON.stringify({ messages: [], has_more_before: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (s.includes("/artifact")) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (s.includes("/thread/") || s.includes("/stream")) {
      return stream.toResponse(init?.signal);
    }
    return new Response(JSON.stringify({}), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  const handle = await renderComponent(
    React.createElement(ChatArea, {
      agentId: AGENT_ID,
      agentName: "coder",
      sessionId: SESSION_ID,
      sessionName: "s1",
      sessionMode: "plan",
      sessionStatus: "ACTIVE",
      thread: {
        id: THREAD_ID,
        name: "t1",
        created_at: "2026-01-01T00:00:00Z",
        last_touched_at: "2026-01-01T00:00:00Z",
        is_open: true,
        status: "AWAITING_USER",
        mode: "plan",
        phase: "discuss",
      },
      isSessionView: false,
      threadCostUsd: 0.0025,
      sessionCostUsd: 0.015,
      onSwitchMode: async () => {},
      onUsageUpdate: (ev) => usageEvents.push(ev),
    })
  );

  try {
    const { act } = await import("react");
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });

    const actions = handle.container.querySelector(".chat-top-actions");
    assert.ok(actions);
    const chip = actions.querySelector(".chat-cost-chip");
    const modeGroup = actions.querySelector(".mode-selector-group");
    assert.ok(chip, "Cost chip should render");
    assert.ok(modeGroup, "Mode selector should render");
    assert.equal(chip.textContent.trim(), "$0.0025 / $0.0150");
    // Chip precedes mode selector in DOM order
    assert.ok(
      Boolean(chip.compareDocumentPosition(modeGroup) & 4),
      "Cost chip must sit immediately left of mode selector"
    );

    await act(async () => {
      stream.push({
        type: "USAGE_UPDATED",
        agent_id: AGENT_ID,
        session_id: SESSION_ID,
        thread_id: THREAD_ID,
        role: "agent",
        model: "anthropic/claude-sonnet-4",
        input_tokens: 100,
        output_tokens: 20,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        delta_cost_usd: 0.001,
        cost_source: "provider",
      });
      await new Promise((r) => setTimeout(r, 20));
    });

    assert.equal(usageEvents.length, 1);
    assert.equal(usageEvents[0].delta_cost_usd, 0.001);
  } finally {
    await handle.unmount();
  }
});

