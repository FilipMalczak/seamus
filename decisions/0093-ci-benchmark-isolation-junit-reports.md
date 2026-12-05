# 0093: Isolate Benchmarks and Publish JUnit Test Results

## Status

Accepted

## Context

The correctness workflow ran benchmarks on every push and pull request, including expensive repeat runs that do not belong in pull-request feedback. Meanwhile, `test.sh` did not emit machine-readable reports, preventing CI from publishing per-suite test results as GitHub checks or retaining them as artifacts.

## Decision

1. Keep correctness and static jobs in `.github/workflows/ci.yml`, retaining push and pull-request triggers and existing cancellation behavior. Remove benchmark execution from that workflow.
2. Run benchmarks in `.github/workflows/benchmarks.yml` only for pushes to `master`. Use independent in-memory and Docker jobs with 120-minute timeouts, existing 25x and 3x repetitions, and sequential execution. Do not configure run cancellation, so a newer push cannot cancel an in-progress benchmark. Upload each mode's JSON and CSV results and summarize available CSV files.
3. Emit JUnit XML for backend, E2E, and UI test-runner suites, and provide suite-level JUnit cases for each static command and restart suite execution. Normalize Node's flat `<testsuites>` output into a suite-nested JUnit document so GitHub's report parser counts frontend cases. Reports live in ignored `test-results/`; failed suites retain their reports and nonzero status.
4. Publish available JUnit reports as GitHub checks and upload them as artifacts from CI jobs, including on failure. The restartability report has one testcase per driver scenario, passing only when its completion marker is emitted, with unreached scenarios marked skipped after an earlier failure. Grant the workflow checks-write permission needed by the reporter.

## Consequences

### Positive
- Pull requests and normal correctness runs no longer wait on or depend on performance benchmarks.
- Benchmark workloads can run to completion on the default branch without canceling prior in-progress runs.
- CI exposes per-suite outcomes and preserves detailed XML reports for download.

### Trade-offs
- Master pushes consume separate benchmark workflow capacity and can queue independently.
- Static and restart reporting records each top-level command/suite as a JUnit testcase rather than fabricating granular subtest cases.
- GitHub check publication requires a third-party test reporter and `checks: write` permission.
