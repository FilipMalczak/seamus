"""Credential resolution, status checking, runnability evaluation, and snapshot building."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from seamus.credentials.models import (
    ApiTokenCredential,
    Credential,
    CredentialLeaf,
    CredentialSnapshot,
    CredentialStatus,
    CredentialType,
    LiteralLeaf,
    LoginPasswordCredential,
    RunnabilityStatus,
    SecretLeaf,
    SshKeyCredential,
    collect_credential_ids_from_config,
    iter_credential_leaves,
)
from seamus.credentials.store import CredentialStore, get_credential_store
from seamus.vault import (
    SecretNotFoundError,
    VaultClient,
    VaultError,
    get_default_vault_client,
)

logger = logging.getLogger(__name__)


class CredentialResolutionError(Exception):
    """Raised when a credential reference cannot be resolved or fails type validation."""

    def __init__(
        self,
        status: CredentialStatus,
        credential_id: str,
        message: str,
    ) -> None:
        self.status = status
        self.credential_id = credential_id
        self.message = message
        super().__init__(message)


class CredentialResolver:
    """Resolves typed credentials against OpenBao and evaluates session runnability."""

    def __init__(self, ttl_seconds: float = 10.0) -> None:
        self._ttl_seconds = ttl_seconds
        self._status_cache: dict[
            tuple[str, CredentialType | None], tuple[float, CredentialStatus, str | None]
        ] = {}

    def invalidate_cache(self, cred_id: str | None = None) -> None:
        """Invalidate cached status for a specific credential or all credentials."""
        if cred_id is None:
            self._status_cache.clear()
            return
        keys = [k for k in self._status_cache if k[0] == cred_id]
        for k in keys:
            self._status_cache.pop(k, None)

    @staticmethod
    def _validate_credential_record(
        cred_id: str,
        cred: Credential | None,
        expected_type: CredentialType | None = None,
    ) -> Credential:
        if cred is None:
            raise CredentialResolutionError(
                CredentialStatus.MISSING_CREDENTIAL,
                cred_id,
                f"Credential '{cred_id}' does not exist.",
            )
        if cred.archived:
            raise CredentialResolutionError(
                CredentialStatus.ARCHIVED_CREDENTIAL,
                cred_id,
                f"Credential '{cred_id}' has been archived.",
            )
        if expected_type is not None and cred.type != expected_type:
            raise CredentialResolutionError(
                CredentialStatus.TYPE_MISMATCH,
                cred_id,
                f"Credential '{cred_id}' has type '{cred.type.value}', "
                f"expected '{expected_type.value}'.",
            )
        return cred

    @staticmethod
    def _resolve_leaf_sync(
        cred_id: str,
        leaf: CredentialLeaf,
        client: VaultClient,
    ) -> tuple[str, dict[tuple[str, str], int]]:
        if isinstance(leaf, LiteralLeaf):
            return leaf.literal, {}
        path = leaf.secret.path
        field = leaf.secret.field
        try:
            data, version = client.get_secret_with_version_sync(path)
        except SecretNotFoundError as exc:
            raise CredentialResolutionError(
                CredentialStatus.MISSING_SECRET,
                cred_id,
                f"Credential '{cred_id}' references missing secret '{path}'.",
            ) from exc
        except VaultError as exc:
            raise CredentialResolutionError(
                CredentialStatus.UNREACHABLE_VAULT,
                cred_id,
                f"Vault unreachable resolving credential '{cred_id}' ({path}): {exc}",
            ) from exc
        if field not in data:
            raise CredentialResolutionError(
                CredentialStatus.MISSING_SECRET,
                cred_id,
                f"Secret '{path}' for credential '{cred_id}' is missing field '{field}'.",
            )
        return str(data[field]), {(path, field): version}

    @staticmethod
    async def _resolve_leaf_async(
        cred_id: str,
        leaf: CredentialLeaf,
        client: VaultClient,
    ) -> tuple[str, dict[tuple[str, str], int]]:
        if isinstance(leaf, LiteralLeaf):
            return leaf.literal, {}
        path = leaf.secret.path
        field = leaf.secret.field
        try:
            data, version = await client.get_secret_with_version(path)
        except SecretNotFoundError as exc:
            raise CredentialResolutionError(
                CredentialStatus.MISSING_SECRET,
                cred_id,
                f"Credential '{cred_id}' references missing secret '{path}'.",
            ) from exc
        except VaultError as exc:
            raise CredentialResolutionError(
                CredentialStatus.UNREACHABLE_VAULT,
                cred_id,
                f"Vault unreachable resolving credential '{cred_id}' ({path}): {exc}",
            ) from exc
        if field not in data:
            raise CredentialResolutionError(
                CredentialStatus.MISSING_SECRET,
                cred_id,
                f"Secret '{path}' for credential '{cred_id}' is missing field '{field}'.",
            )
        return str(data[field]), {(path, field): version}

    def resolve_api_token_sync(
        self,
        cred_id: str,
        *,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
    ) -> tuple[str, dict[tuple[str, str], int]]:
        """Resolve an `api_token` credential synchronously, returning `(token, version_map)`."""
        cred_store = store or get_credential_store()
        vault_client = client or get_default_vault_client()
        cred = self._validate_credential_record(
            cred_id, cred_store.get(cred_id), expected_type=CredentialType.API_TOKEN
        )
        assert isinstance(cred, ApiTokenCredential)
        return self._resolve_leaf_sync(cred_id, cred.token, vault_client)

    async def resolve_api_token_async(
        self,
        cred_id: str,
        *,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
    ) -> tuple[str, dict[tuple[str, str], int]]:
        """Resolve an `api_token` credential asynchronously, returning `(token, version_map)`."""
        cred_store = store or get_credential_store()
        vault_client = client or get_default_vault_client()
        cred = self._validate_credential_record(
            cred_id, cred_store.get(cred_id), expected_type=CredentialType.API_TOKEN
        )
        assert isinstance(cred, ApiTokenCredential)
        return await self._resolve_leaf_async(cred_id, cred.token, vault_client)

    def resolve_git_credential_sync(
        self,
        cred_id: str,
        *,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
    ) -> tuple[dict[str, str], dict[tuple[str, str], int]]:
        """Resolve a Git credential (`login_password`, `ssh_key`, or `api_token`) in memory.

        Returns `(resolved_dict, version_map)` where `resolved_dict` has `type` plus
        either `username`/`password`, `private_key`/(optional `passphrase`), or
        `username`/`token` for API-token git authentication.
        """
        cred_store = store or get_credential_store()
        vault_client = client or get_default_vault_client()
        cred = self._validate_credential_record(cred_id, cred_store.get(cred_id))
        versions: dict[tuple[str, str], int] = {}
        if isinstance(cred, LoginPasswordCredential):
            username, v1 = self._resolve_leaf_sync(cred_id, cred.username, vault_client)
            password, v2 = self._resolve_leaf_sync(cred_id, cred.password, vault_client)
            versions.update(v1)
            versions.update(v2)
            return {
                "type": CredentialType.LOGIN_PASSWORD.value,
                "username": username,
                "password": password,
            }, versions
        if isinstance(cred, ApiTokenCredential):
            token, v1 = self._resolve_leaf_sync(cred_id, cred.token, vault_client)
            versions.update(v1)
            username = "x-access-token"
            if cred.username is not None:
                username, v2 = self._resolve_leaf_sync(cred_id, cred.username, vault_client)
                versions.update(v2)
            return {
                "type": CredentialType.API_TOKEN.value,
                "username": username,
                "token": token,
            }, versions
        if isinstance(cred, SshKeyCredential):
            private_key, v1 = self._resolve_leaf_sync(cred_id, cred.private_key, vault_client)
            versions.update(v1)
            result: dict[str, str] = {
                "type": CredentialType.SSH_KEY.value,
                "private_key": private_key,
            }
            if cred.passphrase is not None:
                passphrase, v2 = self._resolve_leaf_sync(cred_id, cred.passphrase, vault_client)
                versions.update(v2)
                result["passphrase"] = passphrase
            return result, versions
        raise CredentialResolutionError(
            CredentialStatus.TYPE_MISMATCH,
            cred_id,
            f"Credential '{cred_id}' has type '{cred.type.value}', "
            "expected 'login_password', 'ssh_key', or 'api_token' for Git authentication.",
        )

    def check_status_sync(
        self,
        cred_id: str,
        *,
        expected_type: CredentialType | None = None,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
        force: bool = False,
    ) -> tuple[CredentialStatus, str | None]:
        """Check credential health synchronously (uses short TTL cache unless `force=True`)."""
        cache_key = (cred_id, expected_type)
        now = time.monotonic()
        if not force and cache_key in self._status_cache:
            ts, cached_status, cached_reason = self._status_cache[cache_key]
            if now - ts < self._ttl_seconds:
                return cached_status, cached_reason

        cred_store = store or get_credential_store()
        vault_client = client or get_default_vault_client()
        try:
            cred = self._validate_credential_record(
                cred_id, cred_store.get(cred_id), expected_type=expected_type
            )
            for _leaf_name, leaf in iter_credential_leaves(cred):
                if isinstance(leaf, SecretLeaf):
                    self._resolve_leaf_sync(cred_id, leaf, vault_client)
            status, reason = CredentialStatus.OK, None
        except CredentialResolutionError as exc:
            status, reason = exc.status, exc.message

        self._status_cache[cache_key] = (now, status, reason)
        return status, reason

    async def check_status_async(
        self,
        cred_id: str,
        *,
        expected_type: CredentialType | None = None,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
        force: bool = False,
    ) -> tuple[CredentialStatus, str | None]:
        """Check credential health asynchronously (uses short TTL cache unless `force=True`)."""
        cache_key = (cred_id, expected_type)
        now = time.monotonic()
        if not force and cache_key in self._status_cache:
            ts, cached_status, cached_reason = self._status_cache[cache_key]
            if now - ts < self._ttl_seconds:
                return cached_status, cached_reason

        cred_store = store or get_credential_store()
        vault_client = client or get_default_vault_client()
        try:
            cred = self._validate_credential_record(
                cred_id, cred_store.get(cred_id), expected_type=expected_type
            )
            for _leaf_name, leaf in iter_credential_leaves(cred):
                if isinstance(leaf, SecretLeaf):
                    await self._resolve_leaf_async(cred_id, leaf, vault_client)
            status, reason = CredentialStatus.OK, None
        except CredentialResolutionError as exc:
            status, reason = exc.status, exc.message

        self._status_cache[cache_key] = (now, status, reason)
        return status, reason

    def evaluate_config_runnability_sync(
        self,
        config: Any,
        *,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
        force: bool = False,
    ) -> RunnabilityStatus:
        """Evaluate whether an AgentConfig's required credentials can currently resolve."""
        inference = getattr(config, "inference", None)
        if inference is not None and inference.requires_api_key():
            cred_id = getattr(inference, "credential", None)
            if not cred_id or not str(cred_id).strip():
                return RunnabilityStatus(
                    ok=False,
                    reason="No inference credential configured.",
                    credential_id=None,
                    credential_status=CredentialStatus.MISSING_CREDENTIAL,
                )
            status, reason = self.check_status_sync(
                str(cred_id).strip(),
                expected_type=CredentialType.API_TOKEN,
                store=store,
                client=client,
                force=force,
            )
            if status != CredentialStatus.OK:
                return RunnabilityStatus(
                    ok=False,
                    reason=reason,
                    credential_id=str(cred_id).strip(),
                    credential_status=status,
                )

        sub_providers: list[tuple[str, Any]] = []
        daemons = getattr(config, "daemons", None)
        if daemons is not None:
            sub_providers.append(("Daemon 'naming'", getattr(daemons, "naming", None)))
        health_cfg = getattr(config, "health", None)
        if health_cfg is not None:
            sub_providers.append(("Health judge", getattr(health_cfg, "judge", None)))

        main_cred = getattr(inference, "credential", None) if inference is not None else None
        for label, sub_cfg in sub_providers:
            if sub_cfg is None or not getattr(sub_cfg, "enabled", False):
                continue
            provider = getattr(sub_cfg, "provider", None)
            if provider is None or not provider.requires_api_key():
                continue
            eff_cred = getattr(provider, "credential", None) or main_cred
            if not eff_cred or not str(eff_cred).strip():
                return RunnabilityStatus(
                    ok=False,
                    reason=f"{label} requires an API token credential.",
                    credential_id=None,
                    credential_status=CredentialStatus.MISSING_CREDENTIAL,
                )
            status, reason = self.check_status_sync(
                str(eff_cred).strip(),
                expected_type=CredentialType.API_TOKEN,
                store=store,
                client=client,
                force=force,
            )
            if status != CredentialStatus.OK:
                return RunnabilityStatus(
                    ok=False,
                    reason=reason,
                    credential_id=str(eff_cred).strip(),
                    credential_status=status,
                )

        return RunnabilityStatus(ok=True)

    async def evaluate_config_runnability_async(
        self,
        config: Any,
        *,
        store: CredentialStore | None = None,
        client: VaultClient | None = None,
        force: bool = False,
    ) -> RunnabilityStatus:
        """Async variant of `evaluate_config_runnability_sync`."""
        inference = getattr(config, "inference", None)
        if inference is not None and inference.requires_api_key():
            cred_id = getattr(inference, "credential", None)
            if not cred_id or not str(cred_id).strip():
                return RunnabilityStatus(
                    ok=False,
                    reason="No inference credential configured.",
                    credential_id=None,
                    credential_status=CredentialStatus.MISSING_CREDENTIAL,
                )
            status, reason = await self.check_status_async(
                str(cred_id).strip(),
                expected_type=CredentialType.API_TOKEN,
                store=store,
                client=client,
                force=force,
            )
            if status != CredentialStatus.OK:
                return RunnabilityStatus(
                    ok=False,
                    reason=reason,
                    credential_id=str(cred_id).strip(),
                    credential_status=status,
                )

        sub_providers: list[tuple[str, Any]] = []
        daemons = getattr(config, "daemons", None)
        if daemons is not None:
            sub_providers.append(("Daemon 'naming'", getattr(daemons, "naming", None)))
        health_cfg = getattr(config, "health", None)
        if health_cfg is not None:
            sub_providers.append(("Health judge", getattr(health_cfg, "judge", None)))

        main_cred = getattr(inference, "credential", None) if inference is not None else None
        for label, sub_cfg in sub_providers:
            if sub_cfg is None or not getattr(sub_cfg, "enabled", False):
                continue
            provider = getattr(sub_cfg, "provider", None)
            if provider is None or not provider.requires_api_key():
                continue
            eff_cred = getattr(provider, "credential", None) or main_cred
            if not eff_cred or not str(eff_cred).strip():
                return RunnabilityStatus(
                    ok=False,
                    reason=f"{label} requires an API token credential.",
                    credential_id=None,
                    credential_status=CredentialStatus.MISSING_CREDENTIAL,
                )
            status, reason = await self.check_status_async(
                str(eff_cred).strip(),
                expected_type=CredentialType.API_TOKEN,
                store=store,
                client=client,
                force=force,
            )
            if status != CredentialStatus.OK:
                return RunnabilityStatus(
                    ok=False,
                    reason=reason,
                    credential_id=str(eff_cred).strip(),
                    credential_status=status,
                )

        return RunnabilityStatus(ok=True)


