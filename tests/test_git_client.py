"""Tests for the dedicated ``seamus.git`` abstraction and subprocess backend."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from seamus.git import (
    GitClient,
    GitError,
    GitHttpHeaderAuth,
    GitLoginPasswordAuth,
    GitResult,
    GitSshKeyAuth,
    NativeGitClient,
    SubprocessGitClient,
    get_git_client,
    reset_git_client,
    scrub_secrets,
    set_git_client,
)


@pytest.mark.parametrize("client_cls", [SubprocessGitClient, NativeGitClient])
def test_git_client_satisfies_protocol(client_cls: type[GitClient]) -> None:
    client = client_cls()
    assert isinstance(client, GitClient)


def test_singleton_get_set_reset() -> None:
    try:
        reset_git_client()
        default = get_git_client()
        assert isinstance(default, NativeGitClient)
        custom = SubprocessGitClient()
        set_git_client(custom)
        assert get_git_client() is custom
        reset_git_client()
        assert isinstance(get_git_client(), NativeGitClient)
    finally:
        reset_git_client()


def test_scrub_secrets_redacts_three_plus_chars() -> None:
    text = "fatal: auth failed for secret123 and ab"
    assert scrub_secrets(text, ["secret123", "ab", ""]) == "fatal: auth failed for *** and ab"


@pytest.mark.parametrize("client_cls", [SubprocessGitClient, NativeGitClient])
def test_git_client_lifecycle_and_inspection(tmp_path: Path, client_cls: type[GitClient]) -> None:
    git = client_cls()
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git.init(remote, initial_branch="main", bare=True)

    repo = tmp_path / "work"
    repo.mkdir()
    assert not git.is_repo(repo)
    git.init(repo, initial_branch="main")
    assert git.is_repo(repo)

    git.config_set(repo, "user.name", "Test User")
    git.config_set(repo, "user.email", "test@seamus.local")
    assert git.config_get(repo, "user.name") == "Test User"
    assert git.config_get(repo, "nonexistent.key") is None

    (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    git.add(repo, all=True)
    git.commit(repo, "Initial commit\n\nSeamus-Op: op-1")

    head_sha = git.rev_parse(repo, "HEAD")
    assert head_sha is not None
    assert len(head_sha) == 40
    assert git.rev_parse(repo, "HEAD", short=True) is not None
    assert git.current_branch(repo) == "main"
    assert git.current_branch(repo, symbolic=True) == "main"
    assert git.cat_file_exists(repo, f"{head_sha}^{{commit}}")
    assert not git.cat_file_exists(repo, "0" * 40)
    assert git.rev_list_count(repo, "HEAD") == 1
    assert git.log_grep_hashes(repo, grep="Seamus-Op: op-1") == [head_sha]
    assert git.describe(repo) == git.rev_parse(repo, "HEAD", short=True)

    # Remotes, push, ls-remote, clone
    git.remote_add(repo, "origin", str(remote))
    assert git.list_remotes(repo) == ["origin"]
    git.push(repo, "origin", "main", set_upstream=True)
    ls_res = git.ls_remote(repo, "origin", "refs/heads/main")
    assert ls_res.ok
    assert head_sha in ls_res.stdout

    clone_dir = tmp_path / "clone"
    git.clone(str(remote), clone_dir, branch="main")
    assert git.rev_parse(clone_dir, "HEAD") == head_sha

    # Archive, bundle, diff, branch/checkout/switch_detach
    archive_bytes = git.archive_tree(repo, "HEAD")
    assert len(archive_bytes) > 0

    (repo / "hello.txt").write_text("hello world\n", encoding="utf-8")
    assert "hello.txt" in git.status(repo, short=True)
    assert "hello.txt" in git.diff_stat(repo)
    git.add(repo, "hello.txt")
    assert "hello.txt" in git.diff_stat(repo, cached=True)
    git.commit(repo, "Second commit")
    second_sha = git.rev_parse(repo, "HEAD")
    assert second_sha is not None
    assert git.diff_names(repo, f"{head_sha}..{second_sha}") == ["hello.txt"]
    assert git.merge_base(repo, head_sha, second_sha) == head_sha

    bundle_path = tmp_path / "delta.bundle"
    assert git.bundle_create(repo, bundle_path, f"{head_sha}..HEAD")
    assert bundle_path.exists()

    git.checkout(repo, head_sha, create_branch="feat/test")
    assert git.current_branch(repo) == "feat/test"
    git.switch_detach(repo, second_sha)
    assert git.current_branch(repo) is None


@pytest.mark.parametrize("client_cls", [SubprocessGitClient, NativeGitClient])
def test_git_error_on_failure(tmp_path: Path, client_cls: type[GitClient]) -> None:
    git = client_cls()
    with pytest.raises(GitError) as exc_info:
        git.run(tmp_path, ["rev-parse", "HEAD"], check=True)
    assert exc_info.value.returncode != 0

    res = git.run(tmp_path, ["rev-parse", "HEAD"], check=False)
    assert isinstance(res, GitResult)
    assert not res.ok


def test_auth_scrubbing_and_temp_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git = SubprocessGitClient()
    captured_env: dict[str, str] = {}

    def fake_run(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        capture_output: bool,
        text: bool,
        timeout: float | None,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        captured_env.update(env)
        ssh_cmd = env.get("GIT_SSH_COMMAND", "")
        askpass = env.get("SSH_ASKPASS", "")
        if ssh_cmd:
            key_path = Path(ssh_cmd.split()[2])
            assert key_path.exists()
            assert (key_path.stat().st_mode & 0o777) == 0o600
        if askpass:
            assert Path(askpass).exists()
        return subprocess.CompletedProcess(
            cmd, 0, stdout="ok supersecretkey", stderr="warn superpassphrase"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    res1 = git.run(
        tmp_path,
        ["ls-remote", "https://example.com/repo.git"],
        auth=GitLoginPasswordAuth(username="alice", password="supersecretkey"),
    )
    assert "supersecretkey" not in res1.stdout
    assert "***" in res1.stdout
    assert captured_env["GIT_CONFIG_KEY_0"] == "http.extraHeader"

    res2 = git.run(
        tmp_path,
        ["ls-remote", "git@example.com:repo.git"],
        auth=GitSshKeyAuth(private_key="supersecretkey", passphrase="superpassphrase"),
    )
    assert "supersecretkey" not in res2.stdout
    assert "superpassphrase" not in res2.stderr
    key_path = Path(captured_env["GIT_SSH_COMMAND"].split()[2])
    askpass_path = Path(captured_env["SSH_ASKPASS"])
    assert not key_path.exists()
    assert not askpass_path.exists()

    res3 = git.run(
        tmp_path,
        ["ls-remote", "http://gitea.local/repo.git"],
        auth=GitHttpHeaderAuth(header="Authorization: Basic dG9rZW4=", secret="supersecretkey"),
    )
    assert "supersecretkey" not in res3.stdout


def test_seamus_git_stdlib_only_importable() -> None:
    src_dir = Path(__file__).resolve().parent.parent / "src"
    proc = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(src_dir)!r}); "
            "import seamus.git; print(seamus.git.GitClient.__name__)",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "GitClient"
