/**
 * Component tests for the generalized spend-budget UI (decision 0122).
 *
 * Covers the three surfaces the feature adds:
 *
 *   - the `Spend Budgets` config card (draft editing + client-side validation);
 *   - the inspector budget card in the `inference` sub-tab (per-rule meters and
 *     the Reset / Disable controls);
 *   - the `chat-budget-chip` fed by live `BUDGET_UPDATED` events.
 */


import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, before, beforeEach } from "node:test";
import { fileURLToPath } from "node:url";


import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";


let cleanupDom;
let React;
let ConfigModal;
let AgentInspector;
let ChatArea;
let validateConfigDraft;
let parseSteerableQueueFile;


const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");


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


  response(signal) {
    const encoder = new TextEncoder();
    const body = new ReadableStream({
      start: (controller) => {
        this.listeners.push((event) => {
          if (this.closed) return;
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
        });
        signal?.addEventListener("abort", () => {
          this.closed = true;
          try {
            controller.close();
          } catch {
            // Already closed.
          }
        });
      },
      cancel: () => {
        this.closed = true;
      },
    });
    return new Response(body, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });
  }
}


function installChatFetchStub() {
  const stream = new ScriptedStream();
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    if (href.includes("/artifact")) {
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href.includes("/status")) {
      return new Response(JSON.stringify({ status: "AWAITING_USER" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href.includes("/thread/") || href.includes("/stream")) {
      return stream.response(init?.signal);
    }
    return new Response("{}", {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  return stream;
}


const BUDGET_INSPECT = {
  rules: [
    {
      rule_id: "5f8de555",
      scope: "session",
      mode: null,
      unit: "usd",
      limit: 5,
      counter: 4.4,
      fraction: 0.88,
      thresholds_fired: [0.8],
      latched: false,
      suspended: false,
    },
    {
      rule_id: "a1b2c3d4",
      scope: "thread",
      mode: null,
      unit: "total",
      limit: 1000000,
      counter: 1200000,
      fraction: 1.2,
      thresholds_fired: [0.8, 0.95],
      latched: true,
      suspended: false,
    },
  ],
  spend_total_usd: 4.4,
  allowance_offset_usd: 0,
  exhausted: true,
  disabled: false,
  unavailable_cost_calls: 0,
  on_exhausted: "pause",
  when_over_budget: "nothing",
};


before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ConfigModal } = await loadModule("components/ConfigModal.tsx"));
  ({ parseSteerableQueueFile } = await loadModule("utils/steerable.ts"));
  ({ AgentInspector } = await loadModule("components/AgentInspector.tsx"));
  ({ ChatArea } = await loadModule("components/ChatArea.tsx"));
  ({ validateConfigDraft } = await loadModule("components/config/validation.ts"));
});


after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});


beforeEach(() => {
  localStorage.clear();
});


function baseConfig(extra = {}) {
  return {
    inference: {
      format: "openrouter",
      base_url: "https://openrouter.ai/api/v1",
      credential: "openrouter",
    },
    model_name: "openai/gpt-oss-120b",
    ...extra,
  };
}


test("ConfigModal exposes a Spend Budgets card that edits and validates rules", async () => {
  const { container, unmount } = await renderComponent(
    React.createElement(ConfigModal, {
      isOpen: true,
      title: "Edit Config",
      initialConfig: baseConfig({
        budget: {
          rules: [
            {
              id: "r1",
              scope: "session",
              usd_limit: 5,
              thresholds: [0.8],
              token_limit: null,
              token_kind: null,
            },
          ],
          on_exhausted: "pause",
        },
      }),
      onClose: () => {},
      onSave: async () => {},
    })
  );


  assert.match(container.textContent, /Spend Budgets/);
  const budgetToggle = Array.from(container.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes("Spend Budgets")
  );
  assert.ok(budgetToggle, "the Spend Budgets card header must be rendered");
  await click(budgetToggle);


  assert.match(container.textContent, /When a budget is exhausted/);
  assert.match(container.textContent, /USD Limit/);
  assert.match(container.textContent, /Report At \(%\)/);


  const addRule = Array.from(container.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes("Add Rule")
  );
  assert.ok(addRule);
  await click(addRule);
  // Two rules now: the seeded one plus the added default.
  const unitSelects = Array.from(container.querySelectorAll("select")).filter((sel) =>
    Array.from(sel.options).some((o) => o.value === "tokens")
  );
  assert.equal(unitSelects.length, 2, "each rule row renders a unit selector");


  await unmount();
});


