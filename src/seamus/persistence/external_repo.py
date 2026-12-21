"""External Git repository manager, dual-index snapshot engine, and Gitea backing."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tarfile
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from seamus.config.models import ExternalRepositoryConfig
from seamus.domain.repositories import MountedRepositoryCheckpointRecord
from seamus.persistence.atomic import atomic_write_text
from seamus.persistence.config import PersistenceSettings

if TYPE_CHECKING:
    from seamus.persistence.client import GiteaClient
    from seamus.vault.client import VaultClient

logger = logging.getLogger(__name__)


def canonicalize_git_url(url: str) -> str:
    """Normalize a Git repository URL for deterministic project identity hashing."""
    trimmed = url.strip()
    if not trimmed:
        return ""

    # Strip trailing slashes and .git suffix
    cleaned = trimmed.rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4].rstrip("/")

    # Normalize scheme and host if HTTP/HTTPS
    if "://" in cleaned:
        scheme, rest = cleaned.split("://", 1)
        # Remove embedded user:password if present
        if "@" in rest:
            _, rest = rest.split("@", 1)
        if "/" in rest:
            host, path = rest.split("/", 1)
            return f"{scheme.lower()}://{host.lower()}/{path.lower()}"
        return f"{scheme.lower()}://{rest.lower()}"

    # Handle scp-style SSH URLs: git@github.com:user/repo
    if "@" in cleaned and ":" in cleaned and not cleaned.startswith("/"):
        user_host, path = cleaned.split(":", 1)
        return f"{user_host.lower()}:{path.lower()}"

    return cleaned


_URL_USERINFO = re.compile(r"(?<=://)[^/@\s]+@")


def _redact_url_userinfo(text: str) -> str:
    """Replace inline URL credentials (`scheme://user:pass@host`) before exposing error text."""
    return _URL_USERINFO.sub("***@", text)


MIRRORS_ORG_NAME: str = "mirrors"


def derive_project_url_hash(url: str) -> str:
    """Derive a deterministic 8-character hash from a Git URL."""
    norm = canonicalize_git_url(url)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]


def derive_session_hash(session_id: UUID) -> str:
    """Derive an 8-character identifier from a session UUID."""
    return session_id.hex[:8]


def derive_project_id(canonical_url: str) -> str:
    """Derive a deterministic 8-character project identifier from a canonical Git URL."""
    return f"proj-{derive_project_url_hash(canonical_url)}"


def derive_repository_mount_name(url: str) -> str:
    """Derive a clean, safe directory name from a Git repository URL."""
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4].rstrip("/")

    # Extract last path component
    raw_name = cleaned.split("/")[-1].split(":")[-1]
    # Sanitize: allow lowercase alphanumeric, underscores, hyphens
    sanitized = re.sub(r"[^a-zA-Z0-9_\-]", "-", raw_name).lower().strip("-")
    # Prevent path traversal tokens or empty names
    if not sanitized or sanitized in (".", ".."):
        return "repo"
    return sanitized


def derive_project_name(url: str) -> str:
    """Derive the project name component from a Git repository URL."""
    return derive_repository_mount_name(url)


def calculate_mount_paths(
    repositories: Sequence[ExternalRepositoryConfig],
) -> dict[str, str]:
    """Map repository IDs to deterministic, collision-proof mount names under /projects/.

    When multiple repositories produce the same base name, numeric suffixes are appended
    to ALL colliding entries based on their encounter order (_0, _1, ...). Unique names
    remain suffix-free.
    """
    base_names = [derive_repository_mount_name(r.url) for r in repositories]
    counts = Counter(base_names)

    occurrences: dict[str, int] = defaultdict(int)
    mapping: dict[str, str] = {}

    for repo, base in zip(repositories, base_names, strict=True):
        if counts[base] == 1:
            mapping[repo.id] = base
        else:
            idx = occurrences[base]
            occurrences[base] += 1
            mapping[repo.id] = f"{base}_{idx}"

    return mapping


def get_mirror_repo_name(url: str) -> str:
    """Return standardized Gitea repository name for an upstream mirror in mirrors org."""
    project_name = derive_project_name(url)
    url_hash = derive_project_url_hash(url)
    return f"project-{project_name}-{url_hash}"


def get_session_fork_repo_name(url: str, session_id: UUID) -> str:
    """Return standardized Gitea repository name for a session fork in agent org."""
    project_name = derive_project_name(url)
    url_hash = derive_project_url_hash(url)
    session_hash = derive_session_hash(session_id)
    return f"project-{project_name}-{url_hash}-{session_hash}"


class ExternalRepositoryManager:
    """Orchestrates external Git project cloning, dual-index checkpointing, and Gitea backing."""

    def __init__(
        self,
        workspace_root: Path,
        settings: PersistenceSettings | None = None,
        client: GiteaClient | None = None,
        vault_client: VaultClient | None = None,
    ) -> None:
        self.workspace_root = workspace_root
        self.settings = settings or PersistenceSettings()
        self._client = client
        self._vault_client = vault_client
        try:
            from seamus.persistence.git_lock import sweep_workspace_stale_locks

            sweep_workspace_stale_locks(self.workspace_root)
        except Exception:
            logger.debug("Failed to sweep stale locks during external repo manager initialization")

    @property
    def client(self) -> GiteaClient:
        if self._client is None:
            from seamus.persistence.client import GiteaClient

            self._client = GiteaClient(self.settings)
        return self._client

    @property
    def vault_client(self) -> VaultClient:
        if self._vault_client is None:
            from seamus.vault.client import get_default_vault_client

            self._vault_client = get_default_vault_client()
        return self._vault_client

    def clean_stale_locks(self, repo_dir: Path, force: bool = False) -> list[Path]:
        """Find and remove stale git lock files in the specified repository."""
        from seamus.persistence.git_lock import clean_stale_locks

        return clean_stale_locks(repo_dir, force=force)

    def _run_git(
        self,
        cwd: Path,
        args: list[str],
        env: dict[str, str] | None = None,
        check: bool = True,
        max_retries: int = 2,
    ) -> subprocess.CompletedProcess[str]:
        from seamus.persistence.git_lock import (
            clean_stale_locks,
            extract_lock_paths_from_stderr,
            get_repo_lock,
            is_git_process_running_in_repo,
        )

        repo_lock = get_repo_lock(cwd)
        with repo_lock:
            full_env = os.environ.copy()
            if env:
                full_env.update(env)
            # Prevent prompt hangs
            full_env["GIT_TERMINAL_PROMPT"] = "0"
            cmd = ["git", *args]

            for attempt in range(max_retries + 1):
                try:
                    res = subprocess.run(
                        cmd,
                        cwd=cwd,
                        env=full_env,
                        check=check,
                        capture_output=True,
                        text=True,
                    )
                    if not check and res.returncode == 128:
                        stderr = res.stderr or ""
                        lower_stderr = stderr.lower()
                        is_lock_error = (
                            (
                                "unable to create" in lower_stderr
                                and ".lock': file exists" in lower_stderr
                            )
                            or ("another git process seems to be running" in lower_stderr)
                            or ("index.lock': file exists" in lower_stderr)
                        )
                        if is_lock_error and attempt < max_retries:
                            extracted = extract_lock_paths_from_stderr(stderr)
                            for p in extracted:
                                try:
                                    p.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            clean_stale_locks(cwd, force=True)
                            logger.warning(
                                "Recovered from git lock error (check=False) in %s; "
                                "retrying (attempt %d/%d): %s",
                                cwd,
                                attempt + 1,
                                max_retries,
                                " ".join(cmd),
                            )
                            time.sleep(0.05)
                            continue
                    return res
                except subprocess.CalledProcessError as exc:
                    stderr = exc.stderr or ""
                    lower_stderr = stderr.lower()
                    is_lock_error = (
                        (
                            "unable to create" in lower_stderr
                            and ".lock': file exists" in lower_stderr
                        )
                        or ("another git process seems to be running" in lower_stderr)
                        or ("index.lock': file exists" in lower_stderr)
                    )
                    if is_lock_error and attempt < max_retries:
                        extracted = extract_lock_paths_from_stderr(stderr)
                        for p in extracted:
                            try:
                                p.unlink(missing_ok=True)
                            except OSError:
                                pass
                        removed = clean_stale_locks(cwd, force=False)
                        if not removed and not is_git_process_running_in_repo(cwd):
                            clean_stale_locks(cwd, force=True)
                        logger.warning(
                            "Recovered from git lock error in %s; retrying (attempt %d/%d): %s",
                            cwd,
                            attempt + 1,
                            max_retries,
                            " ".join(cmd),
                        )
                        time.sleep(0.05)
                        continue
                    logger.error(
                        "Git command failed in %s (rc=%d): %s%s",
                        cwd,
                        exc.returncode,
                        " ".join(cmd),
                        f"\nstderr: {stderr.strip()}" if stderr.strip() else "",
                    )
                    raise
            raise RuntimeError(
                f"Git command unexpectedly terminated without result: {' '.join(cmd)}"
            )

    def _configure_git_identity(self, repo_dir: Path) -> None:
        self._run_git(repo_dir, ["config", "user.name", "Seamus Agent"])
        self._run_git(repo_dir, ["config", "user.email", "agent@seamus.local"])
        self._run_git(repo_dir, ["config", "safe.directory", "*"])

    def _ensure_commit_identity(self, repo_dir: Path) -> None:
        """Apply the harness author fallback only when no identity is configured."""
        has_identity = True
        for key in ("user.name", "user.email"):
            res = self._run_git(repo_dir, ["config", key], check=False)
            if res.returncode != 0 or not res.stdout.strip():
                has_identity = False
                break
        if not has_identity:
            self._configure_git_identity(repo_dir)

    @staticmethod
    def get_mirror_repo_name(url: str) -> str:
        """Return standardized Gitea repository name for an upstream mirror in mirrors org."""
        return get_mirror_repo_name(url)

    @staticmethod
    def get_session_fork_repo_name(url: str, session_id: UUID) -> str:
        """Return standardized Gitea repository name for a session fork in agent org."""
        return get_session_fork_repo_name(url, session_id)

    def get_project_repo_name(self, project_id: str) -> str:
        """Return the Gitea repository name for an external project (backward compatibility)."""
        return f"project-{project_id}"

    def get_session_projects_dir(self, agent_id: UUID, session_id: UUID) -> Path:
        """Return directory where external repo working copies reside for a session."""
        return self.workspace_root / str(agent_id) / str(session_id) / "projects"

    def get_session_indexes_dir(self, agent_id: UUID, session_id: UUID) -> Path:
        """Return directory where alternate checkpoint indexes reside outside mounts."""
        return self.workspace_root / str(agent_id) / str(session_id) / ".seamus_indexes"

    def get_working_copy_path(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
    ) -> Path:
        """Return local filesystem path of a session's mounted repository working copy."""
        return self.get_session_projects_dir(agent_id, session_id) / mount_name

    def ensure_mirror_in_gitea(
        self,
        repo_config: ExternalRepositoryConfig,
    ) -> str:
        """Ensure mirrors organization exists and mirror repository is migrated from upstream."""
        mirror_name = self.get_mirror_repo_name(repo_config.url)
        if not self.settings.enabled:
            return mirror_name

        # 1. Ensure mirrors organization exists
        self.client.get_or_create_org(
            org_name=MIRRORS_ORG_NAME,
            full_name="External Mirrors",
            description="Central organization holding read-only upstream Git mirrors for Seamus",
        )

        # 2. Check if mirror repository already exists in mirrors org
        mirror_repo = self.client.get_repo(mirror_name, owner=MIRRORS_ORG_NAME)
        if mirror_repo:
            return mirror_name

        # 3. Migrate remote repository as a read-only pull mirror with frequent sync
        auth_token: str | None = None
        auth_username: str | None = None
        auth_password: str | None = None
        if repo_config.credential:
            from seamus.credentials import get_credential_resolver

            resolved_cred, _ = get_credential_resolver().resolve_git_credential_sync(
                repo_config.credential
            )
            if resolved_cred["type"] == "login_password":
                auth_username = resolved_cred["username"]
                auth_password = resolved_cred["password"]
            elif resolved_cred["type"] == "ssh_key":
                # Gitea migrate API supports HTTPS token/user+pass; SSH mirrors use fallback
                pass

        logger.info(
            "Provisioning Gitea pull mirror %s in org %s from %s",
            mirror_name,
            MIRRORS_ORG_NAME,
            repo_config.url,
        )
        try:
            self.client.migrate_repo_as_mirror(
                clone_addr=repo_config.url,
                repo_name=mirror_name,
                repo_owner=MIRRORS_ORG_NAME,
                mirror_interval="10m",
                auth_token=auth_token,
                auth_username=auth_username,
                auth_password=auth_password,
                private=True,
                mirror=False,
            )
        except Exception as exc:
            logger.exception(
                "Failed to migrate pull mirror %s; verifying repo existence", mirror_name
            )
            if not self.client.get_repo(mirror_name, owner=MIRRORS_ORG_NAME):
                err_str = str(exc)
                if repo_config.url.startswith("https://") and (
                    "401" in err_str or "404" in err_str or "403" in err_str
                ):
                    msg = (
                        f"Failed to mirror '{repo_config.url}': authentication failed or "
                        "repository is private (configure a login_password or ssh_key credential)."
                    )
                    raise RuntimeError(msg) from exc
                raise

        return mirror_name

    def ensure_session_fork_in_gitea(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        parent_session_id: UUID | None = None,
    ) -> str:
        """Ensure session fork exists in agent organization, forked from parent or mirror."""
        mirror_name = self.ensure_mirror_in_gitea(repo_config)
        agent_org = f"agent-{agent_id.hex}"
        fork_name = self.get_session_fork_repo_name(repo_config.url, session_id)

        if not self.settings.enabled:
            return fork_name

        # Ensure agent organization exists
        self.client.get_or_create_org(
            org_name=agent_org,
            full_name=f"Agent {agent_id}",
            description=f"Seamus organization for agent {agent_id}",
        )

        existing_fork = self.client.get_repo(fork_name, owner=agent_org)
        if existing_fork:
            return fork_name

        # Determine fork source: parent session fork if available, else central mirror
        source_owner = MIRRORS_ORG_NAME
        source_repo = mirror_name
        if parent_session_id:
            parent_fork_name = self.get_session_fork_repo_name(repo_config.url, parent_session_id)
            if self.client.get_repo(parent_fork_name, owner=agent_org):
                source_owner = agent_org
                source_repo = parent_fork_name

        logger.info(
            "Forking external repo %s/%s into %s/%s for session %s",
            source_owner,
            source_repo,
            agent_org,
            fork_name,
            session_id,
        )
        fork_kwargs: dict[str, Any] = {
            "source_owner": source_owner,
            "source_repo": source_repo,
            "target_org": agent_org,
            "fork_name": fork_name,
        }
        effective_branch = repo_config.branch or "main"
        if effective_branch != "main":
            fork_kwargs["default_branch"] = effective_branch
        self.client.fork_repo(**fork_kwargs)
        return fork_name

    def ensure_project_repo_in_gitea(
        self,
        repo_config: ExternalRepositoryConfig,
    ) -> str:
        """Ensure Gitea mirror repository exists and return project id."""
        self.ensure_mirror_in_gitea(repo_config)
        canonical_url = canonicalize_git_url(repo_config.url)
        return derive_project_id(canonical_url)

    def _mirror_upstream_to_gitea(
        self,
        repo_config: ExternalRepositoryConfig,
        gitea_repo_name: str,
    ) -> None:
        """Clone upstream repo temporarily (anonymously) and push initial branches to Gitea."""
        temp_dir = self.workspace_root / ".temp_mirrors" / gitea_repo_name
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        temp_dir.parent.mkdir(parents=True, exist_ok=True)

        auth_clone_url = repo_config.url

        try:
            # Clone bare using configured credential if present
            if repo_config.credential:
                self._run_git_with_credential(
                    temp_dir.parent,
                    ["clone", "--bare", auth_clone_url, temp_dir.name],
                    repo_config.credential,
                )
            else:
                self._run_git(
                    temp_dir.parent,
                    ["clone", "--bare", auth_clone_url, temp_dir.name],
                )
            self._configure_git_identity(temp_dir)

            gitea_url = self.client.get_authenticated_clone_url(
                gitea_repo_name, owner=MIRRORS_ORG_NAME
            )
            self._run_git(temp_dir, ["remote", "add", "gitea", gitea_url])
            self._run_git(temp_dir, ["push", "--all", "gitea"])
            self._run_git(temp_dir, ["push", "--tags", "gitea"])
        except Exception:
            logger.exception(
                "Failed to mirror upstream %s to Gitea %s", repo_config.url, gitea_repo_name
            )
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)

    def provision_session_working_copy(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        start_commit: str | None = None,
        parent_session_id: UUID | None = None,
    ) -> Path:
        """Create or checkout a session working copy for a mounted repository."""
        fork_name = self.ensure_session_fork_in_gitea(
            agent_id, session_id, repo_config, parent_session_id=parent_session_id
        )
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)

        if not self.settings.enabled:
            # Local offline fallback
            working_copy.mkdir(parents=True, exist_ok=True)
            if not (working_copy / ".git").exists():
                self._run_git(working_copy, ["init", "-b", repo_config.branch])
                self._configure_git_identity(working_copy)
                (working_copy / "README.md").write_text(f"# {mount_name}\n", encoding="utf-8")
                self._run_git(working_copy, ["add", "README.md"])
                self._run_git(working_copy, ["commit", "-m", "Initial commit"])
                self._record_initial_base_commit(agent_id, session_id, repo_config, working_copy)
            return working_copy

        agent_org = f"agent-{agent_id.hex}"
        clone_url = self.client.get_authenticated_clone_url(fork_name, owner=agent_org)
        target_branch = repo_config.branch

        if not (working_copy / ".git").exists():
            working_copy.parent.mkdir(parents=True, exist_ok=True)
            self._run_git(working_copy.parent, ["clone", clone_url, working_copy.name])
            self._configure_git_identity(working_copy)

            # Check if remote repository was empty (e.g. from 409 multi-fork fallback)
            has_commits = (
                self._run_git(
                    working_copy, ["rev-parse", "--verify", "HEAD"], check=False
                ).returncode
                == 0
            )
            if not has_commits:
                source_owner = MIRRORS_ORG_NAME
                source_repo = self.get_mirror_repo_name(repo_config.url)
                if parent_session_id:
                    parent_fork = self.get_session_fork_repo_name(
                        repo_config.url, parent_session_id
                    )
                    if self.client.get_repo(parent_fork, owner=agent_org):
                        source_owner = agent_org
                        source_repo = parent_fork
                source_url = self.client.get_authenticated_clone_url(
                    source_repo, owner=source_owner
                )
                eff_branch = target_branch or "main"
                self._run_git(
                    working_copy,
                    [
                        "fetch",
                        source_url,
                        "+refs/heads/*:refs/remotes/source/*",
                        "+refs/seamus/*:refs/seamus/*",
                    ],
                )
                remote_branch_ref = f"refs/remotes/source/{eff_branch}"
                has_remote_branch = (
                    self._run_git(
                        working_copy,
                        ["rev-parse", "--verify", remote_branch_ref],
                        check=False,
                    ).returncode
                    == 0
                )
                checkout_ref = remote_branch_ref if has_remote_branch else "FETCH_HEAD"
                self._run_git(working_copy, ["checkout", "-B", eff_branch, checkout_ref])
                self._run_git(working_copy, ["push", "-u", "origin", eff_branch])
                seamus_refs = self._run_git(
                    working_copy,
                    ["for-each-ref", "--format=%(refname)", "refs/seamus/"],
                    check=False,
                ).stdout.strip()
                if seamus_refs:
                    self._run_git(
                        working_copy,
                        ["push", "origin", "+refs/seamus/*:refs/seamus/*"],
                        check=False,
                    )

            if start_commit:
                self._run_git(working_copy, ["checkout", "-B", target_branch, start_commit])
            else:
                try:
                    self._run_git(working_copy, ["checkout", target_branch])
                except Exception:
                    try:
                        self._run_git(
                            working_copy,
                            ["checkout", "-B", target_branch, f"origin/{target_branch}"],
                        )
                    except Exception:
                        logger.warning(
                            "Failed to checkout configured branch %s for %s",
                            target_branch,
                            mount_name,
                        )
            self._record_initial_base_commit(agent_id, session_id, repo_config, working_copy)
        else:
            self.clean_stale_locks(working_copy)
            self._configure_git_identity(working_copy)

        self._strip_git_remote_credentials(working_copy)
        return working_copy

    def _strip_git_remote_credentials(
        self, repo_dir: Path, *, clean_url: str | None = None
    ) -> None:
        """Ensure .git/config in `repo_dir` contains no embedded credentials or auth headers."""
        if not (repo_dir / ".git").exists():
            return
        if clean_url:
            self._run_git(repo_dir, ["remote", "set-url", "origin", clean_url], check=False)
        else:
            res = self._run_git(repo_dir, ["config", "--get", "remote.origin.url"], check=False)
            raw_url = res.stdout.strip()
            if raw_url and "://" in raw_url:
                scheme, rest = raw_url.split("://", 1)
                if "@" in rest:
                    _, rest_no_auth = rest.split("@", 1)
                    stripped = f"{scheme}://{rest_no_auth}"
                    self._run_git(repo_dir, ["remote", "set-url", "origin", stripped], check=False)
        self._run_git(repo_dir, ["config", "--unset-all", "http.extraheader"], check=False)

    def _run_git_with_gitea_auth(
        self,
        cwd: Path,
        args: list[str],
        *,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """Execute a git command against Gitea using ephemeral in-memory Basic auth."""
        if not self.settings.enabled:
            return self._run_git(cwd, args, check=check)
        auth_header = self.client.get_gitea_basic_auth_header()
        env = os.environ.copy()
        env.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": auth_header,
            }
        )
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=check,
            env=env,
        )

    @staticmethod
    def _scrub_secrets(text: str, secrets_to_scrub: list[str]) -> str:
        """Remove any resolved secret material from command output or error strings."""
        cleaned = text
        for sec in secrets_to_scrub:
            if sec and len(sec) >= 3:
                cleaned = cleaned.replace(sec, "***")
        return cleaned

    def _run_git_with_credential(
        self,
        cwd: Path,
        args: list[str],
        credential_id: str,
    ) -> str:
        """Execute a host-side git command using a resolved `login_password` or `ssh_key`.

        Secrets are resolved strictly in memory on the host, never written to `.git/config`,
        and scrubbed from any returned output or raised error message.
        """
        import base64
        import tempfile

        from seamus.credentials import get_credential_resolver

        resolved, _ = get_credential_resolver().resolve_git_credential_sync(credential_id)
        secrets_to_scrub: list[str] = []
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        temp_key_path: Path | None = None
        temp_askpass_path: Path | None = None

        try:
            if resolved["type"] == "login_password":
                user = resolved["username"]
                password = resolved["password"]
                secrets_to_scrub.append(password)
                raw_token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
                secrets_to_scrub.append(raw_token)
                env["GIT_CONFIG_COUNT"] = "1"
                env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
                env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {raw_token}"
            else:
                private_key = resolved["private_key"]
                secrets_to_scrub.append(private_key)
                fd, key_name = tempfile.mkstemp(prefix="seamus-ssh-", suffix=".key")
                os.close(fd)
                temp_key_path = Path(key_name)
                temp_key_path.chmod(0o600)
                key_content = private_key if private_key.endswith("\n") else f"{private_key}\n"
                temp_key_path.write_text(key_content, encoding="utf-8")
                env["GIT_SSH_COMMAND"] = (
                    f"ssh -i {temp_key_path} -o IdentitiesOnly=yes "
                    "-o StrictHostKeyChecking=accept-new"
                )
                passphrase = resolved.get("passphrase")
                if passphrase:
                    secrets_to_scrub.append(passphrase)
                    afd, askpass_name = tempfile.mkstemp(prefix="seamus-askpass-", suffix=".sh")
                    os.close(afd)
                    temp_askpass_path = Path(askpass_name)
                    temp_askpass_path.chmod(0o700)
                    temp_askpass_path.write_text(
                        "#!/bin/sh\nprintf '%s\\n' \"$SEAMUS_SSH_PASSPHRASE\"\n",
                        encoding="utf-8",
                    )
                    env["SEAMUS_SSH_PASSPHRASE"] = passphrase
                    env["SSH_ASKPASS"] = str(temp_askpass_path)
                    env["SSH_ASKPASS_REQUIRE"] = "force"

            proc = subprocess.run(
                ["git", *args],
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )
            combined = self._scrub_secrets(
                "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part),
                secrets_to_scrub,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    combined or f"git {args[0]} failed with exit code {proc.returncode}"
                )
            return combined
        finally:
            if temp_key_path is not None and temp_key_path.exists():
                temp_key_path.unlink(missing_ok=True)
            if temp_askpass_path is not None and temp_askpass_path.exists():
                temp_askpass_path.unlink(missing_ok=True)

    def list_local_branches(self, agent_id: UUID, session_id: UUID, mount_name: str) -> list[str]:
        """List pushable branch names across the sandbox working copy and Gitea session fork."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            return []
        branches: list[str] = []
        seen: set[str] = set()
        proc = self._run_git(
            working_copy,
            ["for-each-ref", "--format=%(refname:short)", "refs/heads/"],
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                name = line.strip()
                if name and name not in seen:
                    seen.add(name)
                    branches.append(name)

        origin_proc = self._run_git(
            working_copy,
            ["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/"],
            check=False,
        )
        if origin_proc.returncode == 0:
            for line in origin_proc.stdout.splitlines():
                ref = line.strip()
                if ref in ("origin", "origin/HEAD") or not ref.startswith("origin/"):
                    continue
                name = ref[len("origin/") :]
                if name.startswith("seamus/"):
                    continue
                if name not in seen:
                    seen.add(name)
                    branches.append(name)
        return branches

    def _ref_exists(self, working_copy: Path, full_ref: str) -> bool:
        proc = self._run_git(
            working_copy, ["rev-parse", "--verify", "--quiet", full_ref], check=False
        )
        return proc.returncode == 0

    def push_to_upstream(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        *,
        branches: list[str] | None = None,
        push_all: bool = False,
        push_tags: bool = False,
    ) -> str:
        """Push selected branches (from sandbox or Gitea, or --all / --tags) to upstream URL."""
        if not repo_config.credential:
            raise ValueError(
                f"Repository '{repo_config.url}' has no Git credential configured "
                "for upstream push."
            )
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        push_args: list[str] = ["push", repo_config.url]
        if push_all:
            if self.settings.enabled:
                self._run_git_with_gitea_auth(
                    working_copy, ["push", "--all", "origin"], check=False
                )
            push_args.append("--all")
            # Also push any non-internal Gitea-only branches not present in refs/heads/
            origin_proc = self._run_git(
                working_copy,
                ["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/"],
                check=False,
            )
            if origin_proc.returncode == 0:
                for line in origin_proc.stdout.splitlines():
                    ref = line.strip()
                    if ref in ("origin", "origin/HEAD") or not ref.startswith("origin/"):
                        continue
                    b_name = ref[len("origin/") :]
                    if b_name.startswith("seamus/"):
                        continue
                    if not self._ref_exists(working_copy, f"refs/heads/{b_name}"):
                        push_args.append(f"refs/remotes/origin/{b_name}:refs/heads/{b_name}")
        elif branches:
            for b in branches:
                clean_b = self._validate_branch_name(b)
                if self._ref_exists(working_copy, f"refs/heads/{clean_b}"):
                    if self.settings.enabled:
                        self._run_git_with_gitea_auth(
                            working_copy,
                            ["push", "origin", f"refs/heads/{clean_b}:refs/heads/{clean_b}"],
                            check=False,
                        )
                    push_args.append(f"refs/heads/{clean_b}:refs/heads/{clean_b}")
                elif self._ref_exists(working_copy, f"refs/remotes/origin/{clean_b}"):
                    push_args.append(f"refs/remotes/origin/{clean_b}:refs/heads/{clean_b}")
                else:
                    raise ValueError(f"Branch '{clean_b}' not found in sandbox or Gitea.")
        else:
            raise ValueError("Select at least one branch or enable '--all' / '--tags'.")

        if push_tags:
            push_args.append("--tags")

        return self._run_git_with_credential(working_copy, push_args, repo_config.credential)

    def fetch_upstream(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
    ) -> str:
        """Refresh `refs/remotes/seamus_upstream/*` only; works without Gitea persistence."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            self._fetch_upstream_refs(
                working_copy,
                repo_config,
                "+refs/heads/*:refs/remotes/seamus_upstream/*",
            )
        return f"Fetched upstream refs for '{mount_name}'."

    def commit_all(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
        message: str,
    ) -> str:
        """Stage and commit every uncommitted change in the sandbox working copy."""
        clean = message.strip()
        if not clean:
            raise ValueError("Commit message cannot be empty.")

        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            unmerged = self._run_git(
                working_copy, ["ls-files", "-u"], check=False
            ).stdout.splitlines()
            conflict_paths = {line.split("\t", 1)[1] for line in unmerged if "\t" in line}
            if conflict_paths:
                raise ValueError(
                    "Resolve merge conflicts before committing "
                    f"(unmerged paths: {len(conflict_paths)})."
                )

            self._ensure_commit_identity(working_copy)

            self._run_git(working_copy, ["add", "-A", "--", "."])

            status_res = self._run_git(working_copy, ["status", "--porcelain"], check=False)
            staged = [
                line
                for line in status_res.stdout.splitlines()
                if len(line) > 1 and line[0] not in (" ", "?")
            ]
            if not staged:
                raise ValueError("No uncommitted changes to commit.")

            self._run_git(working_copy, ["commit", "-m", clean])

            short_sha = self._run_git(working_copy, ["rev-parse", "--short", "HEAD"]).stdout.strip()
            subject = self._run_git(working_copy, ["log", "-1", "--format=%s"]).stdout.strip()

        count = len(staged)
        return f"Committed {count} file{'s' if count != 1 else ''}: {short_sha} {subject}"

    @staticmethod
    def _validate_branch_name(branch: str) -> str:
        clean_b = branch.strip()
        if not clean_b or clean_b.startswith("-") or ".." in clean_b or " " in clean_b:
            raise ValueError(f"Invalid branch name: '{branch}'")
        return clean_b

    def _rev_list_ahead_behind(
        self, working_copy: Path, left_ref: str, right_ref: str
    ) -> tuple[int, int] | None:
        """Return `(ahead, behind)` commit counts comparing `left_ref` against `right_ref`."""
        proc = self._run_git(
            working_copy,
            ["rev-list", "--left-right", "--count", f"{left_ref}...{right_ref}"],
            check=False,
        )
        if proc.returncode != 0:
            return None
        parts = proc.stdout.strip().split()
        if len(parts) != 2:
            return None
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            return None

    def push_to_gitea(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
        *,
        branches: list[str] | None = None,
        push_all: bool = False,
        push_tags: bool = False,
        force: bool = False,
    ) -> str:
        """Push selected sandbox branches (or --all / --tags) to the Gitea session fork."""
        if not self.settings.enabled:
            raise ValueError("Gitea persistence is disabled.")
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        push_args: list[str] = ["push"]
        if force:
            push_args.append("--force")
        push_args.append("origin")
        if push_all:
            push_args.append("--all")
        elif branches:
            for b in branches:
                clean_b = self._validate_branch_name(b)
                push_args.append(f"refs/heads/{clean_b}:refs/heads/{clean_b}")
        else:
            raise ValueError("Select at least one branch or enable '--all' / '--tags'.")

        if push_tags:
            push_args.append("--tags")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            proc = self._run_git_with_gitea_auth(working_copy, push_args, check=False)
        output = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
        cleaned = self._scrub_secrets(output, [self.settings.gitea_admin_password])
        if proc.returncode != 0:
            raise RuntimeError(cleaned or f"git push to Gitea failed (exit {proc.returncode}).")
        return cleaned or "Pushed to Gitea."

    def pull_from_gitea(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
        *,
        branch: str | None = None,
    ) -> str:
        """Fetch from Gitea session fork and update the target local branch in the sandbox."""
        if not self.settings.enabled:
            raise ValueError("Gitea persistence is disabled.")
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            cur_res = self._run_git(working_copy, ["symbolic-ref", "--short", "HEAD"], check=False)
            current_branch = cur_res.stdout.strip() if cur_res.returncode == 0 else ""

            target_branch = (
                self._validate_branch_name(branch)
                if branch is not None and branch.strip()
                else current_branch
            )
            if not target_branch:
                raise ValueError("HEAD is detached; specify a branch to pull.")

            fetch_proc = self._run_git_with_gitea_auth(
                working_copy, ["fetch", "origin", "--prune"], check=False
            )
            if fetch_proc.returncode != 0:
                msg = self._scrub_secrets(
                    fetch_proc.stderr.strip() or fetch_proc.stdout.strip(),
                    [self.settings.gitea_admin_password],
                )
                raise RuntimeError(msg or "Failed to fetch from Gitea.")

            verify_proc = self._run_git(
                working_copy,
                ["rev-parse", "--verify", f"refs/remotes/origin/{target_branch}"],
                check=False,
            )
            if verify_proc.returncode != 0:
                raise ValueError(f"Branch '{target_branch}' does not exist on Gitea.")

            if target_branch == current_branch:
                status_proc = self._run_git(working_copy, ["status", "--porcelain"], check=False)
                stashed = False
                if status_proc.stdout.strip():
                    stash_before = self._run_git(
                        working_copy,
                        ["rev-parse", "--verify", "-q", "refs/stash"],
                        check=False,
                    ).stdout.strip()
                    stash_proc = self._run_git(
                        working_copy,
                        ["stash", "push", "--include-untracked", "-m", "seamus-pull-autostash"],
                        check=False,
                    )
                    if stash_proc.returncode != 0:
                        err = (stash_proc.stderr or stash_proc.stdout or "").strip()
                        raise RuntimeError(
                            f"Failed to stash uncommitted changes before pulling: {err}"
                        )
                    stash_after = self._run_git(
                        working_copy,
                        ["rev-parse", "--verify", "-q", "refs/stash"],
                        check=False,
                    ).stdout.strip()
                    stashed = bool(stash_after and stash_after != stash_before)

                merge_proc = self._run_git(
                    working_copy,
                    ["merge", "--ff-only", f"origin/{target_branch}"],
                    check=False,
                )
                if merge_proc.returncode != 0:
                    merge_proc = self._run_git(
                        working_copy,
                        ["merge", "--no-edit", f"origin/{target_branch}"],
                        check=False,
                    )
                    if merge_proc.returncode != 0:
                        self._run_git(working_copy, ["merge", "--abort"], check=False)
                        if stashed:
                            self._run_git(working_copy, ["stash", "pop"], check=False)
                        err = (merge_proc.stderr or merge_proc.stdout or "").strip()
                        raise RuntimeError(f"Merge conflict pulling '{target_branch}': {err}")
                if stashed:
                    pop_proc = self._run_git(working_copy, ["stash", "pop"], check=False)
                    if pop_proc.returncode != 0:
                        err = (pop_proc.stderr or pop_proc.stdout or "").strip()
                        raise RuntimeError(
                            f"Pulled '{target_branch}', but failed to restore stashed changes "
                            f"(stash preserved): {err}"
                        )
                output = (merge_proc.stdout or merge_proc.stderr or "").strip()
                return output or f"Pulled '{target_branch}' from Gitea."

            update_proc = self._run_git_with_gitea_auth(
                working_copy,
                ["fetch", "origin", f"refs/heads/{target_branch}:refs/heads/{target_branch}"],
                check=False,
            )
            if update_proc.returncode != 0:
                err = self._scrub_secrets(
                    (update_proc.stderr or update_proc.stdout or "").strip(),
                    [self.settings.gitea_admin_password],
                )
                raise RuntimeError(err or f"Failed to update branch '{target_branch}' from Gitea.")
            return f"Updated local branch '{target_branch}' from Gitea."

    def _collect_ref_prefix(self, working_copy: Path, ref_prefix: str) -> dict[str, str]:
        """Return `{branch_name: full_sha}` for all refs under `ref_prefix`."""
        refs: dict[str, str] = {}
        proc = self._run_git(
            working_copy,
            ["for-each-ref", "--format=%(refname) %(objectname)", ref_prefix],
            check=False,
        )
        if proc.returncode != 0:
            return refs
        for line in proc.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            ref_name, full_sha = parts
            if not ref_name.startswith(ref_prefix) or ref_name.endswith("/HEAD"):
                continue
            refs[ref_name[len(ref_prefix) :]] = full_sha
        return refs

    @staticmethod
    def _peer_sync_status(self_sha: str, peer_refs: dict[str, str], branch: str) -> str:
        """Return `'ok'`, `'needs_sync'`, or `'missing'` comparing branch SHA to a peer."""
        peer_sha = peer_refs.get(branch)
        if not peer_sha:
            return "missing"
        return "ok" if peer_sha == self_sha else "needs_sync"

    def _peer_counts(
        self, working_copy: Path, self_ref: str, peer_ref: str
    ) -> tuple[int | None, int | None]:
        """Return `(ahead, behind)` of `self_ref` relative to `peer_ref`, or `(None, None)`."""
        counts = self._rev_list_ahead_behind(working_copy, self_ref, peer_ref)
        return counts if counts is not None else (None, None)

    def _build_matrix_edge(
        self,
        working_copy: Path,
        *,
        left_ref: str,
        right_ref: str,
        left_exists: bool,
        right_exists: bool,
        can_push: bool,
        can_pull: bool,
    ) -> dict[str, Any]:
        """Compute ahead/behind (right relative to left) and push/pull availability."""
        ahead: int | None = None
        behind: int | None = None
        if left_exists and right_exists:
            counts = self._rev_list_ahead_behind(working_copy, right_ref, left_ref)
            if counts is not None:
                ahead, behind = counts
        return {
            "ahead": ahead,
            "behind": behind,
            "can_push": can_push,
            "can_pull": can_pull,
        }

    def _fetch_upstream_refs(
        self,
        working_copy: Path,
        repo_config: ExternalRepositoryConfig,
        refspec: str,
    ) -> None:
        """Fetch refs from external upstream using configured credential when present."""
        args = ["fetch", "--prune", repo_config.url, refspec]
        if repo_config.credential:
            self._run_git_with_credential(working_copy, args, repo_config.credential)
            return
        proc = self._run_git(
            working_copy,
            args,
            env={"GIT_TERMINAL_PROMPT": "0"},
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(err or f"Failed to fetch from upstream '{repo_config.url}'.")

    def sync_matrix_edge(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        *,
        edge: str,
        direction: str,
        branch: str,
        force: bool = False,
    ) -> str:
        """Execute a directional push or pull for a single branch on one matrix edge."""
        clean_b = self._validate_branch_name(branch)
        if edge not in ("upstream_mirror", "mirror_fork", "fork_sandbox"):
            raise ValueError(f"Unsupported matrix edge: '{edge}'")
        if direction not in ("push", "pull"):
            raise ValueError(f"Unsupported sync direction: '{direction}'")

        is_internal = clean_b.startswith("seamus/")
        if is_internal and edge == "fork_sandbox":
            raise ValueError(
                f"Internal branch '{clean_b}' cannot be synchronized with the sandbox."
            )

        if edge == "fork_sandbox":
            if direction == "push":
                return self.push_to_gitea(
                    agent_id, session_id, mount_name, branches=[clean_b], force=force
                )
            return self.pull_from_gitea(agent_id, session_id, mount_name, branch=clean_b)

        if not self.settings.enabled:
            raise ValueError("Gitea persistence is disabled.")

        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Working copy for '{mount_name}' does not exist.")

        mirror_name = self.get_mirror_repo_name(repo_config.url)
        mirror_url = self.client.get_authenticated_clone_url(mirror_name, owner=MIRRORS_ORG_NAME)

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            if edge == "mirror_fork":
                if direction == "push":
                    # Fork -> Mirror
                    fetch_proc = self._run_git_with_gitea_auth(
                        working_copy,
                        ["fetch", "origin", f"+refs/heads/{clean_b}:refs/remotes/origin/{clean_b}"],
                        check=False,
                    )
                    if fetch_proc.returncode != 0:
                        msg = self._scrub_secrets(
                            (fetch_proc.stderr or fetch_proc.stdout or "").strip(),
                            [self.settings.gitea_admin_password],
                        )
                        raise RuntimeError(msg or f"Branch '{clean_b}' not found on Fork.")
                    push_args = ["push"]
                    if force:
                        push_args.append("--force")
                    push_args.extend(
                        [mirror_url, f"refs/remotes/origin/{clean_b}:refs/heads/{clean_b}"]
                    )
                    push_proc = self._run_git_with_gitea_auth(
                        working_copy,
                        push_args,
                        check=False,
                    )
                    output = "\n".join(
                        p for p in (push_proc.stdout.strip(), push_proc.stderr.strip()) if p
                    )
                    cleaned = self._scrub_secrets(output, [self.settings.gitea_admin_password])
                    if push_proc.returncode != 0:
                        raise RuntimeError(cleaned or f"Failed to push '{clean_b}' to Mirror.")
                    return cleaned or f"Pushed '{clean_b}' from Fork to Mirror."

                # Mirror -> Fork (pull)
                fetch_proc = self._run_git_with_gitea_auth(
                    working_copy,
                    [
                        "fetch",
                        mirror_url,
                        f"+refs/heads/{clean_b}:refs/remotes/seamus_mirror/{clean_b}",
                    ],
                    check=False,
                )
                if fetch_proc.returncode != 0:
                    msg = self._scrub_secrets(
                        (fetch_proc.stderr or fetch_proc.stdout or "").strip(),
                        [self.settings.gitea_admin_password],
                    )
                    raise RuntimeError(msg or f"Branch '{clean_b}' not found on Mirror.")
                push_proc = self._run_git_with_gitea_auth(
                    working_copy,
                    [
                        "push",
                        "origin",
                        f"refs/remotes/seamus_mirror/{clean_b}:refs/heads/{clean_b}",
                    ],
                    check=False,
                )
                output = "\n".join(
                    p for p in (push_proc.stdout.strip(), push_proc.stderr.strip()) if p
                )
                cleaned = self._scrub_secrets(output, [self.settings.gitea_admin_password])
                if push_proc.returncode != 0:
                    raise RuntimeError(
                        cleaned or f"Failed to pull '{clean_b}' from Mirror to Fork."
                    )
                return cleaned or f"Pulled '{clean_b}' from Mirror to Fork."

            # edge == "upstream_mirror"
            if direction == "push":
                # Mirror -> Upstream
                if not repo_config.credential:
                    raise ValueError(
                        f"Repository '{repo_config.url}' has no Git credential configured "
                        "for upstream push."
                    )
                fetch_proc = self._run_git_with_gitea_auth(
                    working_copy,
                    [
                        "fetch",
                        mirror_url,
                        f"+refs/heads/{clean_b}:refs/remotes/seamus_mirror/{clean_b}",
                    ],
                    check=False,
                )
                if fetch_proc.returncode != 0:
                    msg = self._scrub_secrets(
                        (fetch_proc.stderr or fetch_proc.stdout or "").strip(),
                        [self.settings.gitea_admin_password],
                    )
                    raise RuntimeError(msg or f"Branch '{clean_b}' not found on Mirror.")
                push_args = ["push"]
                if force:
                    push_args.append("--force")
                push_args.extend(
                    [
                        repo_config.url,
                        f"refs/remotes/seamus_mirror/{clean_b}:refs/heads/{clean_b}",
                    ]
                )
                return self._run_git_with_credential(
                    working_copy,
                    push_args,
                    repo_config.credential,
                )

            # Upstream -> Mirror (pull)
            self._fetch_upstream_refs(
                working_copy,
                repo_config,
                f"+refs/heads/{clean_b}:refs/remotes/seamus_upstream/{clean_b}",
            )
            push_proc = self._run_git_with_gitea_auth(
                working_copy,
                [
                    "push",
                    mirror_url,
                    f"refs/remotes/seamus_upstream/{clean_b}:refs/heads/{clean_b}",
                ],
                check=False,
            )
            output = "\n".join(p for p in (push_proc.stdout.strip(), push_proc.stderr.strip()) if p)
            cleaned = self._scrub_secrets(output, [self.settings.gitea_admin_password])
            if push_proc.returncode != 0:
                raise RuntimeError(
                    cleaned or f"Failed to pull '{clean_b}' from Upstream to Mirror."
                )
            return cleaned or f"Pulled '{clean_b}' from Upstream to Mirror."

    def get_git_details(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
    ) -> dict[str, Any] | None:
        """Return remotes, sandbox & Gitea branches, and ahead/behind counts without diffing."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            return None

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            mirror_name = self.get_mirror_repo_name(repo_config.url)
            if self.settings.enabled:
                self._run_git_with_gitea_auth(
                    working_copy, ["fetch", "origin", "--prune"], check=False
                )
                mirror_url = self.client.get_authenticated_clone_url(
                    mirror_name, owner=MIRRORS_ORG_NAME
                )
                self._run_git_with_gitea_auth(
                    working_copy,
                    ["fetch", "--prune", mirror_url, "+refs/heads/*:refs/remotes/seamus_mirror/*"],
                    check=False,
                )
            upstream_fetch_error: str | None = None
            try:
                self._fetch_upstream_refs(
                    working_copy,
                    repo_config,
                    "+refs/heads/*:refs/remotes/seamus_upstream/*",
                )
            except Exception as exc:
                upstream_fetch_error = _redact_url_userinfo(str(exc).strip()) or (
                    "Upstream fetch failed."
                )
                logger.debug(
                    "Best-effort upstream fetch failed for %s: %s",
                    mount_name,
                    upstream_fetch_error,
                )

            head_res = self._run_git(working_copy, ["rev-parse", "HEAD"], check=False)
            head_commit = head_res.stdout.strip() if head_res.returncode == 0 else ""
            base_commit = self._resolve_base_commit(
                agent_id, session_id, repo_config, working_copy, head_commit
            )
            if not head_commit:
                head_commit = base_commit

            branch_res = self._run_git(
                working_copy, ["symbolic-ref", "--short", "HEAD"], check=False
            )
            current_branch = (
                branch_res.stdout.strip() if branch_res.returncode == 0 else head_commit[:7]
            )
            branch_changed = current_branch != repo_config.branch

            status_res = self._run_git(working_copy, ["status", "--porcelain"], check=False)
            dirty_lines = [line for line in status_res.stdout.splitlines() if line.strip()]

            gitea_refs = self._collect_ref_prefix(working_copy, "refs/remotes/origin/")
            sandbox_refs = self._collect_ref_prefix(working_copy, "refs/heads/")
            mirror_refs = (
                self._collect_ref_prefix(working_copy, "refs/remotes/seamus_mirror/")
                if self.settings.enabled
                else {}
            )
            upstream_refs = self._collect_ref_prefix(working_copy, "refs/remotes/seamus_upstream/")

            sandbox_branches: list[dict[str, Any]] = []
            for b_name, full_sha in sandbox_refs.items():
                exists_on_gitea = b_name in gitea_refs
                ahead_gitea: int | None = None
                behind_gitea: int | None = None
                if exists_on_gitea:
                    counts = self._rev_list_ahead_behind(
                        working_copy, f"refs/heads/{b_name}", f"refs/remotes/origin/{b_name}"
                    )
                    if counts is not None:
                        ahead_gitea, behind_gitea = counts
                upstream_ahead, upstream_behind = (
                    self._peer_counts(
                        working_copy,
                        f"refs/heads/{b_name}",
                        f"refs/remotes/seamus_upstream/{b_name}",
                    )
                    if b_name in upstream_refs
                    else (None, None)
                )
                mirror_ahead, mirror_behind = (
                    self._peer_counts(
                        working_copy,
                        f"refs/heads/{b_name}",
                        f"refs/remotes/seamus_mirror/{b_name}",
                    )
                    if b_name in mirror_refs
                    else (None, None)
                )
                sandbox_branches.append(
                    {
                        "name": b_name,
                        "short_sha": full_sha[:7],
                        "is_current": b_name == current_branch,
                        "exists_on_gitea": exists_on_gitea,
                        "ahead_of_gitea": ahead_gitea,
                        "behind_gitea": behind_gitea,
                        "upstream_ahead": upstream_ahead,
                        "upstream_behind": upstream_behind,
                        "mirror_ahead": mirror_ahead,
                        "mirror_behind": mirror_behind,
                        "upstream_status": self._peer_sync_status(full_sha, upstream_refs, b_name),
                        "mirror_status": self._peer_sync_status(full_sha, mirror_refs, b_name),
                        "fork_status": self._peer_sync_status(full_sha, gitea_refs, b_name),
                    }
                )

            gitea_branches: list[dict[str, Any]] = []
            for b_name, full_sha in gitea_refs.items():
                exists_in_sandbox = b_name in sandbox_refs
                ahead_sandbox: int | None = None
                behind_sandbox: int | None = None
                if exists_in_sandbox:
                    counts = self._rev_list_ahead_behind(
                        working_copy, f"refs/remotes/origin/{b_name}", f"refs/heads/{b_name}"
                    )
                    if counts is not None:
                        ahead_sandbox, behind_sandbox = counts
                upstream_ahead, upstream_behind = (
                    self._peer_counts(
                        working_copy,
                        f"refs/remotes/origin/{b_name}",
                        f"refs/remotes/seamus_upstream/{b_name}",
                    )
                    if b_name in upstream_refs
                    else (None, None)
                )
                mirror_ahead, mirror_behind = (
                    self._peer_counts(
                        working_copy,
                        f"refs/remotes/origin/{b_name}",
                        f"refs/remotes/seamus_mirror/{b_name}",
                    )
                    if b_name in mirror_refs
                    else (None, None)
                )
                gitea_branches.append(
                    {
                        "name": b_name,
                        "short_sha": full_sha[:7],
                        "is_internal": b_name.startswith("seamus/"),
                        "exists_in_sandbox": exists_in_sandbox,
                        "ahead_of_sandbox": ahead_sandbox,
                        "behind_sandbox": behind_sandbox,
                        "upstream_ahead": upstream_ahead,
                        "upstream_behind": upstream_behind,
                        "mirror_ahead": mirror_ahead,
                        "mirror_behind": mirror_behind,
                        "upstream_status": self._peer_sync_status(full_sha, upstream_refs, b_name),
                        "mirror_status": self._peer_sync_status(full_sha, mirror_refs, b_name),
                        "sandbox_status": self._peer_sync_status(full_sha, sandbox_refs, b_name),
                    }
                )

            # Ordered deduplicated branch rows (agent blast radius = Sandbox ∪ Session Fork):
            # 1. initial branch, 2. current branch,
            # 3. remaining non-internal Sandbox or Session Fork branches,
            # 4. Fork-internal (seamus/*) branches at the bottom.
            matrix_branch_order: list[str] = []
            seen_matrix_branches: set[str] = set()
            for candidate in (repo_config.branch, current_branch):
                if candidate and candidate not in seen_matrix_branches:
                    seen_matrix_branches.add(candidate)
                    matrix_branch_order.append(candidate)
            non_internal_candidates = sorted(
                set(sandbox_refs) | {b for b in gitea_refs if not b.startswith("seamus/")}
            )
            for b_name in non_internal_candidates:
                if b_name not in seen_matrix_branches:
                    seen_matrix_branches.add(b_name)
                    matrix_branch_order.append(b_name)
            for b_name in sorted(gitea_refs):
                if b_name.startswith("seamus/") and b_name not in seen_matrix_branches:
                    seen_matrix_branches.add(b_name)
                    matrix_branch_order.append(b_name)

            branch_matrix: list[dict[str, Any]] = []
            for b_name in matrix_branch_order:
                is_internal = b_name.startswith("seamus/")
                in_upstream = b_name in upstream_refs
                in_mirror = b_name in mirror_refs
                in_fork = b_name in gitea_refs
                in_sandbox = b_name in sandbox_refs
                gitea_on = bool(self.settings.enabled)

                upstream_mirror = self._build_matrix_edge(
                    working_copy,
                    left_ref=f"refs/remotes/seamus_upstream/{b_name}",
                    right_ref=f"refs/remotes/seamus_mirror/{b_name}",
                    left_exists=in_upstream,
                    right_exists=in_mirror,
                    can_push=gitea_on and in_mirror and bool(repo_config.credential),
                    can_pull=gitea_on and in_upstream,
                )
                mirror_fork = self._build_matrix_edge(
                    working_copy,
                    left_ref=f"refs/remotes/seamus_mirror/{b_name}",
                    right_ref=f"refs/remotes/origin/{b_name}",
                    left_exists=in_mirror,
                    right_exists=in_fork,
                    can_push=gitea_on and in_fork,
                    can_pull=gitea_on and in_mirror,
                )
                fork_sandbox = self._build_matrix_edge(
                    working_copy,
                    left_ref=f"refs/remotes/origin/{b_name}",
                    right_ref=f"refs/heads/{b_name}",
                    left_exists=in_fork,
                    right_exists=in_sandbox,
                    can_push=not is_internal and gitea_on and in_sandbox,
                    can_pull=not is_internal and gitea_on and in_fork,
                )

                branch_matrix.append(
                    {
                        "branch": b_name,
                        "is_initial": b_name == repo_config.branch,
                        "is_current": b_name == current_branch,
                        "is_internal": is_internal,
                        "in_upstream": in_upstream,
                        "in_mirror": in_mirror,
                        "in_fork": in_fork,
                        "in_sandbox": in_sandbox,
                        "upstream_mirror": upstream_mirror,
                        "mirror_fork": mirror_fork,
                        "fork_sandbox": fork_sandbox,
                    }
                )

        gitea_base: str | None = None
        gitea_mirror_url: str | None = None
        if self.settings.enabled and self.settings.gitea_external_url:
            ext_base = self.settings.gitea_external_url.rstrip("/")
            agent_org = f"agent-{agent_id.hex}"
            fork_name = self.get_session_fork_repo_name(repo_config.url, session_id)
            mirror_name = self.get_mirror_repo_name(repo_config.url)
            gitea_base = f"{ext_base}/{agent_org}/{fork_name}"
            gitea_mirror_url = f"{ext_base}/mirrors/{mirror_name}"

        from seamus.forges import detect_forge

        detected = detect_forge(repo_config.url)
        forge_id = detected[0].forge_id if detected else None
        forge_name = detected[0].display_name if detected else None
        forge_repo_url = detected[1].web_url if detected else None

        return {
            "attachment_id": repo_config.id,
            "mount_name": mount_name,
            "mount_path": f"/projects/{mount_name}",
            "url": repo_config.url,
            "configured_branch": repo_config.branch,
            "current_branch": current_branch,
            "branch_changed": branch_changed,
            "base_commit": base_commit,
            "head_commit": head_commit,
            "has_uncommitted_changes": bool(dirty_lines),
            "uncommitted_files_count": len(dirty_lines),
            "has_credential": bool(repo_config.credential),
            "credential_id": repo_config.credential,
            "forge_id": forge_id,
            "forge_name": forge_name,
            "forge_repo_url": forge_repo_url,
            "has_forge_credential": bool(repo_config.forge_credential),
            "forge_credential_id": repo_config.forge_credential,
            "upstream_fetch_error": upstream_fetch_error,
            "gitea_enabled": bool(self.settings.enabled),
            "gitea_repo_url": gitea_base,
            "gitea_mirror_url": gitea_mirror_url,
            "gitea_semantic_branch_url": (
                f"{gitea_base}/src/branch/seamus/semantic/{session_id}/{mount_name}"
                if gitea_base
                else None
            ),
            "gitea_checkpoint_branch_url": (
                f"{gitea_base}/src/branch/seamus/checkpoints/{session_id}/{mount_name}"
                if gitea_base
                else None
            ),
            "gitea_compare_url": (
                f"{gitea_base}/compare/{base_commit}...{head_commit}"
                if gitea_base and base_commit != head_commit
                else None
            ),
            "sandbox_branches": sandbox_branches,
            "gitea_branches": gitea_branches,
            "branch_matrix": branch_matrix,
        }

    def _resolve_branch_git_ref(
        self,
        working_copy: Path,
        branch: str,
        *,
        prefer_remote: bool = False,
    ) -> str | None:
        candidates = (
            [
                f"refs/remotes/seamus_upstream/{branch}",
                f"refs/remotes/origin/{branch}",
                f"refs/heads/{branch}",
            ]
            if prefer_remote
            else [
                f"refs/heads/{branch}",
                f"refs/remotes/origin/{branch}",
                f"refs/remotes/seamus_upstream/{branch}",
            ]
        )
        for ref in candidates:
            if self._ref_exists(working_copy, ref):
                return ref
        return None

    def get_branch_diff(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
        *,
        from_branch: str,
        to_branch: str,
        max_chars: int = 24000,
    ) -> str:
        """Return unified diff for ``to_branch...from_branch`` in the mounted working copy."""
        from_b = self._validate_branch_name(from_branch)
        to_b = self._validate_branch_name(to_branch)
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Mounted repository '{mount_name}' is not provisioned.")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            from_ref = self._resolve_branch_git_ref(working_copy, from_b, prefer_remote=False)
            to_ref = self._resolve_branch_git_ref(working_copy, to_b, prefer_remote=True)
            if not from_ref:
                raise ValueError(f"Source branch '{from_b}' was not found in '{mount_name}'.")
            if not to_ref:
                raise ValueError(f"Target branch '{to_b}' was not found in '{mount_name}'.")

            res = self._run_git(
                working_copy,
                ["diff", f"{to_ref}...{from_ref}"],
                check=False,
            )
            if res.returncode != 0:
                res = self._run_git(
                    working_copy,
                    ["diff", to_ref, from_ref],
                    check=True,
                )
            diff_text = res.stdout or ""
            if len(diff_text) > max_chars:
                diff_text = (
                    diff_text[:max_chars]
                    + f"\n\n[... diff truncated at {max_chars} characters ...]"
                )
            return diff_text

    def _resolve_forge_token(self, forge_credential_id: str | None) -> str:
        if not forge_credential_id:
            raise ValueError(
                "No forge API token credential is configured for this repository. "
                "Configure a Forge API Token credential in Agent Config."
            )
        from seamus.credentials import get_credential_resolver

        token, _versions = get_credential_resolver().resolve_api_token_sync(forge_credential_id)
        return token

    def create_forge_pull_request(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        *,
        from_branch: str,
        to_branch: str,
        title: str,
        body: str = "",
        draft: bool = False,
    ) -> dict[str, Any]:
        """Create a Pull Request on the external forge and a paired PR in the Gitea session fork."""
        from seamus.forges import detect_forge

        detected = detect_forge(repo_config.url)
        if detected is None:
            raise ValueError(
                f"Upstream URL '{repo_config.url}' is not on a supported external forge."
            )
        forge_client, repo_ref = detected

        from_b = self._validate_branch_name(from_branch)
        to_b = self._validate_branch_name(to_branch)
        if from_b == to_b:
            raise ValueError("Source branch and target branch must be different.")
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Pull Request title cannot be empty.")

        token = self._resolve_forge_token(repo_config.forge_credential)
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise ValueError(f"Mounted repository '{mount_name}' is not provisioned.")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            # Push head branch to upstream/Gitea if it exists locally
            if self._ref_exists(working_copy, f"refs/heads/{from_b}"):
                if repo_config.credential:
                    self._run_git_with_credential(
                        working_copy,
                        ["push", repo_config.url, f"refs/heads/{from_b}:refs/heads/{from_b}"],
                        repo_config.credential,
                    )
                if self.settings.enabled:
                    self._run_git_with_gitea_auth(
                        working_copy,
                        ["push", "origin", f"refs/heads/{from_b}:refs/heads/{from_b}"],
                    )
            if self.settings.enabled and self._ref_exists(working_copy, f"refs/heads/{to_b}"):
                self._run_git_with_gitea_auth(
                    working_copy,
                    ["push", "origin", f"refs/heads/{to_b}:refs/heads/{to_b}"],
                    check=False,
                )

        ext_pr = forge_client.create_pull_request(
            repo_ref,
            title=clean_title,
            body=body,
            head=from_b,
            base=to_b,
            token=token,
            draft=draft,
        )

        gitea_pr_number: int | None = None
        gitea_pr_url: str | None = None
        gitea_pr_error: str | None = None
        if self.settings.enabled:
            try:
                gitea_pr_number, gitea_pr_url = self._create_gitea_twin_pr(
                    agent_id,
                    session_id,
                    repo_config,
                    title=clean_title,
                    head_branch=from_b,
                    base_branch=to_b,
                    body=body,
                )
            except Exception as exc:
                gitea_pr_error = str(exc)
                logger.warning(
                    "External PR #%s created, but paired Gitea fork PR creation failed: %s",
                    ext_pr.number,
                    exc,
                )

        return {
            "forge_id": ext_pr.forge_id,
            "number": ext_pr.number,
            "url": ext_pr.url,
            "title": ext_pr.title,
            "body": ext_pr.body,
            "head_branch": ext_pr.head or from_b,
            "base_branch": ext_pr.base or to_b,
            "state": ext_pr.state,
            "gitea_pr_number": gitea_pr_number,
            "gitea_pr_url": gitea_pr_url,
            "gitea_pr_error": gitea_pr_error,
        }

    def _create_gitea_twin_pr(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        *,
        title: str,
        head_branch: str,
        base_branch: str,
        body: str = "",
    ) -> tuple[int | None, str | None]:
        """Create a paired Pull Request in the session's Gitea fork."""
        fork_name = self.ensure_session_fork_in_gitea(agent_id, session_id, repo_config)
        agent_org = f"agent-{agent_id.hex}"
        gitea_pr = self.client.create_pull_request(
            fork_name,
            title=title,
            head=head_branch,
            base=base_branch,
            body=body,
            owner=agent_org,
        )
        gitea_pr_number = int(gitea_pr["number"]) if gitea_pr.get("number") is not None else None
        raw_gitea_url = gitea_pr.get("html_url") or gitea_pr.get("url")
        if raw_gitea_url:
            gitea_pr_url = str(raw_gitea_url)
        elif gitea_pr_number is not None and self.settings.gitea_external_url:
            ext_base = self.settings.gitea_external_url.rstrip("/")
            gitea_pr_url = f"{ext_base}/{agent_org}/{fork_name}/pulls/{gitea_pr_number}"
        else:
            gitea_pr_url = None
        return gitea_pr_number, gitea_pr_url

    def reconcile_forge_pr(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        pr_record: dict[str, Any],
    ) -> dict[str, Any]:
        """Reconcile an open tracked PR with the external forge and its Gitea session-fork twin.

        - If the external forge PR is closed/merged, auto-close the Gitea twin (if still open).
        - If the external forge PR is still open but the Gitea twin was closed/deleted, recreate
          a new Gitea twin PR.
        """
        from seamus.forges import detect_forge

        state = str(pr_record.get("state") or "open")
        gitea_pr_number = pr_record.get("gitea_pr_number")
        gitea_pr_url = pr_record.get("gitea_pr_url")

        detected = detect_forge(repo_config.url)
        if detected is None or not repo_config.forge_credential:
            return {
                "state": state,
                "gitea_pr_number": gitea_pr_number,
                "gitea_pr_url": gitea_pr_url,
            }

        forge_client, repo_ref = detected
        try:
            token = self._resolve_forge_token(repo_config.forge_credential)
            ext_pr = forge_client.get_pull_request(repo_ref, int(pr_record["number"]), token=token)
        except Exception as exc:
            logger.debug(
                "Best-effort forge PR #%s lookup failed during reconcile: %s",
                pr_record.get("number"),
                exc,
            )
            return {
                "state": state,
                "gitea_pr_number": gitea_pr_number,
                "gitea_pr_url": gitea_pr_url,
            }

        if ext_pr is None:
            return {
                "state": state,
                "gitea_pr_number": gitea_pr_number,
                "gitea_pr_url": gitea_pr_url,
            }

        agent_org = f"agent-{agent_id.hex}"
        fork_name = self.get_session_fork_repo_name(repo_config.url, session_id)

        if ext_pr.state != "open":
            if self.settings.enabled and gitea_pr_number is not None:
                try:
                    gitea_pr = self.client.get_pull_request(
                        fork_name, int(gitea_pr_number), owner=agent_org
                    )
                    if str(gitea_pr.get("state") or "").lower() == "open":
                        self.client.close_pull_request(
                            fork_name, int(gitea_pr_number), owner=agent_org
                        )
                except Exception as exc:
                    logger.debug(
                        "Best-effort auto-close of Gitea twin PR #%s failed: %s",
                        gitea_pr_number,
                        exc,
                    )
            return {
                "state": ext_pr.state,
                "gitea_pr_number": gitea_pr_number,
                "gitea_pr_url": gitea_pr_url,
            }

        if self.settings.enabled:
            gitea_needs_recreate = False
            if gitea_pr_number is None:
                gitea_needs_recreate = True
            else:
                try:
                    gitea_pr = self.client.get_pull_request(
                        fork_name, int(gitea_pr_number), owner=agent_org
                    )
                    if str(gitea_pr.get("state") or "").lower() != "open":
                        gitea_needs_recreate = True
                except Exception:
                    gitea_needs_recreate = True

            if gitea_needs_recreate:
                try:
                    working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
                    head_b = str(pr_record.get("head_branch") or "")
                    base_b = str(pr_record.get("base_branch") or "")
                    if (working_copy / ".git").exists():
                        from seamus.persistence.git_lock import get_repo_lock

                        with get_repo_lock(working_copy):
                            for br in (head_b, base_b):
                                if br and self._ref_exists(working_copy, f"refs/heads/{br}"):
                                    self._run_git_with_gitea_auth(
                                        working_copy,
                                        ["push", "origin", f"refs/heads/{br}:refs/heads/{br}"],
                                        check=False,
                                    )
                    new_num, new_url = self._create_gitea_twin_pr(
                        agent_id,
                        session_id,
                        repo_config,
                        title=str(pr_record.get("title") or ext_pr.title),
                        head_branch=head_b,
                        base_branch=base_b,
                        body=str(pr_record.get("body") or ext_pr.body or ""),
                    )
                    if new_num is not None:
                        gitea_pr_number = new_num
                    if new_url is not None:
                        gitea_pr_url = new_url
                except Exception as exc:
                    logger.warning(
                        "Failed to recreate Gitea twin PR for external PR #%s: %s",
                        pr_record.get("number"),
                        exc,
                    )

        return {
            "state": ext_pr.state,
            "gitea_pr_number": gitea_pr_number,
            "gitea_pr_url": gitea_pr_url,
        }

    def close_forge_pull_request(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        pr_record: dict[str, Any],
    ) -> str | None:
        """Close an open PR on the external forge and its paired Gitea session-fork twin."""
        from seamus.forges import detect_forge

        detected = detect_forge(repo_config.url)
        if detected is None or not repo_config.forge_credential:
            return None

        forge_client, repo_ref = detected
        token = self._resolve_forge_token(repo_config.forge_credential)
        closed_pr = forge_client.close_pull_request(repo_ref, int(pr_record["number"]), token=token)

        gitea_pr_number = pr_record.get("gitea_pr_number")
        if self.settings.enabled and gitea_pr_number is not None:
            agent_org = f"agent-{agent_id.hex}"
            fork_name = self.get_session_fork_repo_name(repo_config.url, session_id)
            try:
                gitea_pr = self.client.get_pull_request(
                    fork_name, int(gitea_pr_number), owner=agent_org
                )
                if str(gitea_pr.get("state") or "").lower() == "open":
                    self.client.close_pull_request(fork_name, int(gitea_pr_number), owner=agent_org)
            except Exception as exc:
                logger.debug(
                    "Best-effort close of Gitea twin PR #%s during archive failed: %s",
                    gitea_pr_number,
                    exc,
                )
        return closed_pr.state

    def close_forge_pull_request(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        pr_record: dict[str, Any],
    ) -> str | None:
        """Close an open PR on the external forge and its paired Gitea session-fork twin."""
        from seamus.forges import detect_forge

        detected = detect_forge(repo_config.url)
        if detected is None or not repo_config.forge_credential:
            return None

        forge_client, repo_ref = detected
        token = self._resolve_forge_token(repo_config.forge_credential)
        closed_pr = forge_client.close_pull_request(
            repo_ref, int(pr_record["number"]), token=token
        )

        gitea_pr_number = pr_record.get("gitea_pr_number")
        if self.settings.enabled and gitea_pr_number is not None:
            agent_org = f"agent-{agent_id.hex}"
            fork_name = self.get_session_fork_repo_name(repo_config.url, session_id)
            try:
                gitea_pr = self.client.get_pull_request(
                    fork_name, int(gitea_pr_number), owner=agent_org
                )
                if str(gitea_pr.get("state") or "").lower() == "open":
                    self.client.close_pull_request(
                        fork_name, int(gitea_pr_number), owner=agent_org
                    )
            except Exception as exc:
                logger.debug(
                    "Best-effort close of Gitea twin PR #%s during archive failed: %s",
                    gitea_pr_number,
                    exc,
                )
        return closed_pr.state

    def refresh_forge_pr_state(
        self,
        repo_config: ExternalRepositoryConfig,
        pr_number: int,
    ) -> str | None:
        """Best-effort refresh of an external forge PR's state ('open', 'closed', 'merged')."""
        from seamus.forges import detect_forge

        detected = detect_forge(repo_config.url)
        if detected is None or not repo_config.forge_credential:
            return None
        forge_client, repo_ref = detected
        try:
            token = self._resolve_forge_token(repo_config.forge_credential)
            pr = forge_client.get_pull_request(repo_ref, pr_number, token=token)
            return pr.state if pr is not None else None
        except Exception as exc:
            logger.debug("Best-effort forge PR #%s state check failed: %s", pr_number, exc)
            return None

    def _get_base_commit_file(
        self,
        agent_id: UUID,
        session_id: UUID,
        attachment_id: str,
    ) -> Path:
        return self.get_session_indexes_dir(agent_id, session_id) / f"{attachment_id}.base_commit"

    def _record_initial_base_commit(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        working_copy: Path,
    ) -> str | None:
        """Persist the initial HEAD SHA at mount time outside the working tree."""
        head_res = self._run_git(working_copy, ["rev-parse", "HEAD"], check=False)
        if head_res.returncode != 0:
            return None
        head_sha = head_res.stdout.strip()
        if not head_sha:
            return None
        base_file = self._get_base_commit_file(agent_id, session_id, repo_config.id)
        atomic_write_text(base_file, head_sha)
        return head_sha

    def _resolve_base_commit(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        working_copy: Path,
        head_commit: str,
    ) -> str:
        """Resolve the base commit SHA for diffing changes since initial mount."""
        base_file = self._get_base_commit_file(agent_id, session_id, repo_config.id)
        candidates: list[str] = []
        if base_file.exists():
            recorded = base_file.read_text(encoding="utf-8").strip()
            if recorded:
                candidates.append(recorded)
        candidates.extend([f"origin/{repo_config.branch}", repo_config.branch])

        for ref in candidates:
            res = self._run_git(
                working_copy, ["rev-parse", "--verify", f"{ref}^{{commit}}"], check=False
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        return head_commit

    def get_working_copy_changes(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
    ) -> dict[str, Any] | None:
        """Return commits, branch status, and unified diff since initial mount."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            return None

        head_res = self._run_git(working_copy, ["rev-parse", "HEAD"], check=False)
        if head_res.returncode != 0 or not head_res.stdout.strip():
            return None
        head_commit = head_res.stdout.strip()

        branch_res = self._run_git(working_copy, ["symbolic-ref", "--short", "HEAD"], check=False)
        current_branch = (
            branch_res.stdout.strip()
            if branch_res.returncode == 0 and branch_res.stdout.strip()
            else head_commit[:8]
        )
        branch_changed = current_branch != repo_config.branch

        base_commit = self._resolve_base_commit(
            agent_id, session_id, repo_config, working_copy, head_commit
        )

        repo_name = self.get_session_fork_repo_name(repo_config.url, session_id)
        agent_org = f"agent-{agent_id.hex}"

        gitea_base: str | None = None
        if self.settings.enabled and self.settings.gitea_external_url:
            gitea_base = f"{self.settings.gitea_external_url.rstrip('/')}/{agent_org}/{repo_name}"

        commits: list[dict[str, Any]] = []
        if base_commit != head_commit:
            log_res = self._run_git(
                working_copy,
                [
                    "log",
                    "--format=%H%x1f%h%x1f%s%x1f%an%x1f%aI%x1f%P%x1f%D",
                    f"{base_commit}..HEAD",
                ],
                check=False,
            )
            if log_res.returncode == 0:
                for line in log_res.stdout.splitlines():
                    parts = line.split("\x1f")
                    if len(parts) == 7:
                        sha = parts[0]
                        parents = [p for p in parts[5].split() if p]
                        refs = [r.strip() for r in parts[6].split(",") if r.strip()]
                        commits.append(
                            {
                                "sha": sha,
                                "short_sha": parts[1],
                                "message": parts[2],
                                "author": parts[3],
                                "date": parts[4],
                                "parents": parents,
                                "is_merge": len(parents) > 1,
                                "refs": refs,
                                "gitea_url": f"{gitea_base}/commit/{sha}" if gitea_base else None,
                            }
                        )

        local_branches: list[dict[str, Any]] = []
        branches_res = self._run_git(
            working_copy,
            [
                "for-each-ref",
                "--format=%(refname:short)\t%(objectname:short)\t%(HEAD)",
                "refs/heads",
            ],
            check=False,
        )
        if branches_res.returncode == 0:
            for line in branches_res.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) == 3:
                    local_branches.append(
                        {
                            "name": parts[0],
                            "short_sha": parts[1],
                            "is_current": parts[2].strip() == "*",
                        }
                    )

        status_res = self._run_git(working_copy, ["status", "--porcelain"], check=False)
        uncommitted_files: list[dict[str, Any]] = []
        for line in status_res.stdout.splitlines():
            if len(line) < 4:
                continue
            xy = line[:2]
            raw_path = line[3:]
            if xy == "??":
                uncommitted_files.append(
                    {
                        "path": raw_path,
                        "status": "untracked",
                        "staged": False,
                        "unstaged": True,
                    }
                )
            else:
                staged = xy[0] != " "
                unstaged = xy[1] != " "
                code = xy[0] if staged else xy[1]
                status_map = {
                    "M": "modified",
                    "A": "added",
                    "D": "deleted",
                    "R": "renamed",
                    "C": "copied",
                    "U": "unmerged",
                }
                uncommitted_files.append(
                    {
                        "path": raw_path,
                        "status": status_map.get(code, "modified"),
                        "staged": staged,
                        "unstaged": unstaged,
                    }
                )
        has_uncommitted_changes = len(uncommitted_files) > 0

        indexes_dir = self.get_session_indexes_dir(agent_id, session_id)
        indexes_dir.mkdir(parents=True, exist_ok=True)
        alt_index = indexes_dir / f"{repo_config.id}.diff.idx"
        env = {"GIT_INDEX_FILE": str(alt_index.resolve())}
        self._run_git(working_copy, ["read-tree", head_commit], env=env)
        self._run_git(working_copy, ["add", "-A", "--", "."], env=env)
        diff_res = self._run_git(
            working_copy,
            ["diff", "--cached", "--no-color", base_commit],
            env=env,
            check=False,
        )
        diff_text = diff_res.stdout if diff_res.returncode in (0, 1) else ""

        return {
            "attachment_id": repo_config.id,
            "mount_name": mount_name,
            "mount_path": f"/projects/{mount_name}",
            "url": repo_config.url,
            "configured_branch": repo_config.branch,
            "current_branch": current_branch,
            "branch_changed": branch_changed,
            "base_commit": base_commit,
            "head_commit": head_commit,
            "commits": commits,
            "local_branches": local_branches,
            "uncommitted_files": uncommitted_files,
            "diff": diff_text,
            "has_uncommitted_changes": has_uncommitted_changes,
            "gitea_repo_url": gitea_base,
            "gitea_semantic_branch_url": (
                f"{gitea_base}/src/branch/seamus/semantic/{session_id}/{mount_name}"
                if gitea_base
                else None
            ),
            "gitea_checkpoint_branch_url": (
                f"{gitea_base}/src/branch/seamus/checkpoints/{session_id}/{mount_name}"
                if gitea_base
                else None
            ),
            "gitea_compare_url": (
                f"{gitea_base}/compare/{base_commit}...{head_commit}"
                if gitea_base and base_commit != head_commit
                else None
            ),
        }

    def checkpoint_working_copy(
        self,
        agent_id: UUID,
        session_id: UUID,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        checkpoint_id: str,
        prev_record: MountedRepositoryCheckpointRecord | None = None,
    ) -> MountedRepositoryCheckpointRecord:
        """Capture a dual-index snapshot of the working tree without mutating the agent's index."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if not (working_copy / ".git").exists():
            raise FileNotFoundError(f"Repository working copy not found at {working_copy}")

        from seamus.persistence.git_lock import get_repo_lock

        with get_repo_lock(working_copy):
            self.clean_stale_locks(working_copy)

            canonical_url = canonicalize_git_url(repo_config.url)
            project_id = derive_project_id(canonical_url)

            # 1. Capture the ordinary index state (staged files)
            staged_tree_res = self._run_git(working_copy, ["write-tree"])
            staged_tree = staged_tree_res.stdout.strip()

            # 2. Capture semantic HEAD and active branch
            head_res = self._run_git(working_copy, ["rev-parse", "HEAD"])
            semantic_head = head_res.stdout.strip()

            branch_res = self._run_git(
                working_copy, ["symbolic-ref", "--short", "HEAD"], check=False
            )
            semantic_branch = (
                branch_res.stdout.strip() if branch_res.returncode == 0 else semantic_head
            )

            # 3. Capture working tree contents into alternate index
            indexes_dir = self.get_session_indexes_dir(agent_id, session_id)
            indexes_dir.mkdir(parents=True, exist_ok=True)
            alt_index = indexes_dir / f"{repo_config.id}.idx"
            alt_index_lock = alt_index.with_name(f"{alt_index.name}.lock")
            alt_index_lock.unlink(missing_ok=True)

            env = {"GIT_INDEX_FILE": str(alt_index.resolve())}

            def _snapshot_with_alt_index() -> str:
                self._run_git(working_copy, ["read-tree", semantic_head], env=env)
                self._run_git(working_copy, ["add", "-A", "--", "."], env=env)
                tree_res = self._run_git(working_copy, ["write-tree"], env=env)
                return tree_res.stdout.strip()

            try:
                snapshot_tree = _snapshot_with_alt_index()
            except subprocess.CalledProcessError:
                # Recover if the alternate index or its lock was left in a bad state
                alt_index_lock.unlink(missing_ok=True)
                alt_index.unlink(missing_ok=True)
                snapshot_tree = _snapshot_with_alt_index()

            # 4. Check for idempotency against previous record
            if (
                prev_record is not None
                and prev_record.snapshot_tree == snapshot_tree
                and prev_record.staged_tree == staged_tree
                and prev_record.semantic_head == semantic_head
            ):
                return prev_record

            # 5. Create a snapshot commit with separate ancestry
            prev_parent: list[str] = []
            if prev_record and prev_record.checkpoint_sha:
                prev_parent = ["-p", prev_record.checkpoint_sha]

            commit_msg = (
                f"checkpoint: [session={session_id} attachment={repo_config.id} "
                f"checkpoint={checkpoint_id} head={semantic_head}]"
            )
            cp_commit_res = self._run_git(
                working_copy,
                ["commit-tree", snapshot_tree, *prev_parent, "-m", commit_msg],
            )
            checkpoint_sha = cp_commit_res.stdout.strip()

        # 6. Push checkpoint commit and session branch to durable Gitea storage
        repo_name = self.get_session_fork_repo_name(repo_config.url, session_id)
        agent_org = f"agent-{agent_id.hex}"
        gitea_url: str | None = None
        if self.settings.enabled:
            gitea_url = f"{self.settings.gitea_url.rstrip('/')}/{agent_org}/{repo_name}"
            ref_spec = (
                f"{checkpoint_sha}:refs/seamus/sessions/{session_id}/"
                f"attachments/{repo_config.id}/checkpoints/{checkpoint_id}"
            )
            latest_ref = f"+{checkpoint_sha}:refs/seamus/snapshots/{session_id}/{repo_config.id}"
            # Also push as a visible branch in Gitea so users can inspect it in the Gitea UI
            branch_ref = (
                f"+{checkpoint_sha}:refs/heads/seamus/checkpoints/{session_id}/{mount_name}"
            )
            try:
                push_refs = [ref_spec, latest_ref, branch_ref]
                if semantic_head:
                    push_refs.append(
                        f"+{semantic_head}:refs/heads/seamus/semantic/{session_id}/{mount_name}"
                    )
                self._run_git_with_gitea_auth(working_copy, ["push", "origin", *push_refs])
            except Exception:
                logger.exception("Failed to push checkpoint ref to Gitea for %s", mount_name)
                raise

        return MountedRepositoryCheckpointRecord(
            project_id=project_id,
            attachment_id=repo_config.id,
            mount_name=mount_name,
            url=repo_config.url,
            branch=repo_config.branch,
            checkpoint_sha=checkpoint_sha,
            snapshot_tree=snapshot_tree,
            semantic_head=semantic_head,
            semantic_branch=semantic_branch,
            staged_tree=staged_tree,
            gitea_repo_name=repo_name,
            gitea_repo_url=gitea_url,
        )

    def restore_working_copy_checkpoint(
        self,
        agent_id: UUID,
        session_id: UUID,
        record: MountedRepositoryCheckpointRecord,
        parent_session_id: UUID | None = None,
    ) -> Path:
        """Restore working copy to exact historical state: semantic HEAD, index, and files."""
        working_copy = self.get_working_copy_path(agent_id, session_id, record.mount_name)
        if not (working_copy / ".git").exists():
            repo_config = ExternalRepositoryConfig(
                id=record.attachment_id,
                url=record.url,
                branch=record.branch,
            )
            self.provision_session_working_copy(
                agent_id,
                session_id,
                repo_config,
                record.mount_name,
                start_commit=record.semantic_head,
                parent_session_id=parent_session_id,
            )

        # Fetch custom checkpoint refs if on Gitea
        if self.settings.enabled:
            try:
                self._run_git_with_gitea_auth(
                    working_copy, ["fetch", "origin", "refs/seamus/*:refs/seamus/*"]
                )
            except Exception:
                logger.debug("Failed to fetch refs/seamus/* for %s", record.mount_name)

        # 1. Checkout the semantic HEAD and branch
        self._run_git(
            working_copy, ["checkout", "-B", record.semantic_branch, record.semantic_head]
        )

        # 2. Extract snapshot tree files to working copy without altering git index
        archive_res = subprocess.run(
            ["git", "archive", record.snapshot_tree],
            cwd=working_copy,
            check=True,
            capture_output=True,
        )
        with tarfile.open(fileobj=BytesIO(archive_res.stdout)) as tar:
            tar.extractall(path=working_copy, filter="data")

        # 3. Restore the ordinary index from staged_tree
        self._run_git(working_copy, ["read-tree", record.staged_tree])

        return working_copy

    def unmount_working_copy(
        self,
        agent_id: UUID,
        session_id: UUID,
        mount_name: str,
    ) -> None:
        """Clean up local working tree on unmount. Uncommitted changes are permanently discarded."""
        working_copy = self.get_working_copy_path(agent_id, session_id, mount_name)
        if working_copy.exists():
            try:
                shutil.rmtree(working_copy, ignore_errors=True)
                logger.info("Unmounted and removed working copy for %s", mount_name)
            except Exception:
                logger.exception("Failed to remove working copy directory %s", working_copy)


_GLOBAL_EXTERNAL_REPO_MANAGER: ExternalRepositoryManager | None = None


def get_external_repo_manager() -> ExternalRepositoryManager:
    """Return the global singleton ExternalRepositoryManager instance."""
    global _GLOBAL_EXTERNAL_REPO_MANAGER
    if _GLOBAL_EXTERNAL_REPO_MANAGER is None:
        from seamus.persistence.workspace import get_workspace_manager

        ws_mgr = get_workspace_manager()
        _GLOBAL_EXTERNAL_REPO_MANAGER = ExternalRepositoryManager(
            workspace_root=ws_mgr.workspace_root,
            settings=ws_mgr.settings,
            client=ws_mgr.client,
        )
    return _GLOBAL_EXTERNAL_REPO_MANAGER


def reset_external_repo_manager(
    manager: ExternalRepositoryManager | None = None,
) -> ExternalRepositoryManager:
    """Reset the global singleton instance (useful in tests)."""
    global _GLOBAL_EXTERNAL_REPO_MANAGER
    _GLOBAL_EXTERNAL_REPO_MANAGER = manager
    return get_external_repo_manager()
