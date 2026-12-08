#!/usr/bin/env python3
"""Dump a whole Seamus installation into one portable state archive.

Runs under a plain interpreter: only the standard library and `src/seamus/ops` are imported.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from seamus.ops.dump import DumpOptions, default_output, dump_state  # noqa: E402
from seamus.ops.state_archive import (  # noqa: E402
    DEFAULT_HELPER_IMAGE,
    StateArchiveError,
    SubprocessRunner,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dump the Seamus databases and Gitea data volume into one archive.",
        epilog=(
            "Vault secrets (the openbao database and volume), seamus-workspaces, "
            "ollama-data, OpenSandbox volumes, and .env are never archived."
        ),
    )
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
        "--output", type=Path, default=None, help="Archive path (default: derived filename)"
    )
    parser.add_argument(
        "--stop-gitea",
        action="store_true",
        help="Also stop Gitea while copying (slower, but a fully quiescent copy)",
    )
    parser.add_argument("--no-restart", action="store_true", help="Leave stopped services stopped")
    parser.add_argument(
        "--helper-image",
        default=DEFAULT_HELPER_IMAGE,
        help=f"Container image used to tar the Gitea volume (default: {DEFAULT_HELPER_IMAGE})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    compose_files = args.compose_file or ["docker-compose.yml"]
    output: Path = args.output or default_output(args.project)
    options = DumpOptions(
        output=output,
        project_dir=args.project_dir,
        compose_files=tuple(Path(path) for path in compose_files),
        project=args.project,
        stop_gitea=bool(args.stop_gitea),
        restart=not args.no_restart,
        helper_image=str(args.helper_image),
    )
    try:
        result = dump_state(
            SubprocessRunner(),
            options,
            progress=lambda msg: print(f"[dump] {msg}", file=sys.stderr, flush=True),
        )
    except StateArchiveError as error:
        print(f"dump failed: {error}", file=sys.stderr)
        return 2 if "refusing" in str(error) else 1

    manifest = result.manifest
    for warning in manifest.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(f"State archive written to {result.archive}")
    print(
        f"  project={manifest.compose_project} repos={len(manifest.repos)} "
        f"users={len(manifest.users)} orgs={len(manifest.orgs)} "
        f"seamus_commit={manifest.seamus_repo.commit[:12]}"
    )
    print("Excluded by design: " + ", ".join(manifest.excluded) + " (see FEATURES.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
