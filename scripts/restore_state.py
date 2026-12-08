#!/usr/bin/env python3
"""Restore a Seamus installation from a state archive.

Runs under a plain interpreter: only the standard library and `src/seamus/ops` are imported.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from seamus.ops.restore import (  # noqa: E402
    RestoreOptions,
    RestoreRefused,
    restore_state,
)
from seamus.ops.state_archive import (  # noqa: E402
    DEFAULT_HELPER_IMAGE,
    StateArchiveError,
    SubprocessRunner,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Restore the Seamus databases and Gitea data volume from a state archive. "
            "Replaces existing data; --force is required."
        ),
    )
    parser.add_argument("archive", type=Path, help="State archive produced by dump_state.py")
    parser.add_argument("--project", default=None, help="Docker Compose project name override")
    parser.add_argument(
        "--project-dir", type=Path, default=Path("."), help="Seamus checkout (default: .)"
    )
    parser.add_argument(
        "--compose-file",
        action="append",
        default=None,
        metavar="PATH",
        help="Compose file to use; repeat for overlays (default: docker-compose.yml)",
    )
    parser.add_argument(
        "--git-mismatch",
        choices=("warn", "checkout"),
        default="warn",
        help=(
            "What to do when the Seamus clone is not at the archived commit: warn and "
            "continue, or detach it at that commit (default: warn)"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Acknowledge that existing databases and the Gitea volume are replaced",
    )
    parser.add_argument(
        "--no-restart", action="store_true", help="Leave gitea and the backend stopped"
    )
    parser.add_argument(
        "--helper-image",
        default=DEFAULT_HELPER_IMAGE,
        help=f"Container image used to untar the Gitea volume (default: {DEFAULT_HELPER_IMAGE})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    compose_files = args.compose_file or ["docker-compose.yml"]
    options = RestoreOptions(
        archive=args.archive,
        project_dir=args.project_dir,
        compose_files=tuple(Path(path) for path in compose_files),
        project=args.project,
        git_mismatch=args.git_mismatch,
        force=bool(args.force),
        restart=not args.no_restart,
        helper_image=str(args.helper_image),
    )
    try:
        report = restore_state(
            SubprocessRunner(),
            options,
            progress=lambda msg: print(f"[restore] {msg}", file=sys.stderr, flush=True),
        )
    except RestoreRefused as error:
        print(str(error), file=sys.stderr)
        return 2
    except StateArchiveError as error:
        print(f"restore failed: {error}", file=sys.stderr)
        return 1

    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if report.hard_failures:
        for failure in report.hard_failures:
            print(f"error: {failure}", file=sys.stderr)
        print("Restore completed with verification failures.", file=sys.stderr)
        return 1

    manifest = report.manifest
    print(f"Restored state from {options.archive}")
    print(
        f"  project={manifest.compose_project} repos={len(manifest.repos)} "
        f"users={len(manifest.users)} orgs={len(manifest.orgs)} "
        f"seamus_commit={manifest.seamus_repo.commit[:12]}"
    )
    print(
        "Not restored (out of scope): " + ", ".join(manifest.excluded) + "; recreate them "
        "separately."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
