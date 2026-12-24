"""Partition backend and e2e test files into balanced CI runner batches."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Measured per-file CPU weights (seconds) from CI/local JUnit reports so heavy
# modules are spread across separate runners. Unlisted files receive the suite
# default weight and are still deterministically assigned to a batch.
BACKEND_WEIGHTS: dict[str, float] = {
    "tests/test_git_shim_and_push.py": 82.0,
    "tests/test_workspace.py": 77.0,
    "tests/test_git_lock_recovery.py": 19.0,
    "tests/test_external_repos.py": 18.0,
    "tests/test_server.py": 16.0,
    "tests/test_sql_persistence.py": 11.0,
    "tests/test_state_archive.py": 10.0,
    "tests/test_supervision.py": 9.0,
    "tests/test_session_branching_and_lifecycle.py": 8.0,
    "tests/test_session_pause.py": 7.5,
    "tests/test_storage_split_and_dedup.py": 7.0,
    "tests/test_steerable.py": 7.0,
    "tests/test_inspector.py": 6.5,
    "tests/test_telemetry.py": 6.5,
    "tests/test_persistence_client.py": 6.0,
    "tests/test_metadata_comments.py": 5.0,
    "tests/test_sandbox_toolchains.py": 5.0,
    "tests/test_runner.py": 5.0,
    "tests/test_launch_automation.py": 5.0,
    "tests/test_archive.py": 5.0,
    "tests/test_artifacts.py": 5.0,
    "tests/test_session_moves.py": 4.5,
    "tests/test_state_restore.py": 3.5,
    "tests/test_session_messages_api.py": 3.5,
    "tests/test_todos.py": 3.5,
    "tests/test_session_health.py": 3.0,
    "tests/test_chat_supervision.py": 3.0,
    "tests/test_forges_and_prs.py": 6.0,
    "tests/test_restartability.py": 6.0,
}

E2E_WEIGHTS: dict[str, float] = {
    "tests/e2e/test_session_lifecycle.py": 199.0,
    "tests/e2e/test_autocontinue_daemon.py": 189.0,
    "tests/e2e/test_inference_history.py": 138.0,
    "tests/e2e/test_harness_tools.py": 130.0,
    "tests/e2e/test_session_health_e2e.py": 98.0,
    "tests/e2e/test_artifact_routes.py": 91.0,
    "tests/e2e/test_workspace_and_skills.py": 89.0,
    "tests/e2e/test_plan_lifecycle.py": 86.0,
    "tests/e2e/test_threads.py": 86.0,
    "tests/e2e/test_capability_gating.py": 75.0,
    "tests/e2e/test_agent_lifecycle.py": 73.0,
    "tests/e2e/test_agents.py": 64.0,
    "tests/e2e/test_a2ui_validation.py": 61.0,
    "tests/e2e/test_inspector_and_steerable.py": 59.0,
    "tests/e2e/test_sync_pr_lifecycle.py": 56.0,
    "tests/e2e/test_prompt_composition.py": 54.0,
    "tests/e2e/test_vault.py": 52.0,
    "tests/e2e/test_config_settings_system.py": 48.0,
    "tests/e2e/test_steerable_conversation.py": 48.0,
    "tests/e2e/test_restartability_e2e.py": 44.0,
    "tests/e2e/test_external_repos.py": 42.0,
    "tests/e2e/test_error_diagnostics.py": 40.0,
    "tests/e2e/test_web_search_tools.py": 39.0,
    "tests/e2e/test_terminal_stream.py": 39.0,
    "tests/e2e/test_daemon_naming.py": 37.0,
    "tests/e2e/test_telemetry_and_timestamps.py": 26.0,
    "tests/e2e/test_session_pause.py": 18.0,
    "tests/e2e/test_pagination_and_virtualization.py": 11.0,
    "tests/e2e/test_usage_tracking.py": 8.0,
}

DEFAULT_WEIGHTS: dict[str, float] = {
    "backend": 3.0,
    "e2e": 50.0,
}


def discover_test_files(suite: str, root: Path = Path(".")) -> list[str]:
    """Return sorted relative POSIX paths of all test files for the given suite."""
    if suite == "e2e":
        e2e_dir = root / "tests" / "e2e"
        if not e2e_dir.exists():
            return []
        return sorted(p.relative_to(root).as_posix() for p in e2e_dir.rglob("test_*.py"))

    if suite == "backend":
        tests_dir = root / "tests"
        if not tests_dir.exists():
            return []
        excluded = {"e2e", "benchmark", "restart"}
        files: list[str] = []
        for path in tests_dir.rglob("test_*.py"):
            rel = path.relative_to(root)
            if any(part in excluded for part in rel.parts):
                continue
            files.append(rel.as_posix())
        return sorted(files)

    raise ValueError(f"Unknown suite: {suite!r}")


def partition_batches(
    files: list[str],
    total: int,
    weights: dict[str, float],
    default_weight: float,
) -> list[list[str]]:
    """Assign files to ``total`` batches using longest-processing-time-first packing."""
    if total < 1:
        raise ValueError("total must be >= 1")
    buckets: list[tuple[float, int, list[str]]] = [(0.0, idx, []) for idx in range(total)]
    ordered = sorted(files, key=lambda f: (-weights.get(f, default_weight), f))
    for path in ordered:
        buckets.sort(key=lambda item: (item[0], item[1]))
        current_weight, idx, bucket_files = buckets[0]
        buckets[0] = (
            current_weight + weights.get(path, default_weight),
            idx,
            [*bucket_files, path],
        )
    buckets.sort(key=lambda item: item[1])
    return [sorted(bucket_files) for _, _, bucket_files in buckets]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("backend", "e2e"), required=True)
    parser.add_argument("--batch", type=int, required=True)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--newline", action="store_true")
    args = parser.parse_args()

    if not (0 <= args.batch < args.total):
        parser.error(f"--batch must be in [0, {args.total - 1}]")

    files = discover_test_files(args.suite, root=args.root)
    weights = BACKEND_WEIGHTS if args.suite == "backend" else E2E_WEIGHTS
    batches = partition_batches(files, args.total, weights, DEFAULT_WEIGHTS[args.suite])
    selected = batches[args.batch]
    sep = "\n" if args.newline else " "
    if selected:
        print(sep.join(selected))
    return 0


if __name__ == "__main__":
    sys.exit(main())
