"""Tests for the typed Credentials layer, snapshot explosion, runnability, and API routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, ExternalRepositoryConfig, InferenceConfig
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.credentials import (
    ApiTokenCredential,
    CredentialExposure,
    CredentialResolutionError,
    CredentialResolver,
    CredentialsFile,
    CredentialStatus,
    CredentialStore,
    CredentialType,
    LiteralLeaf,
    LoginPasswordCredential,
    SecretLeaf,
    SecretRefPayload,
    SshKeyCredential,
    build_credential_snapshot,
    reset_credential_resolver,
    reset_credential_store,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.server.app import create_app
from seamus.vault.client import SecretNotFoundError, VaultConnectionError


class _FakeVault:
    def __init__(self, secrets: dict[str, tuple[dict[str, Any], int]] | None = None) -> None:
        self.secrets: dict[str, tuple[dict[str, Any], int]] = secrets or {}
        self.unreachable = False

    def _norm(self, path: str) -> str:
        return f"/{path.strip().lstrip('/')}"

    def get_secret_with_version_sync(self, path: str) -> tuple[dict[str, Any], int]:
        if self.unreachable:
            raise VaultConnectionError("vault down")
        key = self._norm(path)
        if key not in self.secrets:
            raise SecretNotFoundError(f"not found: {key}")
        return self.secrets[key]

    async def get_secret_with_version(self, path: str) -> tuple[dict[str, Any], int]:
        return self.get_secret_with_version_sync(path)

    def get_secret_metadata_sync(self, path: str) -> dict[str, Any]:
        _, ver = self.get_secret_with_version_sync(path)
        return {"current_version": ver}

    async def get_secret_metadata(self, path: str) -> dict[str, Any]:
        return self.get_secret_metadata_sync(path)


def test_credential_models_and_tagged_leaves_validation() -> None:
    tok = ApiTokenCredential(
        id="openrouter",
        token=SecretLeaf(
            secret=SecretRefPayload(path="api-key/inference/openrouter", field="value")
        ),
    )
    assert isinstance(tok.token, SecretLeaf)
    assert tok.token.secret.path == "/api-key/inference/openrouter"
    assert tok.exposure == CredentialExposure.NEVER

    # Rejects ${...} inside literal leaves
    with pytest.raises(ValueError, match="template expressions"):
        ApiTokenCredential(id="bad", token=LiteralLeaf(literal="${secret('/x')}"))

    # Rejects non-PEM SSH private_key literal
    with pytest.raises(ValueError, match="PEM/OpenSSH"):
        SshKeyCredential(id="bad-ssh", private_key=LiteralLeaf(literal="not-a-key"))

    good_ssh = SshKeyCredential(
        id="deploy-key",
        private_key=LiteralLeaf(
            literal="-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
        ),
    )
    assert good_ssh.type == CredentialType.SSH_KEY

    # Rejects ${...} in non-credential config fields
    with pytest.raises(ValueError, match="not permitted"):
        InferenceConfig(base_url="https://${secret('/url')}", credential="openrouter")
    with pytest.raises(ValueError, match="not permitted"):
        AgentConfig(system_prompt="key=${secret('/k')}")
    with pytest.raises(ValueError, match="embedded credentials"):
        ExternalRepositoryConfig(url="https://user:pass@github.com/org/repo.git")


def test_same_secret_reused_as_api_token_and_login_password() -> None:
    vault = _FakeVault({"/github/pat": ({"value": "ghp_shared123"}, 4)})
    store = CredentialStore(initial_file=CredentialsFile())
    store.create(
        ApiTokenCredential(
            id="gh-token",
            token=SecretLeaf(secret=SecretRefPayload(path="/github/pat", field="value")),
        )
    )
    store.create(
        LoginPasswordCredential(
            id="gh-login",
            username=LiteralLeaf(literal="x-access-token"),
            password=SecretLeaf(secret=SecretRefPayload(path="/github/pat", field="value")),
        )
    )

    resolver = CredentialResolver(ttl_seconds=0.0)
    token, vmap = resolver.resolve_api_token_sync("gh-token", store=store, client=vault)  # type: ignore[arg-type]
    assert token == "ghp_shared123"
    assert vmap == {("/github/pat", "value"): 4}

    # Semantic type mismatch: cannot use login_password as api_token
    with pytest.raises(CredentialResolutionError) as exc_info:
        resolver.resolve_api_token_sync("gh-login", store=store, client=vault)  # type: ignore[arg-type]
    assert exc_info.value.status == CredentialStatus.TYPE_MISMATCH


def test_snapshot_pins_versions_and_never_fabricates_version_one() -> None:
    vault = _FakeVault({"/api-key/inference/openrouter": ({"value": "sk-1"}, 7)})
    store = CredentialStore(initial_file=CredentialsFile())
    store.create(
        ApiTokenCredential(
            id="openrouter",
            token=SecretLeaf(secret=SecretRefPayload(path="/api-key/inference/openrouter")),
        )
    )
    cfg = AgentConfig(inference=InferenceConfig(credential="openrouter"))

    # Uses loaded version_map
    snap = build_credential_snapshot(
        cfg,
        store=store,
        version_map={("/api-key/inference/openrouter", "value"): 7},
        client=vault,  # type: ignore[arg-type]
    )
    dumped = snap.model_dump(mode="json", by_alias=True)
    assert dumped["credentials"]["openrouter"]["token"] == {
        "$secret": {"path": "/api-key/inference/openrouter", "field": "value", "version": 7}
    }
    assert "${" not in str(dumped)

    # When vault is unreachable and version_map is empty, marks unresolved instead of version=1
    vault.unreachable = True
    snap_unres = build_credential_snapshot(cfg, store=store, version_map={}, client=vault)  # type: ignore[arg-type]
    assert snap_unres.credentials["openrouter"]["token"]["$secret"] == {
        "path": "/api-key/inference/openrouter",
        "field": "value",
        "unresolved": True,
    }


def test_runnability_blocks_and_auto_recovers() -> None:
    vault = _FakeVault({"/k": ({"value": "secret-val"}, 2)})
    store = CredentialStore(initial_file=CredentialsFile())
    store.create(
        ApiTokenCredential(
            id="my-key",
            token=SecretLeaf(secret=SecretRefPayload(path="/k")),
        )
    )
    cfg = AgentConfig(inference=InferenceConfig(credential="my-key"))
    resolver = CredentialResolver(ttl_seconds=0.0)

    assert resolver.evaluate_config_runnability_sync(cfg, store=store, client=vault).ok is True  # type: ignore[arg-type]

    # Removing secret blocks runnability without mutating config
    del vault.secrets["/k"]
    blocked = resolver.evaluate_config_runnability_sync(cfg, store=store, client=vault)  # type: ignore[arg-type]
    assert blocked.ok is False
    assert blocked.credential_status == CredentialStatus.MISSING_SECRET
    assert blocked.credential_id == "my-key"

    # Restoring secret auto-recovers
    vault.secrets["/k"] = ({"value": "new-val"}, 3)
    recovered = resolver.evaluate_config_runnability_sync(cfg, store=store, client=vault)  # type: ignore[arg-type]
    assert recovered.ok is True


def test_credentials_api_endpoints_and_blocked_turn_409(tmp_path: Path) -> None:
    vault = _FakeVault({"/api-key/inference/openrouter": ({"value": "sk-test"}, 1)})
    store = CredentialStore(initial_file=CredentialsFile())
    reset_credential_store(store)
    reset_credential_resolver(CredentialResolver(ttl_seconds=0.0))
    reset_config_template_store(
        ConfigTemplateStore(
            initial_template=AgentConfig(inference=InferenceConfig(credential="openrouter"))
        )
    )
    reset_harness_store(HarnessStore())
    client = TestClient(create_app())

    with patch("seamus.credentials.resolver.get_default_vault_client", return_value=vault):
        # 1. Create api_token + login_password + ssh_key via POST /credentials
        res = client.post(
            "/api/v-alpha/credentials",
            json={
                "id": "openrouter",
                "type": "api_token",
                "description": "Main key",
                "token": {"$secret": {"path": "/api-key/inference/openrouter", "field": "value"}},
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["id"] == "openrouter"
        assert body["status"] == "ok"
        assert body["leaves"]["token"] == {
            "$secret": {"path": "/api-key/inference/openrouter", "field": "value"}
        }

        res_list = client.get("/api/v-alpha/credentials")
        assert res_list.status_code == 200
        assert len(res_list.json()["credentials"]) == 1

        # 2. Agent + session referencing a missing credential -> saves, turn returns 409
        agent_res = client.post("/api/v-alpha/agents", json={"name": "cred-test-agent"})
        assert agent_res.status_code == 201
        agent_id = agent_res.json()["id"]

        sess_res = client.post(
            f"/api/v-alpha/agent/{agent_id}/session",
            json={
                "name": "blocked-sess",
                "config": {
                    "inference": {
                        "format": "openai",
                        "base_url": "https://openrouter.ai/api/v1",
                        "credential": "missing-cred",
                    },
                    "model_name": "openai/gpt-oss-120b",
                },
            },
        )
        assert sess_res.status_code == 201
        sess_data = sess_res.json()
        assert sess_data["runnability"]["ok"] is False
        assert sess_data["runnability"]["credential_status"] == "missing_credential"

        turn_res = client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{sess_data['id']}/input",
            json={"text": "hello"},
        )
        assert turn_res.status_code == 409

        # 3. Impact + archive
        impact_res = client.get("/api/v-alpha/credentials/openrouter/impact")
        assert impact_res.status_code == 200
        arch_res = client.post("/api/v-alpha/credentials/openrouter/archive")
        assert arch_res.status_code == 200
        assert arch_res.json()["archived"] is True

    reset_credential_store(None)
    reset_credential_resolver(None)


def test_credential_store_seeds_defaults_on_fresh_install() -> None:
    from unittest.mock import MagicMock

    ws_mgr = MagicMock()
    ws_mgr.read_system_credentials.return_value = None

    store = CredentialStore(workspace_manager=ws_mgr)
    creds = {c.id: c for c in store.list_credentials()}

    assert set(creds.keys()) == {"openrouter", "github-seamus"}
    openrouter = creds["openrouter"]
    assert isinstance(openrouter, ApiTokenCredential)
    assert isinstance(openrouter.token, SecretLeaf)
    assert openrouter.token.secret.path == "/api-key/inference/openrouter"
    assert openrouter.token.secret.field == "value"

    github = creds["github-seamus"]
    assert isinstance(github, LoginPasswordCredential)
    assert isinstance(github.username, LiteralLeaf)
    assert github.username.literal == "filip.malczak"
    assert isinstance(github.password, SecretLeaf)
    assert github.password.secret.path == "/github/pat/seamus"
    assert github.password.secret.field == "value"

    ws_mgr.commit_system_credentials.assert_called_once()
