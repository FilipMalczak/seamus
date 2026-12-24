"""Subprocess-backed implementation of :class:`seamus.git.protocol.GitClient`."""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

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

logger = logging.getLogger(__name__)


def scrub_secrets(text: str, secrets_to_scrub: Sequence[str]) -> str:
    """Remove any resolved secret material from command output or error strings."""
    cleaned = text
    for sec in secrets_to_scrub:
        if sec and len(sec) >= 3:
            cleaned = cleaned.replace(sec, "***")
    return cleaned


def _is_lock_error(stderr: str) -> bool:
    lower_stderr = stderr.lower()
    return (
        ("unable to create" in lower_stderr and ".lock': file exists" in lower_stderr)
        or ("another git process seems to be running" in lower_stderr)
        or ("index.lock': file exists" in lower_stderr)
    )


@contextlib.contextmanager
def _prepared_auth_env(
    base_env: Mapping[str, str] | None,
    auth: GitAuth | None,
) -> Iterator[tuple[dict[str, str], list[str]]]:
    """Build subprocess environment with ephemeral auth and return secrets to scrub."""
    full_env = os.environ.copy()
    if base_env:
        full_env.update(base_env)
    full_env["GIT_TERMINAL_PROMPT"] = "0"

    secrets_to_scrub: list[str] = []
    temp_key_path: Path | None = None
    temp_askpass_path: Path | None = None

    try:
        if isinstance(auth, GitHttpHeaderAuth):
            full_env["GIT_CONFIG_COUNT"] = "1"
            full_env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            full_env["GIT_CONFIG_VALUE_0"] = auth.header
            if auth.secret:
                secrets_to_scrub.append(auth.secret)
        elif isinstance(auth, GitLoginPasswordAuth):
            secrets_to_scrub.append(auth.password)
            raw_token = base64.b64encode(f"{auth.username}:{auth.password}".encode()).decode(
                "ascii"
            )
            secrets_to_scrub.append(raw_token)
            full_env["GIT_CONFIG_COUNT"] = "1"
            full_env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            full_env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {raw_token}"
        elif isinstance(auth, GitSshKeyAuth):
            secrets_to_scrub.append(auth.private_key)
            fd, key_name = tempfile.mkstemp(prefix="seamus-ssh-", suffix=".key")
            os.close(fd)
            temp_key_path = Path(key_name)
            temp_key_path.chmod(0o600)
            key_content = (
                auth.private_key if auth.private_key.endswith("\n") else f"{auth.private_key}\n"
            )
            temp_key_path.write_text(key_content, encoding="utf-8")
            full_env["GIT_SSH_COMMAND"] = (
                f"ssh -i {temp_key_path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
            )
            if auth.passphrase:
                secrets_to_scrub.append(auth.passphrase)
                afd, askpass_name = tempfile.mkstemp(prefix="seamus-askpass-", suffix=".sh")
                os.close(afd)
                temp_askpass_path = Path(askpass_name)
                temp_askpass_path.chmod(0o700)
                temp_askpass_path.write_text(
                    "#!/bin/sh\nprintf '%s\\n' \"$SEAMUS_SSH_PASSPHRASE\"\n",
                    encoding="utf-8",
                )
                full_env["SEAMUS_SSH_PASSPHRASE"] = auth.passphrase
                full_env["SSH_ASKPASS"] = str(temp_askpass_path)
                full_env["SSH_ASKPASS_REQUIRE"] = "force"

        yield full_env, secrets_to_scrub
    finally:
        if temp_key_path is not None and temp_key_path.exists():
            temp_key_path.unlink(missing_ok=True)
        if temp_askpass_path is not None and temp_askpass_path.exists():
            temp_askpass_path.unlink(missing_ok=True)