test("threshold input keeps separators so \"50, 80\" can be typed character by character", async () => {
  const { container, unmount } = await renderComponent(
    React.createElement(ConfigModal, {
      isOpen: true,
      title: "Edit Config",
      initialConfig: baseConfig({
        budget: {
          rules: [
            {
              id: "r1",
              scope: "session",
              token_limit: 10000,
              token_kind: "total",
              thresholds: [],
            },
          ],
          on_exhausted: "pause",
        },
      }),
      onClose: () => {},
      onSave: async () => {},
    })
  );

  const budgetToggle = Array.from(container.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes("Spend Budgets")
  );
  assert.ok(budgetToggle);
  await click(budgetToggle);

  const input = Array.from(container.querySelectorAll('input[type="text"]')).find(
    (el) => el.placeholder === "80, 95"
  );
  assert.ok(input, "the Report At (%) input must be present");

  // Type the way a human does: one character at a time so the raw draft text is re-parsed
  // between keystrokes. Non-digit characters must survive, not be swallowed.
  for (const typed of ["5", "50", "50,", "50, ", "50, 8", "50, 80"]) {
    await type(input, typed);
    assert.equal(
      input.value,
      typed,
      `the field must show "${typed}" exactly as typed, got "${input.value}"`
    );
  }

  // The format must be discoverable from the label alone, not just a low-contrast hint.
  const label = Array.from(container.querySelectorAll("label")).find((el) =>
    el.textContent?.includes("Report At")
  );
  assert.ok(label, "the Report At label must be present");
  assert.match(label.textContent, /comma-separated/i);

  await unmount();
});


test("validateConfigDraft mirrors the backend budget rule validators", () => {
  const base = baseConfig({
    budget: {
      rules: [
        {
          id: "r1",
          scope: "session",
          usd_limit: 5,
          thresholds: [0.8, 0.95],
          token_limit: null,
          token_kind: null,
        },
      ],
      on_exhausted: "pause",
      when_over_budget: "nothing",
    },
  });
  assert.equal(validateConfigDraft(base), null);


  const bothUnits = structuredClone(base);
  bothUnits.budget.rules[0].token_limit = 1000;
  bothUnits.budget.rules[0].token_kind = "total";
  assert.match(String(validateConfigDraft(bothUnits)), /exactly one of/i);


  const noUnit = structuredClone(base);
  noUnit.budget.rules[0].usd_limit = null;
  assert.match(String(validateConfigDraft(noUnit)), /exactly one of/i);


  const missingKind = structuredClone(base);
  missingKind.budget.rules[0].usd_limit = null;
  missingKind.budget.rules[0].token_limit = 1000;
  assert.match(String(validateConfigDraft(missingKind)), /token_kind is required/i);


  const badThresholds = structuredClone(base);
  badThresholds.budget.rules[0].thresholds = [0.95, 0.8];
  assert.match(String(validateConfigDraft(badThresholds)), /strictly increasing/i);


  const badPolicy = structuredClone(base);
  badPolicy.budget.on_exhausted = "explode";
  assert.match(String(validateConfigDraft(badPolicy)), /on_exhausted/);


  const modeRuleWithoutMode = structuredClone(base);
  modeRuleWithoutMode.budget.rules[0].scope = "mode";
  assert.match(String(validateConfigDraft(modeRuleWithoutMode)), /mode is required/i);
});


