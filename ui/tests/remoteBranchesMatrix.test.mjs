import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let GitDetailsView;

const AGENT_ID = "11111111-1111-4111-8111-111111111111";
const SESSION_ID = "22222222-2222-4222-8222-222222222222";

async function settle() {
  const { act } = await import("react");
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
}

async function waitFor(predicate, timeoutMs = 2000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return true;
    await settle();
  }
  return predicate();
}

function edge(ahead, behind, canPush = true, canPull = true) {
  return { ahead, behind, can_push: canPush, can_pull: canPull };
}

function repoFixture(overrides = {}) {
  return {
    attachment_id: "att-1",
    mount_name: "seamus",
    mount_path: "/projects/seamus",
    url: "https://github.com/FilipMalczak/seamus",
    configured_branch: "master",
    current_branch: "main",
    branch_changed: false,
    base_commit: "1111111",
    head_commit: "2222222",
    has_uncommitted_changes: false,
    uncommitted_files_count: 0,
    has_credential: true,
    credential_id: "github-seamus",
    upstream_fetch_error: null,
    gitea_enabled: true,
    gitea_repo_url: "http://localhost:3001/agent-1/project-seamus-fork",
    gitea_mirror_url: "http://localhost:3001/mirrors/project-seamus",
    sandbox_branches: [],
    gitea_branches: [],
    branch_matrix: [
      {
        branch: "main",
        is_initial: true,
        is_current: true,
        is_internal: false,
        in_upstream: true,
        in_mirror: true,
        in_fork: true,
        in_sandbox: true,
        upstream_mirror: edge(2, 0),
        mirror_fork: edge(1, 0),
        fork_sandbox: edge(0, 3),
      },
      {
        branch: "release/1.x",
        is_initial: false,
        is_current: false,
        is_internal: false,
        in_upstream: true,
        in_mirror: true,
        in_fork: true,
        in_sandbox: true,
        upstream_mirror: edge(7, 4),
        mirror_fork: edge(0, 0),
        fork_sandbox: edge(5, 0),
      },
      {
        branch: "seamus/checkpoints/s1/repo",
        is_initial: false,
        is_current: false,
        is_internal: true,
        in_upstream: false,
        in_mirror: false,
        in_fork: true,
        in_sandbox: false,
        upstream_mirror: edge(null, null, false, false),
        mirror_fork: edge(null, null, false, false),
        fork_sandbox: edge(null, null, false, false),
      },
    ],
    ...overrides,
  };
}

function gitDetailsResponse(repo) {
  return new Response(
    JSON.stringify({
      agent_id: AGENT_ID,
      session_id: SESSION_ID,
      repositories: [repo],
    }),
    { status: 200, headers: { "Content-Type": "application/json" } }
  );
}

async function renderTab() {
  const rendered = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await waitFor(() => rendered.container.querySelector(".git-chain-card"));
  return rendered;
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ GitDetailsView } = await loadModule("components/GitDetailsView.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

beforeEach(() => {
  globalThis.fetch = async () => new Response(JSON.stringify({}), { status: 200 });
});

test("renders the Remote branches section between the branches grid and the branch matrix", async () => {
  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repoFixture())
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();

  const card = container.querySelector(".git-chain-card");
  assert.ok(card);
  assert.match(card.textContent, /Remote branches/);

  // Section order: branches grid, Remote branches, Repo / Branch Matrix.
  const grid = container.querySelector(".git-branches-grid");
  const matrix = container.querySelector(".git-matrix-card");
  assert.ok(grid && matrix);
  assert.equal(
    grid.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING,
    Node.DOCUMENT_POSITION_FOLLOWING
  );
  assert.equal(
    card.compareDocumentPosition(matrix) & Node.DOCUMENT_POSITION_FOLLOWING,
    Node.DOCUMENT_POSITION_FOLLOWING
  );

  const headers = Array.from(card.querySelectorAll(".git-chain-table thead th")).map((th) =>
    th.textContent?.trim()
  );
  assert.deepEqual(headers, ["±", "Upstream", "Mirror", "Fork", "Sandbox"]);

  const rowLabels = Array.from(card.querySelectorAll("tbody .git-chain-row-label")).map((td) =>
    td.textContent?.trim()
  );
  assert.deepEqual(rowLabels, ["Δ", "Sandbox", "Fork", "Mirror", "Upstream"]);

  assert.match(card.textContent, /Rows are "from", columns are "to"/);

  await unmount();
});

test("branch picker drops internal branches and defaults to the current branch", async () => {
  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repoFixture())
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();

  const picker = container.querySelector('select[aria-label="Remote branch for seamus"]');
  assert.ok(picker);
  const options = Array.from(picker.querySelectorAll("option")).map((o) => o.value);
  assert.deepEqual(options, ["main", "release/1.x"]);
  assert.equal(picker.value, "main");

  const summaryValues = () =>
    Array.from(container.querySelectorAll(".git-chain-summary-cell")).map((td) =>
      td.textContent?.trim()
    );
  assert.deepEqual(summaryValues(), ["↑2 / ↓0", "↑1 / ↓0", "↑0 / ↓3", "—"]);

  await type(picker, "release/1.x");
  await settle();
  assert.deepEqual(summaryValues(), ["↑7 / ↓4", "↑0 / ↓0", "↑5 / ↓0", "—"]);

  await unmount();
});

