"""Tests for working-directory routing in the generated Git shim."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
from typing import Any
from unittest.mock import patch

from seamus.harness.git_shim import ensure_git_shim_dir


def _load_shim(path: Path):
    loader = importlib.machinery.SourceFileLoader("seamus_git_router_test", str(path))
    spec = importlib.util.spec_from_loader("seamus_git_router_test", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_unmanaged_cwd_executes_native_git_while_excluding_shim(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    shim_dir = ensure_git_shim_dir(tmp_path / "shim")
    module = _load_shim(shim_dir / "git")
    monkeypatch.setenv("PATH", f"{shim_dir}:/usr/bin:/bin")
    monkeypatch.setattr(module.os, "getcwd", lambda: "/tmp")
    monkeypatch.setattr(module.sys, "argv", ["git", "status", "--short"])
    executed: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(module.shutil, "which", lambda command, path=None: "/usr/bin/git")

    def execvpe(path: str, args: list[str], env: dict[str, str]) -> None:
        executed.append((path, args, env))
        raise AssertionError("native git exec should replace the process")

    monkeypatch.setattr(module.os, "execvpe", execvpe)
    with patch.object(module, "_candidate_rpc_urls", side_effect=AssertionError("RPC used")):
        try:
            module.main()
        except AssertionError as exc:
            assert str(exc) == "native git exec should replace the process"

    assert executed
    assert executed[0][0] == "/usr/bin/git"
    assert executed[0][1] == ["/usr/bin/git", "status", "--short"]
    assert "seamus-git-shim" not in capsys.readouterr().err


def test_unmanaged_cwd_fails_clearly_if_native_git_missing(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    shim_dir = ensure_git_shim_dir(tmp_path / "shim")
    module = _load_shim(shim_dir / "git")
    monkeypatch.setattr(module.os, "getcwd", lambda: "/tmp")
    monkeypatch.setattr(module.sys, "argv", ["git", "status"])
    monkeypatch.setattr(module.shutil, "which", lambda command, path=None: None)

    assert module.main() == 1
    assert "native Git is not available" in capsys.readouterr().err
