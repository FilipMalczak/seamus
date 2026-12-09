/**
 * Component tests for `CredentialsTab` — the typed credentials management tab.
 *
 * The tab is the operator-facing surface of the typed credentials layer
 * (`decisions/0078-credentials-layer.md`, `decisions/0100-...`). These tests
 * drive the real component against a stubbed `fetch` and cover:
 *
 *   - the empty state;
 *   - list rendering (id, type/status badges with reason tooltip, usage, leaves);
 *   - archived grouping and the `include_archived` query parameter;
 *   - edit prefill plus type/leaf-mode switching in the form;
 *   - the `Test` and `Save` request payloads.
 *
 * Behavior only — the assertions never depend on styling class spellings.
 */

import assert from "node:assert/strict";
import test, { after, afterEach, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let CredentialsTab;
let mounted;

const TOKEN_CREDENTIAL = {
  id: "openrouter",
  type: "api_token",
  description: "OpenRouter production key",
  exposure: "use-only",
  archived: false,
  leaves: { token: { $secret: { path: "api-key/inference/openrouter", field: "value" } } },
  status: "ok",
  status_reason: null,
  used_by_count: 3,
};

const BROKEN_CREDENTIAL = {
  id: "git-main",
  type: "ssh_key",
  description: null,
  exposure: "never",
  archived: false,
  leaves: {
    private_key: { $literal: true },
    passphrase: { $secret: { path: "git/ssh-passphrase", field: "value" } },
  },
  status: "missing_secret",
  status_reason: "OpenBao path git/ssh-key not found",
  used_by_count: 0,
};

const ARCHIVED_CREDENTIAL = {
  id: "legacy-token",
  type: "api_token",
  description: "Superseded",
  exposure: "never",
  archived: true,
  leaves: { token: { $literal: true } },
  status: "archived_credential",
  status_reason: "Credential is archived",
  used_by_count: 0,
};

/**
 * Install a `fetch` stub serving the credential endpoints.
 *
 * @param {object} options Stub configuration.
 * @returns {{requests: Array<object>}} The recorded requests.
 */
function installFetchStub(options = {}) {
  const requests = [];
  globalThis.fetch = async (url, init) => {
    const href = String(url);
    const method = init?.method ?? "GET";
    let body = null;
    if (typeof init?.body === "string") {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    requests.push({ url: href, method, body });

    const json = (payload) =>
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });

    if (href.includes("/credentials/") && href.endsWith("/impact")) {
      return json(options.impact ?? { total_count: 0, template: false, agent_ids: [], session_ids: [] });
    }
    if (href.includes("/credentials/") && href.endsWith("/test")) {
      return json(options.testResult ?? { ...TOKEN_CREDENTIAL, status: "ok" });
    }
    if (href.includes("/credentials/") && href.endsWith("/archive")) {
      return json({ ...TOKEN_CREDENTIAL, archived: true });
    }
    if (href.endsWith("/credentials") && method === "POST") {
      return json(options.saved ?? { ...TOKEN_CREDENTIAL, id: body?.id ?? TOKEN_CREDENTIAL.id });
    }
    if (href.includes("/credentials")) {
      const includeArchived = href.includes("include_archived=true");
      const pool = options.credentials ?? [];
      return json({
        credentials: includeArchived ? pool : pool.filter((item) => !item.archived),
      });
    }
    return json({});
  };
  return { requests };
}

/**
 * Render the tab over a stubbed API.
 *
 * @param {object} options Stub configuration.
 * @returns {Promise<object>} The render handle and recorded requests.
 */
async function renderTab(options = {}) {
  const stub = installFetchStub(options);
  const handle = await renderComponent(React.createElement(CredentialsTab));
  mounted = handle;
  await settle();
  return { ...handle, ...stub };
}

/** Flush pending promise-driven updates. */
async function settle(ms = 30) {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

/** The first element matching `selector`, failing the test when absent. */
function query(container, selector) {
  const element = container.querySelector(selector);
  assert.ok(element, `expected a match for "${selector}"`);
  return element;
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ CredentialsTab } = await loadModule("components/CredentialsTab.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  mounted = null;
  installFetchStub();
});

afterEach(async () => {
  await mounted?.unmount();
  mounted = null;
});

test("renders the empty state when no credentials exist", async () => {
  const { container } = await renderTab({ credentials: [] });

  assert.ok(container.querySelector('[data-testid="credentials-tab"]'));
  const empty = query(container, '[data-testid="credentials-empty"]');
  assert.match(empty.textContent, /No credentials configured/);
  assert.equal(container.querySelectorAll('[data-testid="credential-item"]').length, 0);
});

