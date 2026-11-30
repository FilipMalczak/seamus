"""Persistent store for system-level Credential definitions."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from seamus.credentials.models import (
    ApiTokenCredential,
    Credential,
    CredentialsFile,
    LiteralLeaf,
    LoginPasswordCredential,
    SecretLeaf,
    collect_credential_ids_from_config,
)

if TYPE_CHECKING:
    from seamus.persistence.workspace import GitWorkspaceManager

logger = logging.getLogger(__name__)

DEFAULT_OPENROUTER_CREDENTIAL_ID = "openrouter"
DEFAULT_GITHUB_CREDENTIAL_ID = "github-seamus"


def build_default_credentials(
    *,
    default_cred_id: str = DEFAULT_OPENROUTER_CREDENTIAL_ID,
    openrouter_api_key: str | None = None,
) -> list[Credential]:
    """Return the default credentials seeded for fresh Seamus installations."""
    raw_key = (openrouter_api_key or "").strip()
    if raw_key and "${" not in raw_key:
        token_leaf: LiteralLeaf | SecretLeaf = LiteralLeaf.model_validate({"$literal": raw_key})
    else:
        token_leaf = SecretLeaf.model_validate(
            {"$secret": {"path": "/api-key/inference/openrouter", "field": "value"}}
        )

    return [
        ApiTokenCredential(
            id=default_cred_id,
            description="Default OpenRouter API token",
            token=token_leaf,
        ),
        LoginPasswordCredential(
            id=DEFAULT_GITHUB_CREDENTIAL_ID,
            description=None,
            username=LiteralLeaf.model_validate({"$literal": "filip.malczak"}),
            password=SecretLeaf.model_validate(
                {"$secret": {"path": "/github/pat/seamus", "field": "value"}}
            ),
        ),
    ]


class CredentialStore:
    """Manages service-wide Credential definitions persisted in system/credentials.json."""

    def __init__(
        self,
        initial_file: CredentialsFile | None = None,
        workspace_manager: GitWorkspaceManager | None = None,
    ) -> None:
        self._ws_mgr = workspace_manager
        if initial_file is not None:
            self._file = initial_file.model_copy(deep=True)
        else:
            self._file = self._load_initial()

    def _get_workspace_manager(self) -> GitWorkspaceManager:
        if self._ws_mgr is not None:
            return self._ws_mgr
        from seamus.persistence.workspace import get_workspace_manager

        return get_workspace_manager()

    def _load_initial(self) -> CredentialsFile:
        try:
            ws_mgr = self._get_workspace_manager()
            raw = ws_mgr.read_system_credentials()
            if raw is not None:
                return CredentialsFile.model_validate(raw)
        except Exception:
            logger.exception("Failed to load credentials.json from system repo; seeding defaults")

        seeded = CredentialsFile(
            credentials={cred.id: cred for cred in build_default_credentials()}
        )
        try:
            ws_mgr = self._get_workspace_manager()
            ws_mgr.commit_system_credentials(seeded.model_dump(mode="json", by_alias=True))
        except Exception:
            logger.debug("Skipped persisting seeded default credentials", exc_info=True)
        return seeded

    def _persist(self) -> None:
        try:
            ws_mgr = self._get_workspace_manager()
            ws_mgr.commit_system_credentials(self._file.model_dump(mode="json", by_alias=True))
        except Exception:
            logger.exception("Failed to persist credentials.json to system repo")

    def reload(self) -> None:
        """Reload credentials from disk if available."""
        self._file = self._load_initial()

    def list_credentials(self, *, include_archived: bool = False) -> list[Credential]:
        """Return all stored credentials, optionally including archived tombstones."""
        creds = list(self._file.credentials.values())
        if not include_archived:
            creds = [c for c in creds if not c.archived]
        return [c.model_copy(deep=True) for c in creds]

    def get(self, cred_id: str) -> Credential | None:
        """Return a deep copy of the credential with the given ID, or None."""
        cred = self._file.credentials.get(cred_id)
        return cred.model_copy(deep=True) if cred is not None else None

    def create(self, cred: Credential) -> Credential:
        """Create a new credential. Raises ValueError if its ID already exists."""
        if cred.id in self._file.credentials:
            raise ValueError(f"Credential '{cred.id}' already exists.")
        self._file.credentials[cred.id] = cred.model_copy(deep=True)
        self._persist()
        return self._file.credentials[cred.id].model_copy(deep=True)

    def update(self, cred_id: str, cred: Credential) -> Credential:
        """Update an existing credential (ID is immutable)."""
        if cred_id not in self._file.credentials:
            raise KeyError(f"Credential '{cred_id}' not found.")
        if cred.id != cred_id:
            raise ValueError(
                f"Credential ID is immutable: cannot change '{cred_id}' to '{cred.id}'."
            )
        self._file.credentials[cred_id] = cred.model_copy(deep=True)
        self._persist()
        return self._file.credentials[cred_id].model_copy(deep=True)

    def upsert(self, cred: Credential) -> Credential:
        """Create or replace a credential by ID."""
        self._file.credentials[cred.id] = cred.model_copy(deep=True)
        self._persist()
        return self._file.credentials[cred.id].model_copy(deep=True)

    def archive(self, cred_id: str) -> Credential:
        """Soft-delete (archive) a credential, keeping its tombstone for history."""
        existing = self._file.credentials.get(cred_id)
        if existing is None:
            raise KeyError(f"Credential '{cred_id}' not found.")
        updated = existing.model_copy(update={"archived": True})
        self._file.credentials[cred_id] = updated
        self._persist()
        return updated.model_copy(deep=True)

    @staticmethod
    def compute_usage(
        cred_id: str,
        *,
        config_template: Any = None,
        agents: Sequence[Any] = (),
        sessions: Sequence[Any] = (),
    ) -> dict[str, Any]:
        """Compute which template, agents, and sessions reference `cred_id`."""
        uses_template = (
            cred_id in collect_credential_ids_from_config(config_template)
            if config_template is not None
            else False
        )
        agent_ids = [
            str(getattr(a, "id", ""))
            for a in agents
            if cred_id in collect_credential_ids_from_config(getattr(a, "config", None))
        ]
        session_ids = [
            str(getattr(s, "id", ""))
            for s in sessions
            if cred_id in collect_credential_ids_from_config(getattr(s, "config", None))
        ]
        return {
            "template": uses_template,
            "agent_ids": agent_ids,
            "session_ids": session_ids,
            "total_count": (1 if uses_template else 0) + len(agent_ids) + len(session_ids),
        }


_credential_store: CredentialStore | None = None


def get_credential_store() -> CredentialStore:
    """Return the process-wide CredentialStore singleton."""
    global _credential_store
    if _credential_store is None:
        _credential_store = CredentialStore()
    return _credential_store


def reset_credential_store(store: CredentialStore | None = None) -> None:
    """Reset or inject the process-wide CredentialStore (primarily for tests)."""
    global _credential_store
    _credential_store = store
