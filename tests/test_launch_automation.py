"""Configuration tests for the containerised launch stack.

`REQ-010` specifies a one-command launch with a safe service restart and a
clean reset. The launch path is the first thing a new user touches, and a
broken compose topology is otherwise discovered only at first run.

These tests validate the *configuration* — the compose service graph, the
volume mounts, the health-check wiring, and the `run.sh` control flow — without
starting any container. They are deliberately static: they assert the shape of
the deployment, not the behaviour of a running stack.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
RUN_SH_PATH = REPO_ROOT / "run.sh"
TEST_SH_PATH = REPO_ROOT / "test.sh"
CI_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    """The parsed compose file."""
    with COMPOSE_PATH.open(encoding="utf-8") as handle:
        parsed = yaml.safe_load(handle)
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture(scope="module")
def services(compose: dict[str, Any]) -> dict[str, Any]:
    """The compose service definitions."""
    service_map = compose.get("services")
    assert isinstance(service_map, dict)
    return service_map


@pytest.fixture(scope="module")
def run_script() -> str:
    """The raw text of `run.sh`."""
    return RUN_SH_PATH.read_text(encoding="utf-8")


def test_compose_file_is_valid_yaml_with_services(compose: dict[str, Any]) -> None:
    """REQ-010: the compose file parses and declares a service graph."""
    assert "services" in compose
    assert compose["services"], "expected at least one service"


def test_compose_declares_the_expected_services(services: dict[str, Any]) -> None:
    """REQ-010: every service the product depends on is present."""
    expected = {
        "postgres",
        "gitea",
        "gitea-init",
        "openbao",
        "openbao-init",
        "openbao-db-init",
        "opensandbox",
        "sandbox-image",
        "ollama",
        "backend",
        "frontend",
    }
    assert expected <= set(services)


def test_backend_waits_for_its_dependencies_to_be_healthy(services: dict[str, Any]) -> None:
    """REQ-010: the backend must not start before its dependencies are ready."""
    depends_on = services["backend"].get("depends_on", {})

    assert depends_on["gitea"]["condition"] == "service_healthy"
    assert depends_on["gitea-init"]["condition"] == "service_completed_successfully"
    assert depends_on["openbao-init"]["condition"] == "service_completed_successfully"
    assert depends_on["opensandbox"]["condition"] == "service_healthy"
    assert depends_on["sandbox-image"]["condition"] == "service_completed_successfully"
    assert depends_on["ollama"]["condition"] == "service_healthy"


def test_frontend_waits_for_a_healthy_backend(services: dict[str, Any]) -> None:
    """REQ-010: the UI must not start before the API is serving."""
    depends_on = services["frontend"].get("depends_on", {})
    assert depends_on["backend"]["condition"] == "service_healthy"


def test_gitea_waits_for_postgres(services: dict[str, Any]) -> None:
    """REQ-010: Gitea must not start before its database is ready."""
    depends_on = services["gitea"].get("depends_on", {})
    assert depends_on["postgres"]["condition"] == "service_healthy"


def test_openbao_waits_for_its_database_initialisation(services: dict[str, Any]) -> None:
    """REQ-010: OpenBao must not start before its schema exists."""
    depends_on = services["openbao"].get("depends_on", {})
    assert depends_on["postgres"]["condition"] == "service_healthy"
    assert depends_on["openbao-db-init"]["condition"] == "service_completed_successfully"


def test_services_that_are_depended_on_declare_a_healthcheck(services: dict[str, Any]) -> None:
    """REQ-010: a `service_healthy` dependency is only meaningful with a healthcheck."""
    for name in ("postgres", "gitea", "ollama"):
        healthcheck = services[name].get("healthcheck")
        assert healthcheck is not None, f"{name} must declare a healthcheck"
        assert healthcheck.get("test"), f"{name} must declare a healthcheck command"


def test_backend_and_frontend_publish_their_expected_ports(services: dict[str, Any]) -> None:
    """REQ-010: the published ports are part of the launch contract."""
    assert "8000:8000" in services["backend"]["ports"]
    assert "3000:3000" in services["frontend"]["ports"]
    assert "3001:3000" in services["gitea"]["ports"]
    assert "8200:8200" in services["openbao"]["ports"]


def test_backend_mounts_the_workspace_and_secret_volumes(services: dict[str, Any]) -> None:
    """REQ-010: the backend needs the workspace volume and read-only secret mounts."""
    volumes = services["backend"]["volumes"]

    assert "backend-workspaces:/app/workspaces" in volumes
    assert "opensandbox-auth:/var/run/seamus-opensandbox:ro" in volumes
    assert "openbao-auth:/var/run/seamus-openbao:ro" in volumes


def test_backend_reads_the_env_file_without_interpolation(services: dict[str, Any]) -> None:
    """REQ-010: `${secret(...)}` references in `.env` must not be expanded by Compose."""
    env_file = services["backend"]["env_file"]
    assert isinstance(env_file, list)
    assert env_file[0]["path"] == ".env"
    assert env_file[0]["required"] is False
    assert env_file[0]["format"] == "raw"


def test_compose_declares_the_named_volumes(
    services: dict[str, Any], compose: dict[str, Any]
) -> None:
    """REQ-010: every referenced volume is declared."""
    volumes = compose.get("volumes", {})
    assert "postgres-data" in volumes
    assert "gitea-data" in volumes
    assert "backend-workspaces" in volumes
    assert "opensandbox-data" in volumes
    assert "opensandbox-auth" in volumes
    assert "openbao-auth" in volumes
    assert "ollama-data" in volumes


def test_workspace_volume_has_a_stable_name(
    services: dict[str, Any], compose: dict[str, Any]
) -> None:
    """REQ-010: the workspace volume is shared with the sandbox and must be stable."""
    assert compose["volumes"]["backend-workspaces"]["name"] == "seamus-workspaces"


def test_sandbox_image_is_built_from_the_sandbox_dockerfile(services: dict[str, Any]) -> None:
    """REQ-010: the sandbox image is a first-class build target."""
    build = services["sandbox-image"]["build"]
    assert build["dockerfile"] == "Dockerfile.sandbox"
    assert services["sandbox-image"]["image"] == "seamus-sandbox:latest"


def test_opensandbox_server_is_built_from_its_own_dockerfile(services: dict[str, Any]) -> None:
    """REQ-010: the sandbox server is built from the opensandbox context."""
    build = services["opensandbox"]["build"]
    assert build["context"] == "./opensandbox"
    assert build["dockerfile"] == "Dockerfile"


def test_run_script_is_executable_and_strict(run_script: str) -> None:
    """REQ-010: the launcher must fail fast on errors."""
    assert RUN_SH_PATH.exists()
    assert shutil.which("bash") is not None
    assert run_script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in run_script


def test_run_script_supports_restart_and_clean(run_script: str) -> None:
    """REQ-010: the documented `--restart` and `--clean` flags exist."""
    assert "-r|--restart" in run_script
    assert "-c|--clean" in run_script
    assert "-h|--help" in run_script


def test_run_script_clean_preserves_openbao_secrets(run_script: str) -> None:
    """REQ-010: a clean reset must not destroy the secrets vault."""
    clean_block = run_script.split('if [ "$CLEAN" = true ]', 1)[1].split("elif", 1)[0]

    assert "openbao-auth" not in clean_block
    assert "openbao-data" not in clean_block
    assert '"openbao"' not in clean_block
    # ...but Gitea, Seamus DB, sandbox containers, and workspace state are reset.
    assert "gitea-data" in clean_block
    assert "seamus-workspaces" in clean_block
    assert '"seamus"' in clean_block
    assert "name=^sandbox-" in clean_block


def test_run_script_restart_preserves_persistent_data(run_script: str) -> None:
    """REQ-010: a restart rebuilds application containers without wiping data."""
    restart_block = run_script.split('elif [ "$RESTART" = true ]', 1)[1].split("elif", 1)[0]

    assert (
        "docker compose up -d --build opensandbox sandbox-image backend frontend" in restart_block
    )
    assert "rm -f" not in restart_block
    assert "volume rm" not in restart_block


def test_run_script_waits_for_the_health_endpoints(run_script: str) -> None:
    """REQ-010: the launcher waits for the UI, the API, and Gitea."""
    assert "http://localhost:3000" in run_script
    assert "http://localhost:8000/health" in run_script
    assert "http://localhost:3001/api/v1/version" in run_script
    assert "Timed out waiting for Seamus services to become healthy." in run_script


def test_run_script_disables_compose_env_interpolation(run_script: str) -> None:
    """REQ-010: `${secret(...)}` in `.env` must survive Compose's own expansion."""
    assert 'export COMPOSE_ENV_FILES="${COMPOSE_ENV_FILES:-/dev/null}"' in run_script


