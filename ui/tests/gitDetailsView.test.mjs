import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, flush, renderComponent, setupClientDom, type } from "./helpers/clientDom.mjs";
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

test("GitDetailsView renders remotes, sandbox & Gitea branches, ahead/behind, and sync controls", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), method: init?.method || "GET", body: init?.body });
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            {
              attachment_id: "att-1",
              mount_name: "seamus",
              mount_path: "/projects/seamus",
              url: "https://github.com/FilipMalczak/seamus",
              configured_branch: "master",
              current_branch: "0077-ui-green-accent-color-scheme",
              branch_changed: true,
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
              gitea_semantic_branch_url: "http://localhost:3001/agent-1/project-seamus-fork/src/branch/seamus/semantic",
              gitea_checkpoint_branch_url: "http://localhost:3001/agent-1/project-seamus-fork/src/branch/seamus/checkpoints",
              gitea_compare_url: "http://localhost:3001/agent-1/project-seamus-fork/compare/1111111...2222222",
              sandbox_branches: [
                {
                  name: "0077-ui-green-accent-color-scheme",
                  short_sha: "2222222",
                  is_current: true,
                  exists_on_gitea: true,
                  ahead_of_gitea: 2,
                  behind_gitea: 0,
                  upstream_status: "missing",
                  mirror_status: "missing",
                  fork_status: "needs_sync",
                },
                {
                  name: "master",
                  short_sha: "1111111",
                  is_current: false,
                  exists_on_gitea: true,
                  ahead_of_gitea: 0,
                  behind_gitea: 0,
                  upstream_ahead: 0,
                  upstream_behind: 1,
                  mirror_ahead: 0,
                  mirror_behind: 0,
                  upstream_status: "needs_sync",
                  mirror_status: "ok",
                  fork_status: "ok",
                },
              ],
              gitea_branches: [
                {
                  name: "master",
                  short_sha: "1111111",
                  is_internal: false,
                  exists_in_sandbox: false,
                  ahead_of_sandbox: null,
                  behind_sandbox: null,
                },
                {
                  name: "0077-ui-green-accent-color-scheme",
                  short_sha: "2222222",
                  is_internal: false,
                  exists_in_sandbox: true,
                  ahead_of_sandbox: 2,
                  behind_sandbox: 0,
                },
                {
                  name: "feature/external",
                  short_sha: "4444444",
                  is_internal: false,
                  exists_in_sandbox: true,
                  ahead_of_sandbox: 1,
                  behind_sandbox: 0,
                },
                {
                  name: "seamus/checkpoints/s/seamus",
                  short_sha: "3333333",
                  is_internal: true,
                  exists_in_sandbox: false,
                  ahead_of_sandbox: null,
                  behind_sandbox: null,
                },
              ],
              branch_matrix: [
                {
                  branch: "master",
                  is_initial: true,
                  is_current: false,
                  is_internal: false,
                  in_upstream: true,
                  in_mirror: true,
                  in_fork: true,
                  in_sandbox: true,
                  upstream_mirror: { ahead: 0, behind: 1, can_push: true, can_pull: true },
                  mirror_fork: { ahead: 0, behind: 0, can_push: true, can_pull: true },
                  fork_sandbox: { ahead: 0, behind: 0, can_push: true, can_pull: true },
                },
                {
                  branch: "0077-ui-green-accent-color-scheme",
                  is_initial: false,
                  is_current: true,
                  is_internal: false,
                  in_upstream: false,
                  in_mirror: false,
                  in_fork: true,
                  in_sandbox: true,
                  upstream_mirror: { ahead: null, behind: null, can_push: false, can_pull: false },
                  mirror_fork: { ahead: null, behind: null, can_push: true, can_pull: false },
                  fork_sandbox: { ahead: 2, behind: 0, can_push: true, can_pull: true },
                },
                {
                  branch: "feature/external",
                  is_initial: false,
                  is_current: false,
                  is_internal: false,
                  in_upstream: false,
                  in_mirror: false,
                  in_fork: true,
                  in_sandbox: true,
                  upstream_mirror: { ahead: null, behind: null, can_push: false, can_pull: false },
                  mirror_fork: { ahead: null, behind: null, can_push: true, can_pull: false },
                  fork_sandbox: { ahead: 1, behind: 0, can_push: true, can_pull: true },
                },
                {
                  branch: "seamus/checkpoints/s/seamus",
                  is_initial: false,
                  is_current: false,
                  is_internal: true,
                  in_upstream: false,
                  in_mirror: false,
                  in_fork: true,
                  in_sandbox: false,
                  upstream_mirror: { ahead: null, behind: null, can_push: false, can_pull: false },
                  mirror_fork: { ahead: null, behind: null, can_push: true, can_pull: false },
                  fork_sandbox: { ahead: null, behind: null, can_push: false, can_pull: false },
                },
              ],
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/matrix/sync")) {
      return new Response(
        JSON.stringify({
          status: "synced",
          repo_id: "att-1",
          edge: "fork_sandbox",
          direction: "push",
          branch: "0077-ui-green-accent-color-scheme",
          output: "Pushed to Fork.",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/fetch")) {
      return new Response(
        JSON.stringify({ status: "fetched", repo_id: "att-1", output: "Fetched upstream refs." }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/gitea/push")) {
      return new Response(
        JSON.stringify({ status: "pushed", repo_id: "att-1", output: "Pushed to Gitea." }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/gitea/pull")) {
      return new Response(
        JSON.stringify({ status: "pulled", repo_id: "att-1", output: "Updated local branch 'master' from Gitea." }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await settle();

  assert.match(container.textContent, /Original Upstream/);
  assert.match(container.textContent, /https:\/\/github\.com\/FilipMalczak\/seamus/);
  assert.match(container.textContent, /Gitea Session Fork/);
  assert.match(container.textContent, /Gitea Mirror/);
  assert.doesNotMatch(container.textContent, /Downstream pull from upstream is not yet enabled/);
  assert.match(container.textContent, /Session Fork Branches/);
  assert.match(container.textContent, /Repo \/ Branch Matrix/);
  assert.ok(container.querySelector(".git-branch-table-header"));
  assert.ok(container.querySelector(".git-peer-ok"));
  assert.ok(container.querySelector(".git-peer-needs-sync"));
  assert.ok(container.querySelector(".git-peer-missing"));
  assert.match(container.textContent, /Push to Git/);
  assert.ok(container.querySelector(".git-matrix-card .git-sync-controls"));

  // Header branch pills: initial and current with explanatory titles
  const initialPill = container.querySelector(".git-branch-pill-initial");
  const currentPill = container.querySelector(".git-branch-pill-current");
  assert.ok(initialPill);
  assert.ok(currentPill);
  assert.match(initialPill.textContent, /initial/);
  assert.match(initialPill.textContent, /master/);
  assert.match(initialPill.getAttribute("title") || "", /Initial branch configured when mounting/);
  assert.match(currentPill.textContent, /current/);
  assert.match(currentPill.textContent, /0077-ui-green-accent-color-scheme/);
  assert.match(currentPill.getAttribute("title") || "", /Current checked-out branch in sandbox/);
  assert.equal(currentPill.classList.contains("changed"), false);
  assert.ok(container.querySelector(".git-badge-initial"));
  assert.ok(container.querySelector(".git-badge-current"));

  // Remotes order: Original Upstream -> Gitea Mirror -> Gitea Session Fork
  const remoteLabels = Array.from(container.querySelectorAll(".git-remote-label")).map((el) =>
    el.textContent?.trim()
  );
  assert.deepEqual(remoteLabels, ["Original Upstream", "Gitea Mirror", "Gitea Session Fork"]);

  // Initial/current branches remain visible, while external and internal visibility are independent.
  const forkBranchCard = container.querySelectorAll(".git-branches-card")[1];
  const branchRows = () => Array.from(forkBranchCard.querySelectorAll(".git-branch-row"));
  assert.ok(branchRows().some((row) => row.textContent?.includes("master")));
  assert.ok(branchRows().some((row) => row.textContent?.includes("0077-ui-green-accent-color-scheme")));
  assert.equal(branchRows().some((row) => row.textContent?.includes("feature/external")), false);
  const branchCardButtons = Array.from(
    container.querySelectorAll(".git-branches-card-header .git-internal-toggle-btn")
  );
  const branchShowExternalBtn = branchCardButtons.find(
    (button) => button.textContent?.trim() === "Show external"
  );
  const branchShowInternalBtn = branchCardButtons.find(
    (button) => button.textContent?.trim() === "Show internal"
  );
  assert.ok(branchShowExternalBtn);
  assert.ok(branchShowInternalBtn);
  await click(branchShowExternalBtn);
  await settle();
  assert.ok(branchRows().some((row) => row.textContent?.includes("feature/external")));
  assert.ok(branchRows().some((row) => row.textContent?.includes("seamus/checkpoints/s/seamus")));
  await click(branchShowInternalBtn);
  await settle();
  assert.ok(branchRows().some((row) => row.textContent?.includes("seamus/checkpoints/s/seamus")));
  const branchHideExternalBtn = Array.from(
    container.querySelectorAll(".git-branches-card-header .git-internal-toggle-btn")
  ).find((button) => button.textContent?.trim() === "Hide external");
  assert.ok(branchHideExternalBtn);
  await click(branchHideExternalBtn);
  await settle();
  assert.equal(branchRows().some((row) => row.textContent?.includes("feature/external")), false);
  assert.ok(branchRows().some((row) => row.textContent?.includes("seamus/checkpoints/s/seamus")));

  // No per-branch Pull buttons in Session Fork Branches card
  const branchCardPullButtons = Array.from(
    container.querySelectorAll(".git-branches-card button")
  ).filter((b) => b.textContent?.trim() === "Pull");
  assert.equal(branchCardPullButtons.length, 0);

  // Matrix renders with staggered repo headers, rows, internal toggle, and is collapsible
  assert.ok(container.querySelector(".git-matrix-table"));
  const headerCells = Array.from(container.querySelectorAll(".git-matrix-table thead th")).map(
    (th) => ({ text: th.textContent?.trim(), colSpan: th.colSpan })
  );
  assert.deepEqual(headerCells, [
    { text: "Branch", colSpan: 1 },
    { text: "Upstream", colSpan: 1 },
    { text: "Mirror", colSpan: 2 },
    { text: "Fork", colSpan: 2 },
    { text: "Sandbox", colSpan: 1 },
  ]);
  assert.match(container.textContent, /2 commits ahead/);
  assert.match(container.textContent, /1 commit behind/);
  assert.match(container.textContent, /Push moves changes to the left/);
  assert.equal(container.querySelector(".git-matrix-row-internal"), null);
  assert.equal(
    Array.from(container.querySelectorAll(".git-matrix-table tbody tr")).some((row) =>
      row.textContent?.includes("feature/external")
    ),
    false
  );
  assert.equal(
    Array.from(container.querySelectorAll(".git-matrix-table tbody tr")).some((row) =>
      row.textContent?.includes("0077-ui-green-accent-color-scheme")
    ),
    true
  );
  assert.equal(
    Array.from(container.querySelectorAll(".git-branch-row")).some((row) =>
      row.textContent?.includes("feature/external")
    ),
    false
  );

  const matrixShowExternalBtn = Array.from(
    container.querySelectorAll(".git-matrix-card .git-internal-toggle-btn")
  ).find((button) => button.textContent?.trim() === "Show external");
  assert.ok(matrixShowExternalBtn);
  await click(matrixShowExternalBtn);
  await settle();
  assert.ok(
    Array.from(container.querySelectorAll(".git-matrix-table tbody tr")).some((row) =>
      row.textContent?.includes("feature/external")
    )
  );

  const matrixShowInternalBtn = Array.from(
    container.querySelectorAll(".git-matrix-card .git-internal-toggle-btn")
  ).find((button) => button.textContent?.trim() === "Show internal");
  assert.ok(matrixShowInternalBtn);
  await click(matrixShowInternalBtn);
  await settle();
  const internalMatrixRow = container.querySelector(".git-matrix-row-internal");
  assert.ok(internalMatrixRow);
  assert.ok(internalMatrixRow.querySelector(".git-matrix-td-crossed"));
  const internalMirrorForkPush = internalMatrixRow.querySelector(
    'button[title="Push \'seamus/checkpoints/s/seamus\' from Fork to Mirror"]'
  );
  assert.ok(internalMirrorForkPush);
  assert.equal(internalMirrorForkPush.disabled, false);
  assert.equal(matrixShowExternalBtn.textContent?.trim(), "Hide external");
  const matrixHideExternalBtn = Array.from(
    container.querySelectorAll(".git-matrix-card .git-internal-toggle-btn")
  ).find((button) => button.textContent?.trim() === "Hide external");
  assert.ok(matrixHideExternalBtn);
  await click(matrixHideExternalBtn);
  await settle();
  assert.ok(container.querySelector(".git-matrix-row-internal"));
  assert.equal(
    Array.from(container.querySelectorAll(".git-matrix-table tbody tr")).some((row) =>
      row.textContent?.includes("feature/external")
    ),
    false
  );
  await click(
    Array.from(container.querySelectorAll(".git-matrix-card .git-internal-toggle-btn")).find(
      (button) => button.textContent?.trim() === "Show external"
    )
  );
  await settle();

  // Trigger matrix sync button click
  const matrixPushBtn = container.querySelector(
    'button[title="Push \'0077-ui-green-accent-color-scheme\' from Sandbox to Fork"]'
  );
  assert.ok(matrixPushBtn);
  await click(matrixPushBtn);
  await settle();
  assert.ok(calls.some((c) => c.url.includes("/matrix/sync") && c.method === "POST"));

  const matrixToggleBtn = container.querySelector(
    'button[aria-label="Collapse seamus repo/branch matrix"]'
  );
  assert.ok(matrixToggleBtn);
  await click(matrixToggleBtn);
  await settle();
  assert.equal(container.querySelector(".git-matrix-table"), null);
  await click(
    container.querySelector('button[aria-label="Expand seamus repo/branch matrix"]')
  );
  await settle();
  assert.ok(container.querySelector(".git-matrix-table"));

  // Per-repo card is collapsible
  const repoToggleBtn = container.querySelector(
    'button[aria-label="Collapse seamus repository details"]'
  );
  assert.ok(repoToggleBtn);
  await click(repoToggleBtn);
  await settle();
  assert.equal(container.querySelector(".git-repo-card-body"), null);
  await click(
    container.querySelector('button[aria-label="Expand seamus repository details"]')
  );
  await settle();
  assert.ok(container.querySelector(".git-repo-card-body"));

  const pushBtn = Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.includes("Push 0077-ui-green-accent-color-scheme → Gitea")
  );
  assert.ok(pushBtn);
  await click(pushBtn);
  await settle();
  assert.ok(calls.some((c) => c.url.includes("/gitea/push") && c.method === "POST"));

  // Directional peer counts: downstream-only (↓1) against Upstream on 'master'
  const masterRow = Array.from(container.querySelectorAll(".git-branch-row")).find(
    (row) => row.querySelector(".git-branch-name")?.textContent === "master"
  );
  assert.ok(masterRow);
  const peerCounts = masterRow.querySelectorAll(".git-peer-count");
  assert.equal(peerCounts.length, 1);
  assert.equal(peerCounts[0].textContent, "↓1");
  const upstreamCell = masterRow.querySelector(".git-peer-needs-sync");
  assert.ok(upstreamCell);
  assert.match(upstreamCell.getAttribute("title") || "", /0?1 behind Upstream/);

  await unmount();
});

test("GitDetailsView triggers upstream Fetch from the tab header and repo card", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), method: init?.method || "GET" });
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            {
              attachment_id: "att-1",
              mount_name: "seamus",
              mount_path: "/projects/seamus",
              url: "https://github.com/FilipMalczak/seamus",
              configured_branch: "master",
              current_branch: "master",
              branch_changed: false,
              base_commit: "1111111",
              head_commit: "2222222",
              has_uncommitted_changes: false,
              uncommitted_files_count: 0,
              has_credential: true,
              credential_id: "github-seamus",
              upstream_fetch_error: null,
              gitea_enabled: false,
              gitea_repo_url: null,
              gitea_mirror_url: null,
              sandbox_branches: [],
              gitea_branches: [],
              branch_matrix: [],
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(
      JSON.stringify({ status: "fetched", repo_id: "att-1", output: "Fetched upstream refs." }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await waitFor(() => container.querySelector(".git-repo-card-body"));

  // Tab-wide Fetch hits every repository's upstream fetch route.
  const headerFetchBtn = Array.from(container.querySelectorAll("button")).find(
    (b) => b.textContent?.trim() === "Fetch"
  );
  assert.ok(headerFetchBtn);
  await click(headerFetchBtn);
  assert.ok(
    await waitFor(() =>
      calls.some(
        (c) => c.method === "POST" && c.url.includes("/repositories/att-1/fetch")
      )
    )
  );
  assert.ok(
    await waitFor(() => /Fetched upstream refs/.test(container.textContent || ""))
  );

  // The per-repo Fetch button is re-enabled once the tab-wide fetch settles.
  const repoFetchBtn = container.querySelector(
    'button[title="Fetch latest upstream refs for seamus"]'
  );
  assert.ok(repoFetchBtn);
  await waitFor(() => !repoFetchBtn.disabled);
  const callsBeforeRepoFetch = calls.length;
  await click(repoFetchBtn);
  assert.ok(
    await waitFor(() =>
      calls
        .slice(callsBeforeRepoFetch)
        .some((c) => c.method === "POST" && c.url.includes("/fetch"))
    )
  );

  await unmount();
});

test("GitDetailsView renders inline upstream fetch errors without breaking the tab", async () => {
  globalThis.fetch = async (url) => {
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            {
              attachment_id: "att-1",
              mount_name: "seamus",
              mount_path: "/projects/seamus",
              url: "https://github.com/FilipMalczak/seamus",
              configured_branch: "master",
              current_branch: "master",
              branch_changed: false,
              base_commit: "1111111",
              head_commit: "1111111",
              has_uncommitted_changes: false,
              uncommitted_files_count: 0,
              has_credential: false,
              credential_id: null,
              upstream_fetch_error: "host unreachable",
              gitea_enabled: false,
              gitea_repo_url: null,
              gitea_mirror_url: null,
              sandbox_branches: [],
              gitea_branches: [],
              branch_matrix: [],
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await settle();

  const errorBlock = container.querySelector(".git-action-msg.err");
  assert.ok(errorBlock);
  assert.match(errorBlock.textContent, /Upstream fetch failed/);
  assert.match(errorBlock.textContent, /host unreachable/);
  assert.match(container.textContent, /Original Upstream/);

  await unmount();
});

test("BranchSyncMatrix switches Push to Force push and sends force=true when both ahead and behind > 0", async () => {
  const syncPayloads = [];
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            {
              attachment_id: "att-fp",
              mount_name: "seamus",
              mount_path: "/projects/seamus",
              url: "https://github.com/FilipMalczak/seamus",
              configured_branch: "master",
              current_branch: "rebased-branch",
              branch_changed: true,
              base_commit: "1111111",
              head_commit: "2222222",
              has_uncommitted_changes: false,
              uncommitted_files_count: 0,
              has_credential: true,
              credential_id: "github-seamus",
              gitea_enabled: true,
              sandbox_branches: [],
              gitea_branches: [],
              branch_matrix: [
                {
                  branch: "rebased-branch",
                  is_initial: false,
                  is_current: true,
                  is_internal: false,
                  in_upstream: true,
                  in_mirror: true,
                  in_fork: true,
                  in_sandbox: true,
                  upstream_mirror: { ahead: 0, behind: 2, can_push: true, can_pull: true },
                  mirror_fork: { ahead: 3, behind: 0, can_push: true, can_pull: true },
                  fork_sandbox: { ahead: 2, behind: 1, can_push: true, can_pull: true },
                },
              ],
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/matrix/sync")) {
      syncPayloads.push(JSON.parse(String(init?.body || "{}")));
      return new Response(
        JSON.stringify({
          status: "synced",
          repo_id: "att-fp",
          edge: "fork_sandbox",
          direction: "push",
          branch: "rebased-branch",
          output: "Force pushed.",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await settle();

  // Diverged cell (2 ahead, 1 behind) -> "Force push" with force class and (--force) title
  const forcePushBtn = container.querySelector(
    'button[title="Force push \'rebased-branch\' from Sandbox to Fork (--force)"]'
  );
  assert.ok(forcePushBtn);
  assert.equal(forcePushBtn.textContent?.trim(), "Force push");
  assert.equal(forcePushBtn.classList.contains("git-matrix-force-push-btn"), true);

  // Non-diverged cells (0 ahead / 2 behind, and 3 ahead / 0 behind) -> regular "Push"
  const normalPushBtn = container.querySelector(
    'button[title="Push \'rebased-branch\' from Fork to Mirror"]'
  );
  assert.ok(normalPushBtn);
  assert.equal(normalPushBtn.textContent?.trim(), "Push");
  assert.equal(normalPushBtn.classList.contains("git-matrix-force-push-btn"), false);

  const behindOnlyPushBtn = container.querySelector(
    'button[title="Push \'rebased-branch\' from Mirror to Upstream"]'
  );
  assert.ok(behindOnlyPushBtn);
  assert.equal(behindOnlyPushBtn.textContent?.trim(), "Push");
  assert.equal(behindOnlyPushBtn.classList.contains("git-matrix-force-push-btn"), false);

  // Clicking Force push sends force: true
  await click(forcePushBtn);
  await settle();
  assert.deepEqual(syncPayloads[0], {
    edge: "fork_sandbox",
    direction: "push",
    branch: "rebased-branch",
    force: true,
  });

  // Clicking normal Push sends force: false
  await click(normalPushBtn);
  await settle();
  assert.deepEqual(syncPayloads[1], {
    edge: "mirror_fork",
    direction: "push",
    branch: "rebased-branch",
    force: false,
  });

  await unmount();
});


function repoPayload(overrides = {}) {
  return {
    attachment_id: "att-1",
    mount_name: "seamus",
    mount_path: "/projects/seamus",
    url: "https://github.com/FilipMalczak/seamus",
    configured_branch: "master",
    current_branch: "master",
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
    branch_matrix: [],
    ...overrides,
  };
}


test("GitDetailsView commits all uncommitted changes from the repo card", async () => {
  const calls = [];
  let dirty = true;
  globalThis.fetch = async (url, init) => {
    const body = init?.body;
    calls.push({ url: String(url), method: init?.method || "GET", body });
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            repoPayload({
              has_uncommitted_changes: dirty,
              uncommitted_files_count: dirty ? 2 : 0,
            }),
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/commit")) {
      const parsed = JSON.parse(body);
      if (!parsed.message.trim()) {
        return new Response(JSON.stringify({ detail: "Commit message cannot be empty." }), {
          status: 400,
          headers: { "Content-Type": "application/json" },
        });
      }
      dirty = false;
      return new Response(
        JSON.stringify({
          status: "committed",
          repo_id: "att-1",
          output: "Committed 2 files: abc1234 commit all from ui",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await waitFor(() => container.querySelector(".git-commit-panel"));

  const input = container.querySelector(".git-commit-input");
  const commitBtn = container.querySelector("button.git-commit-btn");
  assert.ok(input);
  assert.ok(commitBtn);
  assert.equal(input.disabled, false);
  assert.equal(commitBtn.disabled, true);
  assert.match(container.textContent, /Stages and commits all 2 uncommitted change/);

  await type(input, "commit all from ui");
  assert.equal(commitBtn.disabled, false);

  const detailFetchesBefore = calls.filter(
    (c) => c.method === "GET" && c.url.endsWith("/git-details")
  ).length;
  await click(commitBtn);
  await waitFor(() => /Committed 2 files/.test(container.textContent || ""));

  const commitCall = calls.find(
    (c) => c.method === "POST" && c.url.includes("/repositories/att-1/commit")
  );
  assert.ok(commitCall);
  assert.equal(JSON.parse(commitCall.body).message, "commit all from ui");
  assert.ok(container.querySelector(".git-action-msg.ok"));
  assert.match(container.querySelector(".git-action-msg.ok").textContent, /Committed 2 files/);
  assert.equal(container.querySelector(".git-commit-input").value, "");
  assert.ok(
    await waitFor(
      () =>
        calls.filter((c) => c.method === "GET" && c.url.endsWith("/git-details")).length >
        detailFetchesBefore
    )
  );

  // A clean working copy disables the control and explains why.
  await waitFor(() => container.querySelector(".git-commit-input").disabled === true);
  assert.equal(container.querySelector("button.git-commit-btn").disabled, true);
  assert.match(container.textContent, /Working copy is clean; nothing to commit/);

  await unmount();
});


test("GitDetailsView keeps commit-all disabled and surfaces backend errors", async () => {
  globalThis.fetch = async (url, init) => {
    if (String(url).endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [repoPayload({ has_uncommitted_changes: true, uncommitted_files_count: 1 })],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (String(url).includes("/commit")) {
      return new Response(
        JSON.stringify({ detail: "Resolve merge conflicts before committing (unmerged paths: 1)." }),
        { status: 400, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await waitFor(() => container.querySelector(".git-commit-input"));

  const input = container.querySelector(".git-commit-input");
  const commitBtn = container.querySelector("button.git-commit-btn");

  // Whitespace alone never enables the action, even with a dirty working copy.
  await type(input, "   ");
  assert.equal(commitBtn.disabled, true);

  await type(input, "attempted commit");
  assert.equal(commitBtn.disabled, false);
  await click(commitBtn);
  await waitFor(() => container.querySelector(".git-action-msg.err"));
  assert.match(container.querySelector(".git-action-msg.err").textContent, /Resolve merge conflicts/);
  // The message survives a failure so the user can retry after resolving.
  assert.equal(container.querySelector(".git-commit-input").value, "attempted commit");

  await unmount();
});


test("every branch-name surface in the GIT details tab exposes a copy action", async () => {
  const copied = [];
  Object.defineProperty(globalThis.navigator, "clipboard", {
    configurable: true,
    value: {
      writeText: async (text) => {
        copied.push(text);
      },
    },
  });

  globalThis.fetch = async (url) => {
    const target = String(url);
    if (target.endsWith("/git-details")) {
      return new Response(
        JSON.stringify({
          agent_id: AGENT_ID,
          session_id: SESSION_ID,
          repositories: [
            repoPayload({
              sandbox_branches: [
                {
                  name: "master",
                  short_sha: "1111111",
                  is_current: false,
                  exists_on_gitea: true,
                  ahead_of_gitea: 0,
                  behind_gitea: 0,
                  upstream_status: "ok",
                  mirror_status: "ok",
                  fork_status: "ok",
                },
              ],
              gitea_branches: [
                {
                  name: "seamus/semantic",
                  short_sha: "3333333",
                  is_internal: false,
                  exists_in_sandbox: true,
                  ahead_of_sandbox: 0,
                  behind_sandbox: 0,
                  upstream_status: "ok",
                  mirror_status: "ok",
                  sandbox_status: "ok",
                },
              ],
              branch_matrix: [
                {
                  branch: "master",
                  is_initial: true,
                  is_current: true,
                  is_internal: false,
                  in_upstream: true,
                  in_mirror: true,
                  in_fork: true,
                  in_sandbox: true,
                  upstream_mirror: { ahead: 0, behind: 0, can_push: true, can_pull: true },
                  mirror_fork: { ahead: 0, behind: 0, can_push: true, can_pull: true },
                  fork_sandbox: { ahead: 0, behind: 0, can_push: true, can_pull: true },
                },
              ],
            }),
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (target.endsWith("/branches")) {
      return new Response(
        JSON.stringify({
          repo_id: "att-1",
          mount_name: "seamus",
          branches: ["master", "feature/two"],
          has_credential: true,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return new Response(JSON.stringify({}), { status: 200 });
  };

  const { container, unmount } = await renderComponent(
    React.createElement(GitDetailsView, { agentId: AGENT_ID, sessionId: SESSION_ID })
  );
  await waitFor(() => container.querySelector(".git-repo-card-body"));

  const copyFor = async (root) => {
    const btn = root?.querySelector(".git-branch-copy-btn");
    assert.ok(btn, `expected a copy button inside ${root?.className}`);
    const before = copied.length;
    await click(btn);
    await flush(() => {});
    assert.equal(copied.length, before + 1);
    return copied[copied.length - 1];
  };

  // Header pills
  assert.equal(
    await copyFor(container.querySelector(".git-branch-pill-initial")),
    "master"
  );
  assert.equal(
    await copyFor(container.querySelector(".git-branch-pill-current")),
    "master"
  );

  // Original Upstream meta line
  assert.equal(await copyFor(container.querySelector(".git-remote-branch")), "master");

  // Sandbox branch row and session-fork branch row (the two branch cards)
  const branchCards = Array.from(container.querySelectorAll(".git-branches-card"));
  assert.equal(branchCards.length, 2);
  assert.equal(await copyFor(branchCards[0].querySelector(".git-branch-row")), "master");
  const showExternalButton = Array.from(
    branchCards[1].querySelectorAll(".git-internal-toggle-btn")
  ).find((button) => button.textContent?.trim() === "Show external");
  assert.ok(showExternalButton);
  await click(showExternalButton);
  await flush(() => {});
  assert.equal(
    await copyFor(branchCards[1].querySelector(".git-branch-row")),
    "seamus/semantic"
  );

  // Matrix branch cell
  assert.equal(await copyFor(container.querySelector(".git-matrix-td-branch")), "master");

  // Push to Git popover: copying a branch must not toggle its checkbox
  const pushBtn = Array.from(container.querySelectorAll("button")).find(
    (b) => b.textContent?.trim() === "Push to Git"
  );
  assert.ok(pushBtn);
  await click(pushBtn);
  assert.ok(await waitFor(() => container.querySelector(".git-push-branch-row")));

  const branchRow = Array.from(container.querySelectorAll(".git-push-branch-row")).find(
    (row) => row.textContent?.includes("feature/two")
  );
  assert.ok(branchRow);
  const checkbox = branchRow.querySelector("input[type=checkbox]");
  assert.equal(checkbox.checked, false);
  assert.equal(await copyFor(branchRow), "feature/two");
  assert.equal(checkbox.checked, false);

  await unmount();
});
