/**
 * Component tests for `ConfigModal` — the dual-mode configuration editor.
 *
 * `ConfigModal` implements REQ-041 / INV-051: the *same* configuration is
 * editable through a guided form and through a raw JSON editor, and the two
 * views must not disagree. Its contracts are:
 *
 *   - the form and the JSON editor are two views of one draft, so a change
 *     made in the form is visible in the JSON editor and vice versa;
 *   - the reasoning-effort selector sits next to the model identifier and
 *     exposes every tier the backend accepts (REQ-047);
 *   - a symbolic `${secret(...)}` API key is *unmasked* so the operator can
 *     verify the path, while a raw secret stays masked (REQ-035 / INV-042);
 *   - the enum guards the backend enforces are enforced in the editor too:
 *     an unknown `todo_implementation`, `skills_implementation`,
 *     `web_search` or `artifacts_implementation` is rejected before saving;
 *   - enabling the naming daemon without a model is rejected;
 *   - invalid JSON blocks the switch back to the form view.
 *
 * The component is driven through a real DOM with `react-dom/client`.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let ConfigModal;

/**
 * A representative agent configuration.
 *
 * @param {object} overrides Field overrides.
 * @returns {object} The configuration.
 */
function makeConfig(overrides = {}) {
  return {
    model_name: "openai/gpt-oss-120b",
    mode: "plan",
    todo_implementation: "deepagents",
    skills_implementation: "seamus",
    web_search: "duckduckgo",
    artifacts_implementation: "seamus",
    system_prompt: null,
    inference: {
      format: "openai",
      base_url: "https://openrouter.ai/api/v1",
      credential: "openrouter",
      reasoning_effort: "default",
    },
    daemons: {
      naming: {
        enabled: true,
        model: "openai/gpt-oss-20b",
      },
    },
    ...overrides,
  };
}

/**
 * Render the config modal.
 *
 * @param {object} options Render options.
 * @returns {Promise<object>} The render handle plus recorded handler calls.
 */
async function renderConfig(options = {}) {
  const calls = { saved: [], closed: 0, navigated: [] };
  const handle = await renderComponent(
    React.createElement(ConfigModal, {
      title: options.title ?? "Agent Configuration",
      initialConfig: options.initialConfig ?? makeConfig(),
      isOpen: options.isOpen ?? true,
      uiScopeKey: options.uiScopeKey,
      onClose: () => {
        calls.closed += 1;
      },
      onSave: async (config) => {
        calls.saved.push(config);
        if (options.saveError) throw new Error(options.saveError);
      },
      canNavigateToInspector: options.canNavigateToInspector ?? false,
      onNavigateToInspector:
        options.onNavigateToInspector ??
        ((subTab) => {
          calls.navigated.push(subTab);
        }),
    })
  );
  return { ...handle, calls };
}

/** The button carrying the given label text. */
function buttonByText(container, text) {
  return Array.from(container.querySelectorAll("button")).find(
    (button) => button.textContent.trim() === text
  );
}

/** The button carrying the given title. */
function buttonByTitle(container, title) {
  return container.querySelector(`button[title="${title}"]`);
}

/** The form field whose label carries the given text. */
function fieldByLabel(container, labelText) {
  return Array.from(container.querySelectorAll(".config-field")).find((field) => {
    const label = field.querySelector(".config-label");
    return label && label.textContent.includes(labelText);
  });
}

/** The save button. */
function saveButton(container) {
  return buttonByText(container, "Save Configuration");
}

