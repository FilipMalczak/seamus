"""Protocol, result, error, and auth types for Seamus Git operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class GitResult:
    """Result of a text-output Git command."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        """Return True if the Git command exited with status 0."""
        return self.returncode == 0


@dataclass(frozen=True, slots=True)
class GitBytesResult:
    """Result of a binary-output Git command (such as ``git archive``)."""

    returncode: int
    stdout: bytes
    stderr: str

    @property
    def ok(self) -> bool:
        """Return True if the Git command exited with status 0."""
        return self.returncode == 0


class GitError(RuntimeError):
    """Raised when a checked Git operation fails."""

    def __init__(
        self,
        message: str,
        *,
        args: Sequence[str] = (),
        cwd: Path | None = None,
        returncode: int = 1,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.args_tuple = tuple(args)
        self.cwd = cwd
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@dataclass(frozen=True, slots=True)
class GitHttpHeaderAuth:
    """Ephemeral HTTP extraHeader authentication (e.g. Gitea Basic auth)."""

    header: str
    secret: str | None = None


@dataclass(frozen=True, slots=True)
class GitLoginPasswordAuth:
    """Ephemeral HTTP Basic username/password authentication."""

    username: str
    password: str


@dataclass(frozen=True, slots=True)
class GitSshKeyAuth:
    """Ephemeral SSH private-key authentication with optional passphrase."""

    private_key: str
    passphrase: str | None = None


type GitAuth = GitHttpHeaderAuth | GitLoginPasswordAuth | GitSshKeyAuth


@runtime_checkable
class GitClient(Protocol):
    """Abstraction over all Git repository and remote operations in Seamus."""

    def run(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Mapping[str, str] | None = None,
        auth: GitAuth | None = None,
        timeout: float | None = None,
        lock_repo: bool = False,
        max_retries: int = 0,
    ) -> GitResult:
        """Execute a Git command in ``cwd`` returning text stdout/stderr."""
        ...

    def run_bytes(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Mapping[str, str] | None = None,
        auth: GitAuth | None = None,
        timeout: float | None = None,
    ) -> GitBytesResult:
        """Execute a Git command in ``cwd`` returning raw byte stdout."""
        ...

    def is_repo(self, repo_dir: Path) -> bool:
        """Return True if ``repo_dir`` is a Git repository."""
        ...

    def rev_parse(
        self,
        repo_dir: Path,
        rev: str,
        *,
        verify: bool = False,
        short: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        """Resolve ``rev`` to a commit/object SHA, or ``None`` if unresolvable."""
        ...

    def current_branch(
        self,
        repo_dir: Path,
        *,
        symbolic: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        """Return the current branch name, or ``None`` if detached or unborn."""
        ...

    def cat_file_exists(self, repo_dir: Path, obj: str) -> bool:
        """Return True if object ``obj`` exists in the repository."""
        ...

    def rev_list_count(self, repo_dir: Path, rev_spec: str) -> int:
        """Return the number of commits in ``rev_spec`` (0 on error/empty)."""
        ...

    def merge_base(self, repo_dir: Path, *refs: str) -> str | None:
        """Return the merge-base SHA of ``refs``, or ``None`` if none exists."""
        ...

    def status(
        self,
        repo_dir: Path,
        *,
        short: bool = False,
        porcelain: bool = False,
        timeout: float | None = None,
    ) -> str:
        """Return ``git status`` output."""
        ...

    def diff_names(self, repo_dir: Path, rev_range: str) -> list[str]:
        """Return changed file paths across ``rev_range``."""
        ...

    def diff_stat(
        self,
        repo_dir: Path,
        *,
        cached: bool = False,
        timeout: float | None = None,
    ) -> str:
        """Return ``git diff --stat`` (or ``--cached --stat``) output."""
        ...

    def log_grep_hashes(
        self,
        repo_dir: Path,
        *,
        grep: str,
        max_count: int = 25,
    ) -> list[str]:
        """Return commit SHAs matching ``grep`` in commit messages."""
        ...

    def describe(
        self,
        repo_dir: Path,
        *,
        tags: bool = True,
        always: bool = True,
        dirty: bool = True,
    ) -> str:
        """Return ``git describe`` output."""
        ...

    def config_get(self, repo_dir: Path, key: str) -> str | None:
        """Return a single Git config value, or ``None`` if unset."""
        ...

    def config_set(self, repo_dir: Path, key: str, value: str) -> None:
        """Set a local Git config key."""
        ...

    def list_remotes(self, repo_dir: Path) -> list[str]:
        """Return configured remote names."""
        ...

    def remote_add(self, repo_dir: Path, name: str, url: str) -> None:
        """Add a named remote."""
        ...

    def remote_set_url(self, repo_dir: Path, name: str, url: str) -> None:
        """Update the URL of an existing remote."""
        ...

    def ls_remote(
        self,
        repo_dir: Path,
        remote: str,
        *refs: str,
        heads: bool = False,
        tags: bool = False,
        auth: GitAuth | None = None,
        timeout: float | None = None,
    ) -> GitResult:
        """Query refs from a remote repository."""
        ...

    def init(
        self,
        repo_dir: Path,
        *,
        initial_branch: str = "main",
        bare: bool = False,
    ) -> None:
        """Initialize a Git repository."""
        ...

    def clone(
        self,
        url: str,
        target_dir: Path,
        *,
        branch: str | None = None,
        auth: GitAuth | None = None,
    ) -> None:
        """Clone ``url`` into ``target_dir``."""
        ...

    def checkout(
        self,
        repo_dir: Path,
        ref: str,
        *,
        create_branch: str | None = None,
        force: bool = False,
    ) -> None:
        """Checkout ``ref`` (optionally creating/resetting ``create_branch``)."""
        ...

    def switch_detach(self, repo_dir: Path, commit: str) -> None:
        """Detach HEAD at ``commit``."""
        ...

    def add(
        self,
        repo_dir: Path,
        *paths: str,
        all: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Stage paths or all changes."""
        ...

    def commit(
        self,
        repo_dir: Path,
        message: str,
        *,
        allow_empty: bool = False,
    ) -> None:
        """Create a commit with ``message``."""
        ...

    def archive_tree(self, repo_dir: Path, tree: str) -> bytes:
        """Return a tar archive of ``tree`` as raw bytes."""
        ...

    def read_tree(
        self,
        repo_dir: Path,
        tree: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Read ``tree`` into the index."""
        ...

    def write_tree(
        self,
        repo_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> str:
        """Write the current index as a tree object and return its SHA."""
        ...

    def bundle_create(self, repo_dir: Path, output_path: Path, rev_spec: str) -> bool:
        """Create a Git bundle at ``output_path`` for ``rev_spec``."""
        ...

    def fetch(
        self,
        repo_dir: Path,
        remote: str = "origin",
        *refspecs: str,
        all_remotes: bool = False,
        tags: bool = False,
        prune: bool = False,
        auth: GitAuth | None = None,
        check: bool = True,
    ) -> GitResult:
        """Fetch objects and refs from a remote."""
        ...

    def pull(
        self,
        repo_dir: Path,
        remote: str = "origin",
        *refspecs: str,
        rebase: bool = False,
        autostash: bool = False,
        auth: GitAuth | None = None,
        check: bool = True,
    ) -> GitResult:
        """Pull from a remote."""
        ...

    def push(
        self,
        repo_dir: Path,
        remote: str = "origin",
        *refspecs: str,
        force: bool = False,
        all_branches: bool = False,
        tags: bool = False,
        set_upstream: bool = False,
        auth: GitAuth | None = None,
        check: bool = True,
    ) -> GitResult:
        """Push refs to a remote."""
        ...

    def rebase_abort(self, repo_dir: Path, *, check: bool = False) -> GitResult:
        """Abort an in-progress rebase."""
        ...
