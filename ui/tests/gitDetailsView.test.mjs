import assert from "node:assert/strict";
import test, { after, before, beforeEach } from "node:test";

import { click, renderComponent, setupClientDom } from "./helpers/clientDom.mjs";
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
                },
                {
                  name: "master",
                  short_sha: "1111111",
                  is_current: false,
                  exists_on_gitea: true,
                  ahead_of_gitea: 0,
                  behind_gitea: 0,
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
                  name: "seamus/checkpoints/s/seamus",
                  short_sha: "3333333",
                  is_internal: true,
                  exists_in_sandbox: false,
                  ahead_of_sandbox: null,
                  behind_sandbox: null,
                },
              ],
            },
          ],
        }),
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
  assert.match(container.textContent, /Session Fork Branches/);
  assert.match(container.textContent, /Repo \/ Branch Matrix/);
  assert.match(container.textContent, /\+2 ahead of Gitea/);
  assert.match(container.textContent, /Not on Sandbox/);
  assert.match(container.textContent, /Push to Git/);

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

  // No per-branch Pull buttons in Session Fork Branches card
  const branchCardPullButtons = Array.from(
    container.querySelectorAll(".git-branches-card button")
  ).filter((b) => b.textContent?.trim() === "Pull");
  assert.equal(branchCardPullButtons.length, 0);

  // Matrix is collapsible
  assert.ok(container.querySelector(".git-matrix-placeholder"));
  const matrixToggleBtn = container.querySelector(
    'button[aria-label="Collapse seamus repo/branch matrix"]'
  );
  assert.ok(matrixToggleBtn);
  click(matrixToggleBtn);
  await settle();
  assert.equal(container.querySelector(".git-matrix-placeholder"), null);

  // Per-repo card is collapsible
  const repoToggleBtn = container.querySelector(
    'button[aria-label="Collapse seamus repository details"]'
  );
  assert.ok(repoToggleBtn);
  click(repoToggleBtn);
  await settle();
  assert.equal(container.querySelector(".git-repo-card-body"), null);
  click(
    container.querySelector('button[aria-label="Expand seamus repository details"]')
  );
  await settle();
  assert.ok(container.querySelector(".git-repo-card-body"));

  const pushBtn = Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.includes("Push 0077-ui-green-accent-color-scheme → Gitea")
  );
  assert.ok(pushBtn);
  click(pushBtn);
  await settle();
  assert.ok(calls.some((c) => c.url.includes("/gitea/push") && c.method === "POST"));

  await unmount();
});