class SubprocessGitClient:
    """``GitClient`` implementation backed by the ``git`` CLI via ``subprocess.run``."""

    def _recover_locks(self, cwd: Path, stderr: str) -> None:
        from seamus.persistence.git_lock import (
            clean_stale_locks,
            extract_lock_paths_from_stderr,
            is_git_process_running_in_repo,
        )

        for lock_path in extract_lock_paths_from_stderr(stderr):
            try:
                lock_path.unlink(missing_ok=True)
                logger.warning("Removed stale lock file mentioned in git error: %s", lock_path)
            except OSError:
                pass
        removed = clean_stale_locks(cwd, force=False)
        if not removed and not is_git_process_running_in_repo(cwd):
            clean_stale_locks(cwd, force=True)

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
        cmd = ["git", *args]
        lock_ctx: contextlib.AbstractContextManager[object]
        if lock_repo:
            from seamus.persistence.git_lock import get_repo_lock

            lock_ctx = get_repo_lock(cwd)
        else:
            lock_ctx = contextlib.nullcontext()

        with lock_ctx, _prepared_auth_env(env, auth) as (full_env, secrets_to_scrub):
            for attempt in range(max_retries + 1):
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=cwd,
                        env=full_env,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise GitError(
                        f"Git command timed out: {' '.join(cmd)} in {cwd}",
                        args=args,
                        cwd=cwd,
                        returncode=124,
                        stdout=exc.stdout.decode("utf-8", errors="replace")
                        if isinstance(exc.stdout, bytes)
                        else (exc.stdout or ""),
                        stderr=exc.stderr.decode("utf-8", errors="replace")
                        if isinstance(exc.stderr, bytes)
                        else (exc.stderr or ""),
                    ) from exc

                stdout = scrub_secrets(proc.stdout or "", secrets_to_scrub)
                stderr = scrub_secrets(proc.stderr or "", secrets_to_scrub)

                if proc.returncode != 0 and _is_lock_error(stderr) and attempt < max_retries:
                    self._recover_locks(cwd, stderr)
                    logger.warning(
                        "Recovered from git lock error in %s; retrying (attempt %d/%d): %s",
                        cwd,
                        attempt + 1,
                        max_retries,
                        " ".join(cmd),
                    )
                    time.sleep(0.05)
                    continue

                result = GitResult(returncode=proc.returncode, stdout=stdout, stderr=stderr)
                if check and proc.returncode != 0:
                    raise GitError(
                        f"Git command failed: '{' '.join(cmd)}' in {cwd}\n"
                        f"Exit code: {proc.returncode}\n"
                        f"Stdout: {stdout}\n"
                        f"Stderr: {stderr}",
                        args=args,
                        cwd=cwd,
                        returncode=proc.returncode,
                        stdout=stdout,
                        stderr=stderr,
                    )
                return result

        raise GitError(
            f"Git command unexpectedly terminated without result: {' '.join(cmd)}",
            args=args,
            cwd=cwd,
        )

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
        cmd = ["git", *args]
        with _prepared_auth_env(env, auth) as (full_env, secrets_to_scrub):
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=full_env,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        stderr = scrub_secrets(
            (proc.stderr or b"").decode("utf-8", errors="replace"),
            secrets_to_scrub,
        )
        if check and proc.returncode != 0:
            raise GitError(
                f"Git command failed: '{' '.join(cmd)}' in {cwd}\n"
                f"Exit code: {proc.returncode}\n"
                f"Stderr: {stderr}",
                args=args,
                cwd=cwd,
                returncode=proc.returncode,
                stderr=stderr,
            )
        return GitBytesResult(returncode=proc.returncode, stdout=proc.stdout, stderr=stderr)

    def is_repo(self, repo_dir: Path) -> bool:
        return (repo_dir / ".git").exists()

    def rev_parse(
        self,
        repo_dir: Path,
        rev: str,
        *,
        verify: bool = False,
        short: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        args = ["rev-parse"]
        if verify:
            args.append("--verify")
        if short:
            args.append("--short")
        args.append(rev)
        try:
            res = self.run(repo_dir, args, check=False, timeout=timeout)
        except GitError:
            return None
        val = res.stdout.strip()
        return val if res.ok and val else None

    def current_branch(
        self,
        repo_dir: Path,
        *,
        symbolic: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        args = (
            ["symbolic-ref", "--short", "-q", "HEAD"] if symbolic else ["branch", "--show-current"]
        )
        try:
            res = self.run(repo_dir, args, check=False, timeout=timeout)
        except GitError:
            return None
        val = res.stdout.strip()
        return val if res.ok and val else None

    def cat_file_exists(self, repo_dir: Path, obj: str) -> bool:
        res = self.run(repo_dir, ["cat-file", "-e", obj], check=False)
        return res.ok

    def rev_list_count(self, repo_dir: Path, rev_spec: str) -> int:
        res = self.run(repo_dir, ["rev-list", "--count", rev_spec], check=False)
        if not res.ok:
            return 0
        try:
            return int(res.stdout.strip() or "0")
        except ValueError:
            return 0

    def merge_base(self, repo_dir: Path, *refs: str) -> str | None:
        res = self.run(repo_dir, ["merge-base", *refs], check=False)
        val = res.stdout.strip()
        return val if res.ok and val else None

    def status(
        self,
        repo_dir: Path,
        *,
        short: bool = False,
        porcelain: bool = False,
        timeout: float | None = None,
    ) -> str:
        args = ["status"]
        if short:
            args.append("--short")
        if porcelain:
            args.append("--porcelain")
        return self.run(repo_dir, args, check=True, timeout=timeout).stdout

    def diff_names(self, repo_dir: Path, rev_range: str) -> list[str]:
        res = self.run(repo_dir, ["diff", "--name-only", rev_range], check=False)
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]

    def diff_stat(
        self,
        repo_dir: Path,
        *,
        cached: bool = False,
        timeout: float | None = None,
    ) -> str:
        args = ["diff"]
        if cached:
            args.append("--cached")
        args.append("--stat")
        try:
            res = self.run(repo_dir, args, check=False, timeout=timeout)
            return res.stdout.strip() if res.ok else ""
        except GitError:
            return ""

    def log_grep_hashes(
        self,
        repo_dir: Path,
        *,
        grep: str,
        max_count: int = 25,
    ) -> list[str]:
        res = self.run(
            repo_dir,
            ["log", "-n", str(max_count), "--grep", grep, "--format=%H"],
            check=False,
        )
        if not res.ok:
            return []
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]

    def describe(
        self,
        repo_dir: Path,
        *,
        tags: bool = True,
        always: bool = True,
        dirty: bool = True,
    ) -> str:
        args = ["describe"]
        if tags:
            args.append("--tags")
        if always:
            args.append("--always")
        if dirty:
            args.append("--dirty")
        return self.run(repo_dir, args, check=True).stdout.strip()

    def config_get(self, repo_dir: Path, key: str) -> str | None:
        res = self.run(repo_dir, ["config", "--get", key], check=False)
        val = res.stdout.strip()
        return val if res.ok and val else None

    def config_set(self, repo_dir: Path, key: str, value: str) -> None:
        self.run(repo_dir, ["config", key, value], check=True)

    def list_remotes(self, repo_dir: Path) -> list[str]:
        res = self.run(repo_dir, ["remote"], check=False)
        return res.stdout.split() if res.ok else []

    def remote_add(self, repo_dir: Path, name: str, url: str) -> None:
        self.run(repo_dir, ["remote", "add", name, url], check=True)

    def remote_set_url(self, repo_dir: Path, name: str, url: str) -> None:
        self.run(repo_dir, ["remote", "set-url", name, url], check=True)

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
        args = ["ls-remote"]
        if heads:
            args.append("--heads")
        if tags:
            args.append("--tags")
        args.append(remote)
        args.extend(refs)
        return self.run(repo_dir, args, check=False, auth=auth, timeout=timeout)

    def init(
        self,
        repo_dir: Path,
        *,
        initial_branch: str = "main",
        bare: bool = False,
    ) -> None:
        args = ["init"]
        if bare:
            args.append("--bare")
        args.extend(["-b", initial_branch])
        self.run(repo_dir, args, check=True)

    def clone(
        self,
        url: str,
        target_dir: Path,
        *,
        branch: str | None = None,
        auth: GitAuth | None = None,
    ) -> None:
        args = ["clone"]
        if branch:
            args.extend(["-b", branch])
        args.extend([url, target_dir.name])
        self.run(target_dir.parent, args, check=True, auth=auth)

    def checkout(
        self,
        repo_dir: Path,
        ref: str,
        *,
        create_branch: str | None = None,
        force: bool = False,
    ) -> None:
        args = ["checkout"]
        if force:
            args.append("-f")
        if create_branch:
            args.extend(["-B", create_branch])
        args.append(ref)
        self.run(repo_dir, args, check=True)

    def switch_detach(self, repo_dir: Path, commit: str) -> None:
        self.run(repo_dir, ["switch", "--detach", commit], check=True)

    def add(
        self,
        repo_dir: Path,
        *paths: str,
        all: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> None:
        args = ["add"]
        if all:
            args.append("-A")
        if paths:
            args.extend(paths)
        self.run(repo_dir, args, check=True, env=env)

    def commit(
        self,
        repo_dir: Path,
        message: str,
        *,
        allow_empty: bool = False,
    ) -> None:
        args = ["commit", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        self.run(repo_dir, args, check=True)

    def archive_tree(self, repo_dir: Path, tree: str) -> bytes:
        return self.run_bytes(repo_dir, ["archive", tree], check=True).stdout

    def read_tree(
        self,
        repo_dir: Path,
        tree: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.run(repo_dir, ["read-tree", tree], check=True, env=env)

    def write_tree(
        self,
        repo_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> str:
        return self.run(repo_dir, ["write-tree"], check=True, env=env).stdout.strip()

    def bundle_create(self, repo_dir: Path, output_path: Path, rev_spec: str) -> bool:
        res = self.run(
            repo_dir,
            ["bundle", "create", str(output_path), rev_spec],
            check=False,
        )
        return res.ok and output_path.exists()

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
        args = ["fetch"]
        if all_remotes:
            args.append("--all")
        if tags:
            args.append("--tags")
        if prune:
            args.append("--prune")
        if not all_remotes:
            args.append(remote)
            args.extend(refspecs)
        return self.run(repo_dir, args, check=check, auth=auth)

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
        args = ["pull"]
        if rebase:
            args.append("--rebase")
        if autostash:
            args.append("--autostash")
        args.append(remote)
        args.extend(refspecs)
        return self.run(repo_dir, args, check=check, auth=auth)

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
        args = ["push"]
        if force:
            args.append("--force")
        if all_branches:
            args.append("--all")
        if tags:
            args.append("--tags")
        if set_upstream:
            args.append("-u")
        args.append(remote)
        args.extend(refspecs)
        return self.run(repo_dir, args, check=check, auth=auth)

    def rebase_abort(self, repo_dir: Path, *, check: bool = False) -> GitResult:
        return self.run(repo_dir, ["rebase", "--abort"], check=check)


_DEFAULT_GIT_CLIENT: GitClient | None = None


def get_git_client() -> GitClient:
    """Return the process-wide :class:`GitClient` instance.

    Defaults to :class:`~seamus.git.native.NativeGitClient` when ``pygit2`` and
    ``dulwich`` are available, falling back to :class:`SubprocessGitClient` in
    minimal standard-library-only environments.
    """
    global _DEFAULT_GIT_CLIENT
    if _DEFAULT_GIT_CLIENT is None:
        try:
            from seamus.git.native import NativeGitClient

            _DEFAULT_GIT_CLIENT = NativeGitClient()
        except ImportError:
            _DEFAULT_GIT_CLIENT = SubprocessGitClient()
    return _DEFAULT_GIT_CLIENT


def set_git_client(client: GitClient) -> None:
    """Override the process-wide :class:`GitClient` instance."""
    global _DEFAULT_GIT_CLIENT
    _DEFAULT_GIT_CLIENT = client


def reset_git_client() -> None:
    """Reset the process-wide :class:`GitClient` instance to default."""
    global _DEFAULT_GIT_CLIENT
    _DEFAULT_GIT_CLIENT = None