/** Flush pending promise-driven updates. */
async function settle(ms = 20) {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ ConfigModal } = await loadModule("components/ConfigModal.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

test("REQ-041: a closed modal renders nothing", async () => {
  const { container, unmount } = await renderConfig({ isOpen: false });

  assert.equal(container.querySelector(".modal-panel"), null);

  await unmount();
});

test("REQ-041: the modal is titled after its scope", async () => {
  const { container, unmount } = await renderConfig({ title: "Config Template" });

  assert.match(container.querySelector(".modal-title").textContent, /Config Template/);

  await unmount();
});

test("REQ-041: the form and the JSON editor are two views of one draft", async () => {
  const { container, unmount } = await renderConfig();

  // Change the model in the form.
  const modelInput = fieldByLabel(container, "Model Identifier").querySelector(".config-input");
  await type(modelInput, "anthropic/claude-sonnet-4");

  // Switch to the JSON editor and confirm the same value is there.
  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  assert.ok(textarea);
  assert.match(textarea.value, /anthropic\/claude-sonnet-4/);

  await unmount();
});

test("REQ-041: a JSON edit is visible in the form", async () => {
  const { container, unmount } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  const edited = JSON.stringify({
    ...makeConfig(),
    model_name: "google/gemini-2.5-pro",
  });
  await type(textarea, edited);

  await click(buttonByText(container, "Form"));
  const modelInput = fieldByLabel(container, "Model Identifier").querySelector(".config-input");
  assert.equal(modelInput.value, "google/gemini-2.5-pro");

  await unmount();
});

test("REQ-047: the reasoning-effort selector sits next to the model identifier", async () => {
  const { container, unmount } = await renderConfig();

  const effortField = fieldByLabel(container, "Reasoning Effort");
  assert.ok(effortField, "expected a Reasoning Effort field");

  const row = effortField.parentElement;
  assert.ok(
    row.textContent.includes("Model Identifier"),
    "the reasoning effort must be adjacent to the model identifier"
  );

  await unmount();
});

test("REQ-047: every reasoning-effort tier is offered", async () => {
  const { container, unmount } = await renderConfig();

  const select = fieldByLabel(container, "Reasoning Effort").querySelector("select");
  const values = Array.from(select.options).map((option) => option.value);

  assert.deepEqual(values, [
    "default",
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
  ]);

  await unmount();
});

test("REQ-047: the selected reasoning effort is the one from the config", async () => {
  const { container, unmount } = await renderConfig({
    initialConfig: makeConfig({
      inference: {
        format: "openai",
        base_url: "https://openrouter.ai/api/v1",
        credential: null,
        reasoning_effort: "high",
      },
    }),
  });

  const select = fieldByLabel(container, "Reasoning Effort").querySelector("select");
  assert.equal(select.value, "high");

  await unmount();
});

test("REQ-047: changing the reasoning effort updates the saved configuration", async () => {
  const { container, unmount, calls } = await renderConfig();

  const select = fieldByLabel(container, "Reasoning Effort").querySelector("select");
  await type(select, "medium");

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 1);
  assert.equal(calls.saved[0].inference.reasoning_effort, "medium");

  await unmount();
});

test("REQ-035: credential reference is shown in the picker without secret expressions", async () => {
  const { container, unmount } = await renderConfig();

  const credField = fieldByLabel(container, "API Token Credential");
  const select = credField.querySelector("select.config-select");
  assert.equal(select.value, "openrouter");
  assert.ok(!select.innerHTML.includes("${secret("));

  await unmount();
});

test("REQ-035: the credential reference can be cleared back to null", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Clear (set null)"));
  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 1);
  assert.equal(calls.saved[0].inference.credential, null);

  await unmount();
});

test("REQ-050: an invalid artifacts implementation is rejected before saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, JSON.stringify({ ...makeConfig(), artifacts_implementation: "bogus" }));

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0, "an invalid configuration must not be saved");
  assert.match(container.querySelector(".alert-error").textContent, /artifacts_implementation/);

  await unmount();
});

test("REQ-029: an invalid todo implementation is rejected before saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, JSON.stringify({ ...makeConfig(), todo_implementation: "bogus" }));

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0);
  assert.match(container.querySelector(".alert-error").textContent, /todo_implementation/);

  await unmount();
});

test("REQ-044: an invalid web search implementation is rejected before saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, JSON.stringify({ ...makeConfig(), web_search: "bogus" }));

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0);
  assert.match(container.querySelector(".alert-error").textContent, /web_search/);

  await unmount();
});

test("REQ-039: enabling the naming daemon without a model is rejected", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(
    textarea,
    JSON.stringify({
      ...makeConfig(),
      daemons: { naming: { enabled: true, model: "" } },
    })
  );

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0);
  assert.match(container.querySelector(".alert-error").textContent, /Naming daemon model/);

  await unmount();
});

test("REQ-056: enabling the LLM health judge without a model is rejected", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(
    textarea,
    JSON.stringify({
      ...makeConfig(),
      health: { mode: "observe", judge: { enabled: true, model: "" } },
    })
  );

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0);
  assert.match(container.querySelector(".alert-error").textContent, /Health judge model/);

  await unmount();
});

test("REQ-041: invalid JSON blocks the switch back to the form view", async () => {
  const { container, unmount } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, "{ not json");

  await click(buttonByText(container, "Form"));

  assert.match(container.querySelector(".alert-error").textContent, /Fix JSON syntax errors/);
  assert.ok(container.querySelector(".json-textarea"), "the JSON editor stays open");

  await unmount();
});

