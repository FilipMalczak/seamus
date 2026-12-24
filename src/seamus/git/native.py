"""Native Git client backed by ``pygit2`` (libgit2) with ``dulwich`` for gaps."""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import tarfile
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

import dulwich.bundle
import dulwich.porcelain
import dulwich.refs
import dulwich.repo
import pygit2
import pygit2.enums

from seamus.git.protocol import (
    GitAuth,
    GitBytesResult,
    GitError,
    GitHttpHeaderAuth,
    GitLoginPasswordAuth,
    GitResult,
)
from seamus.git.subprocess import SubprocessGitClient, scrub_secrets

logger = logging.getLogger(__name__)


class _UnsupportedNativeCommand(Exception):
    """Internal sentinel indicating a CLI command should fall back to subprocess."""


def _secrets_for_auth(auth: GitAuth | None) -> list[str]:
    if isinstance(auth, GitHttpHeaderAuth):
        return [auth.secret] if auth.secret else []
    if isinstance(auth, GitLoginPasswordAuth):
        raw_token = base64.b64encode(f"{auth.username}:{auth.password}".encode()).decode("ascii")
        return [auth.password, raw_token]
    if auth is not None:
        secrets = [auth.private_key]
        if auth.passphrase:
            secrets.append(auth.passphrase)
        return secrets
    return []


def _dulwich_auth_kwargs(auth: GitAuth | None) -> dict[str, Any]:
    """Extract dulwich username/password kwargs when auth is HTTP Basic."""
    if isinstance(auth, GitLoginPasswordAuth):
        return {"username": auth.username, "password": auth.password}
    if isinstance(auth, GitHttpHeaderAuth) and auth.header.lower().startswith(
        "authorization: basic "
    ):
        token = auth.header.split(" ", 2)[2].strip()
        try:
            decoded = base64.b64decode(token).decode("utf-8")
            if ":" in decoded:
                user, pwd = decoded.split(":", 1)
                return {"username": user, "password": pwd}
        except Exception:
            pass
    return {}


def _format_status_flags(flags: int) -> tuple[str, str]:
    """Map pygit2 status bitmask to two-character porcelain/short XY codes."""
    x = " "
    y = " "
    if flags & pygit2.GIT_STATUS_INDEX_NEW:
        x = "A"
    elif flags & pygit2.GIT_STATUS_INDEX_MODIFIED:
        x = "M"
    elif flags & pygit2.GIT_STATUS_INDEX_DELETED:
        x = "D"
    elif flags & pygit2.GIT_STATUS_INDEX_RENAMED:
        x = "R"
    elif flags & pygit2.GIT_STATUS_INDEX_TYPECHANGE:
        x = "T"

    if flags & pygit2.GIT_STATUS_WT_NEW:
        y = "?"
        if x == " ":
            x = "?"
    elif flags & pygit2.GIT_STATUS_WT_MODIFIED:
        y = "M"
    elif flags & pygit2.GIT_STATUS_WT_DELETED:
        y = "D"
    elif flags & pygit2.GIT_STATUS_WT_RENAMED:
        y = "R"
    elif flags & pygit2.GIT_STATUS_WT_TYPECHANGE:
        y = "T"

    if flags & pygit2.GIT_STATUS_CONFLICTED:
        x = "U"
        y = "U"
    return x, y


