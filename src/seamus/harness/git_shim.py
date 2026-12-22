"""In-sandbox Git RPC shim script, session token registry, and harness-side executor."""

from __future__ import annotations

import logging
import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from seamus.harness.toolchains import SandboxToolInfo
from seamus.persistence.external_repo import (
    calculate_mount_paths,
    canonicalize_git_url,
    get_external_repo_manager,
)
from seamus.persistence.git_lock import get_repo_lock
from seamus.persistence.workspace import get_workspace_manager

if TYPE_CHECKING:
    from seamus.config.models import ExternalRepositoryConfig
    from seamus.persistence.external_repo import ExternalRepositoryManager

logger = logging.getLogger(__name__)

GIT_SHIM_MOUNT_DIR = "/opt/seamus/bin"

GIT_SHIM_SCRIPT = """#!/usr/bin/env python3
\"\"\"Seamus in-sandbox Git shim: proxies Git invocations to the harness RPC.\"\"\"
import json
import os
import socket
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request


def _managed_root(path: str) -> str | None:
    \"\"\"Return the managed root prefix for `path`, or None if outside managed mounts.\"\"\"
    resolved = os.path.realpath(path)
    for root in ("/workspace", "/artifacts"):
        if resolved == root or resolved.startswith(root + os.sep):
            return root
    if resolved.startswith("/projects/"):
        return "/projects"
    return None


def _effective_cwd(args: list[str]) -> tuple[str, list[str], bool, bool]:
    \"\"\"Resolve leading `-C` flags and detect `--git-dir`/`--work-tree` boundary crossings.\"\"\"
    cwd = os.path.realpath(os.getcwd())
    remaining: list[str] = []
    has_repo_path_option = False
    option_targets_managed_path = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "-C" and idx + 1 < len(args):
            target = args[idx + 1]
            cwd = os.path.realpath(target if os.path.isabs(target) else os.path.join(cwd, target))
            idx += 2
            continue
        if arg.startswith("-C") and len(arg) > 2:
            target = arg[2:]
            cwd = os.path.realpath(target if os.path.isabs(target) else os.path.join(cwd, target))
            idx += 1
            continue
        if arg == "--":
            remaining.extend(args[idx:])
            break
        if not arg.startswith("-"):
            remaining.extend(args[idx:])
            break
        remaining.append(arg)
        if arg in ("--git-dir", "--work-tree") and idx + 1 < len(args):
            has_repo_path_option = True
            target = args[idx + 1]
            target_path = target if os.path.isabs(target) else os.path.join(cwd, target)
            option_targets_managed_path = option_targets_managed_path or bool(
                _managed_root(target_path)
            )
            remaining.append(target)
            idx += 2
            continue
        if arg.startswith("--git-dir=") or arg.startswith("--work-tree="):
            has_repo_path_option = True
            target = arg.split("=", 1)[1]
            target_path = target if os.path.isabs(target) else os.path.join(cwd, target)
            option_targets_managed_path = option_targets_managed_path or bool(
                _managed_root(target_path)
            )
        if arg == "-c" and idx + 1 < len(args):
            remaining.append(args[idx + 1])
            idx += 2
            continue
        idx += 1
    return cwd, remaining, has_repo_path_option, option_targets_managed_path


def _resolve_against(base: str, target: str) -> str:
    return os.path.realpath(target if os.path.isabs(target) else os.path.join(base, target))


def _is_local_repo_managed(effective_cwd: str, repo: str) -> bool:
    if repo.startswith("file://"):
        return _managed_root(repo[len("file://") :]) is not None
    if "://" in repo or repo.startswith("git@"):
        return False
    return _managed_root(_resolve_against(effective_cwd, repo)) is not None


def _is_explicit_unmanaged_path(effective_cwd: str, repo: str) -> bool:
    if repo.startswith("file://"):
        return _managed_root(repo[len("file://") :]) is None
    if "://" in repo or repo.startswith("git@"):
        return False
    if repo.startswith(("/", "./", "../")) or os.path.sep in repo:
        return _managed_root(_resolve_against(effective_cwd, repo)) is None
    return False


def _parse_subcommand_args(
    args: list[str], value_flags: tuple[str, ...], effective_cwd: str
) -> tuple[list[str], bool]:
    \"\"\"Extract positional args and whether `--separate-git-dir` targets a managed root.\"\"\"
    positional: list[str] = []
    separate_managed = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            positional.extend(args[idx + 1 :])
            break
        if arg == "--separate-git-dir" and idx + 1 < len(args):
            separate_managed = separate_managed or (
                _managed_root(_resolve_against(effective_cwd, args[idx + 1])) is not None
            )
            idx += 2
            continue
        if arg.startswith("--separate-git-dir="):
            val = arg.split("=", 1)[1]
            separate_managed = separate_managed or (
                _managed_root(_resolve_against(effective_cwd, val)) is not None
            )
            idx += 1
            continue
        if arg in value_flags and idx + 1 < len(args):
            idx += 2
            continue
        if arg.startswith("-"):
            idx += 1
            continue
        positional.append(arg)
        idx += 1
    return positional, separate_managed


def _is_managed_invocation(effective_cwd: str, git_args: list[str]) -> bool:
    \"\"\"Determine whether the Git invocation targets a Seamus-managed directory.\"\"\"
    if not git_args:
        return _managed_root(effective_cwd) is not None
    verb = git_args[0]
    rest = git_args[1:]
    if verb == "init":
        pos, separate_managed = _parse_subcommand_args(
            rest,
            ("-b", "--initial-branch", "--template", "--object-format", "--ref-format"),
            effective_cwd,
        )
        if separate_managed:
            return True
        if pos:
            return _managed_root(_resolve_against(effective_cwd, pos[0])) is not None
        return _managed_root(effective_cwd) is not None
    if verb == "clone":
        pos, separate_managed = _parse_subcommand_args(
            rest,
            (
                "-o",
                "--origin",
                "-b",
                "--branch",
                "-u",
                "--upload-pack",
                "--reference",
                "--reference-if-able",
                "--depth",
                "--shallow-since",
                "--shallow-exclude",
                "--filter",
                "-j",
                "--jobs",
                "--template",
                "-c",
                "--config",
                "--server-option",
                "--bundle-uri",
            ),
            effective_cwd,
        )
        if separate_managed:
            return True
        if not pos:
            return _managed_root(effective_cwd) is not None
        if _is_local_repo_managed(effective_cwd, pos[0]):
            return True
        dst = _resolve_against(effective_cwd, pos[1]) if len(pos) >= 2 else effective_cwd
        return _managed_root(dst) is not None
    if verb == "ls-remote":
        pos, _ = _parse_subcommand_args(
            rest,
            ("--upload-pack", "--exec", "-o", "--server-option", "--sort"),
            effective_cwd,
        )
        if pos:
            if _is_local_repo_managed(effective_cwd, pos[0]):
                return True
            if _is_explicit_unmanaged_path(effective_cwd, pos[0]):
                return False
        return _managed_root(effective_cwd) is not None
    return _managed_root(effective_cwd) is not None


def _native_git_path() -> str | None:
    \"\"\"Find a native `git` executable on PATH, excluding this shim and its directory.\"\"\"
    shim_path = os.path.realpath(__file__)
    shim_dir = os.path.dirname(shim_path)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if os.path.realpath(entry or os.curdir) == shim_dir:
            continue
        candidate = os.path.join(entry or os.curdir, "git")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            if os.path.realpath(candidate) != shim_path:
                return candidate
    return None


def _default_gateway_ip() -> str | None:
    \"\"\"Return the container's default IPv4 gateway from /proc/net/route, if available.\"\"\"
    try:
        with open("/proc/net/route", encoding="utf-8") as fh:
            next(fh, None)
            for line in fh:
                fields = line.strip().split()
                if len(fields) >= 3 and fields[1] == "00000000" and fields[2] != "00000000":
                    return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
    except OSError:
        return None
    return None


def _candidate_rpc_urls(rpc_url: str) -> list[str]:
    \"\"\"Build ordered candidate RPC URLs, falling back to the Docker bridge gateway.\"\"\"
    candidates = [rpc_url]
    parsed = urllib.parse.urlparse(rpc_url)
    gw_ip = _default_gateway_ip()
    if gw_ip and parsed.hostname and gw_ip != parsed.hostname:
        netloc = f"{gw_ip}:{parsed.port}" if parsed.port else gw_ip
        candidates.append(parsed._replace(netloc=netloc).geturl())
    return candidates


def main() -> int:
    effective_cwd, git_args, has_repo_path_option, option_targets_managed_path = _effective_cwd(
        sys.argv[1:]
    )
    is_managed = _is_managed_invocation(effective_cwd, git_args)
    if not is_managed:
        if option_targets_managed_path:
            sys.stderr.write(
                "seamus-git-shim: managed Git paths must be accessed from their "
                "managed working directory.\\n"
            )
            return 1
        native_git = _native_git_path()
        if native_git is None:
            sys.stderr.write(
                "seamus-git-shim: native Git is unavailable for unmanaged directories.\\n"
            )
            return 1
        os.execvpe(native_git, [native_git, *sys.argv[1:]], os.environ.copy())
        return 1

    if has_repo_path_option:
        sys.stderr.write(
            "seamus-git-shim: --git-dir and --work-tree are not permitted in "
            "managed directories.\\n"
        )
        return 1

    rpc_url = os.environ.get("SEAMUS_GIT_RPC_URL", "").strip()
    rpc_token = os.environ.get("SEAMUS_GIT_RPC_TOKEN", "").strip()
    if not rpc_url or not rpc_token:
        sys.stderr.write(
            "seamus-git-shim: Git RPC is not configured in this environment.\\n"
        )
        return 1

    payload = json.dumps({"cwd": effective_cwd, "args": git_args}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Seamus-Git-Token": rpc_token,
    }
    data = None
    last_exc: Exception | None = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for candidate_url in _candidate_rpc_urls(rpc_url):
        req = urllib.request.Request(
            candidate_url,
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with opener.open(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            sys.stderr.write(f"seamus-git-shim: RPC error ({exc.code}): {body}\\n")
            return 1
        except Exception as exc:
            last_exc = exc

    if data is None:
        sys.stderr.write(f"seamus-git-shim: failed to reach harness RPC: {last_exc}\\n")
        return 1

    if data.get("stdout"):
        sys.stdout.write(data["stdout"])
    if data.get("stderr"):
        sys.stderr.write(data["stderr"])
    return int(data.get("returncode", 1))


if __name__ == "__main__":
    raise SystemExit(main())
"""