test("REQ-041: invalid JSON is rejected before saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, "{ not json");

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0);
  assert.match(container.querySelector(".alert-error").textContent, /Invalid JSON syntax/);

  await unmount();
});

test("REQ-041: a successful save reports success", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 1);
  assert.match(container.querySelector(".alert-success").textContent, /saved successfully/);

  await unmount();
});

test("REQ-041: a failing save surfaces the error and does not close the modal", async () => {
  const { container, unmount, calls } = await renderConfig({ saveError: "Gitea rejected the write" });

  await click(saveButton(container));
  await settle();

  assert.match(container.querySelector(".alert-error").textContent, /Gitea rejected the write/);
  assert.equal(calls.closed, 0, "a failed save must not close the modal");

  await unmount();
});

test("REQ-041: cancelling closes the modal without saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Cancel"));

  assert.equal(calls.saved.length, 0);
  assert.equal(calls.closed, 1);

  await unmount();
});

test("REQ-041: the JSON editor can reformat the document", async () => {
  const { container, unmount } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, '{"model_name":"x"}');

  await click(buttonByTitle(container, "Format and indent JSON"));

  assert.match(textarea.value, /\n\s{2}"model_name"/);

  await unmount();
});

test("Model & Inference and Harness & Behavior start expanded while secondary cards start collapsed", async () => {
  const { container, unmount } = await renderConfig();

  assert.ok(
    container.querySelector("#config-card-model.expanded .config-card-body"),
    "Model & Inference starts expanded"
  );
  assert.ok(
    container.querySelector("#config-card-harness.expanded .config-card-body"),
    "Harness & Behavior starts expanded"
  );
  assert.equal(
    container.querySelector("#config-card-environment .config-card-body"),
    null,
    "Environment & Context starts collapsed"
  );
  assert.equal(
    container.querySelector("#config-card-daemons .config-card-body"),
    null,
    "Background Daemons starts collapsed"
  );
  assert.equal(
    container.querySelector("#config-card-disabledTools .config-card-body"),
    null,
    "Disabled Tools starts collapsed"
  );

  await unmount();
});

test("Overview quick-navigation pills expand collapsed cards and Expand/Collapse all toggles all", async () => {
  const { container, unmount } = await renderConfig();

  const envPill = Array.from(container.querySelectorAll(".config-overview-pill")).find((pill) =>
    pill.textContent.includes("Environment & Context")
  );
  assert.ok(envPill, "overview pill for Environment & Context is rendered");
  await click(envPill);

  assert.ok(
    container.querySelector("#config-card-environment.expanded .config-card-body"),
    "clicking overview pill expands Environment & Context card"
  );

  await click(buttonByText(container, "Expand all"));
  assert.ok(container.querySelector("#config-card-daemons .config-card-body"));
  assert.ok(container.querySelector("#config-card-disabledTools .config-card-body"));

  await click(buttonByText(container, "Collapse all"));
  assert.equal(container.querySelector("#config-card-model .config-card-body"), null);
  assert.equal(container.querySelector("#config-card-harness .config-card-body"), null);

  await unmount();
});

test("Disabled Tools read-only card displays disabled tools and deep-links to Inspector -> Tools", async () => {
  const { container, unmount, calls } = await renderConfig({
    initialConfig: makeConfig({ disabled_tools: ["web_search", "execute"] }),
    canNavigateToInspector: true,
  });

  const pill = Array.from(container.querySelectorAll(".config-overview-pill")).find((p) =>
    p.textContent.includes("Disabled Tools")
  );
  await click(pill);

  const card = container.querySelector("#config-card-disabledTools");
  assert.match(card.textContent, /web_search/);
  assert.match(card.textContent, /execute/);

  const navBtn = buttonByText(card, "Manage in Inspector → Tools");
  assert.equal(navBtn.disabled, false);
  await click(navBtn);
  assert.deepEqual(calls.navigated, ["tools"]);

  await unmount();
});