def build_credential_snapshot(
    config: Any,
    *,
    store: CredentialStore | None = None,
    version_map: Mapping[Any, int] | None = None,
    client: VaultClient | None = None,
) -> CredentialSnapshot:
    """Build an exploded `CredentialSnapshot` for all credentials referenced by `config`.

    Secret leaves are version-pinned from `version_map` first, then looked up in OpenBao.
    Never fabricates `version=1` when a secret cannot be resolved; marks it `"unresolved": True`.
    """
    cred_store = store or get_credential_store()
    normalized_versions: dict[tuple[str, str], int] = {}
    if version_map:
        for k, v in version_map.items():
            if isinstance(k, tuple) and len(k) == 2:
                norm_p = f"/{str(k[0]).strip().lstrip('/')}"
                normalized_versions[(norm_p, str(k[1]))] = int(v)
            elif isinstance(k, str) and ":" in k:
                p, f = k.split(":", 1)
                norm_p = f"/{p.strip().lstrip('/')}"
                normalized_versions[(norm_p, f)] = int(v)

    vault_client: VaultClient | None = None
    snapshot_creds: dict[str, dict[str, Any]] = {}

    for cred_id in collect_credential_ids_from_config(config):
        cred = cred_store.get(cred_id)
        if cred is None:
            snapshot_creds[cred_id] = {"id": cred_id, "unresolved": True}
            continue

        dumped = cred.model_dump(mode="json", by_alias=True)
        for leaf_name, leaf in iter_credential_leaves(cred):
            if isinstance(leaf, SecretLeaf):
                key = (leaf.secret.path, leaf.secret.field)
                ver = normalized_versions.get(key)
                if ver is None:
                    if vault_client is None:
                        vault_client = client or get_default_vault_client()
                    try:
                        meta = vault_client.get_secret_metadata_sync(leaf.secret.path)
                        raw_ver = meta.get("current_version")
                        if isinstance(raw_ver, int) and raw_ver >= 1:
                            ver = raw_ver
                        else:
                            _, ver = vault_client.get_secret_with_version_sync(leaf.secret.path)
                        normalized_versions[key] = ver
                    except Exception:
                        ver = None
                if ver is not None:
                    dumped[leaf_name] = {
                        "$secret": {
                            "path": leaf.secret.path,
                            "field": leaf.secret.field,
                            "version": ver,
                        }
                    }
                else:
                    dumped[leaf_name] = {
                        "$secret": {
                            "path": leaf.secret.path,
                            "field": leaf.secret.field,
                            "unresolved": True,
                        }
                    }
        snapshot_creds[cred_id] = dumped

    return CredentialSnapshot(schema_version=1, credentials=snapshot_creds)


_credential_resolver: CredentialResolver | None = None


def get_credential_resolver() -> CredentialResolver:
    """Return the process-wide CredentialResolver singleton."""
    global _credential_resolver
    if _credential_resolver is None:
        _credential_resolver = CredentialResolver()
    return _credential_resolver


def reset_credential_resolver(resolver: CredentialResolver | None = None) -> None:
    """Reset or inject the process-wide CredentialResolver (primarily for tests)."""
    global _credential_resolver
    _credential_resolver = resolver