_BLOCKED_REMOTE_SUBCOMMANDS = frozenset(
    {"add", "set-url", "remove", "rm", "rename", "set-head", "set-branches", "prune", "update"}
)
_LOCAL_ALLOWED_VERBS = frozenset(
    {
        "add",
        "am",
        "apply",
        "archive",
        "bisect",
        "blame",
        "branch",
        "cat-file",
        "check-ignore",
        "checkout",
        "cherry-pick",
        "clean",
        "commit",
        "diff",
        "fetch",
        "for-each-ref",
        "grep",
        "init",
        "log",
        "ls-files",
        "ls-remote",
        "merge",
        "merge-base",
        "mv",
        "notes",
        "pull",
        "push",
        "rebase",
        "reflog",
        "remote",
        "reset",
        "restore",
        "rev-list",
        "rev-parse",
        "rm",
        "shortlog",
        "show",
        "stash",
        "status",
        "switch",
        "symbolic-ref",
        "tag",
        "worktree",
    }
)

_URL_USERINFO_RE = re.compile(r"(https?://)([^/@\s]+)@")

# Maps opaque session token -> (agent_id, session_id)
_SESSION_GIT_TOKENS: dict[str, tuple[UUID, UUID]] = {}


def describe_git_shim() -> SandboxToolInfo:
    """Describe managed Git RPC governance for the system-prompt capability catalog.

    Generated from `_LOCAL_ALLOWED_VERBS`, so the prompt can neither advertise a verb the
    managed RPC rejects nor omit one it accepts.
    """
    verbs = " ".join(sorted(_LOCAL_ALLOWED_VERBS))
    return SandboxToolInfo(
        name="git",
        manager="seamus-shim",
        version="seamus-git (harness-mediated)",
        usage=f"git <verb>  (permitted verbs: {verbs})",
        description=(
            "Git calls in Seamus-managed directories are routed through the harness RPC and "
            "governed; Git elsewhere uses the sandbox native client. In managed directories, "
            "read-only remote inspection (`git remote`, `git remote -v`, `git remote get-url`, "
            "`git remote show`, `git ls-remote`) and `git fetch`/`git pull`/`git push` are "
            "supported; remote modification (`git remote add|set-url|remove|rm|rename|"
            "set-head|set-branches|prune|update`) is rejected."
        ),
    )


def issue_git_rpc_token(agent_id: UUID, session_id: UUID) -> str:
    """Issue (or return existing) opaque Git RPC token for a session."""
    for tok, (aid, sid) in _SESSION_GIT_TOKENS.items():
        if aid == agent_id and sid == session_id:
            return tok
    token = secrets.token_urlsafe(32)
    _SESSION_GIT_TOKENS[token] = (agent_id, session_id)
    return token


def resolve_git_rpc_token(token: str) -> tuple[UUID, UUID] | None:
    """Resolve an opaque Git RPC token to `(agent_id, session_id)`."""
    return _SESSION_GIT_TOKENS.get(token.strip())


