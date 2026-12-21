"""External Git forge registry and detection helpers."""

from __future__ import annotations

from seamus.forges.base import (
    ForgeAPIError,
    ForgeClient,
    ForgePullRequest,
    ForgeRepoRef,
)
from seamus.forges.github import GitHubForge

_FORGES: tuple[ForgeClient, ...] = (GitHubForge(),)
_FORGES_BY_ID: dict[str, ForgeClient] = {forge.forge_id: forge for forge in _FORGES}


def detect_forge(url: str) -> tuple[ForgeClient, ForgeRepoRef] | None:
    """Detect the supported forge matching ``url``, returning ``(client, repo_ref)``."""
    for forge in _FORGES:
        ref = forge.parse_repo_url(url)
        if ref is not None:
            return forge, ref
    return None


def get_forge_client(forge_id: str) -> ForgeClient | None:
    """Return the registered ``ForgeClient`` for ``forge_id``, or ``None``."""
    return _FORGES_BY_ID.get(forge_id)


__all__ = [
    "ForgeAPIError",
    "ForgeClient",
    "ForgePullRequest",
    "ForgeRepoRef",
    "GitHubForge",
    "detect_forge",
    "get_forge_client",
]
