# 0075: Benchmark Suite & Timing Report Aggregator

## Context

Optimization work (such as [0074-persistence-performance-and-wal](./0074-persistence-performance-and-wal.md)) requires an objective, repeatable way to measure Seamus system overhead across commits without LLM inference latency or container spin-up noise dominating the numbers.

## Decision

1. **Isolated Benchmark Suite (`--benchmark`)**:
   - Benchmark scenarios live under `tests/benchmark/` with the `@pytest.mark.benchmark` marker and are deselected by default in `tests/conftest.py` so regular test runs (`--backend`, `--e2e`, `--all`) are unaffected.
   - `./test.sh --benchmark` runs the suite **sequentially by default** (avoiding `pytest-xdist` CPU contention across workers) and supports `--docker` (full Postgres/Gitea/outbox persistence), `--in-memory` (pure harness/FastAPI/SQLite overhead), and `--repeat N` (`SEAMUS_BENCHMARK_REPEAT`) for multi-sample runs.
   - All scenarios use the `steerable` inference provider and `StubSandboxBackend`, measuring only the system interaction window via `time.perf_counter()` with minimal assertions.

2. **Timestamped, Mode-Tagged JSON Reports**:
   - Each benchmark session writes a JSON report to `.benchmarks/bench-<YYYYMMDDTHHMMSSZ>-<persistence_mode>-<git_short_sha>.json` containing run metadata (`persistence_mode`, `hostname`, `load_avg_before`, `load_avg_after`, `git_commit`, `git_branch`, `timestamp_utc`) and per-scenario `duration_ms` lists.
   - `.benchmarks/` is listed in `.gitignore` so report files are never committed.

3. **CSV Statistics, Historical Comparison & CI/CD Integration (`scripts/benchmark_report.py`, `.github/workflows/ci.yml`)**:
   - Aggregates any list of timing report JSON files, strictly grouping by `(scenario, persistence_mode)` so `docker` and `in-memory` measurements are never mixed.
   - Computes `samples`, `min_ms`, `max_ms`, `avg_ms`, `median_ms`, and `p90_ms` per `(scenario, persistence_mode)` pair, with an optional `--baseline` flag to emit delta columns against earlier commits.
   - A dedicated `benchmark` job in `.github/workflows/ci.yml` runs 25 iterations of `--in-memory` and 3 iterations of `--docker`, generates per-mode CSV reports (passing `--baseline benchmarks/baseline/*.json` automatically whenever baseline JSON files are committed in `benchmarks/baseline/`), and publishes all JSON and CSV reports as the `benchmark-reports` GitHub Actions artifact.

