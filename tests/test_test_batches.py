from __future__ import annotations

from pathlib import Path

from scripts.test_batches import (
    compute_suite_weights,
    discover_test_files,
    partition_batches,
)


def test_backend_batches_cover_all_backend_files_without_duplicates() -> None:
    files = discover_test_files("backend", root=Path("."))
    assert files
    assert all(not f.startswith("tests/e2e/") for f in files)
    assert all(not f.startswith("tests/benchmark/") for f in files)
    assert all(not f.startswith("tests/restart/") for f in files)

    weights = compute_suite_weights("backend", files, root=Path("."))
    batches = partition_batches(files, 8, weights)
    assert len(batches) == 8
    assert all(len(b) > 0 for b in batches)
    flattened = [f for b in batches for f in b]
    assert len(flattened) == len(files)
    assert sorted(flattened) == files


def test_e2e_batches_cover_all_e2e_files_without_duplicates() -> None:
    files = discover_test_files("e2e", root=Path("."))
    assert files
    assert all(f.startswith("tests/e2e/") for f in files)

    weights = compute_suite_weights("e2e", files, root=Path("."))
    batches = partition_batches(files, 6, weights)
    assert len(batches) == 6
    assert all(len(b) > 0 for b in batches)
    flattened = [f for b in batches for f in b]
    assert len(flattened) == len(files)
    assert sorted(flattened) == files