test("only the strictly world-ward triangle of cells is actionable", async () => {
  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repoFixture())
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();

  const disabledCells = container.querySelectorAll(".git-chain-td-disabled");
  const activeCells = container.querySelectorAll(".git-chain-td:not(.git-chain-td-disabled)");
  assert.equal(disabledCells.length, 10);
  assert.equal(activeCells.length, 6);
  assert.equal(container.querySelectorAll(".git-chain-push-btn").length, 6);
  assert.equal(container.querySelectorAll(".git-chain-pull-btn").length, 6);

  for (const td of disabledCells) {
    assert.equal(td.textContent?.trim(), "—");
  }

  await unmount();
});

test("Push in the sandbox → upstream cell posts a single chain request and renders its output", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    const target = String(url);
    calls.push({ url: target, method: init?.method || "GET", body: init?.body });
    if (target.endsWith("/git-details")) {
      return gitDetailsResponse(repoFixture());
    }
    if (target.includes("/matrix/sync-chain")) {
      return new Response(
        JSON.stringify({
          status: "synced",
          repo_id: "att-1",
          branch: "main",
          direction: "push",
          from: "sandbox",
          to: "upstream",
          hops: [
            { edge: "fork_sandbox", direction: "push", output: "Pushed to Fork." },
            { edge: "mirror_fork", direction: "push", output: "Pushed to Mirror." },
            { edge: "upstream_mirror", direction: "push", output: "Pushed to Upstream." },
          ],
          output: "Chained 3 hops.",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderTab();

  const sandboxRow = Array.from(container.querySelectorAll(".git-chain-row")).find(
    (tr) => tr.querySelector(".git-chain-row-label")?.textContent === "Sandbox"
  );
  assert.ok(sandboxRow);
  const upstreamCell = sandboxRow.querySelectorAll(".git-chain-td")[0];
  const pushBtn = upstreamCell.querySelector(".git-chain-push-btn");
  assert.ok(pushBtn);
  assert.equal(pushBtn.disabled, false);
  assert.equal(
    pushBtn.getAttribute("title"),
    "Push 'main' from Sandbox to Upstream (upstream→mirror→fork→sandbox)"
  );

  await click(pushBtn);
  await waitFor(() => /Chained 3 hops/.test(container.textContent || ""));

  const chainCalls = calls.filter((c) => c.url.includes("/matrix/sync-chain"));
  assert.equal(chainCalls.length, 1);
  assert.equal(chainCalls[0].method, "POST");
  assert.ok(chainCalls[0].url.includes("/repositories/att-1/matrix/sync-chain"));
  assert.deepEqual(JSON.parse(chainCalls[0].body), {
    branch: "main",
    direction: "push",
    from: "sandbox",
    to: "upstream",
  });

  const message = container.querySelector(".git-action-msg.ok");
  assert.ok(message);
  assert.match(message.textContent, /Chained 3 hops/);

  await unmount();
});

test("a failed chain surfaces the backend detail and re-enables the buttons", async () => {
  globalThis.fetch = async (url) => {
    const target = String(url);
    if (target.endsWith("/git-details")) {
      return gitDetailsResponse(repoFixture());
    }
    if (target.includes("/matrix/sync-chain")) {
      return new Response(
        JSON.stringify({
          detail:
            "Matrix chain sync failed: Chain sync failed at hop 2/3 (mirror_fork pull): boom. Completed hops: 1/3.",
        }),
        { status: 502, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderTab();

  const sandboxRow = Array.from(container.querySelectorAll(".git-chain-row")).find(
    (tr) => tr.querySelector(".git-chain-row-label")?.textContent === "Sandbox"
  );
  const pullBtn = sandboxRow.querySelectorAll(".git-chain-td")[0].querySelector(
    ".git-chain-pull-btn"
  );
  assert.ok(pullBtn);

  await click(pullBtn);
  await waitFor(() => Boolean(container.querySelector(".git-action-msg.err")));

  const message = container.querySelector(".git-action-msg.err");
  assert.match(message.textContent, /hop 2\/3/);
  assert.match(message.textContent, /mirror_fork pull/);
  assert.equal(pullBtn.disabled, false);

  await unmount();
});

test("a cell is pull-disabled when any hop in the chain cannot pull", async () => {
  const repo = repoFixture();
  repo.branch_matrix[0].mirror_fork = edge(1, 0, true, false);

  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repo)
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();

  const sandboxRow = Array.from(container.querySelectorAll(".git-chain-row")).find(
    (tr) => tr.querySelector(".git-chain-row-label")?.textContent === "Sandbox"
  );
  const upstreamCell = sandboxRow.querySelectorAll(".git-chain-td")[0];
  const pullBtn = upstreamCell.querySelector(".git-chain-pull-btn");
  const pushBtn = upstreamCell.querySelector(".git-chain-push-btn");

  assert.equal(pullBtn.disabled, true);
  assert.equal(pullBtn.getAttribute("title"), "Unavailable: mirror_fork pull");
  // Push availability is evaluated on its own hop set.
  assert.equal(pushBtn.disabled, false);

  // The single-hop sandbox → fork cell is unaffected: it never crosses mirror_fork.
  const forkCell = sandboxRow.querySelectorAll(".git-chain-td")[2];
  assert.equal(forkCell.querySelector(".git-chain-pull-btn").disabled, false);

  // The sandbox → mirror cell does cross mirror_fork, so it stays blocked.
  const mirrorCell = sandboxRow.querySelectorAll(".git-chain-td")[1];
  assert.equal(mirrorCell.querySelector(".git-chain-pull-btn").disabled, true);

  await unmount();
});
