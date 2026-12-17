"""Git workspace manager orchestrating local clones and repositories."""

import contextlib
import json
import logging
import re
import shutil
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from ag_ui.core.events import Event
from pydantic import TypeAdapter

from seamus.domain.avatars import render_agent_avatar
from seamus.domain.entities import Agent, Session
from seamus.persistence.atomic import atomic_write_json, atomic_write_text
from seamus.persistence.client import GiteaClient
from seamus.persistence.config import PersistenceSettings, get_persistence_settings
from seamus.persistence.git_lock import (
    clean_stale_locks,
    extract_lock_paths_from_stderr,
    get_repo_lock,
    is_git_process_running_in_repo,
    sweep_workspace_stale_locks,
)

logger = logging.getLogger(__name__)

_EVENT_TYPE_ADAPTER: TypeAdapter[Event] | None = None

_PLAN_ARCHIVE_DIR = "past-plans"
_PLAN_ARCHIVE_SUFFIXES = (".md", ".txt")
_PLAN_ARCHIVE_NAME_RE = re.compile(r"plan-(\d+)\.(?:md|txt)")


def get_event_type_adapter() -> TypeAdapter[Event]:
    """Return singleton TypeAdapter for AG-UI events."""
    global _EVENT_TYPE_ADAPTER
    if _EVENT_TYPE_ADAPTER is None:
        _EVENT_TYPE_ADAPTER = TypeAdapter(Event)
    return _EVENT_TYPE_ADAPTER


def parse_stored_event(data: Any) -> Any:
    """Deserialize stored JSON event dict into concrete AG-UI Event model."""
    if isinstance(data, dict):
        try:
            return get_event_type_adapter().validate_python(data)
        except Exception:
            return data
    return data


class GitWorkspaceError(RuntimeError):
    """Raised when a Git command or workspace operation fails."""


def filter_sync_pr_diff(raw_diff: str) -> str:
    """Filter reviewable PR diff so that only files under data/ and artifacts/ are kept."""
    if not raw_diff:
        return ""
    pattern = re.compile(r"(?=^diff --git )", re.MULTILINE)
    chunks = pattern.split(raw_diff)
    kept: list[str] = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        first_line = chunk.split("\n", 1)[0]
        # Restrict to deliverables under data/ and renderable artifacts under artifacts/
        if (
            " a/data/" in first_line
            or " b/data/" in first_line
            or " a/artifacts/" in first_line
            or " b/artifacts/" in first_line
        ):
            kept.append(chunk)
    return "".join(kept)


DEFAULT_WORKSPACE_GITIGNORE = """# Ephemeral build artifacts and caches
__pycache__/
*.py[cod]
*$py.class
*.so
.pytest_cache/
.mypy_cache/
.ruff_cache/

# Virtual environments
.venv/
venv/
env/

# Package and dependency directories
node_modules/
dist/
build/
*.egg-info/
.lake/
.elan/

# Ephemeral runtime data and logs
*.log
.DS_Store
*.seamus-tmp.*
"""


