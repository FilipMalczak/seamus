"""Forge abstraction for external pull request hosts (GitHub, Gitea)."""

from seamus.forge.base import (
    Forge,
    ForgeAuthError,
    ForgeCapabilities,
    ForgeCapabilityError,
    ForgeElement,
    ForgeError,
    ForgeKind,
    ForgeNotFound,
    ForgePullRequestRef,
    ForgeThread,
    RepositoryRef,
    parse_forge_timestamp,
)
from seamus.forge.gitea import GiteaForge
from seamus.forge.github import GitHubForge
from seamus.forge.registry import (
    get_forge,
    register_forge_kind,
    reset_forge_registry,
    resolve_forge_for_url,
)

__all__ = [
    "Forge",
    "ForgeAuthError",
    "ForgeCapabilities",
    "ForgeCapabilityError",
    "ForgeElement",
    "ForgeError",
    "ForgeKind",
    "ForgeNotFound",
    "ForgePullRequestRef",
    "ForgeThread",
    "GiteaForge",
    "GitHubForge",
    "RepositoryRef",
    "get_forge",
    "parse_forge_timestamp",
    "register_forge_kind",
    "reset_forge_registry",
    "resolve_forge_for_url",
]