test("AgentInspector renders per-rule budget meters and controls", async () => {
  const origFetch = globalThis.fetch;
  const posted = [];
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    if (href.includes("/budget/")) {
      posted.push(href);
      return new Response(
        JSON.stringify({ ...BUDGET_INSPECT, exhausted: false, disabled: true }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(
      JSON.stringify({
        agent_id: AGENT_ID,
        agent_name: "coder",
        session_id: SESSION_ID,
        session_name: "budget-demo",
        thread_id: THREAD_ID,
        thread_name: "main",
        status: "AWAITING_USER",
        git: {
          branch: "main",
          commit_sha: "abc123",
          commit_message: "init",
          commit_time: "2026-12-08T00:00:00Z",
          repo_name: "agent-111",
        },
        inference: {
          model_name: "steerable-model",
          format: "steerable",
          base_url: "https://openrouter.ai/api/v1",
          credential: null,
        },
        prompts: { composite: "<sys/>", scaffold: "<scaf/>", custom: null },
        tools: [],
        todos: [],
        skills: [],
        subagents: [],
        history: { message_count: 0, checkpoint_step: 0, messages: [] },
        workspace: { operational_dir: "/workspace", files: [] },
        budget: BUDGET_INSPECT,
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };


  try {
    const { container, unmount } = await renderComponent(
      React.createElement(AgentInspector, {
        agentId: AGENT_ID,
        sessionId: SESSION_ID,
        requestedSubTab: "inference",
      })
    );


    const card = container.querySelector('[data-testid="inspector-budget-card"]');
    assert.ok(card, "the budget card must render in the inference sub-tab");
    assert.match(card.textContent, /Spend Budgets/);
    assert.match(card.textContent, /exhausted/, "the latch must be surfaced");
    assert.match(card.textContent, /88%/, "the tightest rule percentage is shown");
    assert.match(card.textContent, /thresholds fired: 80%/);


    const disable = Array.from(card.querySelectorAll("button")).find((btn) =>
      btn.textContent?.includes("Disable")
    );
    assert.ok(disable);
    await click(disable);
    assert.ok(posted.some((url) => url.endsWith("/budget/disable")), "Disable calls the API");
    await unmount();
  } finally {
    globalThis.fetch = origFetch;
  }
});


test("ChatArea shows the budget chip from live BUDGET_UPDATED events", async () => {
  const origFetch = globalThis.fetch;
  const stream = installChatFetchStub();
  try {
    const { container, unmount } = await renderComponent(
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
          is_open: true,
          status: "AWAITING_USER",
          mode: "chat",
          phase: null,
        },
        isSessionView: false,
      })
    );


    assert.equal(container.querySelector('[data-testid="chat-budget-chip"]'), null);


    const { act } = await import("react");
    await act(async () => {
      stream.push({
        type: "BUDGET_UPDATED",
        session_id: SESSION_ID,
        thread_id: THREAD_ID,
        budget: BUDGET_INSPECT,
      });
      await new Promise((resolve) => setTimeout(resolve, 30));
    });


    const chip = container.querySelector('[data-testid="chat-budget-chip"]');
    assert.ok(chip, "a chip must appear once a budget snapshot arrives");
    assert.match(chip.textContent, /Budget 120%/);
    // UI-005: a latched rule must not be signalled by colour alone.
    assert.match(chip.textContent, /exhausted/);
    assert.ok(chip.classList.contains("budget-latched"));
    assert.ok(chip.getAttribute("title").includes("total spend $4.40"));
    assert.match(chip.getAttribute("title"), /limit reached/);


    await unmount();
  } finally {
    globalThis.fetch = origFetch;
  }
});


test("every budgeting showcase queue parses and declares token usage", () => {
  const dir = path.join(REPO_ROOT, "examples/steerable/budgeting");
  const files = fs
    .readdirSync(dir)
    .filter((name) => name.endsWith(".json"))
    .sort();
  assert.ok(files.length >= 3, "the showcase keeps at least three queues");


  for (const file of files) {
    const raw = fs.readFileSync(path.join(dir, file), "utf-8");
    const parsed = parseSteerableQueueFile(raw);
    assert.equal(parsed.ok, true, `Failed to parse ${file}: ${parsed.ok ? "" : parsed.error}`);
    assert.ok(parsed.responses.length >= 3, `${file} should have >= 3 responses`);
    const declared = parsed.responses.filter(
      (response) => (response.input_tokens ?? 0) + (response.output_tokens ?? 0) > 0
    );
    assert.ok(declared.length >= 2, `${file} must declare token usage on most responses`);
  }
});
