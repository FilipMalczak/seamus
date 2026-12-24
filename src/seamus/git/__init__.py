"""Dedicated Git client abstraction and subprocess-backed implementation."""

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

__all__ = [
    "GitAuth",
    "GitBytesResult",
    "GitClient",
    "GitError",
    "GitHttpHeaderAuth",
    "GitLoginPasswordAuth",
    "GitResult",
    "GitSshKeyAuth",
    "SubprocessGitClient",
    "get_git_client",
    "reset_git_client",
    "scrub_secrets",
    "set_git_client",
]