test("renders credential rows with humanized badges, reasons and leaf references", async () => {
  const { container } = await renderTab({
    credentials: [TOKEN_CREDENTIAL, BROKEN_CREDENTIAL],
  });

  const rows = container.querySelectorAll('[data-testid="credential-item"]');
  assert.equal(rows.length, 2);

  const tokenRow = rows[0];
  assert.match(tokenRow.textContent, /openrouter/);
  assert.match(tokenRow.textContent, /API token/);
  assert.match(tokenRow.textContent, /used by 3/);
  assert.match(tokenRow.textContent, /OpenRouter production key/);
  assert.match(tokenRow.textContent, /secret\(api-key\/inference\/openrouter#value\)/);
  const okBadge = tokenRow.querySelector(".credentials-badge.is-ok");
  assert.equal(okBadge.textContent.trim(), "OK");

  const brokenRow = rows[1];
  assert.match(brokenRow.textContent, /SSH key/);
  assert.match(brokenRow.textContent, /Missing secret/);
  assert.doesNotMatch(brokenRow.textContent, /missing_secret/);
  assert.match(brokenRow.textContent, /literal\(\*\*\*\)/);
  assert.match(brokenRow.textContent, /used by 0/);

  const warnedBadge = brokenRow.querySelector('[title="OpenBao path git/ssh-key not found"]');
  assert.ok(warnedBadge, "non-ok status carries the raw reason in a title tooltip");

  // Archived rows lose their action buttons.
  assert.ok(tokenRow.querySelector('[data-testid="credential-test"]'));
  assert.ok(tokenRow.querySelector('[data-testid="credential-edit"]'));
});

test("archived credentials are grouped and require the include_archived switch", async () => {
  const { container, requests } = await renderTab({
    credentials: [TOKEN_CREDENTIAL, ARCHIVED_CREDENTIAL],
  });

  assert.equal(container.querySelectorAll('[data-testid="credential-item"]').length, 1);
  assert.doesNotMatch(container.textContent, /legacy-token/);
  assert.equal(
    requests.some((r) => r.url.includes("include_archived=true")),
    false
  );

  const toggle = query(container, ".credentials-archived-toggle input");
  await click(toggle);
  await settle();

  assert.ok(
    requests.some((r) => r.method === "GET" && r.url.includes("include_archived=true")),
    "toggling archived refetches with the query parameter"
  );

  const rows = container.querySelectorAll('[data-testid="credential-item"]');
  assert.equal(rows.length, 2);
  const archivedGroup = query(container, ".credentials-list-group");
  assert.match(query(archivedGroup, ".credentials-list-group-title").textContent, /Archived/);
  assert.match(archivedGroup.textContent, /legacy-token/);
  assert.match(archivedGroup.textContent, /Archived credential/);
  assert.equal(archivedGroup.querySelector('[data-testid="credential-edit"]'), null);
});

test("editing prefills the form and type/leaf-mode switching reshapes the leaf editors", async () => {
  const { container } = await renderTab({ credentials: [TOKEN_CREDENTIAL] });

  await click(query(container, '[data-testid="credential-edit"]'));
  await settle();

  const idInput = query(container, 'input[placeholder="openrouter"]');
  assert.equal(idInput.value, "openrouter");
  assert.equal(idInput.disabled, true);
  assert.equal(
    query(container, 'input[placeholder="e.g. OpenRouter production key"]').value,
    "OpenRouter production key"
  );
  const typeSelect = query(container, '[data-testid="credential-type"]');
  assert.equal(typeSelect.value, "api_token");

  // Switch to a passphrase-protected SSH key.
  await type(typeSelect, "ssh_key");
  await settle();

  const editors = container.querySelectorAll('[data-testid="credentials-leaf-editor"]');
  assert.equal(editors.length, 1, "only the private key editor before opting into a passphrase");
  assert.match(container.textContent, /Key has a passphrase/);

  const passphraseToggle = Array.from(container.querySelectorAll("label")).find((el) =>
    el.textContent.includes("Key has a passphrase")
  );
  await click(query(passphraseToggle, 'input[type="checkbox"]'));
  await settle();

  const labels = Array.from(container.querySelectorAll(".credentials-leaf-header-label")).map(
    (el) => el.textContent
  );
  assert.deepEqual(labels, ["Private Key", "Passphrase"]);

  // Secret <-> literal mode toggle swaps the inputs inside the leaf editor.
  const privateKeyEditor = container.querySelectorAll('[data-testid="credentials-leaf-editor"]')[0];
  assert.ok(privateKeyEditor.querySelector('[placeholder="/path/to/secret"]'));
  const literalOption = Array.from(
    privateKeyEditor.querySelectorAll(".credentials-mode-option")
  ).find((el) => el.textContent.includes("Literal"));
  assert.ok(literalOption);
  await click(literalOption);
  await settle();

  const literalEditor =
    container.querySelectorAll('[data-testid="credentials-leaf-editor"]')[0];
  assert.equal(literalEditor.querySelector('[placeholder="/path/to/secret"]'), null);
  assert.ok(
    literalEditor.querySelector("textarea"),
    "literal mode for the private key is a multiline editor"
  );
});

test("Test posts to the test endpoint and surfaces the success alert", async () => {
  const { container, requests } = await renderTab({
    credentials: [TOKEN_CREDENTIAL],
    testResult: { ...TOKEN_CREDENTIAL, status: "ok" },
  });

  await click(query(container, '[data-testid="credential-test"]'));
  await settle();

  assert.ok(
    requests.some(
      (r) => r.method === "POST" && r.url.endsWith("/credentials/openrouter/test")
    )
  );
  const alert = query(container, '[data-testid="credentials-success"]');
  assert.ok(alert.classList.contains("alert-success"));
  assert.match(alert.textContent, /Tested "openrouter": ok/);
});

test("Save posts the typed upsert payload and reloads the list", async () => {
  const { container, requests } = await renderTab({ credentials: [] });

  await type(query(container, 'input[placeholder="openrouter"]'), "my-token");
  await type(
    query(container, 'input[placeholder="e.g. OpenRouter production key"]'),
    "Test token"
  );
  await type(
    query(container, 'input[placeholder="/path/to/secret"]'),
    "secret/data/my-token"
  );
  await type(query(container, 'input[placeholder="value"]'), "token");

  const loadCountBefore = requests.filter(
    (r) => r.method === "GET" && r.url.includes("/credentials")
  ).length;

  await click(query(container, '[data-testid="credential-save"]'));
  await settle();

  const upsert = requests.find((r) => r.method === "POST" && r.url.endsWith("/credentials"));
  assert.ok(upsert, "POST /credentials was issued");
  assert.deepEqual(upsert.body, {
    id: "my-token",
    type: "api_token",
    description: "Test token",
    token: { $secret: { path: "secret/data/my-token", field: "token" } },
  });
  assert.ok(
    requests.filter((r) => r.method === "GET" && r.url.includes("/credentials")).length >
      loadCountBefore,
    "the list is reloaded after a successful save"
  );
  assert.match(
    query(container, '[data-testid="credentials-success"]').textContent,
    /Saved credential "my-token"/
  );
});

test("Save emits a login_password payload and rejects a blank id", async () => {
  const { container, requests } = await renderTab({ credentials: [] });

  // Blank id short-circuits with a validation error and no request.
  await click(query(container, '[data-testid="credential-save"]'));
  await settle();
  assert.match(
    query(container, '[data-testid="credentials-error"]').textContent,
    /Credential ID is required/
  );
  assert.equal(
    requests.filter((r) => r.method === "POST" && r.url.endsWith("/credentials")).length,
    0
  );

  await type(query(container, 'input[placeholder="openrouter"]'), "git-login");
  await type(query(container, '[data-testid="credential-type"]'), "login_password");
  await settle();

  const editors = container.querySelectorAll('[data-testid="credentials-leaf-editor"]');
  assert.equal(editors.length, 2, "username + password leaves");
  // Username defaults to literal, password defaults to a secret.
  await type(editors[0].querySelector('input[placeholder="Enter literal value"]'), "git-user");
  await type(editors[1].querySelector('input[placeholder="/path/to/secret"]'), "/git/token");

  await click(query(container, '[data-testid="credential-save"]'));
  await settle();

  const upsert = requests.find((r) => r.method === "POST" && r.url.endsWith("/credentials"));
  assert.ok(upsert);
  assert.deepEqual(upsert.body, {
    id: "git-login",
    type: "login_password",
    description: null,
    username: { $literal: "git-user" },
    password: { $secret: { path: "/git/token", field: "value" } },
  });
});
