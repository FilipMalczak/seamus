"""Unit and contract tests for sandbox toolchain manifests, commands, and catalog."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from seamus.config.models import ToolchainManifest
from seamus.harness.git_shim import _LOCAL_ALLOWED_VERBS, describe_git_shim
from seamus.harness.sandbox import SANDBOX_PATH
from seamus.harness.toolchains import (
    BUILTIN_TOOL_DESCRIPTIONS,
    CATALOG_CAP_ENTRIES,
    apply_catalog_caps,
    build_declarative_catalog,
    build_describe_command,
    build_reconcile_command,
    build_verify_command,
    parse_describe_output,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
OPEN_SANDBOX = REPO_ROOT / "opensandbox"
DOCKERFILE = OPEN_SANDBOX / "Dockerfile.sandbox"
TOOLCHAINS_JSON = OPEN_SANDBOX / "toolchains.json"
TOOL_CATALOG_JSON = OPEN_SANDBOX / "tool-catalog.json"
RECONCILE_SCRIPT = OPEN_SANDBOX / "seamus-toolchains.sh"


def test_build_reconcile_command_uses_full_manifest() -> None:
    manifest = ToolchainManifest(java="25.0.5.1+2-tem", python="3.14.4", node="24.23.0")
    assert build_reconcile_command(manifest) == (
        "/usr/local/bin/seamus-toolchains ensure "
        "--java 25.0.5.1+2-tem --python 3.14.4 --node 24.23.0"
    )


def test_build_verify_command_switches_mode() -> None:
    manifest = ToolchainManifest()
    assert build_verify_command(manifest).split()[1] == "verify"
    assert "--no-install" not in build_verify_command(manifest)


def test_build_reconcile_command_honours_no_install() -> None:
    command = build_reconcile_command(ToolchainManifest(), allow_install=False)
    assert command.endswith("--node 22.23.5 --no-install")


def test_build_reconcile_command_quotes_hostile_version() -> None:
    command = build_reconcile_command(ToolchainManifest(java="21.0; rm -rf /"))
    assert shlex.split(command) == [
        "/usr/local/bin/seamus-toolchains",
        "ensure",
        "--java",
        "21.0; rm -rf /",
        "--python",
        "3.13.13",
        "--node",
        "22.23.5",
    ]


def test_build_describe_command_is_json_mode() -> None:
    assert build_describe_command() == "/usr/local/bin/seamus-toolchains describe --json"


def test_build_declarative_catalog_is_deterministic() -> None:
    manifest = ToolchainManifest()
    first = build_declarative_catalog(manifest)
    second = build_declarative_catalog(manifest)
    assert first == second
    assert first.source == "declarative"
    assert first.managers is None


def test_build_declarative_catalog_propagates_manifest_versions() -> None:
    catalog = build_declarative_catalog(
        ToolchainManifest(java="25.0.5.1+2-tem", python="3.14.4", node="24.23.0")
    )
    versions = {tool.name: tool.version for tool in catalog.tools}
    assert versions["java"] == "25.0.5.1+2-tem"
    assert versions["javac"] == "25.0.5.1+2-tem"
    assert versions["python3"] == "3.14.4"
    assert versions["pip"] == "3.14.4"
    assert versions["node"] == "24.23.0"
    assert versions["npm"] == "24.23.0"
    assert versions["jq"] is None


def test_build_declarative_catalog_describes_every_tool() -> None:
    catalog = build_declarative_catalog(ToolchainManifest())
    assert catalog.tools
    for tool in catalog.tools:
        assert tool.description, f"{tool.name} has no curated description"


def test_parse_describe_output_valid_payload() -> None:
    payload = json.dumps(
        {
            "managers": {"pyenv": "2.6.30", "nvm": "0.41.0"},
            "tools": [
                {"name": "python3", "manager": "pyenv", "version": "Python 3.13.13"},
                {"name": "git", "manager": "seamus-shim", "missing": True},
            ],
            "extra": "ignored",
        }
    )
    catalog = parse_describe_output(payload)
    assert catalog is not None
    assert catalog.source == "probed"
    assert catalog.managers == {"pyenv": "2.6.30", "nvm": "0.41.0"}
    assert [tool.name for tool in catalog.tools] == ["python3", "git"]
    assert catalog.tools[1].missing is True


@pytest.mark.parametrize("payload", ["", "   ", "not json", "[]", "{}", '{"tools": []}'])
def test_parse_describe_output_rejects_malformed_payload(payload: str) -> None:
    assert parse_describe_output(payload) is None


def test_parse_describe_output_omits_empty_managers() -> None:
    catalog = parse_describe_output('{"managers": {}, "tools": [{"name": "jq", "manager": "apt"}]}')
    assert catalog is not None
    assert catalog.managers is None


def test_apply_catalog_caps_limits_entries() -> None:
    oversized = build_declarative_catalog(ToolchainManifest())
    oversized.tools = [
        oversized.tools[idx % len(oversized.tools)].model_copy(update={"name": f"tool{idx}"})
        for idx in range(CATALOG_CAP_ENTRIES + 20)
    ]
    capped = apply_catalog_caps(oversized)
    assert len(capped.tools) == CATALOG_CAP_ENTRIES
    assert capped.truncated is True


def test_apply_catalog_caps_limits_characters() -> None:
    catalog = build_declarative_catalog(ToolchainManifest())
    fat = catalog.tools[0].model_copy(update={"usage": "x" * 5000})
    capped = apply_catalog_caps(
        catalog.model_copy(update={"tools": [catalog.tools[1], fat, catalog.tools[2]]})
    )
    assert [tool.name for tool in capped.tools] == [catalog.tools[1].name]
    assert capped.truncated is True


def test_apply_catalog_caps_leaves_small_catalog_untouched() -> None:
    catalog = build_declarative_catalog(ToolchainManifest())
    capped = apply_catalog_caps(catalog)
    assert capped.tools == catalog.tools
    assert capped.truncated is None


def test_git_shim_entry_lists_every_allowed_verb() -> None:
    entry = describe_git_shim()
    assert entry.name == "git"
    assert entry.manager == "seamus-shim"
    assert entry.description
    assert "harness RPC" in entry.description
    assert "native Git when available" in entry.description
    assert "auth-related config" in entry.description
    assert entry.usage is not None
    permitted = re.search(r"permitted verbs: ([^)]*)", entry.usage)
    assert permitted is not None
    assert set(permitted.group(1).split()) == set(_LOCAL_ALLOWED_VERBS)
    for blocked in ("clone", "fetch", "pull", "ls-remote", "push"):
        assert blocked not in _LOCAL_ALLOWED_VERBS


def test_toolchains_json_matches_model_defaults() -> None:
    payload = json.loads(TOOLCHAINS_JSON.read_text(encoding="utf-8"))
    manifest = ToolchainManifest.model_validate(payload)
    assert manifest == ToolchainManifest()
    assert set(payload["managers"]) == {"sdkman", "pyenv", "nvm"}


def test_every_catalog_entry_has_a_curated_description() -> None:
    payload = json.loads(TOOL_CATALOG_JSON.read_text(encoding="utf-8"))
    names = [tool["name"] for tool in payload["tools"]]
    assert names
    missing = [name for name in names if name not in BUILTIN_TOOL_DESCRIPTIONS]
    assert not missing, f"catalog entries without a description: {missing}"


def test_catalog_json_matches_declarative_tier_order() -> None:
    payload = json.loads(TOOL_CATALOG_JSON.read_text(encoding="utf-8"))
    declared = [(tool["name"], tool["manager"]) for tool in payload["tools"]]
    tier_one = [
        (tool.name, tool.manager) for tool in build_declarative_catalog(ToolchainManifest()).tools
    ]
    assert declared == tier_one


def test_dockerfile_installs_no_native_git() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "git \\" not in dockerfile


def test_dockerfile_continuations_keep_every_json_line_inside_run() -> None:
    """A JSON program split across lines must continue them, or Docker ends the RUN early."""
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    continuing = False
    previous = ""
    for lineno, line in enumerate(dockerfile.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # A JSON object member starting a physical line is only legal while a prior line
        # continues the instruction. Otherwise Docker parses it as its own instruction and
        # fails with "unknown instruction: base:".
        if not continuing and "://" not in stripped:
            assert not re.match(r"^[A-Za-z_][\w-]*:\s", stripped), (
                f"Dockerfile.sandbox:{lineno} starts a JSON fragment on a new instruction "
                f"(the previous line {previous!r} did not end with '\\'): {stripped!r}"
            )
        continuing = stripped.endswith("\\")
        previous = stripped


@pytest.mark.parametrize("package", ["python3", "python3-minimal", "python3-pip", "nodejs", "npm"])
def test_dockerfile_drops_distribution_runtimes(package: str) -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert not re.search(rf"^\s*{re.escape(package)}\s*\\?$", dockerfile, re.MULTILINE)


@pytest.mark.parametrize("needle", ["sdkman", "pyenv", "nvm"])
def test_dockerfile_installs_every_manager(needle: str) -> None:
    assert needle in DOCKERFILE.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "needle",
    [
        "/usr/local/bin/seamus-toolchains",
        "/etc/seamus-toolchains.json",
        "/etc/seamus-tool-catalog.json",
    ],
)
def test_dockerfile_copies_reconciler_and_manifests(needle: str) -> None:
    assert needle in DOCKERFILE.read_text(encoding="utf-8")


def test_dockerfile_path_matches_harness_constant() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    match = re.search(r"^ENV PATH=(\S+)\s*\\?$", dockerfile, re.MULTILINE)
    assert match is not None
    assert match.group(1) == SANDBOX_PATH


def test_dockerfile_pins_python_for_pyenv_shims() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "PYENV_VERSION" in dockerfile


def test_dockerfile_python_pin_matches_toolchains_manifest() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    match = re.search(r"^\s*PYENV_VERSION=(\S+)\s*$", dockerfile, re.MULTILINE)
    assert match is not None, "image must pin PYENV_VERSION inside an ENV directive"
    manifest = json.loads(TOOLCHAINS_JSON.read_text(encoding="utf-8"))
    assert match.group(1) == manifest["python"]


def test_reconcile_script_contract() -> None:
    script = RECONCILE_SCRIPT.read_text(encoding="utf-8")
    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    # SDKMAN's init script reads unbound positional parameters.
    assert "set +u" in script
    assert "describe" in script
    assert "uv python install --no-bin" in script
    assert "sdk install java" in script
    assert "nvm install" in script


def test_reconcile_script_is_syntactically_valid_bash() -> None:
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run([bash, "-n", str(RECONCILE_SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["bogus"], 2),
        (["ensure", "--java"], 2),
        ([], 2),
        (["ensure"], 0),
    ],
)
def test_reconcile_script_argument_handling(args: list[str], expected: int) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(RECONCILE_SCRIPT), *args], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == expected, result.stderr


def test_reconcile_script_reports_missing_version_without_installing() -> None:
    """`--no-install` must fail loudly instead of downloading or silently succeeding."""
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(RECONCILE_SCRIPT), "ensure", "--java", "0.0.0-not-a-real-tem", "--no-install"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1
    assert "java version not installed" in result.stderr


def test_reconcile_script_help_lists_modes() -> None:
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(RECONCILE_SCRIPT), "--help"], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0
    for mode in ("ensure", "verify", "describe"):
        assert mode in result.stdout


def test_describe_reports_every_installed_manager(tmp_path: Path) -> None:
    """Every manager that is present must appear in the probed catalog.

    nvm 0.41.0 publishes no `NVM_VERSION=` variable, so a variable-grep probe silently
    reports nothing for it; the version has to come from the `nvm --version` command.
    """
    bash = shutil.which("bash")
    if bash is None or shutil.which("jq") is None:
        pytest.skip("describe needs bash and jq")

    sdkman = tmp_path / "sdkman"
    (sdkman / "var").mkdir(parents=True)
    (sdkman / "var" / "version").write_text("5.24.0\n")

    pyenv = tmp_path / "pyenv"
    (pyenv / "bin").mkdir(parents=True)
    pyenv_bin = pyenv / "bin" / "pyenv"
    pyenv_bin.write_text("#!/bin/sh\necho 'pyenv 2.6.30'\n")
    pyenv_bin.chmod(0o755)

    nvm = tmp_path / "nvm"
    nvm.mkdir()
    # Matches the real 0.41.0 layout: a version string appears only in the --version case.
    (nvm / "nvm.sh").write_text('case "$1" in "--version") echo 0.41.0 ;; esac\n')

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, output in (("nvm", "0.41.0"), ("pyenv", "pyenv 2.6.30")):
        stub = bindir / name
        stub.write_text(f"#!/bin/sh\necho '{output}'\n")
        stub.chmod(0o755)

    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "SDKMAN_DIR": str(sdkman),
        "PYENV_ROOT": str(pyenv),
        "NVM_DIR": str(nvm),
        "SEAMUS_TOOL_CATALOG": str(TOOL_CATALOG_JSON),
    }
    result = subprocess.run(
        [bash, str(RECONCILE_SCRIPT), "describe", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    managers = json.loads(result.stdout)["managers"]
    assert managers == {"sdkman": "5.24.0", "pyenv": "2.6.30", "nvm": "0.41.0"}
