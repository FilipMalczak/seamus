"""Dedicated Git client abstraction and native/subprocess implementations."""

from typing import TYPE_CHECKING, Any

from seamus.git.protocol import (
    GitAuth,
    GitBytesResult,
    GitClient,
    GitError,
    GitHttpHeaderAuth,
    GitLoginPasswordAuth,
    GitResult,
    GitSshKeyAuth,
)
from seamus.git.subprocess import (
    SubprocessGitClient,
    get_git_client,
    reset_git_client,
    scrub_secrets,
    set_git_client,
)

if TYPE_CHECKING:
    from seamus.git.native import NativeGitClient as NativeGitClient
else:
    try:
        from seamus.git.native import NativeGitClient
    except ImportError:  # pragma: no cover - standard-library-only operator tooling
        NativeGitClient: Any = None

__all__ = [
    "GitAuth",
    "GitBytesResult",
    "GitClient",
    "GitError",
    "GitHttpHeaderAuth",
    "GitLoginPasswordAuth",
    "GitResult",
    "GitSshKeyAuth",
    "NativeGitClient",
    "SubprocessGitClient",
    "get_git_client",
    "reset_git_client",
    "scrub_secrets",
    "set_git_client",
]
