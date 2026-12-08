/**
 * Component and fixture tests for Session Health & Recovery UI.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, before } from "node:test";
import { fileURLToPath } from "node:url";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");

let cleanupDom;
let React;
let HealthEventCard;
let ChatStreamToggles;
let ConfigModal;
let AgentInspector;
let parseSteerableQueueFile;

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ HealthEventCard } = await loadModule("components/MessageItem.tsx"));
  ({ ChatStreamToggles } = await loadModule("components/ChatStreamToggles.tsx"));
  ({ ConfigModal } = await loadModule("components/ConfigModal.tsx"));
  ({ AgentInspector } = await loadModule("components/AgentInspector.tsx"));
  ({ parseSteerableQueueFile } = await loadModule("utils/steerable.ts"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

function h(...args) {
  return React.createElement(...args);
}

test("HealthEventCard renders trigger -> fix summary, expands details, and fires actions", async () => {
  const actions = [];
  const info = {
    eventId: "health-s1",
    signalId: "s1",
    family: "model_loop",
    signalKind: "identical_tool_call",
    severity: "warning",
    signalSummary: "Repeated identical 'execute' call (3x)",
    evidence: { tool_name: "execute", count: 3 },
    responder: "evidence_note",
    interventionStatus: "applied",
    fixSummary: "Injected corrective evidence note into next system prompt",
    fixDetails: { guidance_note: "FACTS: called 3x. CONSTRAINT: vary args." },
    score: 85,
    mode: "active",
  };

  const { container, unmount } = await renderComponent(
    h(HealthEventCard, {
      info,
      timestamp: "2026-12-08T00:00:00Z",
      isSessionPaused: true,
      onResumeSession: () => actions.push("resume"),
      onReseedSession: () => actions.push("reseed"),
      onTurnOffHealth: () => actions.push("off"),
      onOpenHealthInspector: () => actions.push("inspect"),
    })
  );

  const card = container.querySelector('[data-testid="health-event-card"]');
  assert.ok(card);
  assert.match(card.textContent, /Repeated identical 'execute' call/);
  assert.match(card.textContent, /Guidance Injected/);
  assert.match(card.textContent, /Applied/);
  assert.match(card.textContent, /85\/100/);

  await click(container.querySelector(".health-event-header"));
  assert.match(container.textContent, /FACTS: called 3x/);

  for (const btn of container.querySelectorAll(".health-action-btn")) {
    await click(btn);
  }
  assert.deepEqual(actions, ["resume", "reseed", "inspect", "off"]);

  await unmount();

  const judgeCard = await renderComponent(
    h(HealthEventCard, {
      info: {
        ...info,
        responder: "llm_judge",
        fixSummary: "LLM Judge forked RECOVERY Attempt",
      },
      timestamp: "2026-12-08T00:01:00Z",
    })
  );
  assert.match(judgeCard.container.textContent, /LLM Judge/);
  await judgeCard.unmount();
});

test("ChatStreamToggles renders [H] toggle when onToggleHealth is provided", async () => {
  const calls = [];
  const { container, unmount } = await renderComponent(
    h(ChatStreamToggles, {
      showReasoning: true,
      showToolCalls: true,
      compact: false,
      showHealth: true,
      onToggleReasoning: () => {},
      onToggleTools: () => {},
      onToggleCompact: () => {},
      onToggleHealth: (next) => calls.push(next),
    })
  );

  const btn = container.querySelector(".chat-stream-toggle.toggle-health");
  assert.ok(btn);
  assert.match(btn.className, /active/);
  await click(btn);
  assert.deepEqual(calls, [false]);
  await unmount();
});

test("ConfigModal includes Session Health & Recovery card", async () => {
  const { container, unmount } = await renderComponent(
    h(ConfigModal, {
      isOpen: true,
      title: "Edit Config",
      initialConfig: {
        inference: {
          format: "openrouter",
          base_url: "https://openrouter.ai/api/v1",
          credential: "openrouter",
        },
        model_name: "openai/gpt-oss-120b",
        health: { mode: "observe", loop_detection: true },
      },
      onClose: () => {},
      onSave: async () => {},
    })
  );

  assert.match(container.textContent, /Session Health & Recovery/);
  assert.match(container.textContent, /observe · judge on/);
  const healthToggle = Array.from(container.querySelectorAll("button")).find((btn) =>
    btn.textContent?.includes("Session Health & Recovery")
  );
  assert.ok(healthToggle);
  await click(healthToggle);
  assert.match(container.textContent, /Final-Fallback LLM Health Judge \(Tier N\)/);
  await unmount();
});

test("AgentInspector renders Health sub-tab with score, mode controls, and incidents", async () => {
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      agent_id: "11111111-1111-4111-8111-111111111111",
      agent_name: "coder",
      session_id: "22222222-2222-4222-8222-222222222222",
      session_name: "health-demo",
      thread_id: "33333333-3333-4333-8333-333333333333",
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
      health: {
        mode: "active",
        score: 70,
        status: "intervening",
        resample_k: 1,
        effective_seed: 987654,
        seed_supported: true,
        active_guidance_notes: ["FACTS: loop. CONSTRAINT: vary."],
        temporary_disabled_tools: ["read_file"],
        interventions_this_attempt: 2,
        max_interventions_per_attempt: 4,
        reseed_forks_this_session: 1,
        max_reseed_forks_per_session: 3,
        active_signals_count: 2,
        incidents: [
          {
            id: "hsig-1",
            type: "HEALTH_SIGNAL",
            summary: "Repeated identical 'read_file' call",
            severity: "warning",
          },
        ],
      },
    }),
  });

  try {
    const { container, unmount } = await renderComponent(
      h(AgentInspector, {
        agentId: "11111111-1111-4111-8111-111111111111",
        sessionId: "22222222-2222-4222-8222-222222222222",
        requestedSubTab: "health",
      })
    );

    const panel = container.querySelector('[data-testid="inspector-health-panel"]');
    assert.ok(panel);
    assert.match(panel.textContent, /70\/100/);
    assert.match(panel.textContent, /987654/);
    assert.match(panel.textContent, /read_file/);
    assert.match(panel.textContent, /FACTS: loop\. CONSTRAINT: vary\./);
    assert.match(panel.textContent, /Repeated identical 'read_file' call/);
    await unmount();
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("all steerable session-health showcase queue files parse cleanly in UI importer", () => {
  const dir = path.join(REPO_ROOT, "examples/steerable/session-health");
  const files = fs
    .readdirSync(dir)
    .filter((name) => name.endsWith(".json"))
    .sort();
  assert.equal(files.length, 7);

  for (const file of files) {
    const raw = fs.readFileSync(path.join(dir, file), "utf-8");
    const parsed = parseSteerableQueueFile(raw);
    assert.equal(parsed.ok, true, `Failed to parse ${file}: ${parsed.ok ? "" : parsed.error}`);
    assert.ok(parsed.responses.length >= 3, `${file} should have >= 3 responses`);
  }
});