class NativeGitClient:
    """``GitClient`` implementation using ``pygit2`` primarily and ``dulwich`` for gaps.

    Falls back to :class:`SubprocessGitClient` only for complex CLI pass-through
    invocations (e.g. arbitrary sandbox ``git`` flags, ``rebase``, or ``GIT_INDEX_FILE``
    staging) that neither library implements with full CLI parity.
    """

    def __init__(self, fallback: SubprocessGitClient | None = None) -> None:
        self._fallback = fallback or SubprocessGitClient()

    def _open_repo(self, repo_dir: Path) -> pygit2.Repository:
        try:
            return pygit2.Repository(str(repo_dir))
        except pygit2.GitError as exc:
            raise GitError(
                f"Not a git repository: {repo_dir}",
                cwd=repo_dir,
                returncode=128,
                stderr=str(exc),
            ) from exc

    def is_repo(self, repo_dir: Path) -> bool:
        return (repo_dir / ".git").exists() or pygit2.discover_repository(str(repo_dir)) is not None

    def rev_parse(
        self,
        repo_dir: Path,
        rev: str,
        *,
        verify: bool = False,
        short: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        try:
            repo = self._open_repo(repo_dir)
            obj = repo.revparse_single(rev)
            oid_str = str(obj.id)
            return oid_str[:7] if short else oid_str
        except (GitError, KeyError, ValueError, pygit2.GitError):
            return None

    def current_branch(
        self,
        repo_dir: Path,
        *,
        symbolic: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        try:
            repo = self._open_repo(repo_dir)
            if repo.head_is_unborn:
                try:
                    head_ref = repo.lookup_reference("HEAD")
                    target = str(head_ref.target)
                    if target.startswith("refs/heads/"):
                        return target.removeprefix("refs/heads/")
                except (KeyError, pygit2.GitError):
                    return None
                return None
            if repo.head_is_detached:
                return None
            return str(repo.head.shorthand)
        except (GitError, pygit2.GitError):
            return None

    def cat_file_exists(self, repo_dir: Path, obj: str) -> bool:
        try:
            repo = self._open_repo(repo_dir)
            repo.revparse_single(obj)
            return True
        except (GitError, KeyError, ValueError, pygit2.GitError):
            return False

    def rev_list_count(self, repo_dir: Path, rev_spec: str) -> int:
        try:
            repo = self._open_repo(repo_dir)
            if ".." in rev_spec:
                left, right = rev_spec.split("..", 1)
                right_oid = repo.revparse_single(right or "HEAD").id
                walker = repo.walk(right_oid)
                if left:
                    with contextlib.suppress(KeyError, ValueError, pygit2.GitError):
                        walker.hide(repo.revparse_single(left).id)
                return sum(1 for _ in walker)
            target_oid = repo.revparse_single(rev_spec).id
            return sum(1 for _ in repo.walk(target_oid))
        except (GitError, KeyError, ValueError, pygit2.GitError):
            return 0

    def merge_base(self, repo_dir: Path, *refs: str) -> str | None:
        if len(refs) < 2:
            return None
        try:
            repo = self._open_repo(repo_dir)
            oids = [repo.revparse_single(r).id for r in refs]
            base = repo.merge_base(oids[0], oids[1])
            for extra in oids[2:]:
                if base is None:
                    return None
                base = repo.merge_base(base, extra)
            return str(base) if base is not None else None
        except (GitError, KeyError, ValueError, pygit2.GitError):
            return None

    def status(
        self,
        repo_dir: Path,
        *,
        short: bool = False,
        porcelain: bool = False,
        timeout: float | None = None,
    ) -> str:
        repo = self._open_repo(repo_dir)
        raw_status = repo.status()
        lines: list[str] = []
        for path in sorted(raw_status):
            flags = raw_status[path]
            if flags == pygit2.GIT_STATUS_IGNORED or flags == pygit2.GIT_STATUS_CURRENT:
                continue
            x, y = _format_status_flags(flags)
            if x == " " and y == " ":
                continue
            lines.append(f"{x}{y} {path}\n")
        return "".join(lines)

    def diff_names(self, repo_dir: Path, rev_range: str) -> list[str]:
        try:
            repo = self._open_repo(repo_dir)
            if ".." in rev_range:
                left, right = rev_range.split("..", 1)
                diff = repo.diff(left, right)
            else:
                diff = repo.diff(rev_range)
            return [patch.delta.new_file.path for patch in diff if patch is not None]
        except (GitError, KeyError, ValueError, pygit2.GitError):
            return []

    def diff_stat(
        self,
        repo_dir: Path,
        *,
        cached: bool = False,
        timeout: float | None = None,
    ) -> str:
        try:
            repo = self._open_repo(repo_dir)
            if cached:
                if repo.head_is_unborn:
                    diff = repo.diff(cached=True)
                else:
                    diff = repo.diff("HEAD", cached=True)
            else:
                diff = repo.diff()
            stats = diff.stats
            if stats.files_changed == 0:
                return ""
            return str(stats.format(pygit2.enums.DiffStatsFormat.FULL, 80)).strip()
        except (GitError, pygit2.GitError):
            return ""

    def log_grep_hashes(
        self,
        repo_dir: Path,
        *,
        grep: str,
        max_count: int = 25,
    ) -> list[str]:
        try:
            repo = self._open_repo(repo_dir)
            if repo.head_is_unborn:
                return []
            matches: list[str] = []
            for commit in repo.walk(repo.head.target):
                if grep in (commit.message or ""):
                    matches.append(str(commit.id))
                    if len(matches) >= max_count:
                        break
            return matches
        except (GitError, pygit2.GitError):
            return []

    def describe(
        self,
        repo_dir: Path,
        *,
        tags: bool = True,
        always: bool = True,
        dirty: bool = True,
    ) -> str:
        repo = self._open_repo(repo_dir)
        strategy = (
            pygit2.enums.DescribeStrategy.TAGS if tags else pygit2.enums.DescribeStrategy.DEFAULT
        )
        try:
            return str(
                repo.describe(
                    describe_strategy=strategy,
                    show_commit_oid_as_fallback=always,
                    dirty_suffix="-dirty" if dirty else "",
                )
            ).strip()
        except pygit2.GitError as exc:
            raise GitError(
                f"git describe failed in {repo_dir}: {exc}",
                args=("describe",),
                cwd=repo_dir,
                returncode=128,
                stderr=str(exc),
            ) from exc

    def config_get(self, repo_dir: Path, key: str) -> str | None:
        try:
            global_cfg = os.environ.get("GIT_CONFIG_GLOBAL")
            no_sys = os.environ.get("GIT_CONFIG_NOSYSTEM")
            if global_cfg is not None or no_sys is not None:
                local_cfg_path = repo_dir / ".git" / "config"
                if local_cfg_path.is_file():
                    cfg = pygit2.Config(str(local_cfg_path))
                    if key in cfg:
                        return str(cfg[key])
                if global_cfg and global_cfg != "/dev/null" and Path(global_cfg).is_file():
                    gcfg = pygit2.Config(global_cfg)
                    if key in gcfg:
                        return str(gcfg[key])
                return None
            repo = self._open_repo(repo_dir)
            return str(repo.config[key])
        except (GitError, KeyError, pygit2.GitError):
            return None

    def config_set(self, repo_dir: Path, key: str, value: str) -> None:
        repo = self._open_repo(repo_dir)
        repo.config[key] = value

    def list_remotes(self, repo_dir: Path) -> list[str]:
        try:
            repo = self._open_repo(repo_dir)
            return [str(r.name) for r in repo.remotes if r.name]
        except (GitError, pygit2.GitError):
            return []

    def remote_add(self, repo_dir: Path, name: str, url: str) -> None:
        repo = self._open_repo(repo_dir)
        try:
            repo.remotes.create(name, url)
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("remote", "add", name, url), cwd=repo_dir) from exc

    def remote_set_url(self, repo_dir: Path, name: str, url: str) -> None:
        repo = self._open_repo(repo_dir)
        try:
            repo.remotes.set_url(name, url)
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("remote", "set-url", name, url), cwd=repo_dir) from exc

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
        remote_url = remote
        if "://" not in remote and not remote.startswith("git@") and not Path(remote).exists():
            resolved = self.config_get(repo_dir, f"remote.{remote}.url")
            if resolved:
                remote_url = resolved
        # Use dulwich for pure-Python ls-remote when auth is plain or HTTP Basic.
        if auth is None or _dulwich_auth_kwargs(auth):
            try:
                auth_kw = _dulwich_auth_kwargs(auth)
                res = dulwich.porcelain.ls_remote(remote_url, **auth_kw)
                lines: list[str] = []
                for ref_bytes, sha_bytes in sorted(res.refs.items()):
                    ref_name = ref_bytes.decode("utf-8", errors="replace")
                    if heads and not ref_name.startswith("refs/heads/"):
                        continue
                    if tags and not ref_name.startswith("refs/tags/"):
                        continue
                    if (
                        refs
                        and ref_name not in refs
                        and not any(ref_name.endswith(f"/{r}") or ref_name == r for r in refs)
                    ):
                        continue
                    if sha_bytes is None:
                        continue
                    sha_str = sha_bytes.decode("utf-8", errors="replace")
                    lines.append(f"{sha_str}\t{ref_name}\n")
                return GitResult(returncode=0, stdout="".join(lines), stderr="")
            except Exception as exc:
                logger.debug(
                    "dulwich ls_remote failed for %s, falling back to git CLI: %s",
                    remote_url,
                    exc,
                )
        return self._fallback.ls_remote(
            repo_dir,
            remote,
            *refs,
            heads=heads,
            tags=tags,
            auth=auth,
            timeout=timeout,
        )

    def init(
        self,
        repo_dir: Path,
        *,
        initial_branch: str = "main",
        bare: bool = False,
    ) -> None:
        try:
            pygit2.init_repository(str(repo_dir), bare=bare, initial_head=initial_branch)
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("init",), cwd=repo_dir) from exc

    def clone(
        self,
        url: str,
        target_dir: Path,
        *,
        branch: str | None = None,
        auth: GitAuth | None = None,
    ) -> None:
        if auth is None or _dulwich_auth_kwargs(auth):
            try:
                auth_kw = _dulwich_auth_kwargs(auth)
                err_buf = BytesIO()
                repo = dulwich.porcelain.clone(
                    url,
                    str(target_dir),
                    branch=branch,
                    errstream=err_buf,
                    **auth_kw,
                )
                repo.close()
                return
            except Exception as exc:
                logger.debug("dulwich clone failed for %s, falling back to git CLI: %s", url, exc)
        self._fallback.clone(url, target_dir, branch=branch, auth=auth)

    def checkout(
        self,
        repo_dir: Path,
        ref: str,
        *,
        create_branch: str | None = None,
        force: bool = False,
    ) -> None:
        repo = self._open_repo(repo_dir)
        strategy = (
            pygit2.enums.CheckoutStrategy.FORCE if force else pygit2.enums.CheckoutStrategy.SAFE
        )
        try:
            target_obj = repo.revparse_single(ref)
            commit = target_obj.peel(pygit2.Commit)
            repo.checkout_tree(commit.tree, strategy=strategy)  # type: ignore[no-untyped-call]
            if create_branch:
                repo.branches.local.create(create_branch, commit, force=True)
                repo.set_head(f"refs/heads/{create_branch}")
            elif ref in repo.branches.local:
                repo.set_head(f"refs/heads/{ref}")
            else:
                repo.set_head(commit.id)
        except (KeyError, ValueError, pygit2.GitError) as exc:
            raise GitError(str(exc), args=("checkout", ref), cwd=repo_dir) from exc

    def switch_detach(self, repo_dir: Path, commit: str) -> None:
        self.checkout(repo_dir, commit, force=False)

    def add(
        self,
        repo_dir: Path,
        *paths: str,
        all: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if env and "GIT_INDEX_FILE" in env:
            self._fallback.add(repo_dir, *paths, all=all, env=env)
            return
        repo = self._open_repo(repo_dir)
        try:
            if all:
                repo.index.add_all(list(paths) if paths else [])
            else:
                for p in paths:
                    repo.index.add(p)
            repo.index.write()
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("add", *paths), cwd=repo_dir) from exc

    def commit(
        self,
        repo_dir: Path,
        message: str,
        *,
        allow_empty: bool = False,
    ) -> None:
        repo = self._open_repo(repo_dir)
        try:
            tree_id = repo.index.write_tree()
            try:
                sig = repo.default_signature
            except pygit2.GitError:
                sig = pygit2.Signature("Seamus Agent", "agent@seamus.local")
            parents: list[pygit2.Oid] = (
                [] if repo.head_is_unborn else [pygit2.Oid(hex=str(repo.head.target))]
            )
            if not allow_empty and parents:
                head_commit = repo.get(parents[0])
                if isinstance(head_commit, pygit2.Commit) and head_commit.tree_id == tree_id:
                    raise GitError(
                        "nothing to commit, working tree clean",
                        args=("commit",),
                        cwd=repo_dir,
                        returncode=1,
                    )
            repo.create_commit("HEAD", sig, sig, message, tree_id, parents)
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("commit",), cwd=repo_dir) from exc

    def archive_tree(self, repo_dir: Path, tree: str) -> bytes:
        repo = self._open_repo(repo_dir)
        try:
            target = repo.revparse_single(tree)
            buf = BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                repo.write_archive(target.id, tf)
            return buf.getvalue()
        except (KeyError, ValueError, pygit2.GitError) as exc:
            raise GitError(str(exc), args=("archive", tree), cwd=repo_dir) from exc

    def read_tree(
        self,
        repo_dir: Path,
        tree: str,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        repo = self._open_repo(repo_dir)
        try:
            tree_obj = repo.revparse_single(tree).peel(pygit2.Tree)
            if env and "GIT_INDEX_FILE" in env:
                idx = pygit2.Index(env["GIT_INDEX_FILE"])
                idx.read_tree(tree_obj)
                idx.write()
            else:
                repo.index.read_tree(tree_obj)
                repo.index.write()
        except (KeyError, ValueError, pygit2.GitError) as exc:
            raise GitError(str(exc), args=("read-tree", tree), cwd=repo_dir) from exc

    def write_tree(
        self,
        repo_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> str:
        repo = self._open_repo(repo_dir)
        try:
            if env and "GIT_INDEX_FILE" in env:
                idx = pygit2.Index(env["GIT_INDEX_FILE"])
                return str(idx.write_tree(repo))
            return str(repo.index.write_tree())
        except pygit2.GitError as exc:
            raise GitError(str(exc), args=("write-tree",), cwd=repo_dir) from exc

    def bundle_create(self, repo_dir: Path, output_path: Path, rev_spec: str) -> bool:
        try:
            prerequisites: list[bytes] = []
            if ".." in rev_spec:
                left, right = rev_spec.split("..", 1)
                if left:
                    left_sha = self.rev_parse(repo_dir, left)
                    if left_sha:
                        prerequisites.append(left_sha.encode("ascii"))
                ref_target = right or "HEAD"
            else:
                ref_target = rev_spec
            refs = [dulwich.refs.Ref(ref_target.encode("utf-8"))]
            with dulwich.repo.Repo(str(repo_dir)) as drepo:
                bundle = dulwich.bundle.create_bundle_from_repo(
                    drepo,
                    refs=refs,
                    prerequisites=prerequisites or None,
                )
                with output_path.open("wb") as fh:
                    dulwich.bundle.write_bundle(fh, bundle)
            return output_path.exists()
        except Exception as exc:
            logger.debug("dulwich bundle_create failed: %s", exc)
            return self._fallback.bundle_create(repo_dir, output_path, rev_spec)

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
        if not all_remotes and not refspecs and (auth is None or _dulwich_auth_kwargs(auth)):
            try:
                remote_url = self.config_get(repo_dir, f"remote.{remote}.url") or remote
                auth_kw = _dulwich_auth_kwargs(auth)
                err_buf = BytesIO()
                dulwich.porcelain.fetch(
                    str(repo_dir),
                    remote_location=remote_url,
                    prune=prune,
                    include_tags=tags,
                    errstream=err_buf,
                    **auth_kw,
                )
                return GitResult(
                    returncode=0,
                    stdout="",
                    stderr=scrub_secrets(
                        err_buf.getvalue().decode("utf-8", errors="replace"),
                        _secrets_for_auth(auth),
                    ),
                )
            except Exception as exc:
                logger.debug("dulwich fetch failed, falling back: %s", exc)
        return self._fallback.fetch(
            repo_dir,
            remote,
            *refspecs,
            all_remotes=all_remotes,
            tags=tags,
            prune=prune,
            auth=auth,
            check=check,
        )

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
        if not rebase and not autostash and (auth is None or _dulwich_auth_kwargs(auth)):
            try:
                remote_url = self.config_get(repo_dir, f"remote.{remote}.url") or remote
                auth_kw = _dulwich_auth_kwargs(auth)
                out_buf = BytesIO()
                err_buf = BytesIO()
                dulwich.porcelain.pull(
                    str(repo_dir),
                    remote_location=remote_url,
                    refspecs=list(refspecs) if refspecs else None,
                    outstream=out_buf,
                    errstream=err_buf,
                    **auth_kw,
                )
                secrets = _secrets_for_auth(auth)
                return GitResult(
                    returncode=0,
                    stdout=scrub_secrets(
                        out_buf.getvalue().decode("utf-8", errors="replace"), secrets
                    ),
                    stderr=scrub_secrets(
                        err_buf.getvalue().decode("utf-8", errors="replace"), secrets
                    ),
                )
            except Exception as exc:
                logger.debug("dulwich pull failed, falling back: %s", exc)
        return self._fallback.pull(
            repo_dir,
            remote,
            *refspecs,
            rebase=rebase,
            autostash=autostash,
            auth=auth,
            check=check,
        )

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
        if auth is None or _dulwich_auth_kwargs(auth):
            try:
                remote_url = self.config_get(repo_dir, f"remote.{remote}.url") or remote
                auth_kw = _dulwich_auth_kwargs(auth)
                out_buf = BytesIO()
                err_buf = BytesIO()
                dulwich.porcelain.push(
                    str(repo_dir),
                    remote_location=remote_url,
                    refspecs=list(refspecs) if refspecs else None,
                    force=force,
                    all=all_branches,
                    tags=tags,
                    set_upstream=set_upstream,
                    outstream=out_buf,
                    errstream=err_buf,
                    **auth_kw,
                )
                secrets = _secrets_for_auth(auth)
                return GitResult(
                    returncode=0,
                    stdout=scrub_secrets(
                        out_buf.getvalue().decode("utf-8", errors="replace"), secrets
                    ),
                    stderr=scrub_secrets(
                        err_buf.getvalue().decode("utf-8", errors="replace"), secrets
                    ),
                )
            except Exception as exc:
                logger.debug("dulwich push failed, falling back: %s", exc)
        return self._fallback.push(
            repo_dir,
            remote,
            *refspecs,
            force=force,
            all_branches=all_branches,
            tags=tags,
            set_upstream=set_upstream,
            auth=auth,
            check=check,
        )

    def rebase_abort(self, repo_dir: Path, *, check: bool = False) -> GitResult:
        return self._fallback.rebase_abort(repo_dir, check=check)

    def _try_native_run(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        auth: GitAuth | None = None,
    ) -> GitResult:
        """Dispatch common CLI commands natively in-process before falling back."""
        if not args:
            raise _UnsupportedNativeCommand()
        verb = args[0]
        rest = list(args[1:])

        if verb == "rev-parse":
            verify = "--verify" in rest
            short = "--short" in rest
            targets = [a for a in rest if not a.startswith("-")]
            if len(targets) == 1 and all(
                a in ("--verify", "--short") for a in rest if a.startswith("-")
            ):
                val = self.rev_parse(cwd, targets[0], verify=verify, short=short)
                if val is not None:
                    return GitResult(returncode=0, stdout=f"{val}\n", stderr="")
                return GitResult(
                    returncode=128,
                    stdout="",
                    stderr=f"fatal: Needed a single revision ({targets[0]})\n",
                )

        elif verb == "symbolic-ref":
            if rest == ["--short", "HEAD"] or rest == ["--short", "-q", "HEAD"]:
                branch = self.current_branch(cwd, symbolic=True)
                if branch:
                    return GitResult(returncode=0, stdout=f"{branch}\n", stderr="")
                return GitResult(
                    returncode=1, stdout="", stderr="fatal: ref HEAD is not a symbolic ref\n"
                )

        elif verb == "branch" and rest == ["--show-current"]:
            branch = self.current_branch(cwd, symbolic=False)
            return GitResult(returncode=0, stdout=f"{branch}\n" if branch else "", stderr="")

        elif verb == "cat-file" and len(rest) == 2 and rest[0] == "-e":
            exists = self.cat_file_exists(cwd, rest[1])
            return GitResult(returncode=0 if exists else 1, stdout="", stderr="")

        elif verb == "rev-list" and len(rest) == 2 and rest[0] == "--count":
            count = self.rev_list_count(cwd, rest[1])
            return GitResult(returncode=0, stdout=f"{count}\n", stderr="")

        elif verb == "merge-base" and len(rest) == 2 and not any(a.startswith("-") for a in rest):
            mb = self.merge_base(cwd, rest[0], rest[1])
            if mb:
                return GitResult(returncode=0, stdout=f"{mb}\n", stderr="")
            return GitResult(returncode=1, stdout="", stderr="")

        elif verb == "config":
            if len(rest) == 2 and rest[0] == "--get":
                val = self.config_get(cwd, rest[1])
                if val is not None:
                    return GitResult(returncode=0, stdout=f"{val}\n", stderr="")
                return GitResult(returncode=1, stdout="", stderr="")
            if len(rest) == 1 and not rest[0].startswith("-"):
                val = self.config_get(cwd, rest[0])
                if val is not None:
                    return GitResult(returncode=0, stdout=f"{val}\n", stderr="")
                return GitResult(returncode=1, stdout="", stderr="")
            if len(rest) == 2 and not rest[0].startswith("-"):
                self.config_set(cwd, rest[0], rest[1])
                return GitResult(returncode=0, stdout="", stderr="")

        elif verb == "remote":
            if not rest:
                remotes = self.list_remotes(cwd)
                return GitResult(
                    returncode=0,
                    stdout="\n".join(remotes) + ("\n" if remotes else ""),
                    stderr="",
                )
            if len(rest) == 3 and rest[0] == "add":
                self.remote_add(cwd, rest[1], rest[2])
                return GitResult(returncode=0, stdout="", stderr="")
            if len(rest) == 3 and rest[0] == "set-url":
                self.remote_set_url(cwd, rest[1], rest[2])
                return GitResult(returncode=0, stdout="", stderr="")

        elif verb == "for-each-ref" and rest == ["--format=%(refname:short)", "refs/heads/"]:
            repo = self._open_repo(cwd)
            branches = sorted(repo.branches.local)
            return GitResult(
                returncode=0,
                stdout="\n".join(branches) + ("\n" if branches else ""),
                stderr="",
            )

        elif verb == "read-tree" and len(rest) == 1 and not rest[0].startswith("-"):
            self.read_tree(cwd, rest[0], env=env)
            return GitResult(returncode=0, stdout="", stderr="")

        elif verb == "write-tree" and not rest:
            tree_sha = self.write_tree(cwd, env=env)
            return GitResult(returncode=0, stdout=f"{tree_sha}\n", stderr="")

        elif verb == "update-ref" and len(rest) == 2 and not any(a.startswith("-") for a in rest):
            repo = self._open_repo(cwd)
            oid = repo.revparse_single(rest[1]).id
            repo.references.create(rest[0], oid, force=True)
            return GitResult(returncode=0, stdout="", stderr="")

        elif verb == "diff" and len(rest) == 2 and rest[0] == "--name-only":
            names = self.diff_names(cwd, rest[1])
            return GitResult(
                returncode=0,
                stdout="\n".join(names) + ("\n" if names else ""),
                stderr="",
            )

        raise _UnsupportedNativeCommand()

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
        try:
            res = self._try_native_run(cwd, args, env=env, auth=auth)
            if check and not res.ok:
                raise GitError(
                    f"Git command failed: 'git {' '.join(args)}' in {cwd}\n"
                    f"Exit code: {res.returncode}\n"
                    f"Stdout: {res.stdout}\n"
                    f"Stderr: {res.stderr}",
                    args=args,
                    cwd=cwd,
                    returncode=res.returncode,
                    stdout=res.stdout,
                    stderr=res.stderr,
                )
            return res
        except _UnsupportedNativeCommand:
            return self._fallback.run(
                cwd,
                args,
                check=check,
                env=env,
                auth=auth,
                timeout=timeout,
                lock_repo=lock_repo,
                max_retries=max_retries,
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
        if len(args) == 2 and args[0] == "archive":
            data = self.archive_tree(cwd, args[1])
            return GitBytesResult(returncode=0, stdout=data, stderr="")
        return self._fallback.run_bytes(
            cwd,
            args,
            check=check,
            env=env,
            auth=auth,
            timeout=timeout,
        )
