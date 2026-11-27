"""Crash-safe atomic file persistence helpers using write-fsync-replace."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

TEMP_FILE_MARKER = ".seamus-tmp."


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> Path:
    """Write text atomically to path via a sibling temp file, fsync, and os.replace.

    Because os.replace swaps the directory entry onto a fresh inode instead of
    truncating the existing inode in place (O_TRUNC), concurrent readers such as
    ``git add`` / ``git commit`` holding ``mmap()`` mappings never receive SIGBUS,
    and abrupt process termination (SIGKILL / power loss) never leaves truncated or
    partially written files at ``path``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = (
        f".{path.name}{TEMP_FILE_MARKER}{os.getpid()}.{threading.get_ident()}.{uuid4().hex[:8]}"
    )
    tmp_path = path.parent / tmp_name
    try:
        with tmp_path.open("w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def atomic_write_json(path: Path, data: Any, *, indent: int | None = 2) -> Path:
    """Serialize data as JSON and write it atomically to path."""
    serialized = json.dumps(data, indent=indent)
    return atomic_write_text(path, serialized, encoding="utf-8")


def sweep_temp_files(root_dir: Path) -> int:
    """Remove any orphaned atomic-write temp files left behind by abrupt crashes."""
    if not root_dir.exists():
        return 0
    removed = 0
    try:
        for candidate in root_dir.rglob(f"*{TEMP_FILE_MARKER}*"):
            if not candidate.is_file():
                continue
            try:
                candidate.unlink(missing_ok=True)
                removed += 1
            except OSError as exc:
                logger.debug("Failed to remove orphaned temp file %s: %s", candidate, exc)
    except Exception as exc:
        logger.debug("Error sweeping orphaned temp files in %s: %s", root_dir, exc)
    if removed > 0:
        logger.info("Swept %d orphaned atomic temp files across %s", removed, root_dir)
    return removed
