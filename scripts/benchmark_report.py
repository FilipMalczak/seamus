"""Aggregate Seamus benchmark timing reports into a CSV statistics summary."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ScenarioStats:
    """Summary latency statistics (in milliseconds) for a (scenario, persistence_mode) pair."""

    samples: int
    min_ms: float
    max_ms: float
    avg_ms: float
    median_ms: float
    p90_ms: float


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Compute a percentile using linear interpolation on a pre-sorted sequence."""
    if not sorted_values:
        msg = "Cannot compute percentile of an empty sequence"
        raise ValueError(msg)
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(sorted_values[low])
    weight = rank - low
    return float(sorted_values[low] + weight * (sorted_values[high] - sorted_values[low]))


def compute_stats(samples: Sequence[float]) -> ScenarioStats:
    """Compute min, max, avg, median, and p90 from raw millisecond samples."""
    if not samples:
        msg = "Cannot compute stats from an empty sample list"
        raise ValueError(msg)
    ordered = sorted(float(v) for v in samples)
    return ScenarioStats(
        samples=len(ordered),
        min_ms=round(ordered[0], 3),
        max_ms=round(ordered[-1], 3),
        avg_ms=round(statistics.fmean(ordered), 3),
        median_ms=round(statistics.median(ordered), 3),
        p90_ms=round(percentile(ordered, 90.0), 3),
    )


def load_grouped_samples(paths: Sequence[Path]) -> dict[tuple[str, str], list[float]]:
    """Load timing reports and group samples by (scenario, persistence_mode)."""
    grouped: dict[tuple[str, str], list[float]] = {}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        mode = str(data.get("persistence_mode") or "unknown")
        scenarios = data.get("scenarios", {})
        if not isinstance(scenarios, dict):
            continue
        for scenario, durations in scenarios.items():
            if not isinstance(durations, list):
                continue
            bucket = grouped.setdefault((str(scenario), mode), [])
            bucket.extend(float(d) for d in durations)
    return grouped


def _delta_pct(current: float, baseline: float) -> float | str:
    """Return percentage change vs. baseline, or '' when baseline is zero."""
    if baseline == 0:
        return ""
    return round(((current - baseline) / baseline) * 100.0, 2)


def build_report_rows(
    current: dict[tuple[str, str], list[float]],
    baseline: dict[tuple[str, str], list[float]] | None = None,
) -> list[dict[str, str | int | float]]:
    """Build sorted CSV row dictionaries, optionally comparing against baseline."""
    rows: list[dict[str, str | int | float]] = []
    for scenario, mode in sorted(current.keys()):
        samples = current[(scenario, mode)]
        if not samples:
            continue
        stats = compute_stats(samples)
        row: dict[str, str | int | float] = {
            "scenario": scenario,
            "persistence_mode": mode,
            "samples": stats.samples,
            "min_ms": stats.min_ms,
            "max_ms": stats.max_ms,
            "avg_ms": stats.avg_ms,
            "median_ms": stats.median_ms,
            "p90_ms": stats.p90_ms,
        }
        if baseline is not None:
            base_samples = baseline.get((scenario, mode))
            if base_samples:
                base_stats = compute_stats(base_samples)
                row.update(
                    {
                        "baseline_samples": base_stats.samples,
                        "baseline_avg_ms": base_stats.avg_ms,
                        "avg_delta_ms": round(stats.avg_ms - base_stats.avg_ms, 3),
                        "avg_delta_pct": _delta_pct(stats.avg_ms, base_stats.avg_ms),
                        "baseline_p90_ms": base_stats.p90_ms,
                        "p90_delta_ms": round(stats.p90_ms - base_stats.p90_ms, 3),
                        "p90_delta_pct": _delta_pct(stats.p90_ms, base_stats.p90_ms),
                    }
                )
            else:
                row.update(
                    {
                        "baseline_samples": "",
                        "baseline_avg_ms": "",
                        "avg_delta_ms": "",
                        "avg_delta_pct": "",
                        "baseline_p90_ms": "",
                        "p90_delta_ms": "",
                        "p90_delta_pct": "",
                    }
                )
        rows.append(row)
    return rows


BASE_COLUMNS = [
    "scenario",
    "persistence_mode",
    "samples",
    "min_ms",
    "max_ms",
    "avg_ms",
    "median_ms",
    "p90_ms",
]

COMPARE_COLUMNS = [
    *BASE_COLUMNS,
    "baseline_samples",
    "baseline_avg_ms",
    "avg_delta_ms",
    "avg_delta_pct",
    "baseline_p90_ms",
    "p90_delta_ms",
    "p90_delta_pct",
]


def write_csv(
    rows: Sequence[dict[str, str | int | float]], *, include_baseline: bool, out: Path | None
) -> str:
    """Serialize rows to CSV and write to `out` (or stdout when `out` is None)."""
    fieldnames = COMPARE_COLUMNS if include_baseline else BASE_COLUMNS
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        return str(out)

    writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return "stdout"


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for aggregating Seamus benchmark JSON reports."""
    parser = argparse.ArgumentParser(
        description="Aggregate Seamus benchmark JSON timing reports into a CSV summary."
    )
    parser.add_argument(
        "reports",
        nargs="+",
        type=Path,
        help="Timing report JSON files to aggregate.",
    )
    parser.add_argument(
        "--baseline",
        nargs="+",
        type=Path,
        default=None,
        help="Optional baseline timing report JSON files to compare against.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write CSV output to this file instead of stdout.",
    )
    args = parser.parse_args(argv)

    current = load_grouped_samples(args.reports)
    baseline = load_grouped_samples(args.baseline) if args.baseline else None
    rows = build_report_rows(current, baseline)
    write_csv(rows, include_baseline=baseline is not None, out=args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