def revoke_git_rpc_token(session_id: UUID) -> None:
    """Revoke any Git RPC tokens issued for `session_id`."""
    to_del = [tok for tok, (_, sid) in _SESSION_GIT_TOKENS.items() if sid == session_id]
    for tok in to_del:
        _SESSION_GIT_TOKENS.pop(tok, None)


def ensure_git_shim_dir(base_dir: Path | None = None) -> Path:
    """Materialize the executable `git` shim script on the host for sandbox bind-mounting."""
    if base_dir is not None:
        target_dir = base_dir
    elif env_dir := os.environ.get("SEAMUS_GIT_SHIM_DIR"):
        target_dir = Path(env_dir)
    else:
        default_dir = Path("/tmp/seamus-git-shim")
        if default_dir.exists() and not os.access(default_dir, os.W_OK):
            target_dir = Path(f"/tmp/seamus-git-shim-{os.getuid()}")
        else:
            target_dir = default_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    shim_file = target_dir / "git"
    if not shim_file.exists() or shim_file.read_text(encoding="utf-8") != GIT_SHIM_SCRIPT:
        shim_file.write_text(GIT_SHIM_SCRIPT, encoding="utf-8")
    shim_file.chmod(0o755)
    return target_dir


def _map_sandbox_cwd_to_host(
    agent_id: UUID, session_id: UUID, sandbox_cwd: str
) -> tuple[Path, Path]:
    """Map `/workspace/...`, `/artifacts/...`, or `/projects/<mount>/...` to host paths."""
    norm = Path(sandbox_cwd).as_posix()
    ws_mgr = get_workspace_manager()
    ext_mgr = get_external_repo_manager()

    if norm == "/workspace" or norm.startswith("/workspace/"):
        rel = norm[len("/workspace") :].lstrip("/")
        host_base = ws_mgr.get_session_workspace_path(agent_id, session_id).resolve()
        boundary = "/workspace"
    elif norm == "/artifacts" or norm.startswith("/artifacts/"):
        rel = norm[len("/artifacts") :].lstrip("/")
        host_base = ws_mgr.get_session_artifacts_dir(agent_id, session_id).resolve()
        boundary = "/artifacts"
    elif norm.startswith("/projects/"):
        rest = norm[len("/projects/") :]
        parts = rest.split("/", 1)
        mount_name = parts[0]
        if not mount_name:
            raise ValueError("A project mount name is required.")
        rel = parts[1] if len(parts) > 1 else ""
        host_base = ext_mgr.get_working_copy_path(agent_id, session_id, mount_name).resolve()
        boundary = "/projects mount"
    else:
        raise ValueError(
            f"Git operations are only permitted inside /workspace, /artifacts, or /projects/<name> "
            f"(got '{sandbox_cwd}')."
        )

    candidate = (host_base / rel).resolve()
    if candidate != host_base and host_base not in candidate.parents:
        raise ValueError(f"Path escapes {boundary} boundary.")
    return candidate, host_base


def _extract_verb_and_args(args: list[str]) -> tuple[str | None, list[str]]:
    """Find the primary Git subcommand, skipping leading `-C` / `-c` / `--git-dir` flags."""
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg in ("-C", "-c", "--git-dir", "--work-tree"):
            idx += 2
            continue
        if arg.startswith("-"):
            idx += 1
            continue
        return arg, args[idx + 1 :]
    return None, []


def _resolve_mount_name(sandbox_cwd: str) -> str | None:
    """Return the `/projects/<mount_name>` segment if `sandbox_cwd` targets a project mount."""
    norm = Path(sandbox_cwd).as_posix()
    if norm.startswith("/projects/"):
        rest = norm[len("/projects/") :]
        mount_name = rest.split("/", 1)[0]
        return mount_name or None
    return None


def _resolve_repo_config(
    agent_id: UUID, session_id: UUID, mount_name: str | None
) -> ExternalRepositoryConfig | None:
    """Look up the `ExternalRepositoryConfig` for a `/projects/<mount_name>` directory."""
    if not mount_name:
        return None
    from seamus.harness.store import get_harness_store

    store = get_harness_store()
    agent = next((a for a in store.list_agents() if a.id == agent_id), None)
    if agent is None:
        return None
    session = agent.sessions.get(session_id)
    repos = session.config.repositories if session is not None else agent.config.repositories
    mounts = calculate_mount_paths(repos)
    for repo_cfg in repos:
        if mounts.get(repo_cfg.id) == mount_name:
            return repo_cfg
    return None


def _strip_url_userinfo(url: str) -> str:
    """Strip embedded `user:pass@` from `http(s)://` URLs while preserving path and suffix."""
    return _URL_USERINFO_RE.sub(r"\1", url.strip())


def _is_local_or_file_url(url: str) -> bool:
    """Return True if `url` is a local filesystem path or `file://` URL."""
    stripped = url.strip()
    return stripped.startswith("file://") or (
        "://" not in stripped and not stripped.startswith("git@")
    )


def _resolve_display_url(
    repo_root: Path, repo_config: ExternalRepositoryConfig | None
) -> str | None:
    """Return the sanitized remote URL to expose to the sandbox (actual upstream for mounts)."""
    if repo_config is not None:
        return _strip_url_userinfo(repo_config.url)
    proc = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return _strip_url_userinfo(proc.stdout.strip())
    return None


def _hidden_internal_urls(
    repo_root: Path,
    repo_config: ExternalRepositoryConfig | None,
    ext_mgr: ExternalRepositoryManager,
) -> tuple[str, ...]:
    """Collect internal Gitea/mirror/credentialed URLs that must be hidden from sandbox output."""
    urls: list[str] = []
    if repo_config is not None:
        urls.append(repo_config.url)
        if ext_mgr.settings.enabled:
            mirror_name = ext_mgr.get_mirror_repo_name(repo_config.url)
            try:
                urls.append(
                    ext_mgr.client.get_authenticated_clone_url(mirror_name, owner="mirrors")
                )
            except Exception:
                pass
    proc = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        origin_url = proc.stdout.strip()
        if repo_config is not None or "@" in origin_url:
            urls.append(origin_url)
            urls.append(_strip_url_userinfo(origin_url))
    return tuple(dict.fromkeys(u for u in urls if u))


def _sanitize_output(
    text: str,
    *,
    gitea_password: str | None = None,
    hidden_urls: tuple[str, ...] = (),
    replacement_url: str | None = None,
) -> str:
    """Scrub internal URLs, userinfo, and any Gitea password from Git output."""
    if not text:
        return ""
    cleaned = text
    if gitea_password and len(gitea_password) >= 3:
        cleaned = cleaned.replace(gitea_password, "***")
    if replacement_url:
        for hidden in hidden_urls:
            if hidden and hidden != replacement_url:
                cleaned = cleaned.replace(hidden, replacement_url)
    cleaned = _URL_USERINFO_RE.sub(r"\1", cleaned)
    return cleaned