test("Steerable read-only card appears for steerable format and deep-links to Inspector -> Steerable", async () => {
  const { container, unmount, calls } = await renderConfig({
    initialConfig: makeConfig({
      inference: {
        format: "steerable",
        base_url: "http://localhost",
        steerable: {
          empty_queue_strategy: "repeat",
          wait_timeout: 120,
          default_response: "Scripted",
        },
      },
    }),
    canNavigateToInspector: false,
  });

  const pill = Array.from(container.querySelectorAll(".config-overview-pill")).find((p) =>
    p.textContent.includes("Steerable Model")
  );
  assert.ok(pill);
  await click(pill);

  const card = container.querySelector("#config-card-steerable");
  assert.match(card.textContent, /repeat/);
  assert.match(card.textContent, /120s/);
  assert.match(card.textContent, /Scripted/);
  const disabledBtn = buttonByText(card, "Configure in Inspector → Steerable");
  assert.equal(disabledBtn.disabled, true);
  assert.equal(calls.navigated.length, 0);

  await unmount();
});

test("Card expanded/collapsed state persists in localStorage per uiScopeKey", async () => {
  localStorage.clear();

  // Agent A expands Environment & Context and collapses Model & Inference
  const first = await renderConfig({ uiScopeKey: "agent-a" });
  const envHeader = first.container.querySelector("#config-card-environment .config-card-header");
  const modelHeader = first.container.querySelector("#config-card-model .config-card-header");
  await click(envHeader);
  await click(modelHeader);
  await first.unmount();

  // Reopening for Agent A (e.g. session or page reload) restores the persisted state
  const second = await renderConfig({ uiScopeKey: "agent-a" });
  assert.ok(
    second.container.querySelector("#config-card-environment.expanded .config-card-body"),
    "Environment & Context stays expanded for agent-a"
  );
  assert.equal(
    second.container.querySelector("#config-card-model .config-card-body"),
    null,
    "Model & Inference stays collapsed for agent-a"
  );
  await second.unmount();

  // Opening for Agent B or Config Template starts with defaults, isolated from Agent A
  const other = await renderConfig({ uiScopeKey: "agent-b" });
  assert.ok(
    other.container.querySelector("#config-card-model.expanded .config-card-body"),
    "agent-b uses default expanded state for Model & Inference"
  );
  assert.equal(
    other.container.querySelector("#config-card-environment .config-card-body"),
    null,
    "agent-b uses default collapsed state for Environment & Context"
  );
  await other.unmount();
  localStorage.clear();
});


test("REQ-068: the harness form exposes the subagents toggle", async () => {
  const { container, unmount } = await renderConfig();

  const selects = Array.from(container.querySelectorAll(".config-field")).filter((field) =>
    (field.querySelector(".config-label")?.textContent || "").includes("Subagents")
  );
  assert.equal(selects.length, 1);
  const select = selects[0].querySelector("select");
  const values = Array.from(select.querySelectorAll("option")).map((o) => o.value);
  assert.deepEqual(values, ["deepagents", "none"]);

  await unmount();
});


test("REQ-068: an invalid subagents implementation is rejected before saving", async () => {
  const { container, unmount, calls } = await renderConfig();

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(textarea, JSON.stringify({ ...makeConfig(), subagents: "bogus" }));

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0, "an invalid configuration must not be saved");
  assert.match(container.querySelector(".alert-error").textContent, /subagents/);

  await unmount();
});


test("REQ-069: the harness form exposes Plan Execute Supervision controls and validates model", async () => {
  const { container, unmount, calls } = await renderConfig();

  const statusField = Array.from(container.querySelectorAll(".config-field")).find((field) =>
    (field.querySelector(".config-label")?.textContent || "").includes("Execute Supervision Status")
  );
  assert.ok(statusField, "Execute Supervision Status field should render in Harness & Behavior");
  const statusSelect = statusField.querySelector("select");
  assert.equal(statusSelect.value, "enabled");

  await click(buttonByText(container, "Raw JSON"));
  const textarea = container.querySelector(".json-textarea");
  await type(
    textarea,
    JSON.stringify({
      ...makeConfig(),
      plan_execute_supervision: { enabled: true, model: "" },
    })
  );

  await click(saveButton(container));
  await settle();

  assert.equal(calls.saved.length, 0, "enabling execute supervision without a model must be rejected");
  assert.match(container.querySelector(".alert-error").textContent, /execute supervision/i);

  await type(
    textarea,
    JSON.stringify({
      ...makeConfig(),
      chat_supervision: { enabled: true, model: "" },
    })
  );

  await click(saveButton(container));
  await settle();

  assert.equal(
    calls.saved.length,
    0,
    "enabling chat supervision without a model must be rejected"
  );
  assert.match(container.querySelector(".alert-error").textContent, /chat supervision/i);

  await unmount();
});
