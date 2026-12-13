"""Forge registry resolving repository hosts to concrete implementations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from seamus.forge.base import Forge, ForgeCapabilityError, ForgeKind

ForgeFactory = Callable[..., Forge]

_REGISTRY: dict[ForgeKind, ForgeFactory] = {}


def register_forge_kind(kind: ForgeKind, factory: ForgeFactory) -> None:
    """Register (or replace) the factory producing forges of one kind."""
    _REGISTRY[kind] = factory


def _default_factories() -> dict[ForgeKind, ForgeFactory]:
    from seamus.forge.gitea import GiteaForge
    from seamus.forge.github import GitHubForge
    from seamus.persistence.client import GiteaClient

    def _github(**kwargs: Any) -> Forge:
        return GitHubForge(
            str(kwargs.get("token") or ""),
            base_url=str(kwargs.get("base_url") or "https://api.github.com"),
        )

    def _gitea(**kwargs: Any) -> Forge:
        del kwargs  # Gitea layer operations always use the configured admin client.
        return GiteaForge(GiteaClient())

    return {ForgeKind.GITHUB: _github, ForgeKind.GITEA: _gitea}


def get_forge(
    kind: ForgeKind | str,
    *,
    token: str | None = None,
    username: str | None = None,
    base_url: str | None = None,
) -> Forge:
    """Instantiate a forge of the requested kind, registering built-ins on first use."""
    resolved_kind = ForgeKind(kind) if not isinstance(kind, ForgeKind) else kind
    if resolved_kind not in _REGISTRY:
        _REGISTRY.update(_default_factories())
    factory = _REGISTRY.get(resolved_kind)
    if factory is None:
        raise ForgeCapabilityError(f"No forge implementation registered for '{resolved_kind}'.")
    return factory(token=token, username=username, base_url=base_url)


def reset_forge_registry() -> None:
    """Drop every registered factory (test isolation hook)."""
    _REGISTRY.clear()


def _host_of(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme and parsed.netloc:
        return parsed.netloc.lower()
    # scp-style `git@host:owner/repo`
    if "@" in url and ":" in url:
        return url.split("@", 1)[1].split(":", 1)[0].lower()
    return ""


def resolve_forge_for_url(
    url: str,
    *,
    token: str | None = None,
    username: str | None = None,
    kind: ForgeKind | str | None = None,
) -> Forge:
    """Resolve the forge responsible for a repository URL.

    An explicit `kind` override always wins; otherwise the host is matched against
    `github.com` and the configured Gitea endpoints.
    """
    if kind is not None:
        return get_forge(kind, token=token, username=username)

    from seamus.persistence.config import get_persistence_settings

    settings = get_persistence_settings()
    host = _host_of(url)
    gitea_hosts = {
        _host_of(settings.gitea_url),
        _host_of(settings.gitea_external_url),
    }
    if host == "github.com" or host.startswith("github.com:"):
        return get_forge(ForgeKind.GITHUB, token=token, username=username)
    if host and host in gitea_hosts:
        return get_forge(ForgeKind.GITEA, token=token, username=username)
    raise ForgeCapabilityError(
        f"No forge implementation is configured for repository host '{host or url}'."
    )