def _run_upstream_git_result(
    host_cwd: Path,
    args: list[str],
    repo_config: ExternalRepositoryConfig,
    ext_mgr: ExternalRepositoryManager,
) -> tuple[int, str, str]:
    """Run a git command against upstream using `repo_config.credential` when configured."""
    if repo_config.credential:
        return ext_mgr._run_git_with_credential_result(host_cwd, args, repo_config.credential)
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(
        ["git", *args],
        cwd=host_cwd,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _parse_flags_and_positionals(
    args: list[str], value_flags: tuple[str, ...]
) -> tuple[list[str], list[str]]:
    """Split `args` into `(flag_args, positional_args)` respecting `--` and value flags."""
    flags: list[str] = []
    positional: list[str] = []
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            positional.extend(args[idx + 1 :])
            break
        if arg in value_flags and idx + 1 < len(args):
            flags.extend([arg, args[idx + 1]])
            idx += 2
            continue
        if arg.startswith("-"):
            flags.append(arg)
            idx += 1
            continue
        positional.append(arg)
        idx += 1
    return flags, positional


def _handle_remote(
    host_cwd: Path,
    rest: list[str],
    *,
    repo_config: ExternalRepositoryConfig | None,
    display_url: str | None,
    ext_mgr: ExternalRepositoryManager,
    hidden_urls: tuple[str, ...],
) -> dict[str, Any]:
    """Handle read-only `git remote` inspection while blocking remote mutations."""
    gitea_pw = ext_mgr.settings.gitea_admin_password
    flags, positional = _parse_flags_and_positionals(rest, ())
    sub = positional[0] if positional else ""

    if sub in _BLOCKED_REMOTE_SUBCOMMANDS:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                f"seamus-git: 'git remote {sub}' is disabled; "
                "remotes are managed by the Seamus harness.\n"
            ),
        }

    if not sub:
        if display_url is None:
            return {"returncode": 0, "stdout": "", "stderr": ""}
        verbose = any(f in ("-v", "--verbose") for f in flags)
        if verbose:
            return {
                "returncode": 0,
                "stdout": f"origin\t{display_url} (fetch)\norigin\t{display_url} (push)\n",
                "stderr": "",
            }
        return {"returncode": 0, "stdout": "origin\n", "stderr": ""}

    if sub == "get-url":
        if len(positional) < 2:
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": "usage: git remote get-url [--push] [--all] <name>\n",
            }
        remote_name = positional[1]
        if remote_name != "origin" or display_url is None:
            return {
                "returncode": 2,
                "stdout": "",
                "stderr": f"error: No such remote '{remote_name}'\n",
            }
        return {"returncode": 0, "stdout": f"{display_url}\n", "stderr": ""}

    if sub == "show":
        if len(positional) < 2:
            return {
                "returncode": 0,
                "stdout": "origin\n" if display_url is not None else "",
                "stderr": "",
            }
        remote_name = positional[1]
        if remote_name != "origin" or display_url is None:
            return {
                "returncode": 2,
                "stdout": "",
                "stderr": f"error: No such remote '{remote_name}'\n",
            }
        no_query = "-n" in flags
        if no_query:
            proc = subprocess.run(
                ["git", "-c", f"remote.origin.url={display_url}", "remote", "show", "-n", "origin"],
                cwd=host_cwd,
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        elif repo_config is not None:
            rc, out, err = _run_upstream_git_result(
                host_cwd,
                ["-c", f"remote.origin.url={repo_config.url}", "remote", "show", "origin"],
                repo_config,
                ext_mgr,
            )
        elif ext_mgr.settings.enabled:
            proc = ext_mgr._run_git_with_gitea_auth(
                host_cwd, ["remote", "show", "origin"], check=False
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        else:
            proc = subprocess.run(
                ["git", "remote", "show", "origin"],
                cwd=host_cwd,
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        return {
            "returncode": rc,
            "stdout": _sanitize_output(
                out,
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
            "stderr": _sanitize_output(
                err,
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
        }

    return {
        "returncode": 1,
        "stdout": "",
        "stderr": f"seamus-git: unsupported 'git remote {sub}' subcommand.\n",
    }


def _handle_config(
    host_cwd: Path,
    rest: list[str],
    *,
    display_url: str | None,
    gitea_pw: str | None,
    hidden_urls: tuple[str, ...],
) -> dict[str, Any] | None:
    """Govern `git config`: allow read-only `remote.origin.url` inspection, block auth/writes."""
    joined = " ".join(rest).lower()
    if any(k in joined for k in ("credential", "http.extraheader", "url.")):
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                "seamus-git: reading or modifying Git remote/auth config is disabled; "
                "Git authentication is managed by the Seamus harness.\n"
            ),
        }

    if "remote." in joined:
        mutating_flags = {
            "--unset",
            "--unset-all",
            "--add",
            "--replace-all",
            "--rename-section",
            "--remove-section",
            "-e",
            "--edit",
        }
        flags, positional = _parse_flags_and_positionals(rest, ("-f", "--file", "--blob"))
        if any(f in mutating_flags for f in flags) or len(positional) != 1:
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": (
                    "seamus-git: modifying Git remote config is disabled; "
                    "remotes are managed by the Seamus harness.\n"
                ),
            }
        key = positional[0].lower()
        if key == "remote.origin.url":
            if display_url is None:
                return {"returncode": 1, "stdout": "", "stderr": ""}
            return {"returncode": 0, "stdout": f"{display_url}\n", "stderr": ""}
        if key.startswith("remote.") and key.endswith(".url"):
            return {"returncode": 1, "stdout": "", "stderr": ""}
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                "seamus-git: reading or modifying Git remote/auth config is disabled; "
                "Git authentication is managed by the Seamus harness.\n"
            ),
        }

    if any(f in ("-l", "--list") for f in rest):
        proc = subprocess.run(
            ["git", "config", *rest],
            cwd=host_cwd,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        filtered_lines: list[str] = []
        for line in proc.stdout.splitlines(keepends=True):
            lower = line.lower()
            if lower.startswith(("http.extraheader=", "credential.", "remote.seamus_")):
                continue
            if lower.startswith("remote.origin.url="):
                if display_url is not None:
                    filtered_lines.append(f"remote.origin.url={display_url}\n")
                continue
            filtered_lines.append(line)
        return {
            "returncode": proc.returncode,
            "stdout": _sanitize_output(
                "".join(filtered_lines),
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
            "stderr": _sanitize_output(
                proc.stderr,
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
        }

    return None


def _handle_ls_remote(
    host_cwd: Path,
    rest: list[str],
    *,
    repo_config: ExternalRepositoryConfig | None,
    display_url: str | None,
    ext_mgr: ExternalRepositoryManager,
    hidden_urls: tuple[str, ...],
) -> dict[str, Any]:
    """Run `git ls-remote` against the actual upstream (or origin for workspace)."""
    gitea_pw = ext_mgr.settings.gitea_admin_password
    flags, positional = _parse_flags_and_positionals(
        rest, ("--upload-pack", "--exec", "-o", "--server-option", "--sort")
    )

    refs: list[str] = []
    explicit_external_url: str | None = None
    if positional:
        target = positional[0]
        refs = positional[1:]
        matches_upstream = (
            repo_config is not None
            and ("://" in target or target.startswith("git@"))
            and canonicalize_git_url(target) == canonicalize_git_url(repo_config.url)
        )
        if target != "origin" and not matches_upstream:
            if "://" in target or target.startswith("git@"):
                gitea_urls = [
                    u
                    for u in (ext_mgr.settings.gitea_url, ext_mgr.settings.gitea_external_url)
                    if u
                ]
                target_norm = _strip_url_userinfo(target).rstrip("/")
                if any(target_norm.startswith(g.rstrip("/")) for g in gitea_urls):
                    return {
                        "returncode": 1,
                        "stdout": "",
                        "stderr": (
                            "seamus-git: internal Gitea URLs cannot be inspected directly; "
                            "use 'origin' to inspect the configured upstream.\n"
                        ),
                    }
                explicit_external_url = target
            else:
                return {
                    "returncode": 128,
                    "stdout": "",
                    "stderr": f"fatal: '{target}' does not appear to be a git repository\n",
                }

    if "--get-url" in flags:
        if explicit_external_url is not None:
            return {
                "returncode": 0,
                "stdout": f"{_strip_url_userinfo(explicit_external_url)}\n",
                "stderr": "",
            }
        if display_url is None:
            return {
                "returncode": 128,
                "stdout": "",
                "stderr": "fatal: No remote configured to list refs from.\n",
            }
        return {"returncode": 0, "stdout": f"{display_url}\n", "stderr": ""}

    if explicit_external_url is not None:
        proc = subprocess.run(
            ["git", "ls-remote", *flags, explicit_external_url, *refs],
            cwd=host_cwd,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return {
            "returncode": proc.returncode,
            "stdout": _sanitize_output(proc.stdout, gitea_password=gitea_pw),
            "stderr": _sanitize_output(proc.stderr, gitea_password=gitea_pw),
        }

    if repo_config is not None:
        rc, out, err = _run_upstream_git_result(
            host_cwd, ["ls-remote", *flags, repo_config.url, *refs], repo_config, ext_mgr
        )
    elif ext_mgr.settings.enabled and display_url is not None:
        proc = ext_mgr._run_git_with_gitea_auth(
            host_cwd, ["ls-remote", *flags, "origin", *refs], check=False
        )
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    else:
        proc = subprocess.run(
            ["git", "ls-remote", *flags, "origin", *refs],
            cwd=host_cwd,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        rc, out, err = proc.returncode, proc.stdout, proc.stderr

    return {
        "returncode": rc,
        "stdout": _sanitize_output(
            out,
            gitea_password=gitea_pw,
            hidden_urls=hidden_urls,
            replacement_url=display_url,
        ),
        "stderr": _sanitize_output(
            err,
            gitea_password=gitea_pw,
            hidden_urls=hidden_urls,
            replacement_url=display_url,
        ),
    }


def _current_branch_name(host_cwd: Path) -> str | None:
    proc = subprocess.run(
        ["git", "symbolic-ref", "--short", "HEAD"],
        cwd=host_cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return None


def _handle_fetch_or_pull(
    agent_id: UUID,
    session_id: UUID,
    host_cwd: Path,
    repo_root: Path,
    mount_name: str | None,
    verb: str,
    rest: list[str],
    *,
    repo_config: ExternalRepositoryConfig | None,
    display_url: str | None,
    ext_mgr: ExternalRepositoryManager,
    hidden_urls: tuple[str, ...],
) -> dict[str, Any]:
    """Execute `git fetch` or `git pull` chained Upstream -> Mirror -> Fork -> Sandbox."""
    gitea_pw = ext_mgr.settings.gitea_admin_password
    flags, positional = _parse_flags_and_positionals(
        rest, ("-s", "--strategy", "-X", "--strategy-option", "-o", "--server-option", "--depth")
    )
    if positional and positional[0] != "origin":
        return {
            "returncode": 128,
            "stdout": "",
            "stderr": f"fatal: '{positional[0]}' does not appear to be a git repository\n",
        }
    req_branches = [b.removeprefix("refs/heads/") for b in positional[1:] if b]

    if repo_config is None or not mount_name:
        if ext_mgr.settings.enabled:
            proc = ext_mgr._run_git_with_gitea_auth(host_cwd, [verb, *rest], check=False)
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        else:
            proc = subprocess.run(
                ["git", verb, *rest],
                cwd=host_cwd,
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        return {
            "returncode": rc,
            "stdout": _sanitize_output(
                out, gitea_password=gitea_pw, hidden_urls=hidden_urls, replacement_url=display_url
            ),
            "stderr": _sanitize_output(
                err, gitea_password=gitea_pw, hidden_urls=hidden_urls, replacement_url=display_url
            ),
        }

    with get_repo_lock(repo_root):
        current_branch = _current_branch_name(host_cwd)
        if verb == "pull" and not req_branches:
            if not current_branch:
                return {
                    "returncode": 1,
                    "stdout": "",
                    "stderr": ("seamus-git: HEAD is detached; specify a branch to pull.\n"),
                }
            req_branches = [current_branch]

        branches_to_sync = req_branches or ([current_branch] if current_branch else [])
        for branch in branches_to_sync:
            if branch.startswith("seamus/"):
                return {
                    "returncode": 1,
                    "stdout": "",
                    "stderr": f"seamus-git: internal branch '{branch}' cannot be synchronized.\n",
                }

        fetch_tags = any(f in ("-t", "--tags") for f in flags)

        if ext_mgr.settings.enabled:
            mirror_name = ext_mgr.get_mirror_repo_name(repo_config.url)
            mirror_url = ext_mgr.client.get_authenticated_clone_url(mirror_name, owner="mirrors")

            # 1. Upstream -> Mirror
            for branch in branches_to_sync:
                ext_mgr._fetch_upstream_refs(
                    host_cwd,
                    repo_config,
                    f"+refs/heads/{branch}:refs/remotes/seamus_upstream/{branch}",
                )
                push_mirror = ext_mgr._run_git_with_gitea_auth(
                    host_cwd,
                    [
                        "push",
                        mirror_url,
                        f"refs/remotes/seamus_upstream/{branch}:refs/heads/{branch}",
                    ],
                    check=False,
                )
                if push_mirror.returncode != 0:
                    return {
                        "returncode": push_mirror.returncode,
                        "stdout": "",
                        "stderr": _sanitize_output(
                            push_mirror.stderr or push_mirror.stdout,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                    }
            if fetch_tags:
                _run_upstream_git_result(
                    host_cwd, ["fetch", "--tags", repo_config.url], repo_config, ext_mgr
                )
                ext_mgr._run_git_with_gitea_auth(
                    host_cwd, ["push", mirror_url, "--tags"], check=False
                )

            # 2. Mirror -> Fork
            for branch in branches_to_sync:
                fetch_mirror = ext_mgr._run_git_with_gitea_auth(
                    host_cwd,
                    [
                        "fetch",
                        mirror_url,
                        f"+refs/heads/{branch}:refs/remotes/seamus_mirror/{branch}",
                    ],
                    check=False,
                )
                if fetch_mirror.returncode != 0:
                    return {
                        "returncode": fetch_mirror.returncode,
                        "stdout": "",
                        "stderr": _sanitize_output(
                            fetch_mirror.stderr or fetch_mirror.stdout,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                    }
                push_fork = ext_mgr._run_git_with_gitea_auth(
                    host_cwd,
                    ["push", "origin", f"refs/remotes/seamus_mirror/{branch}:refs/heads/{branch}"],
                    check=False,
                )
                if push_fork.returncode != 0:
                    return {
                        "returncode": push_fork.returncode,
                        "stdout": "",
                        "stderr": _sanitize_output(
                            push_fork.stderr or push_fork.stdout,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                    }
            if fetch_tags:
                ext_mgr._run_git_with_gitea_auth(
                    host_cwd, ["push", "origin", "--tags"], check=False
                )

            # 3. Fork -> Sandbox
            if verb == "fetch":
                fetch_args = [
                    "fetch",
                    *flags,
                    "origin",
                    *[f"refs/heads/{b}:refs/remotes/origin/{b}" for b in req_branches],
                ]
                proc = ext_mgr._run_git_with_gitea_auth(host_cwd, fetch_args, check=False)
                return {
                    "returncode": proc.returncode,
                    "stdout": _sanitize_output(
                        proc.stdout,
                        gitea_password=gitea_pw,
                        hidden_urls=hidden_urls,
                        replacement_url=display_url,
                    ),
                    "stderr": _sanitize_output(
                        proc.stderr,
                        gitea_password=gitea_pw,
                        hidden_urls=hidden_urls,
                        replacement_url=display_url,
                    ),
                }

            # verb == "pull"
            outputs: list[str] = []
            ff_only = "--ff-only" in flags
            rebase = "--rebase" in flags
            for branch in branches_to_sync:
                if ff_only or rebase:
                    fetch_proc = ext_mgr._run_git_with_gitea_auth(
                        host_cwd, ["fetch", "origin", "--prune"], check=False
                    )
                    if fetch_proc.returncode != 0:
                        return {
                            "returncode": fetch_proc.returncode,
                            "stdout": "",
                            "stderr": _sanitize_output(
                                fetch_proc.stderr or fetch_proc.stdout,
                                gitea_password=gitea_pw,
                                hidden_urls=hidden_urls,
                                replacement_url=display_url,
                            ),
                        }
                    if branch == current_branch:
                        cmd = (
                            ["rebase", f"origin/{branch}"]
                            if rebase
                            else ["merge", "--ff-only", f"origin/{branch}"]
                        )
                        upd = subprocess.run(
                            ["git", *cmd],
                            cwd=host_cwd,
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        if upd.returncode != 0:
                            return {
                                "returncode": upd.returncode,
                                "stdout": upd.stdout,
                                "stderr": upd.stderr,
                            }
                        outputs.append((upd.stdout or upd.stderr or "").strip())
                    else:
                        upd = ext_mgr._run_git_with_gitea_auth(
                            host_cwd,
                            ["fetch", "origin", f"refs/heads/{branch}:refs/heads/{branch}"],
                            check=False,
                        )
                        if upd.returncode != 0:
                            return {
                                "returncode": upd.returncode,
                                "stdout": "",
                                "stderr": _sanitize_output(
                                    upd.stderr or upd.stdout,
                                    gitea_password=gitea_pw,
                                    hidden_urls=hidden_urls,
                                    replacement_url=display_url,
                                ),
                            }
                else:
                    outputs.append(
                        ext_mgr.pull_from_gitea(agent_id, session_id, mount_name, branch=branch)
                    )
            combined = "\n".join(o for o in outputs if o)
            return {
                "returncode": 0,
                "stdout": (combined + "\n") if combined else "",
                "stderr": "",
            }

        # Gitea disabled: fetch/pull directly from upstream URL
        if verb == "fetch":
            rc, out, err = _run_upstream_git_result(
                host_cwd,
                [
                    "fetch",
                    *flags,
                    repo_config.url,
                    *[f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in branches_to_sync],
                ],
                repo_config,
                ext_mgr,
            )
            return {
                "returncode": rc,
                "stdout": _sanitize_output(
                    out,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
                "stderr": _sanitize_output(
                    err,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
            }

        # verb == "pull" without Gitea
        outputs = []
        for branch in branches_to_sync:
            rc, out, err = _run_upstream_git_result(
                host_cwd,
                ["fetch", repo_config.url, f"+refs/heads/{branch}:refs/remotes/origin/{branch}"],
                repo_config,
                ext_mgr,
            )
            if rc != 0:
                return {
                    "returncode": rc,
                    "stdout": _sanitize_output(
                        out,
                        gitea_password=gitea_pw,
                        hidden_urls=hidden_urls,
                        replacement_url=display_url,
                    ),
                    "stderr": _sanitize_output(
                        err,
                        gitea_password=gitea_pw,
                        hidden_urls=hidden_urls,
                        replacement_url=display_url,
                    ),
                }
            if branch == current_branch:
                cmd = (
                    ["rebase", f"origin/{branch}"]
                    if "--rebase" in flags
                    else ["merge", "--ff-only", f"origin/{branch}"]
                    if "--ff-only" in flags
                    else ["merge", "--no-edit", f"origin/{branch}"]
                )
                upd = subprocess.run(
                    ["git", *cmd], cwd=host_cwd, capture_output=True, text=True, check=False
                )
                if upd.returncode != 0:
                    return {
                        "returncode": upd.returncode,
                        "stdout": upd.stdout,
                        "stderr": upd.stderr,
                    }
                outputs.append((upd.stdout or upd.stderr or "").strip())
            else:
                upd_rc, upd_out, upd_err = _run_upstream_git_result(
                    host_cwd,
                    ["fetch", repo_config.url, f"refs/heads/{branch}:refs/heads/{branch}"],
                    repo_config,
                    ext_mgr,
                )
                if upd_rc != 0:
                    return {
                        "returncode": upd_rc,
                        "stdout": _sanitize_output(
                            upd_out,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                        "stderr": _sanitize_output(
                            upd_err,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                    }
        combined = "\n".join(o for o in outputs if o)
        return {"returncode": 0, "stdout": (combined + "\n") if combined else "", "stderr": ""}


def _handle_push(
    host_cwd: Path,
    repo_root: Path,
    mount_name: str | None,
    rest: list[str],
    *,
    repo_config: ExternalRepositoryConfig | None,
    display_url: str | None,
    ext_mgr: ExternalRepositoryManager,
    hidden_urls: tuple[str, ...],
) -> dict[str, Any]:
    """Execute `git push` chained Sandbox -> Fork -> Mirror -> Upstream."""
    gitea_pw = ext_mgr.settings.gitea_admin_password
    flags, positional = _parse_flags_and_positionals(
        rest, ("-o", "--push-option", "--repo", "--exec", "--receive-pack")
    )
    if positional and positional[0] != "origin":
        return {
            "returncode": 128,
            "stdout": "",
            "stderr": f"fatal: '{positional[0]}' does not appear to be a git repository\n",
        }
    refspecs = positional[1:]
    force = any(f in ("-f", "--force") or f.startswith("--force-with-lease") for f in flags)
    push_all = "--all" in flags
    push_tags = "--tags" in flags
    delete_flag = any(f in ("-d", "--delete") for f in flags)
    dry_run = any(f in ("-n", "--dry-run") for f in flags)

    if repo_config is None or not mount_name:
        if ext_mgr.settings.enabled:
            proc = ext_mgr._run_git_with_gitea_auth(host_cwd, ["push", *rest], check=False)
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        else:
            proc = subprocess.run(
                ["git", "push", *rest],
                cwd=host_cwd,
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        return {
            "returncode": rc,
            "stdout": _sanitize_output(
                out, gitea_password=gitea_pw, hidden_urls=hidden_urls, replacement_url=display_url
            ),
            "stderr": _sanitize_output(
                err, gitea_password=gitea_pw, hidden_urls=hidden_urls, replacement_url=display_url
            ),
        }

    with get_repo_lock(repo_root):
        if not ext_mgr.settings.enabled:
            # Gitea disabled: push directly to upstream URL
            target_args = ["push", *flags, repo_config.url, *refspecs]
            if not repo_config.credential and not _is_local_or_file_url(repo_config.url):
                return {
                    "returncode": 1,
                    "stdout": "",
                    "stderr": (
                        f"seamus-git: Repository '{display_url}' has no Git credential "
                        "configured for upstream push.\n"
                    ),
                }
            rc, out, err = _run_upstream_git_result(host_cwd, target_args, repo_config, ext_mgr)
            return {
                "returncode": rc,
                "stdout": _sanitize_output(
                    out,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
                "stderr": _sanitize_output(
                    err,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
            }

        # 1. Sandbox -> Fork (origin)
        fork_proc = ext_mgr._run_git_with_gitea_auth(host_cwd, ["push", *rest], check=False)
        if fork_proc.returncode != 0 or dry_run:
            return {
                "returncode": fork_proc.returncode,
                "stdout": _sanitize_output(
                    fork_proc.stdout,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
                "stderr": _sanitize_output(
                    fork_proc.stderr,
                    gitea_password=gitea_pw,
                    hidden_urls=hidden_urls,
                    replacement_url=display_url,
                ),
            }

        # Resolve which branch refs were pushed
        current_branch = _current_branch_name(host_cwd)
        branch_ops: list[tuple[str, bool]] = []  # (branch_name, is_delete)
        if not push_all:
            if refspecs:
                for spec in refspecs:
                    if delete_flag or spec.startswith(":"):
                        b = spec.lstrip(":").removeprefix("refs/heads/")
                        branch_ops.append((b, True))
                    elif ":" in spec:
                        _, dst = spec.split(":", 1)
                        b = dst.removeprefix("refs/heads/")
                        branch_ops.append((b, False))
                    elif spec == "HEAD":
                        if current_branch:
                            branch_ops.append((current_branch, False))
                    else:
                        branch_ops.append((spec.removeprefix("refs/heads/"), False))
            elif not push_tags and current_branch:
                branch_ops.append((current_branch, False))

        # 2. Fork -> Mirror
        mirror_name = ext_mgr.get_mirror_repo_name(repo_config.url)
        mirror_url = ext_mgr.client.get_authenticated_clone_url(mirror_name, owner="mirrors")
        force_flag = ["--force"] if force else []

        if push_all:
            ext_mgr._run_git_with_gitea_auth(host_cwd, ["fetch", "origin", "--prune"], check=False)
            origin_refs = ext_mgr._collect_ref_prefix(host_cwd, "refs/remotes/origin/")
            mirror_specs = [
                f"refs/remotes/origin/{b}:refs/heads/{b}"
                for b in origin_refs
                if not b.startswith("seamus/")
            ]
            if mirror_specs:
                m_proc = ext_mgr._run_git_with_gitea_auth(
                    host_cwd, ["push", *force_flag, mirror_url, *mirror_specs], check=False
                )
                if m_proc.returncode != 0:
                    return {
                        "returncode": m_proc.returncode,
                        "stdout": "",
                        "stderr": _sanitize_output(
                            m_proc.stderr or m_proc.stdout,
                            gitea_password=gitea_pw,
                            hidden_urls=hidden_urls,
                            replacement_url=display_url,
                        ),
                    }
        else:
            for b, is_del in branch_ops:
                if is_del:
                    ext_mgr._run_git_with_gitea_auth(
                        host_cwd, ["push", mirror_url, f":refs/heads/{b}"], check=False
                    )
                else:
                    ext_mgr._run_git_with_gitea_auth(
                        host_cwd,
                        ["fetch", "origin", f"+refs/heads/{b}:refs/remotes/origin/{b}"],
                        check=False,
                    )
                    m_proc = ext_mgr._run_git_with_gitea_auth(
                        host_cwd,
                        [
                            "push",
                            *force_flag,
                            mirror_url,
                            f"refs/remotes/origin/{b}:refs/heads/{b}",
                        ],
                        check=False,
                    )
                    if m_proc.returncode != 0:
                        return {
                            "returncode": m_proc.returncode,
                            "stdout": "",
                            "stderr": _sanitize_output(
                                m_proc.stderr or m_proc.stdout,
                                gitea_password=gitea_pw,
                                hidden_urls=hidden_urls,
                                replacement_url=display_url,
                            ),
                        }
        if push_tags:
            ext_mgr._run_git_with_gitea_auth(host_cwd, ["fetch", "origin", "--tags"], check=False)
            ext_mgr._run_git_with_gitea_auth(
                host_cwd, ["push", *force_flag, mirror_url, "--tags"], check=False
            )

        # 3. Mirror -> Upstream
        if not repo_config.credential and not _is_local_or_file_url(repo_config.url):
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": (
                    f"seamus-git: pushed to Fork and Mirror, but upstream push failed: "
                    f"Repository '{display_url}' has no Git credential configured for "
                    "upstream push.\n"
                ),
            }

        upstream_specs: list[str] = []
        if push_all:
            ext_mgr._run_git_with_gitea_auth(
                host_cwd,
                ["fetch", mirror_url, "+refs/heads/*:refs/remotes/seamus_mirror/*"],
                check=False,
            )
            mirror_refs = ext_mgr._collect_ref_prefix(host_cwd, "refs/remotes/seamus_mirror/")
            upstream_specs = [
                f"refs/remotes/seamus_mirror/{b}:refs/heads/{b}"
                for b in mirror_refs
                if not b.startswith("seamus/")
            ]
        else:
            for b, is_del in branch_ops:
                if is_del:
                    upstream_specs.append(f":refs/heads/{b}")
                else:
                    ext_mgr._run_git_with_gitea_auth(
                        host_cwd,
                        ["fetch", mirror_url, f"+refs/heads/{b}:refs/remotes/seamus_mirror/{b}"],
                        check=False,
                    )
                    upstream_specs.append(f"refs/remotes/seamus_mirror/{b}:refs/heads/{b}")

        upstream_args = ["push", *force_flag, repo_config.url, *upstream_specs]
        if push_tags:
            upstream_args.append("--tags")

        rc, out, err = _run_upstream_git_result(host_cwd, upstream_args, repo_config, ext_mgr)
        return {
            "returncode": rc,
            "stdout": _sanitize_output(
                out or fork_proc.stdout,
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
            "stderr": _sanitize_output(
                err,
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
        }


def execute_git_rpc(
    agent_id: UUID,
    session_id: UUID,
    cwd: str,
    args: list[str],
) -> dict[str, Any]:
    """Execute a governed Git command on the harness host on behalf of a sandboxed session."""
    try:
        host_cwd, repo_root = _map_sandbox_cwd_to_host(agent_id, session_id, cwd)
    except ValueError as exc:
        return {"returncode": 1, "stdout": "", "stderr": f"seamus-git: {exc}\n"}

    if not host_cwd.exists():
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": f"seamus-git: directory does not exist: {cwd}\n",
        }

    if any(
        arg in ("--git-dir", "--work-tree") or arg.startswith(("--git-dir=", "--work-tree="))
        for arg in args
    ):
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                "seamus-git: --git-dir and --work-tree are not permitted in managed directories.\n"
            ),
        }

    verb, rest = _extract_verb_and_args(args)
    if verb is None:
        return {
            "returncode": 0,
            "stdout": "seamus-git (harness-mediated git shim)\n",
            "stderr": "",
        }

    mount_name = _resolve_mount_name(cwd)
    repo_config = _resolve_repo_config(agent_id, session_id, mount_name)
    display_url = _resolve_display_url(repo_root, repo_config)
    ext_mgr = get_external_repo_manager()
    gitea_pw = ext_mgr.settings.gitea_admin_password
    hidden_urls = _hidden_internal_urls(repo_root, repo_config, ext_mgr)

    # Block external URLs in any argument (except `ls-remote` matching configured upstream)
    if verb != "ls-remote" and any("://" in a or a.startswith("git@") for a in args):
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                "seamus-git: external repository URLs are managed by the Seamus harness; "
                "use 'origin' or the UI to inspect or synchronize repositories.\n"
            ),
        }

    try:
        if verb == "remote":
            with get_repo_lock(repo_root):
                return _handle_remote(
                    host_cwd,
                    rest,
                    repo_config=repo_config,
                    display_url=display_url,
                    ext_mgr=ext_mgr,
                    hidden_urls=hidden_urls,
                )

        if verb == "config":
            with get_repo_lock(repo_root):
                cfg_res = _handle_config(
                    host_cwd,
                    rest,
                    display_url=display_url,
                    gitea_pw=gitea_pw,
                    hidden_urls=hidden_urls,
                )
            if cfg_res is not None:
                return cfg_res

        if verb == "ls-remote":
            with get_repo_lock(repo_root):
                return _handle_ls_remote(
                    host_cwd,
                    rest,
                    repo_config=repo_config,
                    display_url=display_url,
                    ext_mgr=ext_mgr,
                    hidden_urls=hidden_urls,
                )

        if verb == "clone":
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": (
                    "seamus-git: 'git clone' is not permitted from the sandbox; "
                    "repository provisioning is handled by the Seamus harness.\n"
                ),
            }

        if verb in ("fetch", "pull"):
            return _handle_fetch_or_pull(
                agent_id,
                session_id,
                host_cwd,
                repo_root,
                mount_name,
                verb,
                rest,
                repo_config=repo_config,
                display_url=display_url,
                ext_mgr=ext_mgr,
                hidden_urls=hidden_urls,
            )

        if verb == "push":
            return _handle_push(
                host_cwd,
                repo_root,
                mount_name,
                rest,
                repo_config=repo_config,
                display_url=display_url,
                ext_mgr=ext_mgr,
                hidden_urls=hidden_urls,
            )
    except Exception as exc:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": _sanitize_output(
                f"seamus-git: {verb} failed: {exc}\n",
                gitea_password=gitea_pw,
                hidden_urls=hidden_urls,
                replacement_url=display_url,
            ),
        }

    if verb not in _LOCAL_ALLOWED_VERBS:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                f"seamus-git: unsupported or restricted git command '{verb}'. "
                "Local git commands (status, diff, log, add, commit, branch, switch, etc.), "
                "remote inspection (remote, ls-remote), and 'git fetch'/'git pull'/'git push' "
                "are supported.\n"
            ),
        }

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    with get_repo_lock(repo_root):
        proc = subprocess.run(
            ["git", *args],
            cwd=host_cwd,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
    return {
        "returncode": proc.returncode,
        "stdout": _sanitize_output(
            proc.stdout,
            gitea_password=gitea_pw,
            hidden_urls=hidden_urls,
            replacement_url=display_url,
        ),
        "stderr": _sanitize_output(
            proc.stderr,
            gitea_password=gitea_pw,
            hidden_urls=hidden_urls,
            replacement_url=display_url,
        ),
    }
