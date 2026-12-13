"""Tests for Stage 3: Git credentials, .git/config scraping, Git RPC shim, and upstream push."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, ExternalRepositoryConfig, InferenceConfig
from seamus.credentials import (
    ApiTokenCredential,
    CredentialResolutionError,
    CredentialsFile,
    CredentialStatus,
    CredentialStore,
    LiteralLeaf,
    LoginPasswordCredential,
    SshKeyCredential,
    reset_credential_resolver,
    reset_credential_store,
)
from seamus.harness.git_shim import (
    ensure_git_shim_dir,
    execute_git_rpc,
    issue_git_rpc_token,
    revoke_git_rpc_token,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.config import PersistenceSettings
from seamus.persistence.external_repo import (
    ExternalRepositoryManager,
    reset_external_repo_manager,
)
from seamus.persistence.workspace import GitWorkspaceManager, reset_workspace_manager
from seamus.server.app import create_app


def test_git_credential_resolution_type_enforcement() -> None:
    store = CredentialStore(initial_file=CredentialsFile())
    store.create(ApiTokenCredential(id="tok", token=LiteralLeaf(literal="abc")))
    store.create(
        LoginPasswordCredential(
            id="gh-https",
            username=LiteralLeaf(literal="octocat"),
            password=LiteralLeaf(literal="ghp_secret123"),
        )
    )
    store.create(
        SshKeyCredential(
            id="gh-ssh",
            private_key=LiteralLeaf(
                literal=(
                    "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
                )
            ),
        )
    )
    reset_credential_store(store)
    reset_credential_resolver()

    from seamus.credentials import get_credential_resolver

    resolver = get_credential_resolver()
    lp, _ = resolver.resolve_git_credential_sync("gh-https")
    assert lp["type"] == "login_password"
    assert lp["username"] == "octocat"
    assert lp["password"] == "ghp_secret123"

    sk, _ = resolver.resolve_git_credential_sync("gh-ssh")
    assert sk["type"] == "ssh_key"

    with pytest.raises(CredentialResolutionError) as exc_info:
        resolver.resolve_git_credential_sync("tok")
    assert exc_info.value.status == CredentialStatus.TYPE_MISMATCH

    with pytest.raises(ValueError, match="not permitted"):
        ExternalRepositoryConfig(
            url="https://github.com/org/repo.git",
            credential="${secret('/git/pat')}",
        )


def test_strip_git_remote_credentials(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "http://gitea:3000/org/r.git"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "http.extraheader", "Authorization: Basic dXNlcjpwYXNz"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )

    mgr = ExternalRepositoryManager(
        workspace_root=tmp_path,
        settings=PersistenceSettings(workspace_dir=tmp_path, enabled=False),
    )
    mgr._strip_git_remote_credentials(repo_dir)

    git_cfg = (repo_dir / ".git" / "config").read_text(encoding="utf-8")
    assert "supersecret" not in git_cfg
    assert "extraheader" not in git_cfg.lower()
    assert "http://gitea:3000/org/r.git" in git_cfg


def test_git_shim_governance_and_rpc_endpoint(tmp_path: Path) -> None:
    ws_settings = PersistenceSettings(
        workspace_dir=tmp_path / "ws",
        enabled=False,
        gitea_admin_password="seamus-admin-pw-999",
    )
    ws_mgr = GitWorkspaceManager(settings=ws_settings)
    ext_mgr = ExternalRepositoryManager(workspace_root=tmp_path / "ws", settings=ws_settings)
    reset_workspace_manager(ws_mgr)
    reset_external_repo_manager(ext_mgr)
    reset_harness_store(HarnessStore())

    from seamus.domain.entities import Agent

    agent = Agent(
        name="shim-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[ExternalRepositoryConfig(id="r1", url="https://github.com/org/repo.git")],
        ),
    )
    session = agent.create_session(name="shim-sess")

    # Materialize a local git repo at /projects/repo
    repo_dir = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@seamus.local"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    # 1. Local status works
    res_status = execute_git_rpc(agent.id, session.id, "/projects/repo", ["status", "--short"])
    assert res_status["returncode"] == 0

    # 2. Remote mutation and config URL inspection are blocked
    res_remote = execute_git_rpc(
        agent.id, session.id, "/projects/repo", ["remote", "add", "evil", "https://evil.com/x.git"]
    )
    assert res_remote["returncode"] == 1
    assert "managed by the Seamus harness" in res_remote["stderr"]

    res_cfg = execute_git_rpc(
        agent.id, session.id, "/projects/repo", ["config", "--get", "remote.origin.url"]
    )
    assert res_cfg["returncode"] == 1

    # 3. Path traversal is blocked
    res_escape = execute_git_rpc(agent.id, session.id, "/etc", ["status"])
    assert res_escape["returncode"] == 1

    # 4. Internal HTTP RPC endpoint requires valid token
    token = issue_git_rpc_token(agent.id, session.id)
    client = TestClient(create_app())
    assert (
        client.post("/api/v-alpha/internal/git-rpc", json={"cwd": "/projects/repo"}).status_code
        == 401
    )
    ok_resp = client.post(
        "/api/v-alpha/internal/git-rpc",
        headers={"X-Seamus-Git-Token": token},
        json={"cwd": "/projects/repo", "args": ["branch", "--show-current"]},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["stdout"].strip() == "main"

    revoke_git_rpc_token(session.id)
    shim_dir = ensure_git_shim_dir(tmp_path / "shim")
    assert (shim_dir / "git").exists()


def test_push_to_upstream_scrubs_secrets_and_bundled_image_has_no_git(tmp_path: Path) -> None:
    dockerfile = Path("opensandbox/Dockerfile.sandbox").read_text(encoding="utf-8")
    assert "git \\" not in dockerfile

    # Verify _scrub_secrets removes sensitive material
    scrubbed = ExternalRepositoryManager._scrub_secrets(
        "fatal: auth failed with ghp_supersecret123 on remote",
        ["ghp_supersecret123"],
    )
    assert "ghp_supersecret123" not in scrubbed
    assert "***" in scrubbed

    # Verify push_mounted_repo_upstream endpoint validates and invokes push_to_upstream
    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    store.upsert(
        LoginPasswordCredential(
            id="gh-push",
            username=LiteralLeaf(literal="octocat"),
            password=LiteralLeaf(literal="ghp_secret"),
        )
    )
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    agent = harness.create_agent(
        name="push-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[
                ExternalRepositoryConfig(
                    id="repo-1",
                    url="https://github.com/org/repo.git",
                    branch="main",
                    credential="gh-push",
                )
            ],
        ),
    )
    session = list(agent.sessions.values())[0]
    client = TestClient(create_app())

    with patch.object(
        ExternalRepositoryManager, "push_to_upstream", return_value="Everything up-to-date"
    ) as mock_push:
        resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/push",
            json={"branches": ["main"], "all": False, "tags": True},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "pushed"
        mock_push.assert_called_once()


def test_git_shim_script_falls_back_to_gateway_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import importlib.machinery
    import importlib.util
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    captured_tokens: list[str | None] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            captured_tokens.append(self.headers.get("X-Seamus-Git-Token"))
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({"returncode": 0, "stdout": "On branch main\n", "stderr": ""}).encode(
                "utf-8"
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        shim_dir = ensure_git_shim_dir(tmp_path / "shim")
        shim_path = shim_dir / "git"
        loader = importlib.machinery.SourceFileLoader("seamus_git_shim_mod", str(shim_path))
        spec = importlib.util.spec_from_loader("seamus_git_shim_mod", loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        monkeypatch.setattr(mod, "_default_gateway_ip", lambda: "127.0.0.1")
        monkeypatch.setenv(
            "SEAMUS_GIT_RPC_URL",
            f"http://seamus-harness.invalid:{port}/api/v-alpha/internal/git-rpc",
        )
        monkeypatch.setenv("SEAMUS_GIT_RPC_TOKEN", "tok-123")
        monkeypatch.setattr("sys.argv", ["git", "status"])

        rc = mod.main()
        assert rc == 0
        assert captured_tokens == ["tok-123"]
        assert "On branch main" in capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()


def test_sandbox_git_shim_pvc_volume_and_default_rpc_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from seamus.harness.sandbox import SandboxSettings, SeamusOpenSandboxBackend

    agent_id = uuid4()
    session_id = uuid4()
    ws_root = tmp_path / "workspaces"
    data_dir = ws_root / str(agent_id) / str(session_id) / "data"
    data_dir.mkdir(parents=True)

    monkeypatch.delenv("SEAMUS_GIT_RPC_URL", raising=False)
    monkeypatch.delenv("PORT", raising=False)

    mock_sandbox = MagicMock()
    mock_create = MagicMock(return_value=mock_sandbox)
    monkeypatch.setattr("seamus.harness.sandbox.SandboxSync.create", mock_create)

    settings = SandboxSettings(workspace_volume="seamus-workspaces")
    backend = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        settings=settings,
        workspace_root=ws_root,
    )
    monkeypatch.setattr(backend, "_probe_native_git_shadowing", lambda: None)

    backend._ensure_sandbox()

    assert (ws_root / "git_shim" / "git").is_file()
    call_kwargs = mock_create.call_args.kwargs
    env = call_kwargs["env"]
    assert (
        env["SEAMUS_GIT_RPC_URL"] == "http://host.docker.internal:8000/api/v-alpha/internal/git-rpc"
    )

    shim_vols = [v for v in call_kwargs["volumes"] if v.name == "seamus-git-shim"]
    assert len(shim_vols) == 1
    assert shim_vols[0].pvc is not None
    assert shim_vols[0].pvc.claim_name == "seamus-workspaces"
    assert shim_vols[0].sub_path == "git_shim"


def test_git_details_and_sandbox_gitea_push_pull(tmp_path: Path) -> None:
    ws_root = tmp_path / "workspaces"
    bare_origin = tmp_path / "gitea-origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_origin)], check=True)

    ws_settings = PersistenceSettings(
        enabled=False,
        workspace_dir=ws_root,
    )
    settings = PersistenceSettings(
        enabled=True,
        workspace_dir=ws_root,
        gitea_url="http://gitea.local:3000",
        gitea_external_url="http://localhost:3001",
    )
    ws_mgr = GitWorkspaceManager(settings=ws_settings)
    reset_workspace_manager(ws_mgr)
    ext_mgr = ExternalRepositoryManager(workspace_root=ws_root, settings=settings)
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-1",
        url="https://github.com/org/repo.git",
        branch="main",
    )
    agent = harness.create_agent(
        name="git-details-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    subprocess.run(["git", "clone", str(bare_origin), str(working_copy)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=working_copy, check=True)
    (working_copy / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=working_copy, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=working_copy, check=True)

    # Create a local commit ahead of origin/main
    (working_copy / "README.md").write_text("ahead\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "ahead commit"], cwd=working_copy, check=True)

    client = TestClient(create_app())
    with patch.object(
        ext_mgr,
        "_run_git_with_gitea_auth",
        side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
    ):
        resp = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/git-details")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["repositories"]) == 1
        repo_info = body["repositories"][0]
        assert repo_info["url"] == "https://github.com/org/repo.git"
        assert repo_info["gitea_mirror_url"] is not None
        assert repo_info["gitea_repo_url"] is not None
        sb_main = next(b for b in repo_info["sandbox_branches"] if b["name"] == "main")
        assert sb_main["ahead_of_gitea"] == 1
        assert sb_main["behind_gitea"] == 0

        # Push from sandbox -> Gitea
        push_resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/gitea/push",
            json={"branches": ["main"], "all": False, "tags": False},
        )
        assert push_resp.status_code == 200

        # Verify now in sync
        resp2 = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/git-details")
        assert resp2.status_code == 200
        sb_main2 = next(
            b for b in resp2.json()["repositories"][0]["sandbox_branches"] if b["name"] == "main"
        )
        assert sb_main2["ahead_of_gitea"] == 0
        assert sb_main2["behind_gitea"] == 0

        # Advance bare_origin from a second clone, then pull from Gitea -> sandbox
        other_clone = tmp_path / "other"
        subprocess.run(["git", "clone", str(bare_origin), str(other_clone)], check=True)
        subprocess.run(["git", "config", "user.name", "Other"], cwd=other_clone, check=True)
        subprocess.run(["git", "config", "user.email", "o@t.local"], cwd=other_clone, check=True)
        (other_clone / "REMOTE.txt").write_text("from gitea\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=other_clone, check=True)
        subprocess.run(["git", "commit", "-m", "remote commit"], cwd=other_clone, check=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=other_clone, check=True)

        resp3 = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/git-details")
        sb_main3 = next(
            b for b in resp3.json()["repositories"][0]["sandbox_branches"] if b["name"] == "main"
        )
        assert sb_main3["behind_gitea"] == 1

        pull_resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/gitea/pull",
            json={"branch": "main"},
        )
        assert pull_resp.status_code == 200
        assert (working_copy / "REMOTE.txt").read_text(encoding="utf-8") == "from gitea\n"

        # Create a Gitea-only branch on bare_origin and verify it appears in /branches
        subprocess.run(["git", "checkout", "-b", "gitea-only"], cwd=other_clone, check=True)
        (other_clone / "GITEA_ONLY.txt").write_text("only on gitea\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=other_clone, check=True)
        subprocess.run(["git", "commit", "-m", "gitea only"], cwd=other_clone, check=True)
        subprocess.run(["git", "push", "origin", "gitea-only"], cwd=other_clone, check=True)

        # Fetch into working_copy's origin/* without creating refs/heads/gitea-only
        ext_mgr._run_git(working_copy, ["fetch", "origin", "--prune"])
        branches_resp = client.get(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/branches"
        )
        assert branches_resp.status_code == 200
        assert "gitea-only" in branches_resp.json()["branches"]

        # Verify push_to_upstream can push a Gitea-only branch via refs/remotes/origin/gitea-only
        upstream_bare = tmp_path / "upstream.git"
        subprocess.run(["git", "init", "--bare", str(upstream_bare)], check=True)
        repo_cfg_up = ExternalRepositoryConfig(
            id="repo-1",
            url=str(upstream_bare),
            branch="main",
            credential="gh-push",
        )
        with patch.object(
            ext_mgr,
            "_run_git_with_credential",
            side_effect=lambda cwd, args, cred: ext_mgr._run_git(cwd, args).stdout,
        ):
            ext_mgr.push_to_upstream(
                agent.id,
                session.id,
                repo_cfg_up,
                "repo",
                branches=["gitea-only"],
            )
        ls_up = subprocess.run(
            ["git", "ls-remote", "--heads", str(upstream_bare), "gitea-only"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "refs/heads/gitea-only" in ls_up.stdout


def test_branch_matrix_inspection_and_edge_sync(tmp_path: Path) -> None:
    """Verify 4-layer branch_matrix computation, ordering, and matrix/sync across all 3 edges."""
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    upstream_bare = tmp_path / "repo.git"
    mirror_bare = tmp_path / "mirror.git"
    fork_bare = tmp_path / "fork.git"
    for bare in (upstream_bare, mirror_bare, fork_bare):
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)

    # Seed upstream with 'main' (initial)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(upstream_bare), str(seed)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.name", "Seed"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.email", "s@t.local"], cwd=seed, check=True)
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=seed, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=seed, check=True)
    # Mirror and fork start at v1 on main
    subprocess.run(["git", "push", str(mirror_bare), "main:refs/heads/main"], cwd=seed, check=True)
    subprocess.run(["git", "push", str(fork_bare), "main:refs/heads/main"], cwd=seed, check=True)

    # Advance upstream 'main' to v2 (so Mirror is 1 behind Upstream)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "v2"], cwd=seed, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=seed, check=True)

    # Create a Fork-internal branch and a Fork-only non-internal branch on fork_bare
    subprocess.run(
        ["git", "push", str(fork_bare), "HEAD~1:refs/heads/seamus/checkpoints/s1/repo"],
        cwd=seed,
        check=True,
    )
    subprocess.run(
        ["git", "push", str(fork_bare), "HEAD~1:refs/heads/fork-only"],
        cwd=seed,
        check=True,
    )

    ws_settings = PersistenceSettings(enabled=False, workspace_dir=ws_root)
    settings = PersistenceSettings(
        enabled=True,
        workspace_dir=ws_root,
        gitea_url="http://gitea.local:3000",
        gitea_external_url="http://localhost:3001",
    )
    reset_workspace_manager(GitWorkspaceManager(settings=ws_settings))
    ext_mgr = ExternalRepositoryManager(workspace_root=ws_root, settings=settings)
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-m",
        url=str(upstream_bare),
        branch="main",
        credential="gh-cred",
    )
    agent = harness.create_agent(
        name="matrix-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    subprocess.run(["git", "clone", str(fork_bare), str(working_copy)], check=True)
    subprocess.run(["git", "config", "user.name", "Sandbox"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "sb@t.local"], cwd=working_copy, check=True)
    # Create a new feature branch in sandbox (current != initial)
    subprocess.run(["git", "checkout", "-b", "feat/x"], cwd=working_copy, check=True)
    (working_copy / "FEAT.txt").write_text("feat\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "feat x"], cwd=working_copy, check=True)

    client = TestClient(create_app())
    with (
        patch.object(
            ext_mgr,
            "_run_git_with_gitea_auth",
            side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
        ),
        patch.object(
            ext_mgr,
            "_run_git_with_credential",
            side_effect=lambda cwd, args, cred: ext_mgr._run_git(cwd, args).stdout,
        ),
        patch.object(
            ext_mgr.client,
            "get_authenticated_clone_url",
            return_value=str(mirror_bare),
        ),
    ):
        resp = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/git-details")
        assert resp.status_code == 200
        matrix = resp.json()["repositories"][0]["branch_matrix"]
        # Order: initial ('main'), current ('feat/x'), remaining Sandbox/Fork ('fork-only'),
        # internal ('seamus/checkpoints/s1/repo')
        assert [r["branch"] for r in matrix] == [
            "main",
            "feat/x",
            "fork-only",
            "seamus/checkpoints/s1/repo",
        ]

        row_main = matrix[0]
        assert row_main["is_initial"] is True
        assert row_main["is_current"] is False
        assert row_main["upstream_mirror"] == {
            "ahead": 0,
            "behind": 1,
            "can_push": True,
            "can_pull": True,
        }

        row_feat = matrix[1]
        assert row_feat["is_current"] is True
        assert row_feat["fork_sandbox"]["can_push"] is True
        assert row_feat["fork_sandbox"]["can_pull"] is False

        row_fork_only = matrix[2]
        assert row_fork_only["in_fork"] is True
        assert row_fork_only["in_sandbox"] is False
        assert row_fork_only["fork_sandbox"]["can_pull"] is True
        assert row_fork_only["fork_sandbox"]["can_push"] is False

        row_internal = matrix[3]
        assert row_internal["is_internal"] is True
        assert row_internal["upstream_mirror"]["can_push"] is False
        assert row_internal["mirror_fork"]["can_push"] is True
        assert row_internal["fork_sandbox"]["can_push"] is False
        assert row_internal["fork_sandbox"]["can_pull"] is False

        # Pull main: Upstream -> Mirror, then Mirror -> Fork
        r1 = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-m/matrix/sync",
            json={"edge": "upstream_mirror", "direction": "pull", "branch": "main"},
        )
        assert r1.status_code == 200

        # Push feat/x: Sandbox -> Fork, Fork -> Mirror, Mirror -> Upstream
        for edge in ("fork_sandbox", "mirror_fork", "upstream_mirror"):
            r_push = client.post(
                f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-m/matrix/sync",
                json={"edge": edge, "direction": "push", "branch": "feat/x"},
            )
            assert r_push.status_code == 200

        # Verify feat/x reached upstream_bare
        ls_feat = subprocess.run(
            ["git", "ls-remote", "--heads", str(upstream_bare), "feat/x"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "refs/heads/feat/x" in ls_feat.stdout

        # Internal branch can be manually pushed Fork -> Mirror, but never synced with Sandbox
        r_internal_push = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-m/matrix/sync",
            json={
                "edge": "mirror_fork",
                "direction": "push",
                "branch": "seamus/checkpoints/s1/repo",
            },
        )
        assert r_internal_push.status_code == 200

        r_bad = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-m/matrix/sync",
            json={
                "edge": "fork_sandbox",
                "direction": "pull",
                "branch": "seamus/checkpoints/s1/repo",
            },
        )
        assert r_bad.status_code == 400


def test_matrix_chain_sync_across_layers(tmp_path: Path) -> None:
    """Verify multi-hop chain sync in both directions, validation, and forward-only failure."""
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    upstream_bare = tmp_path / "repo.git"
    mirror_bare = tmp_path / "mirror.git"
    fork_bare = tmp_path / "fork.git"
    for bare in (upstream_bare, mirror_bare, fork_bare):
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)

    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(upstream_bare), str(seed)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.name", "Seed"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.email", "s@t.local"], cwd=seed, check=True)
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=seed, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=seed, check=True)
    subprocess.run(["git", "push", str(mirror_bare), "main:refs/heads/main"], cwd=seed, check=True)
    subprocess.run(["git", "push", str(fork_bare), "main:refs/heads/main"], cwd=seed, check=True)

    def advance_upstream(content: str, message: str) -> None:
        (seed / "README.md").write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=seed, check=True)
        subprocess.run(["git", "commit", "-m", message], cwd=seed, check=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=seed, check=True)

    advance_upstream("v2\n", "v2")

    ws_settings = PersistenceSettings(enabled=False, workspace_dir=ws_root)
    settings = PersistenceSettings(
        enabled=True,
        workspace_dir=ws_root,
        gitea_url="http://gitea.local:3000",
        gitea_external_url="http://localhost:3001",
    )
    reset_workspace_manager(GitWorkspaceManager(settings=ws_settings))
    ext_mgr = ExternalRepositoryManager(workspace_root=ws_root, settings=settings)
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-chain",
        url=str(upstream_bare),
        branch="main",
        credential="gh-cred",
    )
    agent = harness.create_agent(
        name="chain-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    subprocess.run(["git", "clone", str(fork_bare), str(working_copy)], check=True)
    subprocess.run(["git", "config", "user.name", "Sandbox"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "sb@t.local"], cwd=working_copy, check=True)

    chain_url = (
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}"
        "/repositories/repo-chain/matrix/sync-chain"
    )

    def bare_branch_contains(bare: Path, branch: str, content: str) -> bool:
        show = subprocess.run(
            ["git", "show", f"{branch}:README.md"],
            cwd=bare,
            check=True,
            capture_output=True,
            text=True,
        )
        return show.stdout == content

    client = TestClient(create_app())
    with (
        patch.object(
            ext_mgr,
            "_run_git_with_gitea_auth",
            side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
        ),
        patch.object(
            ext_mgr,
            "_run_git_with_credential",
            side_effect=lambda cwd, args, cred: ext_mgr._run_git(cwd, args).stdout,
        ),
        patch.object(
            ext_mgr.client,
            "get_authenticated_clone_url",
            return_value=str(mirror_bare),
        ),
    ):
        # Pull chain: a single request brings upstream's 'main' all the way into the sandbox.
        pull_resp = client.post(
            chain_url,
            json={"branch": "main", "direction": "pull", "from": "sandbox", "to": "upstream"},
        )
        assert pull_resp.status_code == 200, pull_resp.text
        pull_body = pull_resp.json()
        assert [hop["edge"] for hop in pull_body["hops"]] == [
            "upstream_mirror",
            "mirror_fork",
            "fork_sandbox",
        ]
        assert all(hop["direction"] == "pull" for hop in pull_body["hops"])
        assert pull_body["from"] == "sandbox"
        assert pull_body["to"] == "upstream"
        assert (working_copy / "README.md").read_text(encoding="utf-8") == "v2\n"
        assert bare_branch_contains(mirror_bare, "main", "v2\n")
        assert bare_branch_contains(fork_bare, "main", "v2\n")

        # A new sandbox branch travels back out through the same hops in reverse.
        subprocess.run(["git", "checkout", "-b", "feat/x"], cwd=working_copy, check=True)
        (working_copy / "FEAT.txt").write_text("feat\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
        subprocess.run(["git", "commit", "-m", "feat x"], cwd=working_copy, check=True)

        push_resp = client.post(
            chain_url,
            json={"branch": "feat/x", "direction": "push", "from": "sandbox", "to": "upstream"},
        )
        assert push_resp.status_code == 200, push_resp.text
        assert [hop["edge"] for hop in push_resp.json()["hops"]] == [
            "fork_sandbox",
            "mirror_fork",
            "upstream_mirror",
        ]
        ls_feat = subprocess.run(
            ["git", "ls-remote", "--heads", str(upstream_bare), "feat/x"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "refs/heads/feat/x" in ls_feat.stdout

        # Structural errors are rejected before any hop runs.
        for bad_payload in (
            {"branch": "main", "direction": "pull", "from": "upstream", "to": "sandbox"},
            {"branch": "main", "direction": "pull", "from": "sandbox", "to": "sandbox"},
            {
                "branch": "seamus/checkpoints/s1/repo",
                "direction": "pull",
                "from": "sandbox",
                "to": "upstream",
            },
            {"branch": "main", "direction": "pull", "from": "sandbox", "to": "nowhere"},
        ):
            bad_resp = client.post(chain_url, json=bad_payload)
            assert bad_resp.status_code == 400, bad_resp.text

        # A mid-chain failure stops at the failing hop and keeps what already landed.
        advance_upstream("v3\n", "v3")
        real_sync = ExternalRepositoryManager.sync_matrix_edge

        def flaky_sync(self: ExternalRepositoryManager, *args: Any, **kwargs: Any) -> str:
            if kwargs.get("edge") == "mirror_fork":
                raise RuntimeError("boom")
            return real_sync(self, *args, **kwargs)

        with patch.object(ext_mgr, "sync_matrix_edge", flaky_sync.__get__(ext_mgr)):
            fail_resp = client.post(
                chain_url,
                json={"branch": "main", "direction": "pull", "from": "sandbox", "to": "upstream"},
            )
        assert fail_resp.status_code == 502, fail_resp.text
        detail = fail_resp.json()["detail"]
        assert "hop 2/3" in detail
        assert "mirror_fork" in detail
        assert "Completed hops: 1/3" in detail
        # The first hop was applied and is not rolled back.
        assert bare_branch_contains(mirror_bare, "main", "v3\n")
        assert bare_branch_contains(fork_bare, "main", "v2\n")


def _setup_dirty_pull_env(
    tmp_path: Path,
) -> tuple[Any, Any, ExternalRepositoryManager, Path, Path]:
    ws_root = tmp_path / "workspaces"
    bare_origin = tmp_path / "gitea-origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_origin)], check=True)

    reset_workspace_manager(
        GitWorkspaceManager(settings=PersistenceSettings(enabled=False, workspace_dir=ws_root))
    )
    ext_mgr = ExternalRepositoryManager(
        workspace_root=ws_root,
        settings=PersistenceSettings(
            enabled=True,
            workspace_dir=ws_root,
            gitea_url="http://gitea.local:3000",
            gitea_external_url="http://localhost:3001",
        ),
    )
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-1",
        url="https://github.com/org/repo.git",
        branch="main",
    )
    agent = harness.create_agent(
        name="dirty-pull-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    subprocess.run(["git", "clone", str(bare_origin), str(working_copy)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=working_copy, check=True)
    (working_copy / "README.md").write_text("base\n", encoding="utf-8")
    (working_copy / "NOTES.md").write_text("notes base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=working_copy, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=working_copy, check=True)

    other_clone = tmp_path / "other"
    subprocess.run(["git", "clone", str(bare_origin), str(other_clone)], check=True)
    subprocess.run(["git", "config", "user.name", "Other"], cwd=other_clone, check=True)
    subprocess.run(["git", "config", "user.email", "o@t.local"], cwd=other_clone, check=True)

    return agent, session, ext_mgr, working_copy, other_clone


def test_pull_from_gitea_stashes_and_unstashes_dirty_working_copy(tmp_path: Path) -> None:
    agent, session, ext_mgr, working_copy, other_clone = _setup_dirty_pull_env(tmp_path)

    # Advance remote with a non-conflicting file
    (other_clone / "REMOTE.txt").write_text("from gitea\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=other_clone, check=True)
    subprocess.run(["git", "commit", "-m", "remote commit"], cwd=other_clone, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=other_clone, check=True)

    # Dirty the sandbox with both a tracked modification and an untracked file
    (working_copy / "README.md").write_text("base\nlocal dirty edit\n", encoding="utf-8")
    (working_copy / "scratch.txt").write_text("untracked work\n", encoding="utf-8")

    client = TestClient(create_app())
    with patch.object(
        ext_mgr,
        "_run_git_with_gitea_auth",
        side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
    ):
        resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/gitea/pull",
            json={"branch": "main"},
        )
        assert resp.status_code == 200, resp.text

    assert (working_copy / "REMOTE.txt").read_text(encoding="utf-8") == "from gitea\n"
    assert (working_copy / "README.md").read_text(encoding="utf-8") == "base\nlocal dirty edit\n"
    assert (working_copy / "scratch.txt").read_text(encoding="utf-8") == "untracked work\n"
    stash_list = subprocess.run(
        ["git", "stash", "list"], cwd=working_copy, check=True, capture_output=True, text=True
    )
    assert stash_list.stdout.strip() == ""


def test_pull_from_gitea_dirty_merge_conflict_restores_stash(tmp_path: Path) -> None:
    agent, session, ext_mgr, working_copy, other_clone = _setup_dirty_pull_env(tmp_path)

    # Create conflicting commits on README.md in both sandbox and remote
    (working_copy / "README.md").write_text("sandbox commit\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "sandbox commit"], cwd=working_copy, check=True)

    (other_clone / "README.md").write_text("remote commit\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=other_clone, check=True)
    subprocess.run(["git", "commit", "-m", "remote commit"], cwd=other_clone, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=other_clone, check=True)

    # Dirty the sandbox with uncommitted tracked + untracked changes
    (working_copy / "NOTES.md").write_text("uncommitted note\n", encoding="utf-8")
    (working_copy / "temp.txt").write_text("untracked temp\n", encoding="utf-8")

    client = TestClient(create_app())
    with patch.object(
        ext_mgr,
        "_run_git_with_gitea_auth",
        side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
    ):
        resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/gitea/pull",
            json={"branch": "main"},
        )
        assert resp.status_code == 502
        assert "Merge conflict" in resp.json()["detail"]

    assert (working_copy / "NOTES.md").read_text(encoding="utf-8") == "uncommitted note\n"
    assert (working_copy / "temp.txt").read_text(encoding="utf-8") == "untracked temp\n"
    stash_list = subprocess.run(
        ["git", "stash", "list"], cwd=working_copy, check=True, capture_output=True, text=True
    )
    assert stash_list.stdout.strip() == ""


def test_pull_from_gitea_unstash_conflict_preserves_stash(tmp_path: Path) -> None:
    agent, session, ext_mgr, working_copy, other_clone = _setup_dirty_pull_env(tmp_path)

    # Remote modifies README.md
    (other_clone / "README.md").write_text("remote change\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=other_clone, check=True)
    subprocess.run(["git", "commit", "-m", "remote readme"], cwd=other_clone, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=other_clone, check=True)

    # Sandbox has uncommitted conflicting edit to README.md
    (working_copy / "README.md").write_text("local conflicting edit\n", encoding="utf-8")

    client = TestClient(create_app())
    with patch.object(
        ext_mgr,
        "_run_git_with_gitea_auth",
        side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
    ):
        resp = client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-1/gitea/pull",
            json={"branch": "main"},
        )
        assert resp.status_code == 502
        assert "stash preserved" in resp.json()["detail"]

    stash_list = subprocess.run(
        ["git", "stash", "list"], cwd=working_copy, check=True, capture_output=True, text=True
    )
    assert "seamus-pull-autostash" in stash_list.stdout


def test_branch_matrix_force_push_diverged_history(tmp_path: Path) -> None:
    """Verify matrix/sync rejects non-FF push and succeeds with force=True across all 3 edges."""
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    upstream_bare = tmp_path / "repo.git"
    mirror_bare = tmp_path / "mirror.git"
    fork_bare = tmp_path / "fork.git"
    for bare in (upstream_bare, mirror_bare, fork_bare):
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)

    # Seed all three bare repos with base commit + v1 commit on 'main'
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(upstream_bare), str(seed)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.name", "Seed"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.email", "s@t.local"], cwd=seed, check=True)
    (seed / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=seed, check=True)
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=seed, check=True)
    for bare in (upstream_bare, mirror_bare, fork_bare):
        subprocess.run(["git", "push", str(bare), "main:refs/heads/main"], cwd=seed, check=True)

    ws_settings = PersistenceSettings(enabled=False, workspace_dir=ws_root)
    settings = PersistenceSettings(
        enabled=True,
        workspace_dir=ws_root,
        gitea_url="http://gitea.local:3000",
        gitea_external_url="http://localhost:3001",
    )
    reset_workspace_manager(GitWorkspaceManager(settings=ws_settings))
    ext_mgr = ExternalRepositoryManager(workspace_root=ws_root, settings=settings)
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-fp",
        url=str(upstream_bare),
        branch="main",
        credential="gh-cred",
    )
    agent = harness.create_agent(
        name="force-push-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "repo")
    subprocess.run(["git", "clone", str(fork_bare), str(working_copy)], check=True)
    subprocess.run(["git", "config", "user.name", "Sandbox"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "sb@t.local"], cwd=working_copy, check=True)

    # Amend the tip commit in sandbox to simulate a rebase (1 ahead, 1 behind Fork)
    (working_copy / "README.md").write_text("v1-rebased\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "--amend", "-m", "v1 rebased"], cwd=working_copy, check=True)
    rebased_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=working_copy,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    client = TestClient(create_app())
    with (
        patch.object(
            ext_mgr,
            "_run_git_with_gitea_auth",
            side_effect=lambda cwd, args, check=True: ext_mgr._run_git(cwd, args, check=check),
        ),
        patch.object(
            ext_mgr,
            "_run_git_with_credential",
            side_effect=lambda cwd, args, cred: ext_mgr._run_git(cwd, args).stdout,
        ),
        patch.object(
            ext_mgr.client,
            "get_authenticated_clone_url",
            return_value=str(mirror_bare),
        ),
    ):
        resp = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/git-details")
        assert resp.status_code == 200
        row_main = resp.json()["repositories"][0]["branch_matrix"][0]
        assert row_main["fork_sandbox"]["ahead"] == 1
        assert row_main["fork_sandbox"]["behind"] == 1

        sync_url = (
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/repositories/repo-fp/matrix/sync"
        )
        for edge, target_bare in (
            ("fork_sandbox", fork_bare),
            ("mirror_fork", mirror_bare),
            ("upstream_mirror", upstream_bare),
        ):
            # Non-forced push must fail on diverged history
            r_fail = client.post(
                sync_url,
                json={"edge": edge, "direction": "push", "branch": "main", "force": False},
            )
            assert r_fail.status_code == 502

            # Forced push must succeed and update the target bare repo to the rebased SHA
            r_ok = client.post(
                sync_url,
                json={"edge": edge, "direction": "push", "branch": "main", "force": True},
            )
            assert r_ok.status_code == 200
            remote_sha = subprocess.run(
                ["git", "rev-parse", "refs/heads/main"],
                cwd=target_bare,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            assert remote_sha == rebased_sha


def test_git_details_upstream_fetch_counts_and_route(tmp_path: Path) -> None:
    """Explicit upstream fetch, directional peer counts, and per-repo fetch errors."""
    ws_root = tmp_path / "workspaces"
    upstream_bare = tmp_path / "upstream.git"
    fork_bare = tmp_path / "fork.git"
    for bare in (upstream_bare, fork_bare):
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True)

    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(upstream_bare), str(seed)], check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.name", "Seed"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.email", "s@t.local"], cwd=seed, check=True)
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=seed, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=seed, check=True)
    subprocess.run(["git", "push", str(fork_bare), "main:refs/heads/main"], cwd=seed, check=True)

    reset_workspace_manager(
        GitWorkspaceManager(settings=PersistenceSettings(enabled=False, workspace_dir=ws_root))
    )
    ext_mgr = ExternalRepositoryManager(
        workspace_root=ws_root,
        settings=PersistenceSettings(
            enabled=False,
            workspace_dir=ws_root,
        ),
    )
    reset_external_repo_manager(ext_mgr)

    store = CredentialStore(initial_file=CredentialsFile())
    store.upsert(ApiTokenCredential(id="test-key", token=LiteralLeaf(literal="test-key")))
    reset_credential_store(store)
    harness = HarnessStore()
    reset_harness_store(harness)

    repo_cfg = ExternalRepositoryConfig(
        id="repo-1",
        url=str(upstream_bare),
        branch="main",
    )
    agent = harness.create_agent(
        name="fetch-agent",
        config=AgentConfig(
            inference=InferenceConfig(credential="test-key"),
            repositories=[repo_cfg],
        ),
    )
    session = list(agent.sessions.values())[0]

    working_copy = ext_mgr.get_working_copy_path(agent.id, session.id, "upstream")
    subprocess.run(["git", "clone", str(fork_bare), str(working_copy)], check=True)
    subprocess.run(["git", "config", "user.name", "Sandbox"], cwd=working_copy, check=True)
    subprocess.run(["git", "config", "user.email", "sb@t.local"], cwd=working_copy, check=True)

    # Advance upstream from a second clone so the sandbox is 1 behind Upstream.
    other_clone = tmp_path / "other"
    subprocess.run(["git", "clone", str(upstream_bare), str(other_clone)], check=True)
    subprocess.run(["git", "config", "user.name", "Other"], cwd=other_clone, check=True)
    subprocess.run(["git", "config", "user.email", "o@t.local"], cwd=other_clone, check=True)
    (other_clone / "UPSTREAM.txt").write_text("upstream only\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=other_clone, check=True)
    subprocess.run(["git", "commit", "-m", "upstream commit"], cwd=other_clone, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=other_clone, check=True)

    client = TestClient(create_app())
    base_url = f"/api/v-alpha/agent/{agent.id}/session/{session.id}"

    details = client.get(f"{base_url}/git-details")
    assert details.status_code == 200
    repo_info = details.json()["repositories"][0]
    assert repo_info["upstream_fetch_error"] is None
    sb_main = next(b for b in repo_info["sandbox_branches"] if b["name"] == "main")
    assert sb_main["upstream_ahead"] == 0
    assert sb_main["upstream_behind"] == 1
    assert sb_main["upstream_status"] == "needs_sync"
    # Gitea persistence disabled: Mirror is never tracked, so its counts stay empty.
    assert sb_main["mirror_ahead"] is None
    assert sb_main["mirror_behind"] is None
    assert sb_main["mirror_status"] == "missing"

    fetch_resp = client.post(f"{base_url}/repositories/repo-1/fetch")
    assert fetch_resp.status_code == 200
    assert fetch_resp.json()["status"] == "fetched"

    missing_resp = client.post(f"{base_url}/repositories/nope/fetch")
    assert missing_resp.status_code == 404

    # Unreachable upstream: the tab must still render, reporting a scrubbed error that can
    # never leak inline URL userinfo, while the explicit fetch surfaces a 502.
    def _fail_fetch(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(
            "fatal: unable to access 'https://octocat:s3krit@example.invalid/org/repo.git/'"
        )

    with patch.object(ext_mgr, "_fetch_upstream_refs", side_effect=_fail_fetch):
        broken = client.get(f"{base_url}/git-details")
        assert broken.status_code == 200
        error = broken.json()["repositories"][0]["upstream_fetch_error"]
        assert "s3krit" not in error
        assert "https://***@example.invalid" in error

        failed_fetch = client.post(f"{base_url}/repositories/repo-1/fetch")
    assert failed_fetch.status_code == 502
    assert "Upstream Git fetch failed" in failed_fetch.json()["detail"]


def _git_text(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_commit_all_stages_commits_and_reports_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commit-all stages every change, refreshes details, and rejects unsafe requests."""
    agent, session, ext_mgr, working_copy, _ = _setup_dirty_pull_env(tmp_path)
    client = TestClient(create_app())
    base_url = f"/api/v-alpha/agent/{agent.id}/session/{session.id}"

    # Modified tracked file, untracked file, and a deleted tracked file.
    (working_copy / "README.md").write_text("base\nlocal\n", encoding="utf-8")
    (working_copy / "scratch.txt").write_text("untracked\n", encoding="utf-8")
    (working_copy / "NOTES.md").unlink()

    resp = client.post(
        f"{base_url}/repositories/repo-1/commit",
        json={"message": "commit all from ui"},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["status"] == "committed"
    assert payload["repo_id"] == "repo-1"
    assert payload["output"].startswith("Committed 3 files:")
    assert "commit all from ui" in payload["output"]

    assert _git_text(working_copy, "status", "--porcelain") == ""
    assert _git_text(working_copy, "log", "-1", "--format=%s") == "commit all from ui"
    changed = _git_text(working_copy, "show", "--name-only", "--format=")
    assert set(changed.splitlines()) == {"README.md", "NOTES.md", "scratch.txt"}

    details = client.get(f"{base_url}/git-details")
    assert details.status_code == 200
    repo_info = details.json()["repositories"][0]
    assert repo_info["has_uncommitted_changes"] is False
    assert repo_info["uncommitted_files_count"] == 0

    empty = client.post(f"{base_url}/repositories/repo-1/commit", json={"message": "   "})
    assert empty.status_code == 400
    assert "Commit message cannot be empty" in empty.json()["detail"]

    clean = client.post(
        f"{base_url}/repositories/repo-1/commit", json={"message": "nothing staged"}
    )
    assert clean.status_code == 400
    assert "No uncommitted changes to commit" in clean.json()["detail"]

    missing = client.post(f"{base_url}/repositories/nope/commit", json={"message": "x"})
    assert missing.status_code == 404

    # Author fallback applies only when the working copy has no identity configured.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    subprocess.run(["git", "config", "--unset", "user.name"], cwd=working_copy, check=False)
    subprocess.run(["git", "config", "--unset", "user.email"], cwd=working_copy, check=False)
    (working_copy / "README.md").write_text("base\nlocal\nfallback\n", encoding="utf-8")
    fallback = client.post(
        f"{base_url}/repositories/repo-1/commit", json={"message": "fallback identity"}
    )
    assert fallback.status_code == 200, fallback.text
    assert _git_text(working_copy, "log", "-1", "--format=%an <%ae>") == (
        "Seamus Agent <agent@seamus.local>"
    )

    # Unresolved merge conflicts must be rejected instead of committed.
    subprocess.run(["git", "checkout", "-b", "conflict-side"], cwd=working_copy, check=True)
    (working_copy / "README.md").write_text("side\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "side edit"], cwd=working_copy, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=working_copy, check=True)
    (working_copy / "README.md").write_text("main\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=working_copy, check=True)
    subprocess.run(["git", "commit", "-m", "main edit"], cwd=working_copy, check=True)
    merge = subprocess.run(
        ["git", "merge", "conflict-side"],
        cwd=working_copy,
        check=False,
        capture_output=True,
        text=True,
    )
    assert merge.returncode != 0
    assert _git_text(working_copy, "ls-files", "-u") != ""

    conflicted = client.post(
        f"{base_url}/repositories/repo-1/commit", json={"message": "merge commit"}
    )
    assert conflicted.status_code == 400
    assert "Resolve merge conflicts" in conflicted.json()["detail"]
