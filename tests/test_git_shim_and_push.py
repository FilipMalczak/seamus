"""Tests for Stage 3: Git credentials, .git/config scraping, Git RPC shim, and upstream push."""

from __future__ import annotations

import subprocess
from pathlib import Path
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
        ["git", "remote", "add", "origin", "http://seamus:supersecret@gitea:3000/org/r.git"],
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
