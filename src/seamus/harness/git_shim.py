"""In-sandbox Git RPC shim script, session token registry, and harness-side executor."""

from __future__ import annotations

import logging
import os
import secrets
import subprocess
from pathlib import Path
from typing import Any
from uuid import UUID

from seamus.harness.toolchains import SandboxToolInfo
from seamus.persistence.external_repo import (
    canonicalize_git_url,
    get_external_repo_manager,
)
from seamus.persistence.git_lock import get_repo_lock
from seamus.persistence.workspace import get_workspace_manager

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

_BLOCKED_REMOTE_SUBCOMMANDS = frozenset({"add", "set-url", "remove", "rm", "rename", "get-url"})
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
        "for-each-ref",
        "grep",
        "init",
        "log",
        "ls-files",
        "merge",
        "merge-base",
        "mv",
        "notes",
        "rebase",
        "reflog",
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
            "Git calls in `/workspace`, `/artifacts`, and `/projects/<mount>` are routed through "
            "the harness RPC and governed; Git elsewhere uses the sandbox native client. In "
            "managed directories, `git remote add|set-url|remove|rm|rename|get-url` is rejected."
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


def _sanitize_output(text: str, *, gitea_password: str | None = None) -> str:
    """Scrub internal URLs, userinfo, and any Gitea password from Git output."""
    if not text:
        return ""
    cleaned = text
    if gitea_password and len(gitea_password) >= 3:
        cleaned = cleaned.replace(gitea_password, "***")
    # Strip any http(s)://user:pass@host patterns
    lines = []
    for line in cleaned.splitlines(keepends=True):
        if "://" in line and "@" in line:
            tokens = line.split(" ")
            tokens = [canonicalize_git_url(t) if "://" in t and "@" in t else t for t in tokens]
            line = " ".join(tokens)
        lines.append(line)
    return "".join(lines)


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

    # Block external URLs in any argument
    if any("://" in a or a.startswith("git@") for a in args):
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                "seamus-git: external repository URLs are managed by the Seamus harness; "
                "use the UI to configure remotes or push upstream.\n"
            ),
        }

    # Govern `remote`
    if verb == "remote":
        sub = rest[0] if rest else ""
        if sub in _BLOCKED_REMOTE_SUBCOMMANDS:
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": (
                    f"seamus-git: 'git remote {sub}' is disabled; "
                    "remotes are managed by the Seamus harness.\n"
                ),
            }
        return {"returncode": 0, "stdout": "origin\n", "stderr": ""}

    # Govern `config` (protect remote URLs and credential helpers)
    if verb == "config":
        joined = " ".join(rest).lower()
        if any(k in joined for k in ("remote.", "credential", "http.extraheader", "url.")):
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": (
                    "seamus-git: reading or modifying Git remote/auth config is disabled; "
                    "Git authentication is managed by the Seamus harness.\n"
                ),
            }

    # Govern `clone`, `fetch`, `pull`, `ls-remote`
    if verb in ("clone", "fetch", "pull", "ls-remote"):
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                f"seamus-git: 'git {verb}' is not permitted from the sandbox; "
                "upstream synchronization is handled by the Seamus harness.\n"
            ),
        }

    ext_mgr = get_external_repo_manager()
    gitea_pw = ext_mgr.settings.gitea_admin_password

    # Agent `git push` -> pushes sandbox working copy to Gitea session fork/mirror
    if verb == "push":
        try:
            with get_repo_lock(repo_root):
                proc = ext_mgr._run_git_with_gitea_auth(host_cwd, args, check=False)
            return {
                "returncode": proc.returncode,
                "stdout": _sanitize_output(proc.stdout, gitea_password=gitea_pw),
                "stderr": _sanitize_output(proc.stderr, gitea_password=gitea_pw),
            }
        except Exception as exc:
            return {
                "returncode": 1,
                "stdout": "",
                "stderr": _sanitize_output(
                    f"seamus-git: push failed: {exc}\n", gitea_password=gitea_pw
                ),
            }

    if verb not in _LOCAL_ALLOWED_VERBS:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": (
                f"seamus-git: unsupported or restricted git command '{verb}'. "
                "Local git commands (status, diff, log, add, commit, branch, switch, etc.) "
                "and 'git push' (to the harness session repository) are supported.\n"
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
        "stdout": _sanitize_output(proc.stdout, gitea_password=gitea_pw),
        "stderr": _sanitize_output(proc.stderr, gitea_password=gitea_pw),
    }