class GitWorkspaceManager:
    """Manages local git working copies and synchronizes them with Gitea."""

    def __init__(
        self,
        settings: PersistenceSettings | None = None,
        client: GiteaClient | None = None,
    ) -> None:
        self.settings = settings or get_persistence_settings()
        self.client = client or GiteaClient(self.settings)
        self.workspace_root = self.settings.workspace_dir
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        try:
            sweep_workspace_stale_locks(self.workspace_root)
        except Exception:
            logger.debug("Failed to sweep stale locks during workspace initialization")
        try:
            from seamus.harness.sandbox import sync_bundled_skills

            sync_bundled_skills(self.workspace_root / "bundled_skills")
        except Exception:
            logger.debug("Failed to sync bundled skills during workspace initialization")

    def clean_stale_locks(self, repo_dir: Path, force: bool = False) -> list[Path]:
        """Find and remove stale git lock files in the specified repository."""
        return clean_stale_locks(repo_dir, force=force)

    def _run_git(
        self,
        cwd: Path,
        args: list[str],
        check: bool = True,
        max_retries: int = 2,
    ) -> subprocess.CompletedProcess[str]:
        """Execute a git command within the specified working directory with stale lock recovery."""
        repo_lock = get_repo_lock(cwd)
        with repo_lock:
            cmd = ["git", *args]
            for attempt in range(max_retries + 1):
                try:
                    res = subprocess.run(
                        cmd,
                        cwd=cwd,
                        check=check,
                        text=True,
                        capture_output=True,
                    )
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
                        # Extract any specific lock path mentioned in error message
                        extracted = extract_lock_paths_from_stderr(stderr)
                        for p in extracted:
                            try:
                                p.unlink(missing_ok=True)
                                logger.warning(
                                    "Removed stale lock file mentioned in git error: %s", p
                                )
                            except OSError:
                                pass

                        # Clean any other stale locks in cwd
                        removed = clean_stale_locks(cwd, force=False)
                        if not removed and not is_git_process_running_in_repo(cwd):
                            removed = clean_stale_locks(cwd, force=True)

                        logger.warning(
                            "Recovered from git lock error in %s; retrying (attempt %d/%d): %s",
                            cwd,
                            attempt + 1,
                            max_retries,
                            " ".join(cmd),
                        )
                        time.sleep(0.05)
                        continue

                    msg = (
                        f"Git command failed: '{' '.join(cmd)}' in {cwd}\n"
                        f"Exit code: {exc.returncode}\n"
                        f"Stdout: {exc.stdout}\n"
                        f"Stderr: {exc.stderr}"
                    )
                    logger.error(msg)
                    raise GitWorkspaceError(msg) from exc
            raise GitWorkspaceError(
                f"Git command unexpectedly terminated without result: {' '.join(cmd)}"
            )

    def _configure_git_identity(self, repo_dir: Path) -> None:
        """Configure local repository author name and email."""
        self._run_git(repo_dir, ["config", "user.name", "Seamus Agent"])
        self._run_git(repo_dir, ["config", "user.email", "agent@seamus.local"])

    @staticmethod
    def _is_transient_remote_error(message: str) -> bool:
        """Return True when a git push/fetch failure stems from an unreachable remote service."""
        lower = message.lower()
        markers = (
            "could not resolve host",
            "failed to connect",
            "connection refused",
            "connection reset",
            "recv failure",
            "empty reply from server",
            "the requested url returned error: 50",
            "timed out",
            "unable to access",
        )
        return any(marker in lower for marker in markers)

    def _push_branch_best_effort(
        self,
        repo_dir: Path,
        branch_name: str,
        *,
        set_upstream: bool = False,
    ) -> bool:
        """Push branch_name to origin, rebasing on divergence and deferring if remote is offline."""
        push_args = (
            ["push", "-u", "origin", branch_name]
            if set_upstream
            else ["push", "origin", branch_name]
        )
        try:
            self._run_git(repo_dir, push_args)
            return True
        except GitWorkspaceError as exc:
            err_text = str(exc)
            if self._is_transient_remote_error(err_text):
                logger.warning(
                    "Remote Gitea unavailable while pushing %s (%s); local commit preserved",
                    repo_dir,
                    branch_name,
                )
                return False
            if (repo_dir / ".git" / "rebase-merge").exists() or (
                repo_dir / ".git" / "rebase-apply"
            ).exists():
                with contextlib.suppress(GitWorkspaceError):
                    self._run_git(repo_dir, ["rebase", "--abort"])
            try:
                self._run_git(
                    repo_dir,
                    ["pull", "--rebase", "--autostash", "-X", "theirs", "origin", branch_name],
                )
                self._run_git(repo_dir, push_args)
                return True
            except GitWorkspaceError as retry_exc:
                if (repo_dir / ".git" / "rebase-merge").exists() or (
                    repo_dir / ".git" / "rebase-apply"
                ).exists():
                    with contextlib.suppress(GitWorkspaceError):
                        self._run_git(repo_dir, ["rebase", "--abort"])
                if self._is_transient_remote_error(str(retry_exc)):
                    logger.warning(
                        "Remote Gitea unavailable on retry push for %s (%s); "
                        "local commit preserved",
                        repo_dir,
                        branch_name,
                    )
                    return False
                raise

    def _collect_nested_git_exclusions(self, repo_dir: Path, data_rel: str = "data") -> list[str]:
        """Identify broken or unborn nested .git directories under data/ to exclude from git add."""
        data_root = repo_dir / data_rel
        if not data_root.is_dir():
            return []

        exclusions: list[str] = []
        try:
            for nested_git in data_root.rglob(".git"):
                sub_dir = nested_git.parent
                if sub_dir == repo_dir:
                    continue
                valid_head = False
                try:
                    probe = subprocess.run(
                        ["git", "rev-parse", "--verify", "HEAD"],
                        cwd=sub_dir,
                        check=False,
                        text=True,
                        capture_output=True,
                    )
                    valid_head = probe.returncode == 0 and bool(probe.stdout.strip())
                except OSError:
                    valid_head = False
                if not valid_head:
                    rel = sub_dir.relative_to(repo_dir).as_posix()
                    spec = f":(exclude){rel}"
                    if spec not in exclusions:
                        exclusions.append(spec)
        except Exception as exc:
            logger.debug("Failed scanning nested .git directories in %s: %s", data_root, exc)
        return exclusions

    def ensure_local_repo_clone(
        self,
        owner: str,
        repo_name: str,
        target_dir: Path,
        branch: str = "main",
    ) -> Path | None:
        """Ensure target_dir has a local git clone of owner/repo_name via Git Smart HTTP."""
        if not self.settings.enabled:
            return target_dir if (target_dir / ".git").exists() else None

        clone_url = self.client.get_authenticated_clone_url(repo_name, owner=owner)
        if (target_dir / ".git").exists():
            clean_stale_locks(target_dir)
            try:
                self._configure_git_identity(target_dir)
                self._run_git(target_dir, ["remote", "set-url", "origin", clone_url], check=False)
                self._run_git(target_dir, ["fetch", "origin", branch], check=False)
            except Exception:
                logger.debug("Best-effort fetch skipped for existing clone %s", target_dir)
            return target_dir

        try:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            if target_dir.exists() and not any(target_dir.iterdir()):
                target_dir.rmdir()
            if not target_dir.exists():
                self._run_git(target_dir.parent, ["clone", clone_url, target_dir.name])
                if (target_dir / ".git").exists():
                    self._configure_git_identity(target_dir)
                    has_head = (
                        self._run_git(
                            target_dir, ["rev-parse", "--verify", "HEAD"], check=False
                        ).returncode
                        == 0
                    )
                    if has_head:
                        return target_dir
        except Exception as exc:
            logger.debug("Unable to clone %s/%s into %s: %s", owner, repo_name, target_dir, exc)
        return target_dir if (target_dir / ".git").exists() else None

    def sync_unpushed_local_commits(self) -> int:
        """Push any local workspace commits ahead of origin after a Gitea outage."""
        if not self.settings.enabled or not self.workspace_root.exists():
            return 0
        if not self.client.is_healthy():
            return 0

        synced = 0
        for git_dir in self.workspace_root.glob("**/.git"):
            if not git_dir.is_dir():
                continue
            repo_dir = git_dir.parent
            # Only manage top-level system, _agent, and session repos (depth <= 2)
            try:
                rel_parts = repo_dir.relative_to(self.workspace_root).parts
            except ValueError:
                continue
            if len(rel_parts) > 2:
                continue

            clean_stale_locks(repo_dir)
            try:
                remotes = self._run_git(repo_dir, ["remote"], check=False).stdout.split()
                if "origin" not in remotes:
                    continue
                head_res = self._run_git(repo_dir, ["rev-parse", "--verify", "HEAD"], check=False)
                if head_res.returncode != 0:
                    continue
                branch_name = (
                    self._run_git(
                        repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
                    ).stdout.strip()
                    or "main"
                )
                if branch_name == "HEAD":
                    branch_name = "main"
                self._run_git(repo_dir, ["fetch", "origin", branch_name], check=False)
                remote_res = self._run_git(
                    repo_dir, ["rev-parse", "--verify", f"origin/{branch_name}"], check=False
                )
                needs_push = remote_res.returncode != 0
                if not needs_push:
                    ahead = self._run_git(
                        repo_dir,
                        ["rev-list", "--count", f"origin/{branch_name}..HEAD"],
                        check=False,
                    ).stdout.strip()
                    needs_push = ahead.isdigit() and int(ahead) > 0
                if needs_push and self._push_branch_best_effort(
                    repo_dir, branch_name, set_upstream=True
                ):
                    synced += 1
            except Exception:
                logger.debug("Skipping unpushed-commit sync for %s", repo_dir, exc_info=True)
        if synced > 0:
            logger.info("Synchronized unpushed commits for %d workspace repositories", synced)
        return synced

    def get_agent_org_name(self, agent_id: UUID) -> str:
        """Return standardized Gitea organization name for an agent."""
        return f"agent-{agent_id.hex}"

    def get_session_repo_name(self, session_id: UUID) -> str:
        """Return standardized repository name for a session."""
        return f"session-{session_id}"

    def get_agent_repo_name(self, agent_id: UUID | None = None) -> str:
        """Return standardized repository name for an agent baseline repository."""
        return "agent"

    def get_system_repo_name(self) -> str:
        """Return standardized repository name for system settings and templates."""
        return "system"

    def get_system_workspace_path(self) -> Path:
        """Return path to the local system repository clone."""
        return self.workspace_root / "_system"

    def get_agent_workspace_path(self, agent_id: UUID) -> Path:
        """Return path to the agent's base workspace directory."""
        return self.workspace_root / str(agent_id) / "_agent"

    def get_session_workspace_path(self, agent_id: UUID, session_id: UUID) -> Path:
        """Return path to the session's workspace directory."""
        return self.workspace_root / str(agent_id) / str(session_id)

    def get_session_data_dir(self, agent_id: UUID, session_id: UUID) -> Path:
        """Return path to the session's agent-accessible data/ directory."""
        return self.get_session_workspace_path(agent_id, session_id) / "data"

    def archive_session_plan_files(self, agent_id: UUID, session_id: UUID) -> list[Path]:
        """Move workspace plan files into data/past-plans/plan-<n>.<ext>.

        Best-effort: archival must never break mode switching or `resume_discussing`, so failures
        are logged and skipped. Numbering is monotonic (max existing + 1) and never reuses gaps.
        """
        data_dir = self.get_session_data_dir(agent_id, session_id)
        if not data_dir.is_dir():
            return []

        sources: list[Path] = []
        try:
            entries = [p for p in data_dir.iterdir() if p.is_file()]
        except OSError:
            return []
        for suffix in _PLAN_ARCHIVE_SUFFIXES:
            for candidate in entries:
                if candidate.stem.lower() == "plan" and candidate.suffix.lower() == suffix:
                    sources.append(candidate)
                    break
        if not sources:
            return []

        archive_dir = data_dir / _PLAN_ARCHIVE_DIR
        try:
            archive_dir.mkdir(parents=True, exist_ok=True)
            numbers = [
                int(match.group(1))
                for entry in archive_dir.iterdir()
                if (match := _PLAN_ARCHIVE_NAME_RE.fullmatch(entry.name))
            ]
            next_n = max(numbers, default=0) + 1
        except OSError:
            logger.debug(
                "Failed to prepare plan archive directory for session %s",
                session_id,
                exc_info=True,
            )
            return []

        archived: list[Path] = []
        for source in sources:
            destination = archive_dir / f"plan-{next_n}{source.suffix.lower()}"
            try:
                shutil.move(str(source), str(destination))
            except OSError:
                logger.debug(
                    "Failed to archive plan file %s for session %s",
                    source,
                    session_id,
                    exc_info=True,
                )
                continue
            logger.debug("Archived plan file %s -> %s", source, destination)
            archived.append(destination)
        return archived

    def get_session_artifacts_dir(self, agent_id: UUID, session_id: UUID) -> Path:
        """Return path to the session's artifacts/ directory."""
        return self.get_session_workspace_path(agent_id, session_id) / "artifacts"

    def get_thread_state_dir(self, agent_id: UUID, session_id: UUID, thread_id: UUID) -> Path:
        """Return path to a specific thread's state directory within the session workspace."""
        return (
            self.get_session_workspace_path(agent_id, session_id)
            / "agent"
            / "state"
            / "threads"
            / str(thread_id)
        )

    def initialize_agent_repo(self, agent: Agent) -> Path:
        """Initialize remote repository and local clone on main branch."""
        if not self.settings.enabled:
            agent_dir = self.get_agent_workspace_path(agent.id)
            agent_dir.mkdir(parents=True, exist_ok=True)
            return agent_dir

        org_name = self.get_agent_org_name(agent.id)
        self.client.get_or_create_org(
            org_name=org_name,
            full_name=agent.name or f"Agent {agent.id}",
            description=f"Seamus organization for agent {agent.name or agent.id}",
        )
        self.client.update_org_avatar(org_name, render_agent_avatar(agent.id))

        repo_name = self.get_agent_repo_name(agent.id)
        self.client.get_or_create_repo(
            repo_name=repo_name,
            description=f"Seamus repository for agent {agent.name or agent.id}",
            owner=org_name,
        )

        agent_dir = self.get_agent_workspace_path(agent.id)
        clone_url = self.client.get_authenticated_clone_url(repo_name, owner=org_name)

        if not (agent_dir / ".git").exists():
            agent_dir.mkdir(parents=True, exist_ok=True)
            self._run_git(agent_dir, ["init", "-b", "main"])
            self._configure_git_identity(agent_dir)
            self._run_git(agent_dir, ["remote", "add", "origin", clone_url])

            # Initialize repo structure: data/ only (agent config/state live in SQL)
            data_dir = agent_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)

            data_gitkeep = data_dir / ".gitkeep"
            if not data_gitkeep.exists():
                data_gitkeep.touch()

            # Seed default .gitignore
            gitignore_file = agent_dir / ".gitignore"
            if not gitignore_file.exists():
                atomic_write_text(gitignore_file, DEFAULT_WORKSPACE_GITIGNORE)

            self._run_git(agent_dir, ["add", "-A"])
            self._run_git(
                agent_dir,
                ["commit", "-m", f"workspace: initialize agent [agent={agent.id}]"],
            )
            self._push_branch_best_effort(agent_dir, "main", set_upstream=True)
        else:
            self._configure_git_identity(agent_dir)

        return agent_dir

    def commit_agent_config(self, agent: Agent) -> None:
        """Deprecated no-op: agent configuration is persisted authoritatively in SQL."""
        _ = agent
        return

    def initialize_system_repo(
        self,
        default_settings: dict[str, Any] | None = None,
        default_config_template: dict[str, Any] | None = None,
    ) -> Path:
        """Initialize remote system repository and local clone on main branch."""
        system_dir = self.get_system_workspace_path()
        if not self.settings.enabled:
            system_dir.mkdir(parents=True, exist_ok=True)
            settings_file = system_dir / "settings.json"
            template_file = system_dir / "config-template.json"
            if not settings_file.exists():
                atomic_write_json(
                    settings_file,
                    default_settings or {"skill_directories": ["~/.seamus/skills", "~/.skills"]},
                )
            if not template_file.exists() and default_config_template is not None:
                atomic_write_json(template_file, default_config_template)
            return system_dir

        repo_name = self.get_system_repo_name()
        self.client.get_or_create_repo(
            repo_name=repo_name,
            description="Seamus system settings and configuration templates",
        )

        clone_url = self.client.get_authenticated_clone_url(repo_name)

        if not (system_dir / ".git").exists():
            remote_branches = self.client.list_branches(repo_name)
            if "main" in remote_branches:
                system_dir.parent.mkdir(parents=True, exist_ok=True)
                self._run_git(system_dir.parent, ["clone", clone_url, system_dir.name])
                self._configure_git_identity(system_dir)
            else:
                system_dir.mkdir(parents=True, exist_ok=True)
                self._run_git(system_dir, ["init", "-b", "main"])
                self._configure_git_identity(system_dir)
                self._run_git(system_dir, ["remote", "add", "origin", clone_url])

            settings_file = system_dir / "settings.json"
            template_file = system_dir / "config-template.json"
            needs_commit = False
            if not settings_file.exists():
                atomic_write_json(
                    settings_file,
                    default_settings or {"skill_directories": ["~/.seamus/skills", "~/.skills"]},
                )
                needs_commit = True
            if not template_file.exists() and default_config_template is not None:
                atomic_write_json(template_file, default_config_template)
                needs_commit = True

            if needs_commit:
                self._run_git(system_dir, ["add", "-A"])
                self._run_git(
                    system_dir,
                    ["commit", "-m", "system: initialize settings and configuration template"],
                )
                self._push_branch_best_effort(system_dir, "main", set_upstream=True)
        else:
            self._configure_git_identity(system_dir)

        return system_dir

    def read_system_settings(self) -> dict[str, Any] | None:
        """Read and deserialize system settings from the system repository."""
        system_dir = self.get_system_workspace_path()
        settings_file = system_dir / "settings.json"
        if not settings_file.exists():
            if self.settings.enabled:
                self.initialize_system_repo()
            else:
                return None
        if not settings_file.exists():
            return None
        try:
            data = json.loads(settings_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            logger.exception("Failed to parse settings.json from %s", settings_file)
            return None

    def commit_system_settings(self, settings_dict: dict[str, Any]) -> None:
        """Persist, commit, and push updated system settings."""
        system_dir = self.get_system_workspace_path()
        if not (system_dir / ".git").exists() and self.settings.enabled:
            self.initialize_system_repo(default_settings=settings_dict)
        else:
            system_dir.mkdir(parents=True, exist_ok=True)

        with get_repo_lock(system_dir):
            settings_file = system_dir / "settings.json"
            atomic_write_json(settings_file, settings_dict)

            if self.settings.enabled and (system_dir / ".git").exists():
                clean_stale_locks(system_dir)
                status = self._run_git(system_dir, ["status", "--porcelain", "settings.json"])
                if status.stdout.strip():
                    self._run_git(system_dir, ["add", "settings.json"])
                    self._run_git(system_dir, ["commit", "-m", "settings: update system settings"])
                    self._push_branch_best_effort(system_dir, "main")

    def read_system_config_template(self) -> dict[str, Any] | None:
        """Read and deserialize agent config template from the system repository."""
        system_dir = self.get_system_workspace_path()
        template_file = system_dir / "config-template.json"
        if not template_file.exists():
            if self.settings.enabled:
                self.initialize_system_repo()
            else:
                return None
        if not template_file.exists():
            return None
        try:
            data = json.loads(template_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            logger.exception("Failed to parse config-template.json from %s", template_file)
            return None

    def commit_system_config_template(self, template_dict: dict[str, Any]) -> None:
        """Persist, commit, and push updated configuration template."""
        system_dir = self.get_system_workspace_path()
        if not (system_dir / ".git").exists() and self.settings.enabled:
            self.initialize_system_repo(default_config_template=template_dict)
        else:
            system_dir.mkdir(parents=True, exist_ok=True)

        with get_repo_lock(system_dir):
            template_file = system_dir / "config-template.json"
            atomic_write_json(template_file, template_dict)

            if self.settings.enabled and (system_dir / ".git").exists():
                clean_stale_locks(system_dir)
                status = self._run_git(
                    system_dir, ["status", "--porcelain", "config-template.json"]
                )
                if status.stdout.strip():
                    self._run_git(system_dir, ["add", "config-template.json"])
                    self._run_git(system_dir, ["commit", "-m", "config: update template"])
                    self._push_branch_best_effort(system_dir, "main")

    def read_system_credentials(self) -> dict[str, Any] | None:
        """Read and deserialize credentials.json from the system repository."""
        system_dir = self.get_system_workspace_path()
        creds_file = system_dir / "credentials.json"
        if not creds_file.exists():
            if self.settings.enabled and not (system_dir / ".git").exists():
                self.initialize_system_repo()
            if not creds_file.exists():
                return None
        try:
            data = json.loads(creds_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            logger.exception("Failed to parse credentials.json from %s", creds_file)
            return None

    def commit_system_credentials(self, credentials_dict: dict[str, Any]) -> None:
        """Persist, commit, and push updated system credentials.json."""
        system_dir = self.get_system_workspace_path()
        if not (system_dir / ".git").exists() and self.settings.enabled:
            self.initialize_system_repo()
        else:
            system_dir.mkdir(parents=True, exist_ok=True)

        with get_repo_lock(system_dir):
            creds_file = system_dir / "credentials.json"
            atomic_write_json(creds_file, credentials_dict)

            if self.settings.enabled and (system_dir / ".git").exists():
                clean_stale_locks(system_dir)
                status = self._run_git(system_dir, ["status", "--porcelain", "credentials.json"])
                if status.stdout.strip():
                    self._run_git(system_dir, ["add", "credentials.json"])
                    self._run_git(system_dir, ["commit", "-m", "credentials: update credentials"])
                    self._push_branch_best_effort(system_dir, "main")

    def create_session_workspace(
        self,
        session: Session,
        agent: Agent,
        branch_from: str | None = None,
    ) -> Path:
        """Create or checkout session working tree in dedicated session repo."""
        if not self.settings.enabled:
            session_dir = self.get_session_workspace_path(session.agent_id, session.id)
            if (session_dir / ".git").exists():
                clean_stale_locks(session_dir)
            (session_dir / "data").mkdir(parents=True, exist_ok=True)
            (session_dir / "data" / "skills").mkdir(parents=True, exist_ok=True)
            (session_dir / "data" / ".skills").mkdir(parents=True, exist_ok=True)
            artifacts_dir = self.get_session_artifacts_dir(session.agent_id, session.id)
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            from seamus.harness.artifacts import seed_default_artifacts

            seed_default_artifacts(artifacts_dir)
            return session_dir

        # Ensure base agent repo exists first
        agent_dir = self.get_agent_workspace_path(agent.id)
        if not (agent_dir / ".git").exists():
            self.initialize_agent_repo(agent)
        else:
            clean_stale_locks(agent_dir)

        org_name = self.get_agent_org_name(session.agent_id)
        session_repo_name = self.get_session_repo_name(session.id)
        agent_repo_name = self.get_agent_repo_name(agent.id)

        parent_session_id: UUID | None = None
        parent_agent_id: UUID | None = None
        if session.provenance and session.provenance.parent_session_id:
            parent_session_id = session.provenance.parent_session_id
            parent_agent_id = session.provenance.parent_agent_id

        # Check if session repo exists in Gitea org
        session_repo = self.client.get_repo(session_repo_name, owner=org_name)
        if not session_repo:
            # Fork from parent session if branched, otherwise from agent baseline repo
            source_owner = org_name
            if parent_session_id:
                parent_repo_name = self.get_session_repo_name(parent_session_id)
                if self.client.get_repo(parent_repo_name, owner=org_name):
                    source_repo = parent_repo_name
                else:
                    # The parent may have been moved to another agent's org, so look there
                    # before degrading to the local agent baseline.
                    moved_owner = self._find_session_repo_org(
                        parent_repo_name, parent_agent_id=parent_agent_id
                    )
                    if moved_owner is not None:
                        source_owner = moved_owner
                        source_repo = parent_repo_name
                    else:
                        source_repo = agent_repo_name
            else:
                source_repo = agent_repo_name

            self.client.fork_repo(
                source_owner=source_owner,
                source_repo=source_repo,
                target_org=org_name,
                fork_name=session_repo_name,
            )

        clone_url = self.client.get_authenticated_clone_url(session_repo_name, owner=org_name)
        session_dir = self.get_session_workspace_path(session.agent_id, session.id)
        branch_name = "main"

        if not (session_dir / ".git").exists():
            session_dir.parent.mkdir(parents=True, exist_ok=True)
            # If the remote repository was created empty (e.g. 409 multi-fork fallback),
            # seed it first. The parent may live under a different agent after a move.
            source_dir = self.get_agent_workspace_path(session.agent_id)
            if parent_session_id is not None:
                candidates = [self.get_session_workspace_path(session.agent_id, parent_session_id)]
                if parent_agent_id is not None:
                    candidates.insert(
                        0, self.get_session_workspace_path(parent_agent_id, parent_session_id)
                    )
                source_dir = next(
                    (path for path in candidates if (path / ".git").exists()), source_dir
                )
            if (source_dir / ".git").exists():
                with contextlib.suppress(GitWorkspaceError):
                    self._run_git(source_dir, ["push", clone_url, "main:main"])

            self._run_git(session_dir.parent, ["clone", clone_url, session_dir.name])
            self._configure_git_identity(session_dir)

            if branch_from:
                try:
                    self._run_git(session_dir, ["checkout", "-B", branch_name, branch_from])
                except GitWorkspaceError:
                    if (source_dir / ".git").exists():
                        self._run_git(session_dir, ["fetch", str(source_dir), branch_from])
                        self._run_git(session_dir, ["checkout", "-B", branch_name, "FETCH_HEAD"])
                    else:
                        raise
                self._run_git(session_dir, ["push", "--force", "-u", "origin", branch_name])
            else:
                try:
                    self._run_git(session_dir, ["checkout", branch_name])
                except Exception:
                    pass
        else:
            clean_stale_locks(session_dir)
            self._configure_git_identity(session_dir)
            self.sync_session_workspace(session)

        (session_dir / "data").mkdir(exist_ok=True)
        (session_dir / "data" / "skills").mkdir(parents=True, exist_ok=True)
        (session_dir / "data" / ".skills").mkdir(parents=True, exist_ok=True)
        artifacts_dir = self.get_session_artifacts_dir(session.agent_id, session.id)
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        from seamus.harness.artifacts import seed_default_artifacts

        seed_default_artifacts(artifacts_dir)

        if (session_dir / ".git").exists() and self.settings.enabled:
            status = self._run_git(session_dir, ["status", "--porcelain", "--", "artifacts"])
            if status.stdout.strip():
                self._run_git(session_dir, ["add", "artifacts"])
                self._run_git(session_dir, ["commit", "-m", "artifacts: initialize defaults"])
                active_branch = (
                    self._run_git(
                        session_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
                    ).stdout.strip()
                    or branch_name
                )
                if not active_branch or active_branch == "HEAD":
                    active_branch = branch_name
                self._run_git(session_dir, ["push", "origin", active_branch])

        return session_dir

    def _find_session_repo_org(
        self,
        session_repo_name: str,
        *,
        parent_agent_id: UUID | None,
    ) -> str | None:
        """Locate the agent org that currently owns a session repo (branches across moves)."""
        if parent_agent_id is not None:
            candidate = self.get_agent_org_name(parent_agent_id)
            if self.client.get_repo(session_repo_name, owner=candidate):
                return candidate
        try:
            orgs = self.client.list_orgs()
        except Exception:
            logger.warning("Failed to scan Gitea orgs for %s", session_repo_name)
            return None
        for org in orgs:
            org_name = str(org.get("username") or org.get("name") or "")
            if not org_name.startswith("agent-"):
                continue
            if self.client.get_repo(session_repo_name, owner=org_name):
                return org_name
        return None

    def move_session_between_agents(
        self,
        session: Session,
        *,
        source_agent: Agent,
        target_agent: Agent,
    ) -> Path:
        """Relocate a session's workspace and Gitea repos to another agent.

        Must run before ``session.agent_id`` is mutated: every Sync PR helper derives the org
        from the session, so the move is expressed explicitly via ``source_agent``/``target_agent``.
        """
        src_dir = self.get_session_workspace_path(source_agent.id, session.id)
        dst_dir = self.get_session_workspace_path(target_agent.id, session.id)

        if not self.settings.enabled:
            self._relocate_session_dir(src_dir, dst_dir)
            return dst_dir

        with contextlib.suppress(Exception):
            self.close_sync_pr(session, source_agent)

        self._relocate_session_dir(src_dir, dst_dir)

        source_org = self.get_agent_org_name(source_agent.id)
        target_org = self.get_agent_org_name(target_agent.id)
        try:
            self.client.get_or_create_org(
                org_name=target_org,
                full_name=f"Agent {target_agent.id}",
                description=f"Seamus organization for agent {target_agent.id}",
            )
            self.client.update_org_avatar(target_org, render_agent_avatar(target_agent.id))
            repo_names = self.get_movable_session_repos(source_org, session.id)
            project_copies = self._project_copies_by_repo_name(dst_dir)
            for repo_name in repo_names:
                if not self.client.transfer_repo(repo_name, owner=source_org, new_owner=target_org):
                    self._copy_repo_between_orgs(
                        repo_name,
                        source_org,
                        target_org,
                        dst_dir,
                        project_mount=project_copies.get(repo_name),
                    )
            self._rewrite_moved_remotes(session, dst_dir, target_org)
        except Exception:
            self._rollback_session_dir(dst_dir, src_dir)
            raise
        return dst_dir

    def _relocate_session_dir(self, src_dir: Path, dst_dir: Path) -> None:
        if dst_dir.exists() and src_dir.exists():
            msg = f"Both {src_dir} and {dst_dir} exist; refusing to nest directories"
            raise GitWorkspaceError(msg)
        if src_dir.exists():
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src_dir), str(dst_dir))

    @staticmethod
    def _rollback_session_dir(dst_dir: Path, src_dir: Path) -> None:
        if not dst_dir.exists() or src_dir.exists():
            return
        try:
            src_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst_dir), str(src_dir))
        except Exception:
            logger.warning("Failed to roll back relocated session workspace %s", dst_dir)

    def get_movable_session_repos(self, org_name: str, session_id: UUID) -> list[str]:
        """Return the session repo plus this session's external-repo forks in ``org_name``."""
        repo_names = [self.get_session_repo_name(session_id)]
        suffix = f"-{session_id.hex[:8]}"
        try:
            repos = self.client.list_org_repos(org_name)
        except Exception:
            logger.warning("Failed to list repos in %s while moving %s", org_name, session_id)
            return repo_names
        repo_names.extend(
            str(repo.get("name"))
            for repo in repos
            if str(repo.get("name", "")).startswith("project-")
            and str(repo.get("name", "")).endswith(suffix)
        )
        return repo_names

    def _project_copies_by_repo_name(self, session_dir: Path) -> dict[str, str]:
        """Map every local project fork's origin repo name to its mount directory name."""
        projects_dir = session_dir / "projects"
        if not projects_dir.is_dir():
            return {}
        mapping: dict[str, str] = {}
        for working_copy in projects_dir.iterdir():
            if not (working_copy / ".git").exists():
                continue
            res = self._run_git(working_copy, ["config", "--get", "remote.origin.url"], check=False)
            repo_name = res.stdout.strip().rstrip("/").rsplit("/", 1)[-1]
            if repo_name.endswith(".git"):
                repo_name = repo_name[: -len(".git")]
            if repo_name:
                mapping[repo_name] = working_copy.name
        return mapping

    def _copy_repo_between_orgs(
        self,
        repo_name: str,
        source_org: str,
        target_org: str,
        session_dir: Path,
        project_mount: str | None = None,
    ) -> None:
        """Fallback for transfers Gitea refuses: create in target, push all refs, delete source."""
        self.client.get_or_create_repo(repo_name, owner=target_org)
        working_copy = (
            session_dir if project_mount is None else session_dir / "projects" / (project_mount)
        )
        if project_mount is None:
            self._run_git(
                working_copy,
                [
                    "remote",
                    "set-url",
                    "origin",
                    self.client.get_authenticated_clone_url(repo_name, owner=target_org),
                ],
            )
            self._run_git(working_copy, ["push", "--all", "--force", "origin"])
            self._run_git(
                working_copy,
                ["push", "--force", "origin", "refs/seamus/*:refs/seamus/*"],
                check=False,
            )
        else:
            from seamus.persistence.external_repo import get_external_repo_manager

            ext_mgr = get_external_repo_manager()
            ext_mgr._run_git(
                working_copy,
                [
                    "remote",
                    "set-url",
                    "origin",
                    self.client.get_credential_free_clone_url(repo_name, owner=target_org),
                ],
            )
            ext_mgr._run_git_with_gitea_auth(working_copy, ["push", "--all", "--force", "origin"])
            ext_mgr._run_git_with_gitea_auth(
                working_copy,
                ["push", "--force", "origin", "refs/seamus/*:refs/seamus/*"],
                check=False,
            )
        self.client.delete_repo(repo_name, owner=source_org)

    def _rewrite_moved_remotes(self, session: Session, session_dir: Path, target_org: str) -> None:
        """Point the relocated session clone (and project forks) at the target org."""
        session_repo_name = self.get_session_repo_name(session.id)
        if (session_dir / ".git").exists():
            self._run_git(
                session_dir,
                [
                    "remote",
                    "set-url",
                    "origin",
                    self.client.get_authenticated_clone_url(session_repo_name, owner=target_org),
                ],
                check=False,
            )
        # Resolve repo names before rewriting so a mount directory whose name differs from the
        # repository name still gets a correct target-org URL.
        project_copies = self._project_copies_by_repo_name(session_dir)
        if not project_copies:
            return
        from seamus.persistence.external_repo import get_external_repo_manager

        ext_mgr = get_external_repo_manager()
        for repo_name, mount_name in project_copies.items():
            working_copy = session_dir / "projects" / mount_name
            ext_mgr._strip_git_remote_credentials(
                working_copy,
                clean_url=self.client.get_credential_free_clone_url(repo_name, owner=target_org),
            )

    def sync_session_workspace(self, session: Session) -> bool:
        """Synchronize the local session working tree with its remote Gitea repository.

        Rationale: The agent workspace is not a freely accessible content base.
        External modifications in Gitea (e.g. administrator intervention or manual skill
        provisioning) represent purposeful changes that must immediately reflect in the agent's
        live workspace.
        """
        if not self.settings.enabled:
            return False

        session_dir = self.get_session_workspace_path(session.agent_id, session.id)
        if not (session_dir / ".git").exists():
            return False

        clean_stale_locks(session_dir)
        try:
            active_branch = (
                self._run_git(
                    session_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
                ).stdout.strip()
                or "main"
            )
            self._run_git(session_dir, ["pull", "--rebase", "--autostash", "origin", active_branch])
            logger.info("Synchronized local session workspace with remote %s", active_branch)
            return True
        except Exception as exc:
            logger.warning("Failed to auto-pull session workspace %s: %s", session.id, exc)
            return False

    def write_session_config_file(
        self,
        session: Session,
        config_dict: dict[str, Any] | None = None,
        secret_versions: dict[tuple[str, str], int] | Mapping[Any, int] | None = None,
    ) -> Path | None:
        """Write session configuration JSON to agent/config/config.json in the session workspace."""
        session_dir = self.get_session_workspace_path(session.agent_id, session.id)
        if not session_dir.exists() and not self.settings.enabled:
            return None
        if self.settings.enabled and not (session_dir / ".git").exists():
            return None

        config_dir = session_dir / "agent" / "config"
        config_dir.mkdir(parents=True, exist_ok=True)

        raw_config = config_dict if config_dict is not None else session.config.model_dump()

        v_map: dict[Any, int] = dict(secret_versions or {})
        if not v_map and getattr(session, "secret_versions", None):
            v_map.update(session.secret_versions)
        if not v_map:
            try:
                from seamus.harness.runner import get_runner_registry

                runner = get_runner_registry().peek_runner(str(session.id))
                if runner and getattr(runner, "_loaded_secret_versions", None):
                    v_map.update(runner._loaded_secret_versions)
            except Exception:
                pass

        from seamus.credentials.resolver import build_credential_snapshot

        snapshot = build_credential_snapshot(session.config, version_map=v_map)

        config_payload = {
            "id": str(session.id),
            "agent_id": str(session.agent_id),
            "custom_name": session.custom_name,
            "daemon_name": session.daemon_name,
            "name": session.name,
            "created_at": session.created_at.isoformat(),
            "config": raw_config,
            "status": session.status.value,
            "active_plan_id": session.active_plan_id,
            "provenance": (
                session.provenance.model_dump(mode="json") if session.provenance else None
            ),
            "lineage": [entry.model_dump(mode="json") for entry in session.lineage],
            "head_attempt_id": str(session.head_attempt_id) if session.head_attempt_id else None,
            "attempts": [
                {
                    "id": str(att.id),
                    "session_id": str(att.session_id),
                    "index": att.index,
                    "parent_attempt_id": (
                        str(att.parent_attempt_id) if att.parent_attempt_id else None
                    ),
                    "created_at": att.created_at.isoformat(),
                    "last_touched_at": att.last_touched_at.isoformat(),
                    "status": att.status.value,
                    "trigger": att.trigger.value,
                    "trigger_reason": att.trigger_reason,
                    "failure_reason": att.failure_reason,
                    "config": (
                        raw_config
                        if att.id == session.head_attempt_id
                        else att.config.model_dump(mode="json")
                    ),
                    "active_plan_id": att.active_plan_id,
                    "secret_versions": dict(att.secret_versions),
                    "provenance": (
                        att.provenance.model_dump(mode="json") if att.provenance else None
                    ),
                    "tip_commit": att.tip_commit,
                    "threads": [
                        {
                            "id": str(t.id),
                            "custom_name": t.custom_name,
                            "daemon_name": t.daemon_name,
                            "name": t.name,
                            "exchange_count": t.exchange_count,
                            "created_at": t.created_at.isoformat(),
                            "is_open": t.is_open,
                            "status": t.status.value,
                            "mode": t.mode,
                            "phase": t.phase,
                        }
                        for t in sorted(att.threads.values(), key=lambda t: t.created_at)
                    ],
                }
                for att in session.ordered_attempts()
            ],
            "threads": [
                {
                    "id": str(t.id),
                    "custom_name": t.custom_name,
                    "daemon_name": t.daemon_name,
                    "name": t.name,
                    "exchange_count": t.exchange_count,
                    "created_at": t.created_at.isoformat(),
                    "is_open": t.is_open,
                    "status": t.status.value,
                    "mode": t.mode,
                    "phase": t.phase,
                }
                for t in sorted(session.threads.values(), key=lambda t: t.created_at)
            ],
        }
        config_file = config_dir / "config.json"
        creds_file = config_dir / "credentials.json"
        with get_repo_lock(session_dir):
            atomic_write_json(config_file, config_payload)
            atomic_write_json(creds_file, snapshot.model_dump(mode="json", by_alias=True))
        return config_file

    def commit_session_config(
        self,
        session: Session,
        config_dict: dict[str, Any] | None = None,
        secret_versions: dict[tuple[str, str], int] | Mapping[Any, int] | None = None,
    ) -> None:
        """Deprecated no-op: session configuration is persisted authoritatively in SQL."""
        _ = (session, config_dict, secret_versions)
        return

    def ensure_sync_pr_branch_commit(
        self,
        agent_id: UUID,
        session_id: UUID,
        message: str | None = None,
    ) -> bool:
        """Ensure session main branch has at least one commit ahead of agent main for Gitea PRs."""
        if not self.settings.enabled:
            return False

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        agent_dir = self.get_agent_workspace_path(agent_id)
        if not (session_dir / ".git").exists():
            return False

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            sess_head = self._run_git(
                session_dir, ["rev-parse", "HEAD"], check=False
            ).stdout.strip()
            agent_head = (
                self._run_git(agent_dir, ["rev-parse", "HEAD"], check=False).stdout.strip()
                if (agent_dir / ".git").exists()
                else ""
            )
            if not sess_head or (agent_head and sess_head != agent_head):
                return False

            msg = message or f"sync: open PR branch [session={session_id}]"
            self._run_git(session_dir, ["commit", "--allow-empty", "-m", msg])
            self._push_branch_best_effort(session_dir, "main", set_upstream=True)
            return True

    def get_active_sync_pr(self, session: Session, agent: Agent) -> dict[str, Any] | None:
        """Find the active open cross-fork Sync PR from session repo to agent repo."""
        if not self.settings.enabled:
            return None

        org_name = self.get_agent_org_name(session.agent_id)
        base_repo = self.get_agent_repo_name(session.agent_id)
        session_repo = self.get_session_repo_name(session.id)
        try:
            open_prs = self.client.list_pull_requests(base_repo, state="open", owner=org_name)
            for pr in open_prs:
                head_repo = pr.get("head", {}).get("repo", {}).get("name")
                head_label = pr.get("head", {}).get("label", "")
                if head_repo == session_repo or session_repo in head_label:
                    return pr
            return None
        except Exception:
            logger.exception("Failed to query active Sync PR for session %s", session.id)
            return None

    def get_sync_pr_diff(self, session: Session, agent: Agent) -> tuple[dict[str, Any] | None, str]:
        """Find the active open Sync PR and retrieve its unified diff."""
        if not self.settings.enabled:
            return None, ""

        active_pr = self.get_active_sync_pr(session, agent)
        if active_pr is None:
            return None, ""

        org_name = self.get_agent_org_name(session.agent_id)
        base_repo = self.get_agent_repo_name(session.agent_id)
        pr_number = active_pr.get("number")
        if not pr_number:
            return active_pr, ""

        try:
            diff_text = self.client.get_pull_request_diff(base_repo, int(pr_number), owner=org_name)
            filtered_diff = filter_sync_pr_diff(diff_text)
            return active_pr, filtered_diff
        except Exception:
            logger.exception(
                "Failed to query diff for Sync PR #%s in %s/%s", pr_number, org_name, base_repo
            )
            return active_pr, ""

    def get_local_sync_diff(self, session: Session, agent: Agent) -> tuple[str, str, str]:
        """Compute data/ diff locally between agent:main and session HEAD without Gitea HTTP.

        Returns ``(base_sha, head_sha, filtered_diff)``.
        """
        if not self.settings.enabled:
            return "", "", ""

        session_dir = self.get_session_workspace_path(session.agent_id, session.id)
        agent_dir = self.get_agent_workspace_path(agent.id)
        return self.get_diff_between(session_dir, agent_dir)

    def get_diff_between(self, session_dir: Path, agent_dir: Path) -> tuple[str, str, str]:
        """Compute the data/artifacts diff between a session clone and its agent baseline."""
        if not (session_dir / ".git").exists():
            return "", "", ""

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            head_res = self._run_git(session_dir, ["rev-parse", "HEAD"], check=False)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""

            base_sha = ""
            if (agent_dir / ".git").exists():
                base_res = self._run_git(agent_dir, ["rev-parse", "HEAD"], check=False)
                if base_res.returncode == 0:
                    base_sha = base_res.stdout.strip()

            if base_sha and head_sha:
                # Ensure agent base commit object is reachable if needed
                has_base = self._run_git(
                    session_dir, ["cat-file", "-e", f"{base_sha}^{{commit}}"], check=False
                )
                if has_base.returncode != 0 and (agent_dir / ".git").exists():
                    self._run_git(
                        session_dir,
                        ["fetch", "--quiet", str(agent_dir), "main"],
                        check=False,
                    )
                diff_res = self._run_git(
                    session_dir,
                    ["diff", "--no-ext-diff", f"{base_sha}..{head_sha}", "--", "data", "artifacts"],
                    check=False,
                )
                raw_diff = diff_res.stdout if diff_res.returncode == 0 else ""
            else:
                diff_res = self._run_git(
                    session_dir,
                    ["diff", "--no-ext-diff", "HEAD", "--", "data", "artifacts"],
                    check=False,
                )
                raw_diff = diff_res.stdout if diff_res.returncode == 0 else ""

            return base_sha, head_sha, filter_sync_pr_diff(raw_diff)

    def open_sync_pr(self, session: Session, agent: Agent) -> dict[str, Any] | None:
        """Open an automated cross-fork Sync PR from session repo to agent repo."""
        if not self.settings.enabled:
            return None

        active_pr = self.get_active_sync_pr(session, agent)
        if active_pr is not None:
            return active_pr

        org_name = self.get_agent_org_name(session.agent_id)
        base_repo = self.get_agent_repo_name(session.agent_id)
        session_repo = self.get_session_repo_name(session.id)
        head = f"{org_name}/{session_repo}:main"
        base = "main"
        title = f"Sync PR: session/{session.name or session.id}"
        body = f"Automated Sync PR for session `{session.id}` (agent `{agent.name or agent.id}`)."
        try:
            pr = self.client.create_pull_request(
                repo_name=base_repo,
                title=title,
                head=head,
                base=base,
                body=body,
                owner=org_name,
            )
            logger.info("Opened Sync PR #%s for session %s", pr.get("number"), session.id)
            return pr
        except Exception:
            logger.exception("Failed to open Sync PR for session %s", session.id)
            return None

    def merge_sync_pr(self, session: Session, agent: Agent) -> bool:
        """Approve and merge active Sync PR into main, restricted to data/ deliverables."""
        if not self.settings.enabled:
            return True

        active_pr = self.get_active_sync_pr(session, agent)
        if active_pr is None:
            logger.warning("No active Sync PR found for session %s to merge", session.id)
            return False

        pr_number = active_pr["number"]
        org_name = self.get_agent_org_name(session.agent_id)
        base_repo = self.get_agent_repo_name(session.agent_id)

        # 1. Attempt approval review (log and continue if self-approval rejected)
        try:
            self.client.approve_pull_request(
                repo_name=base_repo,
                index=pr_number,
                body="Accepted by user",
                owner=org_name,
            )
        except Exception:
            logger.warning("Approval review failed on PR #%d (proceeding with merge)", pr_number)

        # 2. Wait briefly for Gitea to evaluate mergeability
        for _ in range(10):
            time.sleep(0.3)
            try:
                pr_data = self.client.get_pull_request(base_repo, pr_number, owner=org_name)
                if pr_data.get("mergeable") is True:
                    break
            except Exception:
                break

        # 3. Execute data-scoped merge into main on agent repo
        merge_sha: str | None = None
        try:
            agent_dir = self.get_agent_workspace_path(agent.id)
            if not (agent_dir / ".git").exists():
                self.initialize_agent_repo(agent)

            session_dir = self.get_session_workspace_path(session.agent_id, session.id)
            if (session_dir / ".git").exists():
                self._run_git(agent_dir, ["checkout", "main"])
                self._run_git(agent_dir, ["pull", "origin", "main"])
                self._run_git(agent_dir, ["fetch", str(session_dir.resolve()), "main"])

                try:
                    self._run_git(
                        agent_dir,
                        ["merge", "--no-commit", "--no-ff", "FETCH_HEAD"],
                    )
                except GitWorkspaceError:
                    # Discard conflicts arising in harness-internal state/config directories
                    pass

                # Reset and restore non-data directories to HEAD (main)
                for internal_dir in ("agent", "notes", "artifacts"):
                    with contextlib.suppress(GitWorkspaceError):
                        self._run_git(agent_dir, ["reset", "HEAD", "--", internal_dir])
                    with contextlib.suppress(GitWorkspaceError):
                        self._run_git(agent_dir, ["checkout", "HEAD", "--", internal_dir])
                    with contextlib.suppress(GitWorkspaceError):
                        self._run_git(agent_dir, ["clean", "-fd", internal_dir])

                # Stage only data/ deliverables
                exclusions = self._collect_nested_git_exclusions(agent_dir, "data")
                if (agent_dir / "data").exists():
                    self._run_git(agent_dir, ["add", "-A", "--", "data", *exclusions])

                status = self._run_git(
                    agent_dir, ["status", "--porcelain", "--", "data", *exclusions]
                )
                if status.stdout.strip():
                    commit_msg = f"sync: session/{session.name or session.id} (data/ deliverables)"
                    self._run_git(agent_dir, ["commit", "-m", commit_msg])
                    self._run_git(agent_dir, ["push", "origin", "main"])
                    merge_sha = self._run_git(agent_dir, ["rev-parse", "HEAD"]).stdout.strip()
                else:
                    with contextlib.suppress(GitWorkspaceError):
                        self._run_git(agent_dir, ["merge", "--abort"])
        except Exception:
            logger.exception(
                "Failed to perform data-scoped git merge on main for session %s", session.id
            )

        # 4. Finalize Sync PR in Gitea
        try:
            if merge_sha:
                return self.client.merge_pull_request(
                    repo_name=base_repo,
                    index=pr_number,
                    do="manually-merged",
                    delete_branch=False,
                    merge_commit_id=merge_sha,
                    owner=org_name,
                )
            return self.client.merge_pull_request(
                repo_name=base_repo,
                index=pr_number,
                do="merge",
                delete_branch=False,
                owner=org_name,
            )
        except Exception:
            # Check if PR was already marked merged by Gitea auto-detection
            try:
                pr_info = self.client.get_pull_request(base_repo, pr_number, owner=org_name)
                if pr_info.get("merged") is True:
                    return True
            except Exception:
                pass
            logger.exception("Failed to finalize Sync PR #%d for session %s", pr_number, session.id)
            return False

    def close_sync_pr(self, session: Session, agent: Agent) -> bool:
        """Close any active open Sync PR for the session without merging."""
        if not self.settings.enabled:
            return True

        active_pr = self.get_active_sync_pr(session, agent)
        if active_pr is None:
            return False

        pr_number = active_pr.get("number")
        if not pr_number:
            return False

        org_name = self.get_agent_org_name(session.agent_id)
        base_repo = self.get_agent_repo_name(session.agent_id)
        try:
            res = self.client.close_pull_request(base_repo, int(pr_number), owner=org_name)
            logger.info("Closed Sync PR #%d for session %s", pr_number, session.id)
            return res
        except Exception:
            logger.exception("Failed to close Sync PR #%d for session %s", pr_number, session.id)
            return False

    def pin_attempt_tip_ref(
        self,
        agent_id: UUID,
        session_id: UUID,
        attempt_id: UUID,
    ) -> str | None:
        """Pin HEAD to refs/seamus/attempts/{attempt_id}/tip before rewinding main."""
        if not self.settings.enabled:
            return None

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not (session_dir / ".git").exists():
            return None

        ref_name = f"refs/seamus/attempts/{attempt_id}/tip"
        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            head_res = self._run_git(session_dir, ["rev-parse", "HEAD"], check=False)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""
            if not head_sha:
                return None
            self._run_git(session_dir, ["update-ref", ref_name, head_sha])
            return head_sha

    def rewind_workspace_to_commit(
        self,
        agent_id: UUID,
        session_id: UUID,
        target_commit_sha: str | None,
        new_attempt_id: UUID,
        new_attempt_index: int,
        session: Session,
        *,
        secret_versions: dict[tuple[str, str], int] | Mapping[Any, int] | None = None,
    ) -> str | None:
        """Perform a G1 monotonic tree-restore commit on main to target_commit_sha.

        Replaces data/, artifacts/, and notes/ trees from target_commit_sha while keeping
        agent/state/threads/ intact and keeping main strictly fast-forward.
        """
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not self.settings.enabled or not (session_dir / ".git").exists():
            _ = secret_versions
            return None

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            head_res = self._run_git(session_dir, ["rev-parse", "HEAD"], check=False)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""

            if target_commit_sha and target_commit_sha != head_sha:
                valid = self._run_git(
                    session_dir,
                    ["cat-file", "-e", f"{target_commit_sha}^{{commit}}"],
                    check=False,
                )
                if valid.returncode == 0:
                    for tree_dir in ("data", "artifacts", "notes"):
                        self._run_git(
                            session_dir,
                            ["rm", "-rf", "--ignore-unmatch", "--", tree_dir],
                            check=False,
                        )
                        target_path = session_dir / tree_dir
                        if target_path.exists():
                            shutil.rmtree(target_path, ignore_errors=True)
                        has_tree = self._run_git(
                            session_dir,
                            ["cat-file", "-e", f"{target_commit_sha}:{tree_dir}"],
                            check=False,
                        )
                        if has_tree.returncode == 0:
                            self._run_git(
                                session_dir,
                                ["checkout", target_commit_sha, "--", tree_dir],
                            )

                    (session_dir / "data").mkdir(parents=True, exist_ok=True)
                    (session_dir / "data" / "skills").mkdir(parents=True, exist_ok=True)
                    (session_dir / "data" / ".skills").mkdir(parents=True, exist_ok=True)
                    (session_dir / "artifacts").mkdir(parents=True, exist_ok=True)

            stage_paths = [p for p in ("data", "artifacts", "notes") if (session_dir / p).exists()]
            exclusions = (
                self._collect_nested_git_exclusions(session_dir, "data")
                if "data" in stage_paths
                else []
            )
            if stage_paths:
                self._run_git(session_dir, ["add", "-A", "--", *stage_paths, *exclusions])
            staged = self._run_git(session_dir, ["diff", "--cached", "--name-only"], check=False)
            if staged.stdout.strip():
                short_target = target_commit_sha[:8] if target_commit_sha else "head"
                commit_msg = (
                    f"rewind: fork attempt {new_attempt_index} from {short_target} "
                    f"[session={session.id} attempt={new_attempt_id}]"
                )
                self._run_git(session_dir, ["commit", "-m", commit_msg])

            new_head = self._run_git(session_dir, ["rev-parse", "HEAD"], check=False)
            return new_head.stdout.strip() if new_head.returncode == 0 else None

    def find_commit_for_event(
        self,
        agent_id: UUID,
        session_id: UUID,
        search_string: str,
        before: bool = False,
        *,
        ref: str = "HEAD",
    ) -> str | None:
        """Find the git commit SHA on the session branch/ref that introduced search_string.

        Skips monotonic `rewind:` commits and takes the earliest matching commit so tree
        restores do not masquerade as event introductions. If before is True, attempts to
        resolve the immediate parent commit (the state prior to this event).
        """
        if not self.settings.enabled:
            return None

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not (session_dir / ".git").exists():
            return None

        try:
            target_ref = ref
            if target_ref != "HEAD":
                probe = self._run_git(
                    session_dir, ["rev-parse", "--verify", "--quiet", target_ref], check=False
                )
                if probe.returncode != 0:
                    target_ref = "HEAD"

            res = self._run_git(
                session_dir,
                [
                    "log",
                    target_ref,
                    "--invert-grep",
                    "--grep=^rewind:",
                    f"-S{search_string}",
                    "--reverse",
                    "-n",
                    "1",
                    "--format=%H",
                ],
            )
            sha = res.stdout.strip()
            if not sha:
                return None
            if before:
                try:
                    parent_res = self._run_git(session_dir, ["rev-parse", f"{sha}~1"])
                    parent_sha = parent_res.stdout.strip()
                    if parent_sha:
                        return parent_sha
                except Exception:
                    pass
            return sha
        except Exception:
            logger.debug(
                "No commit found for search string %s in session %s", search_string, session_id
            )
            return None

    def save_thread_events(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        events: list[Any],
    ) -> Path:
        """Serialize and save thread AG-UI events to agent/state/threads/{thread_id}/events.json."""
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        thread_dir = self.get_thread_state_dir(agent_id, session_id, thread_id)
        events_file = thread_dir / "events.json"

        serialized: list[Any] = []
        for ev in list(events):
            if hasattr(ev, "model_dump"):
                serialized.append(ev.model_dump(mode="json", by_alias=True))
            elif isinstance(ev, dict):
                serialized.append(ev)
            else:
                serialized.append({"type": "RAW", "data": str(ev)})

        with get_repo_lock(session_dir):
            thread_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(events_file, serialized)
        return events_file

    def load_thread_events(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> list[Any]:
        """Load and deserialize thread AG-UI events from the thread state directory."""
        events_file = self.get_thread_state_dir(agent_id, session_id, thread_id) / "events.json"
        if not events_file.exists():
            return []

        try:
            content = events_file.read_text(encoding="utf-8")
            data = json.loads(content)
            if not isinstance(data, list):
                return []
            return [parse_stored_event(item) for item in data]
        except Exception:
            logger.exception("Failed to load thread events from %s", events_file)
            return []

    def save_thread_checkpoints(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        checkpoint_data: dict[str, Any],
    ) -> Path:
        """Save serialized LangGraph checkpoint data to the thread state directory."""
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        thread_dir = self.get_thread_state_dir(agent_id, session_id, thread_id)
        cp_file = thread_dir / "checkpoints.json"
        with get_repo_lock(session_dir):
            thread_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(cp_file, checkpoint_data)
        return cp_file

    def load_thread_checkpoints(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> dict[str, Any] | None:
        """Load serialized LangGraph checkpoint data from the thread state directory."""
        cp_file = self.get_thread_state_dir(agent_id, session_id, thread_id) / "checkpoints.json"
        if not cp_file.exists():
            return None
        try:
            content = cp_file.read_text(encoding="utf-8")
            return json.loads(content)  # type: ignore[no-any-return]
        except Exception:
            logger.exception("Failed to load thread checkpoints from %s", cp_file)
            return None

    def load_all_thread_checkpoints(
        self,
        agent_id: UUID,
        session_id: UUID,
    ) -> list[dict[str, Any]]:
        """Load all checkpoints across all threads in a session workspace."""
        threads_dir = (
            self.get_session_workspace_path(agent_id, session_id) / "agent" / "state" / "threads"
        )
        if not threads_dir.exists():
            return []
        results: list[dict[str, Any]] = []
        for child in threads_dir.iterdir():
            if child.is_dir():
                cp_file = child / "checkpoints.json"
                if cp_file.exists():
                    try:
                        content = cp_file.read_text(encoding="utf-8")
                        results.append(json.loads(content))
                    except Exception:
                        logger.exception("Failed to read checkpoints from %s", cp_file)
        return results

    def save_thread_messages(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        messages: list[dict[str, Any]],
    ) -> Path:
        """Save human-readable conversation messages to the thread state directory."""
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        thread_dir = self.get_thread_state_dir(agent_id, session_id, thread_id)
        msgs_file = thread_dir / "messages.json"
        with get_repo_lock(session_dir):
            thread_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(msgs_file, messages)
        return msgs_file

    def load_thread_messages(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> list[dict[str, Any]]:
        """Load human-readable conversation messages from the thread state directory."""
        msgs_file = self.get_thread_state_dir(agent_id, session_id, thread_id) / "messages.json"
        if not msgs_file.exists():
            return []
        try:
            content = msgs_file.read_text(encoding="utf-8")
            data = json.loads(content)
            return data if isinstance(data, list) else []
        except Exception:
            logger.exception("Failed to load thread messages from %s", msgs_file)
            return []

    def save_thread_todos(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        todos: list[dict[str, Any]],
    ) -> Path:
        """Save task todos to the thread state directory."""
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        thread_dir = self.get_thread_state_dir(agent_id, session_id, thread_id)
        todos_file = thread_dir / "todos.json"
        with get_repo_lock(session_dir):
            thread_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(todos_file, todos)
        return todos_file

    def load_thread_todos(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> list[dict[str, Any]]:
        """Load task todos from the thread state directory."""
        todos_file = self.get_thread_state_dir(agent_id, session_id, thread_id) / "todos.json"
        if not todos_file.exists():
            return []
        try:
            content = todos_file.read_text(encoding="utf-8")
            data = json.loads(content)
            return data if isinstance(data, list) else []
        except Exception:
            logger.exception("Failed to load thread todos from %s", todos_file)
            return []

    def save_thread_external_checkpoints(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        manifest_data: dict[str, Any],
    ) -> Path:
        """Save mounted repository checkpoint metadata to thread state directory."""
        session_dir = self.get_session_workspace_path(agent_id, session_id)
        thread_dir = self.get_thread_state_dir(agent_id, session_id, thread_id)
        ext_cp_file = thread_dir / "external_checkpoints.json"
        with get_repo_lock(session_dir):
            thread_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_json(ext_cp_file, manifest_data)
        return ext_cp_file

    def load_thread_external_checkpoints(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> dict[str, Any] | None:
        """Load mounted repository checkpoint metadata from thread state directory."""
        ext_cp_file = (
            self.get_thread_state_dir(agent_id, session_id, thread_id) / "external_checkpoints.json"
        )
        if not ext_cp_file.exists():
            return None
        try:
            content = ext_cp_file.read_text(encoding="utf-8")
            return json.loads(content)  # type: ignore[no-any-return]
        except Exception:
            logger.exception("Failed to load thread external checkpoints from %s", ext_cp_file)
            return None

    def get_session_git_info(
        self,
        agent_id: UUID,
        session_id: UUID,
    ) -> dict[str, str | None]:
        """Return git commit SHA, message, and timestamp for the session branch."""
        return self.get_git_info_at(self.get_session_workspace_path(agent_id, session_id))

    def get_git_info_at(self, session_dir: Path) -> dict[str, str | None]:
        """Return git commit SHA, message, and timestamp for an arbitrary clone directory."""
        if not (session_dir / ".git").exists():
            return {
                "commit_sha": None,
                "commit_message": None,
                "commit_time": None,
            }
        try:
            sha = self._run_git(session_dir, ["rev-parse", "HEAD"]).stdout.strip()
            msg = self._run_git(session_dir, ["log", "-1", "--format=%s"]).stdout.strip()
            ts = self._run_git(session_dir, ["log", "-1", "--format=%cI"]).stdout.strip()
            return {
                "commit_sha": sha or None,
                "commit_message": msg or None,
                "commit_time": ts or None,
            }
        except Exception:
            return {
                "commit_sha": None,
                "commit_message": None,
                "commit_time": None,
            }

    def commit_checkpoint_changes(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        checkpoint_id: str | None = None,
    ) -> bool:
        """Commit all modified or untracked files in data/ and agent/state/ to session branch."""
        if not self.settings.enabled:
            return False

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not (session_dir / ".git").exists():
            return False

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)

            paths_to_check = [
                p for p in ["data", "artifacts", "notes"] if (session_dir / p).exists()
            ]
            if not paths_to_check:
                return False

            exclusions = (
                self._collect_nested_git_exclusions(session_dir, "data")
                if "data" in paths_to_check
                else []
            )
            status = self._run_git(
                session_dir, ["status", "--porcelain", "--", *paths_to_check, *exclusions]
            )
            if not status.stdout.strip():
                return False

            branch_name = (
                self._run_git(
                    session_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
                ).stdout.strip()
                or "main"
            )
            if branch_name == "HEAD":
                branch_name = "main"
            cp_ident = checkpoint_id or "none"
            commit_msg = (
                f"checkpoint: [session={session_id} thread={thread_id} checkpoint={cp_ident}]"
            )

            try:
                self._run_git(session_dir, ["add", "-A", "--", *paths_to_check, *exclusions])
            except GitWorkspaceError:
                # Re-scan nested .git exclusions in case a sandbox tool created one mid-step
                exclusions = (
                    self._collect_nested_git_exclusions(session_dir, "data")
                    if "data" in paths_to_check
                    else []
                )
                try:
                    self._run_git(session_dir, ["add", "-A", "--", *paths_to_check, *exclusions])
                except GitWorkspaceError:
                    non_data_paths = [p for p in paths_to_check if p != "data"]
                    if not non_data_paths:
                        raise
                    logger.warning(
                        "Skipping obstructed data/ directory during checkpoint commit "
                        "for session %s; staging state/config/artifacts cleanly",
                        session_id,
                    )
                    self._run_git(session_dir, ["add", "-A", "--", *non_data_paths])

            staged_status = self._run_git(session_dir, ["diff", "--cached", "--name-only"])
            if not staged_status.stdout.strip():
                return False

            self._run_git(session_dir, ["commit", "-m", commit_msg])
            self._push_branch_best_effort(session_dir, branch_name)
            logger.info(
                "Committed checkpoint changes for session %s thread %s (checkpoint %s)",
                session_id,
                thread_id,
                cp_ident,
            )
            return True

    def commit_local_data_changes(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        *,
        op_key: str | None = None,
    ) -> str | None:
        """Fast local-only git commit of data/, artifacts/, and notes/ (no Gitea push).

        Returns the resulting commit SHA if a commit was created, or None if clean.
        """
        if not self.settings.enabled:
            return None

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not (session_dir / ".git").exists():
            return None

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            paths_to_check = [
                p for p in ["data", "artifacts", "notes"] if (session_dir / p).exists()
            ]
            if not paths_to_check:
                return None

            exclusions = (
                self._collect_nested_git_exclusions(session_dir, "data")
                if "data" in paths_to_check
                else []
            )
            status = self._run_git(
                session_dir, ["status", "--porcelain", "--", *paths_to_check, *exclusions]
            )
            if not status.stdout.strip():
                return None

            self._run_git(session_dir, ["add", "-A", "--", *paths_to_check, *exclusions])
            staged = self._run_git(session_dir, ["diff", "--cached", "--name-only"])
            if not staged.stdout.strip():
                return None

            trailer = f"\n\nSeamus-Op: {op_key}" if op_key else ""
            commit_msg = f"checkpoint: [session={session_id} thread={thread_id}]{trailer}"
            self._run_git(session_dir, ["commit", "-m", commit_msg])
            head_res = self._run_git(session_dir, ["rev-parse", "HEAD"], check=False)
            return head_res.stdout.strip() if head_res.returncode == 0 else None

    def commit_data_changes(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
        checkpoint_id: str | None = None,
    ) -> bool:
        """Backward-compatible alias for commit_checkpoint_changes."""
        return self.commit_checkpoint_changes(
            agent_id=agent_id,
            session_id=session_id,
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
        )

    def commit_state_changes(
        self,
        agent_id: UUID,
        session_id: UUID,
        thread_id: UUID,
    ) -> bool:
        """Commit thread events and state updates in agent/state/ to session branch."""
        if not self.settings.enabled:
            return False

        session_dir = self.get_session_workspace_path(agent_id, session_id)
        if not (session_dir / ".git").exists():
            return False

        if not (session_dir / "agent" / "state").exists():
            return False

        with get_repo_lock(session_dir):
            clean_stale_locks(session_dir)
            status = self._run_git(session_dir, ["status", "--porcelain", "--", "agent/state"])
            if not status.stdout.strip():
                return False

            branch_name = (
                self._run_git(
                    session_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=False
                ).stdout.strip()
                or "main"
            )
            if branch_name == "HEAD":
                branch_name = "main"
            commit_msg = f"state: update thread events [session={session_id} thread={thread_id}]"

            self._run_git(session_dir, ["add", "-A", "--", "agent/state"])
            self._run_git(session_dir, ["commit", "-m", commit_msg])
            self._push_branch_best_effort(session_dir, branch_name)
            logger.info(
                "Committed state changes for session %s thread %s",
                session_id,
                thread_id,
            )
            return True


_GLOBAL_WORKSPACE_MANAGER: GitWorkspaceManager | None = None


def get_workspace_manager() -> GitWorkspaceManager:
    """Return the global singleton GitWorkspaceManager instance."""
    global _GLOBAL_WORKSPACE_MANAGER
    if _GLOBAL_WORKSPACE_MANAGER is None:
        _GLOBAL_WORKSPACE_MANAGER = GitWorkspaceManager()
    return _GLOBAL_WORKSPACE_MANAGER


def reset_workspace_manager(manager: GitWorkspaceManager | None = None) -> None:
    """Reset or override the global GitWorkspaceManager singleton instance."""
    global _GLOBAL_WORKSPACE_MANAGER
    _GLOBAL_WORKSPACE_MANAGER = manager
