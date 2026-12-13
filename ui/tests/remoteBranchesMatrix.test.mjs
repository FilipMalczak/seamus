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

function rowByLabel(container, label) {
  return Array.from(container.querySelectorAll(".git-chain-row")).find(
    (tr) => tr.querySelector(".git-chain-row-label")?.textContent === label
  );
}

test("pushing a sandbox-only branch to upstream is enabled", async () => {
  // Regression: the reported use case. The branch exists only in the sandbox, so `mirror_fork`
  // and `upstream_mirror` report can_push=false (nothing to push *from* yet) even though the
  // first hop creates it on the fork and the next one on the mirror. Gating on every hop
  // disabled the most common shortcut.
  const repo = repoFixture();
  repo.current_branch = "feat/sandbox-only";
  repo.branch_matrix = [
    {
      branch: "feat/sandbox-only",
      is_initial: false,
      is_current: true,
      is_internal: false,
      in_upstream: false,
      in_mirror: false,
      in_fork: false,
      in_sandbox: true,
      upstream_mirror: edge(null, null, false, false),
      mirror_fork: edge(null, null, false, false),
      fork_sandbox: edge(0, 0, true, false),
    },
    repo.branch_matrix[2],
  ];

  const calls = [];
  globalThis.fetch = async (url, init) => {
    const target = String(url);
    calls.push({ url: target, method: init?.method || "GET", body: init?.body });
    if (target.endsWith("/git-details")) {
      return gitDetailsResponse(repo);
    }
    if (target.includes("/matrix/sync-chain")) {
      return new Response(
        JSON.stringify({ status: "synced", repo_id: "att-1", output: "Chained 3 hops." }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderTab();

  const sandboxRow = rowByLabel(container, "Sandbox");
  const upstreamCell = sandboxRow.querySelectorAll(".git-chain-td")[0];
  const pushBtn = upstreamCell.querySelector(".git-chain-push-btn");
  assert.equal(pushBtn.disabled, false);

  await click(pushBtn);
  await waitFor(() => calls.some((c) => c.method === "POST" && c.url.includes("/matrix/sync-chain")));

  const chainCall = calls.find((c) => c.url.includes("/matrix/sync-chain"));
  assert.deepEqual(JSON.parse(chainCall.body), {
    branch: "feat/sandbox-only",
    direction: "push",
    from: "sandbox",
    to: "upstream",
  });

  await unmount();
});

test("chain availability is decided by the first hop, not by every hop", async () => {
  const repo = repoFixture();
  // `main` exists everywhere, so a blocked first hop is a genuine block.
  repo.branch_matrix[0].fork_sandbox = edge(0, 3, false, true);
  // A hop in the middle of the push chain is not the one that starts it.
  repo.branch_matrix[0].mirror_fork = edge(1, 0, false, true);

  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repo)
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();
  const sandboxRow = rowByLabel(container, "Sandbox");

  // Push starts at fork_sandbox, which is blocked here.
  const upstreamPush = sandboxRow
    .querySelectorAll(".git-chain-td")[0]
    .querySelector(".git-chain-push-btn");
  assert.equal(upstreamPush.disabled, true);
  assert.equal(upstreamPush.getAttribute("title"), "Unavailable: fork_sandbox push");

  // Sandbox → fork is also its own first hop, so it is blocked for the same reason.
  const forkPush = sandboxRow
    .querySelectorAll(".git-chain-td")[2]
    .querySelector(".git-chain-push-btn");
  assert.equal(forkPush.disabled, true);

  // Pull's first hop is fork_sandbox too (can_pull), so the pull chain stays available.
  const upstreamPull = sandboxRow
    .querySelectorAll(".git-chain-td")[0]
    .querySelector(".git-chain-pull-btn");
  assert.equal(upstreamPull.disabled, false);

  await unmount();
});

test("pull is enabled for a branch that exists only upstream", async () => {
  const repo = repoFixture();
  repo.current_branch = "release/2.0";
  repo.branch_matrix = [
    {
      branch: "release/2.0",
      is_initial: false,
      is_current: true,
      is_internal: false,
      in_upstream: true,
      in_mirror: false,
      in_fork: false,
      in_sandbox: false,
      upstream_mirror: edge(null, 4, false, true),
      mirror_fork: edge(null, null, false, false),
      fork_sandbox: edge(null, null, false, false),
    },
  ];

  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repo)
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();
  const sandboxRow = rowByLabel(container, "Sandbox");

  // Pull starts at upstream_mirror (can_pull); later hops are satisfied by earlier ones.
  const pullBtn = sandboxRow
    .querySelectorAll(".git-chain-td")[0]
    .querySelector(".git-chain-pull-btn");
  assert.equal(pullBtn.disabled, false);

  // Pushing it back out starts at fork_sandbox, where the branch does not exist.
  const pushBtn = sandboxRow
    .querySelectorAll(".git-chain-td")[0]
    .querySelector(".git-chain-push-btn");
  assert.equal(pushBtn.disabled, true);

  await unmount();
});

test("an upstream push chain is disabled without a Git credential", async () => {
  const repo = repoFixture({ has_credential: false, credential_id: null });

  globalThis.fetch = async (url) =>
    String(url).endsWith("/git-details")
      ? gitDetailsResponse(repo)
      : new Response(JSON.stringify({}), { status: 200 });

  const { container, unmount } = await renderTab();
  const sandboxRow = rowByLabel(container, "Sandbox");

  // The upstream edge's own flags cannot express "no credential", so the UI must.
  const upstreamPush = sandboxRow
    .querySelectorAll(".git-chain-td")[0]
    .querySelector(".git-chain-push-btn");
  assert.equal(upstreamPush.disabled, true);
  assert.equal(upstreamPush.getAttribute("title"), "Unavailable: no Git credential push");

  // Chains that stop at the fork need no credential.
  const forkPush = sandboxRow
    .querySelectorAll(".git-chain-td")[2]
    .querySelector(".git-chain-push-btn");
  assert.equal(forkPush.disabled, false);

  await unmount();
});
