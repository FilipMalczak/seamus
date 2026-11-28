"""Unit tests for the benchmark collector and CSV report aggregator."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from scripts.benchmark_report import (
    build_report_rows,
    compute_stats,
    load_grouped_samples,
    main,
)
from tests.benchmark.conftest import BenchmarkCollector


def _write_report(path: Path, mode: str, scenarios: dict[str, list[float]]) -> Path:
    payload = {
        "timestamp_utc": "2026-11-28T13:00:00+00:00",
        "git_commit": "abc1234",
        "git_branch": "0075-benchmark-suite",
        "persistence_mode": mode,
        "python_version": "3.12.0",
        "platform": "Linux",
        "scenarios": scenarios,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_compute_stats_calculates_min_max_avg_median_p90() -> None:
    """Verify summary statistics including linear-interpolated p90."""
    stats = compute_stats([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0])
    assert stats.samples == 10
    assert stats.min_ms == 10.0
    assert stats.max_ms == 100.0
    assert stats.avg_ms == 55.0
    assert stats.median_ms == 55.0
    assert stats.p90_ms == 91.0


def test_docker_and_in_memory_are_aggregated_separately(tmp_path: Path) -> None:
    """Reports from docker and in-memory must never be mixed in statistics."""
    r1 = _write_report(tmp_path / "r1.json", "docker", {"03_single_turn_chat": [100.0, 120.0]})
    r2 = _write_report(tmp_path / "r2.json", "in-memory", {"03_single_turn_chat": [10.0, 20.0]})
    r3 = _write_report(tmp_path / "r3.json", "docker", {"03_single_turn_chat": [140.0]})

    grouped = load_grouped_samples([r1, r2, r3])
    rows = build_report_rows(grouped)
    assert len(rows) == 2

    by_mode = {row["persistence_mode"]: row for row in rows}
    assert by_mode["docker"]["samples"] == 3
    assert by_mode["docker"]["avg_ms"] == 120.0
    assert by_mode["in-memory"]["samples"] == 2
    assert by_mode["in-memory"]["avg_ms"] == 15.0


def test_baseline_comparison_csv_output(tmp_path: Path) -> None:
    """Verify --baseline compares matching (scenario, persistence_mode) pairs and writes CSV."""
    base_docker = _write_report(tmp_path / "base_d.json", "docker", {"02_tree": [100.0, 100.0]})
    curr_docker = _write_report(tmp_path / "curr_d.json", "docker", {"02_tree": [80.0, 80.0]})
    curr_mem = _write_report(tmp_path / "curr_m.json", "in-memory", {"02_tree": [12.0]})
    out_csv = tmp_path / "summary.csv"

    rc = main([str(curr_docker), str(curr_mem), "--baseline", str(base_docker), "-o", str(out_csv)])
    assert rc == 0

    with out_csv.open(encoding="utf-8") as fh:
        parsed = list(csv.DictReader(fh))

    assert len(parsed) == 2
    docker_row = next(r for r in parsed if r["persistence_mode"] == "docker")
    mem_row = next(r for r in parsed if r["persistence_mode"] == "in-memory")

    assert float(docker_row["baseline_avg_ms"]) == 100.0
    assert float(docker_row["avg_delta_ms"]) == -20.0
    assert float(docker_row["avg_delta_pct"]) == -20.0
    assert mem_row["baseline_avg_ms"] == ""


def test_benchmark_collector_emits_hostname_and_load_averages(tmp_path: Path) -> None:
    """Verify BenchmarkCollector includes hostname and before/after 1m/5m/15m load averages."""
    collector = BenchmarkCollector(persistence_mode="in-memory", output_dir=tmp_path)
    with collector.measure("03_single_turn_chat"):
        pass

    report_path = collector.write_report()
    assert report_path is not None
    assert "-in-memory-" in report_path.name

    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert isinstance(data["hostname"], str) and data["hostname"]
    for key in ("load_avg_before", "load_avg_after"):
        load = data[key]
        assert isinstance(load, dict)
        assert set(load.keys()) == {"1m", "5m", "15m"}
        assert all(isinstance(v, float) for v in load.values())
