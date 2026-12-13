"""Typed credential models, tagged leaves, and snapshot structures."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CREDENTIAL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class CredentialType(StrEnum):
    """Supported semantic credential types."""

    API_TOKEN = "api_token"
    LOGIN_PASSWORD = "login_password"
    SSH_KEY = "ssh_key"


class CredentialExposure(StrEnum):
    """Policy governing whether resolved credential material may leave the harness."""

    NEVER = "never"
    USE_ONLY = "use-only"
    READABLE = "readable"


class CredentialStatus(StrEnum):
    """Health/resolvability status of a credential or credential reference."""

    OK = "ok"
    MISSING_CREDENTIAL = "missing_credential"
    ARCHIVED_CREDENTIAL = "archived_credential"
    TYPE_MISMATCH = "type_mismatch"
    MISSING_SECRET = "missing_secret"
    UNREACHABLE_VAULT = "unreachable_vault"


def normalize_secret_path(path: str) -> str:
    """Normalize an OpenBao secret path to start with a single leading slash."""
    cleaned = path.strip().strip("/")
    if not cleaned:
        raise ValueError("Secret path cannot be empty.")
    return f"/{cleaned}"


class SecretRefPayload(BaseModel):
    """Reference to a specific field of a secret stored in OpenBao."""

    path: str
    field: str = "value"

    @field_validator("path")
    @classmethod
    def _validate_path(cls, v: str) -> str:
        return normalize_secret_path(v)

    @field_validator("field")
    @classmethod
    def _validate_field(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Secret field name cannot be empty.")
        return trimmed


class ExplodedSecretRefPayload(SecretRefPayload):
    """Version-pinned secret reference used in checkpoint credentials.json snapshots."""

    version: int = Field(ge=1)


class LiteralLeaf(BaseModel):
    """Credential leaf holding a literal string value (never a template expression)."""

    model_config = ConfigDict(populate_by_name=True)

    literal: str = Field(..., alias="$literal")

    if TYPE_CHECKING:

        def __init__(self, *, literal: str) -> None: ...

    @field_validator("literal")
    @classmethod
    def _validate_literal(cls, v: str) -> str:
        if "${" in v:
            raise ValueError(
                "Literal credential leaf cannot contain '${' template expressions; "
                "use a '$secret' leaf instead."
            )
        return v


class SecretLeaf(BaseModel):
    """Credential leaf referencing an OpenBao secret path and field."""

    model_config = ConfigDict(populate_by_name=True)

    secret: SecretRefPayload = Field(..., alias="$secret")

    if TYPE_CHECKING:

        def __init__(self, *, secret: SecretRefPayload) -> None: ...


class ExplodedSecretLeaf(BaseModel):
    """Version-pinned secret leaf persisted in checkpoint credentials.json."""

    model_config = ConfigDict(populate_by_name=True)

    secret: ExplodedSecretRefPayload = Field(..., alias="$secret")


CredentialLeaf = LiteralLeaf | SecretLeaf
ExplodedCredentialLeaf = LiteralLeaf | ExplodedSecretLeaf


class _BaseCredential(BaseModel):
    """Common metadata shared by all typed credential models."""

    id: str
    description: str | None = None
    exposure: CredentialExposure = CredentialExposure.NEVER
    archived: bool = False

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        trimmed = v.strip()
        if not CREDENTIAL_ID_PATTERN.match(trimmed):
            msg = (
                f"Invalid credential id '{v}'. Must match ^[a-z0-9][a-z0-9._-]{{0,63}}$ "
                "(lowercase letters, digits, '.', '_', '-')."
            )
            raise ValueError(msg)
        return trimmed


class ApiTokenCredential(_BaseCredential):
    """Bearer / API token credential (e.g. LLM provider API key).

    `username` is optional and only meaningful for hosts that authenticate git-over-HTTPS
    with a token *and* a login (Gitea); GitHub-compatible hosts accept any non-empty value.
    """

    type: Literal[CredentialType.API_TOKEN] = CredentialType.API_TOKEN
    token: CredentialLeaf
    username: CredentialLeaf | None = None

    @model_validator(mode="after")
    def _validate_token_non_empty(self) -> Self:
        if isinstance(self.token, LiteralLeaf) and not self.token.literal.strip():
            raise ValueError("API token literal value cannot be empty.")
        if isinstance(self.username, LiteralLeaf) and not self.username.literal.strip():
            raise ValueError("Username literal value cannot be empty.")
        return self


class LoginPasswordCredential(_BaseCredential):
    """Username + password credential (e.g. HTTP Basic / Git HTTPS)."""

    type: Literal[CredentialType.LOGIN_PASSWORD] = CredentialType.LOGIN_PASSWORD
    username: CredentialLeaf
    password: CredentialLeaf

    @model_validator(mode="after")
    def _validate_non_empty(self) -> Self:
        if isinstance(self.username, LiteralLeaf) and not self.username.literal.strip():
            raise ValueError("Username literal value cannot be empty.")
        if isinstance(self.password, LiteralLeaf) and not self.password.literal.strip():
            raise ValueError("Password literal value cannot be empty.")
        return self


class SshKeyCredential(_BaseCredential):
    """SSH private key credential with optional passphrase."""

    type: Literal[CredentialType.SSH_KEY] = CredentialType.SSH_KEY
    private_key: CredentialLeaf
    passphrase: CredentialLeaf | None = None

    @model_validator(mode="after")
    def _validate_key_format(self) -> Self:
        if isinstance(self.private_key, LiteralLeaf):
            val = self.private_key.literal.strip()
            if not val:
                raise ValueError("SSH private_key literal value cannot be empty.")
            if "-----BEGIN " not in val:
                raise ValueError(
                    "SSH private_key literal must be a PEM/OpenSSH private key "
                    "(starting with '-----BEGIN ...')."
                )
        return self


Credential = Annotated[
    ApiTokenCredential | LoginPasswordCredential | SshKeyCredential,
    Field(discriminator="type"),
]


class CredentialsFile(BaseModel):
    """On-disk representation of system-repo credentials.json."""

    schema_version: int = 1
    credentials: dict[str, Credential] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_keys_match_ids(self) -> Self:
        for key, cred in self.credentials.items():
            if key != cred.id:
                raise ValueError(f"Credential dict key '{key}' does not match cred.id '{cred.id}'.")
        return self


class CredentialSnapshot(BaseModel):
    """Exploded, version-pinned credential manifest written to agent/config/credentials.json."""

    schema_version: int = 1
    credentials: dict[str, dict[str, Any]] = Field(default_factory=dict)


class RunnabilityStatus(BaseModel):
    """Derived non-terminal runnability state of a session or config."""

    ok: bool = True
    reason: str | None = None
    credential_id: str | None = None
    credential_status: CredentialStatus | None = None


def iter_credential_leaves(cred: Credential) -> list[tuple[str, CredentialLeaf]]:
    """Return `(field_name, leaf)` pairs for all non-None leaves of a credential."""
    if isinstance(cred, ApiTokenCredential):
        token_leaves: list[tuple[str, CredentialLeaf]] = [("token", cred.token)]
        if cred.username is not None:
            token_leaves.append(("username", cred.username))
        return token_leaves
    if isinstance(cred, LoginPasswordCredential):
        return [("username", cred.username), ("password", cred.password)]
    if isinstance(cred, SshKeyCredential):
        key_leaves: list[tuple[str, CredentialLeaf]] = [("private_key", cred.private_key)]
        if cred.passphrase is not None:
            key_leaves.append(("passphrase", cred.passphrase))
        return key_leaves
    return []


def collect_credential_ids_from_config(config: Any) -> list[str]:
    """Collect unique credential IDs referenced by an AgentConfig (preserving order)."""
    seen: list[str] = []

    def _add(cred_id: str | None) -> None:
        if cred_id and cred_id.strip() and cred_id not in seen:
            seen.append(cred_id.strip())

    inference = getattr(config, "inference", None)
    if inference is not None:
        _add(getattr(inference, "credential", None))

    daemons = getattr(config, "daemons", None)
    if daemons is not None:
        naming_cfg = getattr(daemons, "naming", None)
        provider = getattr(naming_cfg, "provider", None) if naming_cfg is not None else None
        if provider is not None:
            _add(getattr(provider, "credential", None))

    health = getattr(config, "health", None)
    judge = getattr(health, "judge", None) if health is not None else None
    judge_provider = getattr(judge, "provider", None) if judge is not None else None
    if judge_provider is not None:
        _add(getattr(judge_provider, "credential", None))

    repositories = getattr(config, "repositories", None) or ()
    for repo in repositories:
        _add(getattr(repo, "credential", None))

    return seen