def test_run_script_rejects_unknown_options(run_script: str) -> None:
    """REQ-010: an unknown flag must fail loudly rather than silently start the stack."""
    assert "Unknown option:" in run_script
    assert "exit 1" in run_script


def test_run_script_help_exits_successfully() -> None:
    """REQ-010: `--help` must not attempt to start anything."""
    result = subprocess.run(
        [str(RUN_SH_PATH), "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0
    assert "Usage:" in result.stdout
    assert "--restart" in result.stdout
    assert "--clean" in result.stdout


def test_run_script_rejects_unknown_flags() -> None:
    """REQ-010: an unknown flag must exit non-zero."""
    result = subprocess.run(
        [str(RUN_SH_PATH), "--not-a-flag"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 1
    assert "Unknown option" in result.stderr


def test_test_sh_help_displays_parallel_options() -> None:
    """test.sh --help must display usage and --parallel flag details."""
    result = subprocess.run(
        [str(TEST_SH_PATH), "--help"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )

    assert "--parallel true|false|N" in result.stdout
    assert "--backend" in result.stdout
    assert "--e2e" in result.stdout
    assert "--ui" in result.stdout
    assert "--static" in result.stdout
    assert "--docker" in result.stdout
    assert "--in-memory" in result.stdout


def test_test_sh_rejects_invalid_parallel_arguments() -> None:
    """test.sh must reject invalid --parallel arguments."""
    result = subprocess.run(
        [str(TEST_SH_PATH), "--parallel", "invalid-val"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 1
    assert "Invalid value for --parallel" in result.stderr

    missing_arg_result = subprocess.run(
        [str(TEST_SH_PATH), "--parallel"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert missing_arg_result.returncode == 1
    assert "--parallel requires an argument" in missing_arg_result.stderr


def test_test_sh_warns_when_parallel_used_with_ui_only(tmp_path: Path) -> None:
    """test.sh must warn and proceed when --parallel is used with only --ui."""
    import os

    fake_npm = tmp_path / "npm"
    fake_npm.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_npm.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env['PATH']}"

    result = subprocess.run(
        [str(TEST_SH_PATH), "--ui", "--parallel", "false"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )
    assert result.returncode == 0
    assert "Warning: --parallel has no effect" in result.stderr


def test_test_sh_parallel_flag_mapping(tmp_path: Path) -> None:
    """test.sh must map --parallel true/false/N to appropriate pytest xdist args."""
    import os

    fake_uv = tmp_path / "uv"
    fake_uv.write_text('#!/bin/sh\necho "pytest-args: $@"\nexit 0\n', encoding="utf-8")
    fake_uv.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env['PATH']}"

    # Default should map to -n auto
    default_res = subprocess.run(
        [str(TEST_SH_PATH), "--backend"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )
    assert default_res.returncode == 0
    assert "pytest-args: run pytest -n auto" in default_res.stdout

    # --parallel false should run sequentially with -n 0
    false_res = subprocess.run(
        [str(TEST_SH_PATH), "--backend", "--parallel", "false"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )
    assert false_res.returncode == 0
    assert "pytest-args: run pytest -n 0 --junitxml=" in false_res.stdout

    # --parallel N should pass -n N
    n_res = subprocess.run(
        [str(TEST_SH_PATH), "--backend", "--parallel=4"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )
    assert n_res.returncode == 0
    assert "pytest-args: run pytest -n 4" in n_res.stdout

    # --e2e should also honour --parallel false
    e2e_res = subprocess.run(
        [str(TEST_SH_PATH), "--e2e", "--parallel", "false"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )
    assert e2e_res.returncode == 0
    assert "pytest-args: run pytest tests/e2e --e2e -n 0" in e2e_res.stdout


def test_test_sh_static_runs_backend_and_frontend_analysis(tmp_path: Path) -> None:
    """REQ-002 / INV-002: --static must run every backend and frontend analyzer."""
    import os

    fake_uv = tmp_path / "uv"
    fake_uv.write_text('#!/bin/sh\necho "uv: $@"\nexit 0\n', encoding="utf-8")
    fake_uv.chmod(0o755)

    fake_npm = tmp_path / "npm"
    fake_npm.write_text('#!/bin/sh\necho "npm(cwd=$PWD): $@"\nexit 0\n', encoding="utf-8")
    fake_npm.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env['PATH']}"

    result = subprocess.run(
        [str(TEST_SH_PATH), "--static"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )

    assert result.returncode == 0
    assert "uv: run ruff format --check" in result.stdout
    assert "uv: run ruff check" in result.stdout
    assert "uv: run mypy" in result.stdout
    assert f"npm(cwd={REPO_ROOT / 'ui'}): run build" in result.stdout
    # --static is a selection flag, so it must not fall back to the default backend suite.
    assert "uv: run pytest" not in result.stdout


def test_test_sh_static_composes_with_dynamic_suites(tmp_path: Path) -> None:
    """--static must combine with other suite flags rather than replace them."""
    import os

    fake_uv = tmp_path / "uv"
    fake_uv.write_text('#!/bin/sh\necho "uv: $@"\nexit 0\n', encoding="utf-8")
    fake_uv.chmod(0o755)

    fake_npm = tmp_path / "npm"
    fake_npm.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_npm.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env['PATH']}"

    result = subprocess.run(
        [str(TEST_SH_PATH), "--static", "--backend", "--parallel", "false"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )

    assert result.returncode == 0
    assert "uv: run mypy" in result.stdout
    assert "uv: run pytest -n 0 --junitxml=" in result.stdout


def test_ci_workflow_runs_the_python_and_frontend_suites() -> None:
    """REQ-028: CI must exercise both the Python and the frontend suites."""
    workflow = CI_PATH.read_text(encoding="utf-8")

    assert "./test.sh --backend --docker --parallel false" in workflow
    assert "./test.sh --backend --in-memory --parallel true" in workflow
    assert "./test.sh --ui" in workflow


def test_ci_workflow_runs_the_end_to_end_suite() -> None:
    """REQ-052: the deterministic end-to-end suite must run in CI."""
    workflow = CI_PATH.read_text(encoding="utf-8")

    assert "./test.sh --e2e --docker --parallel false" in workflow
    assert "./test.sh --restart" in workflow


def test_pyproject_and_uv_lock_require_python_312() -> None:
    """REQ-001 / INV-001: Python >=3.12 and synchronized uv lockfile in project and CI."""
    import tomllib

    pyproject_path = REPO_ROOT / "pyproject.toml"
    uv_lock_path = REPO_ROOT / "uv.lock"
    assert pyproject_path.is_file()
    assert uv_lock_path.is_file()
    assert uv_lock_path.stat().st_size > 0

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    requires_python = pyproject["project"]["requires-python"]
    assert ">=3.12" in requires_python

    workflow = CI_PATH.read_text(encoding="utf-8")
    assert "uv python install 3.12" in workflow
    assert "uv sync --frozen" in workflow


def test_ci_workflow_runs_static_verification_checks() -> None:
    """REQ-002 / INV-002: CI must enforce backend and frontend static analysis via test.sh."""
    workflow = CI_PATH.read_text(encoding="utf-8")

    assert "./test.sh --static" in workflow
    assert "./test.sh --backend" in workflow

    script = TEST_SH_PATH.read_text(encoding="utf-8")
    assert "ruff format --check" in script
    assert "ruff check" in script
    assert "mypy" in script
    assert "npm run build" in script


def test_ci_workflow_gates_duplicate_push_runs() -> None:
    """REQ-028: a push covered by an open pull request must not run a second pipeline."""
    with CI_PATH.open(encoding="utf-8") as handle:
        workflow = yaml.safe_load(handle)

    # PyYAML resolves the `on:` key to the boolean True.
    triggers = workflow.get("on") or workflow.get(True)
    assert "push" in triggers
    assert "pull_request" in triggers

    assert workflow["permissions"]["pull-requests"] == "read"

    gate = workflow["jobs"]["gate"]
    assert gate["outputs"]["should_run"] == "${{ steps.resolve.outputs.should_run }}"
    assert gate["permissions"]["pull-requests"] == "read"
    (step,) = gate["steps"]
    assert step["id"] == "resolve"
    assert "gh pr list" in step["run"]

    gated = {
        "static",
        "frontend",
        "test-docker",
        "report-docker",
        "test-in-memory",
        "test-e2e",
        "report-e2e",
        "test-restart",
    }
    assert set(workflow["jobs"]) == gated | {"gate"}
    for name in sorted(gated):
        job = workflow["jobs"][name]
        needs = job["needs"]
        needs = [needs] if isinstance(needs, str) else needs
        assert "gate" in needs, f"{name} does not depend on the gate job"
        assert "needs.gate.outputs.should_run" in job["if"], f"{name} ignores the gate decision"


def _ci_gate_script() -> str:
    """The decision script run by the CI `gate` job."""
    with CI_PATH.open(encoding="utf-8") as handle:
        workflow = yaml.safe_load(handle)
    (step,) = workflow["jobs"]["gate"]["steps"]
    script = step["run"]
    assert isinstance(script, str)
    return script


def _run_ci_gate(
    tmp_path: Path,
    *,
    event_name: str,
    branch: str,
    open_pull_requests: int,
    default_branch: str = "master",
    gh_exit_code: int = 0,
) -> tuple[int, dict[str, str], list[str]]:
    """Run the gate script against a stub `gh`, returning its exit code, outputs, and gh args."""
    args_log = tmp_path / "gh-args.log"
    args_log.unlink(missing_ok=True)
    stub_gh = tmp_path / "gh"
    stub_gh.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" >> "$STUB_GH_ARGS"\n'
        'printf "%s\\n" "$STUB_GH_COUNT"\n'
        'exit "$STUB_GH_EXIT"\n',
        encoding="utf-8",
    )
    stub_gh.chmod(0o755)

    output_path = tmp_path / "github-output"
    output_path.write_text("", encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{tmp_path}:{env['PATH']}",
            "GITHUB_OUTPUT": str(output_path),
            "EVENT_NAME": event_name,
            "BRANCH": branch,
            "DEFAULT_BRANCH": default_branch,
            "REPOSITORY": "example/seamus",
            "STUB_GH_ARGS": str(args_log),
            "STUB_GH_COUNT": str(open_pull_requests),
            "STUB_GH_EXIT": str(gh_exit_code),
        }
    )

    result = subprocess.run(
        ["/bin/sh", "-c", _ci_gate_script()],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
    )

    outputs = {}
    for line in output_path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        outputs[key] = value

    gh_args = args_log.read_text(encoding="utf-8").split() if args_log.exists() else []

    assert result.returncode == 0
    return result.returncode, outputs, gh_args


def test_ci_gate_script_skips_pushes_covered_by_an_open_pull_request(tmp_path: Path) -> None:
    """REQ-028: the gate keeps push runs without a pull request and skips covered ones."""
    _, outputs, gh_args = _run_ci_gate(
        tmp_path, event_name="push", branch="feature-x", open_pull_requests=0
    )
    assert outputs["should_run"] == "true"
    assert "--head" in gh_args
    assert "feature-x" in gh_args

    _, outputs, _ = _run_ci_gate(
        tmp_path, event_name="push", branch="feature-x", open_pull_requests=2
    )
    assert outputs["should_run"] == "false"

    _, outputs, gh_args = _run_ci_gate(
        tmp_path, event_name="pull_request", branch="feature-x", open_pull_requests=2
    )
    assert outputs["should_run"] == "true"
    assert gh_args == []

    _, outputs, _ = _run_ci_gate(tmp_path, event_name="push", branch="master", open_pull_requests=1)
    assert outputs["should_run"] == "true"

    _, outputs, _ = _run_ci_gate(
        tmp_path,
        event_name="push",
        branch="feature-x",
        open_pull_requests=0,
        gh_exit_code=1,
    )
    assert outputs["should_run"] == "true"


def test_test_sh_static_fails_when_a_linter_fails(tmp_path: Path) -> None:
    """test.sh --static must propagate a failing linter's exit code."""
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        '#!/bin/sh\nif [ "$1" = "run" ] && [ "$2" = "ruff" ] && [ "$3" = "check" ]; then\n'
        "  exit 1\nfi\nexit 0\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)

    fake_npm = tmp_path / "npm"
    fake_npm.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_npm.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env['PATH']}"

    result = subprocess.run(
        [str(TEST_SH_PATH), "--static"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env,
    )

    assert result.returncode == 1


def test_knowledge_and_decisions_exist_and_use_relative_links() -> None:
    """REQ-003 / INV-003: required knowledge docs exist and Markdown links are relative."""
    knowledge_dir = REPO_ROOT / "knowledge"
    decisions_dir = REPO_ROOT / "decisions"
    assert decisions_dir.is_dir()

    required_knowledge = (
        "vocabulary.md",
        "requirements.md",
        "invariants.md",
        "architecture.md",
        "abstractions.md",
        "conventions.md",
        "backlog.md",
    )
    for filename in required_knowledge:
        assert (knowledge_dir / filename).is_file(), f"Missing knowledge/{filename}"

    for directory in (knowledge_dir, decisions_dir):
        for md_file in sorted(directory.glob("*.md")):
            content = md_file.read_text(encoding="utf-8")
            for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", content):
                assert not target.startswith(("/", "file://")), (
                    f"{md_file.relative_to(REPO_ROOT)} contains non-relative link: {target}"
                )
