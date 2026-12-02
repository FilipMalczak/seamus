# 0084. Unified `test.sh --static` Mode and CI Delegation

Date: 2026-12-02

## Status

Accepted

## Context

Static verification was split across two places that had to be kept in sync by hand:

- `.github/workflows/ci.yml` invoked `uv run ruff format --check`, `uv run ruff check`, and `uv run mypy` as three separate steps in `lint-and-typecheck`, and `npm run build` (which is `tsc -b && vite build`) as a step in `frontend`.
- `./test.sh` covered every dynamic suite (`--backend`, `--e2e`, `--ui`, `--restart`, `--benchmark`) but had no equivalent for static analysis, so a developer verifying locally had to remember four unrelated commands, and the exact command set was duplicated between local workflow and CI.

Duplication is the problem: adding or reordering a linter required editing CI, the `README`, and the developer's own habits independently, and a local run could silently diverge from the CI gate. [REQ-002](../knowledge/requirements.md#req-002-rigorous-code-quality--static-verification) and [INV-002](../knowledge/invariants.md#inv-002-zero-tooling-check-failures) already require that no task completes while any of these checks fail, so the entrypoint that enforces them should be the same one that runs the tests.

## Decision

1. **`./test.sh --static` runs the full static gate**:
   - Backend: `uv run ruff format --check`, `uv run ruff check`, `uv run mypy`.
   - Frontend: `npm run build` from `ui/`, which is `tsc -b && vite build` and therefore covers both the TypeScript typecheck and the production bundle compilation.
   - The backend checks run first so a formatting or typing failure fails fast before the slower bundle build.

2. **`--static` is a first-class selection flag, not part of `--all`**:
   - It sets `ANY_SELECTED`, so `./test.sh --static` does not fall back to the default `--backend` suite.
   - `--all` keeps its existing meaning (the dynamic suites: `--backend`, `--e2e`, `--ui`, and `--restart` when Docker is available). Folding static analysis into `--all` would silently change the runtime and dependency footprint of an existing, widely used flag.
   - `--static` composes with the other suite flags, so `./test.sh --static --backend` runs both.

3. **CI delegates instead of re-implementing**:
   - The `lint-and-typecheck` job is replaced by a `static` job that installs uv, Python 3.12, Node 22, `uv sync --frozen`, and `npm ci`, then runs a single step: `./test.sh --static`.
   - The `frontend` job keeps `npm ci` and `./test.sh --ui` but drops its own `npm run build` step, because the build now belongs to the static gate and would otherwise run twice.
   - Job count stays at eight, so the topology documented in [REQ-028](../knowledge/requirements.md#req-028-automated-continuous-integration-via-github-actions) is preserved.

## Consequences

### Positive
- One command reproduces the entire CI static gate locally, so a green local run implies a green CI static job.
- Adding, removing, or reordering a linter is a single edit in `test.sh`; CI picks it up automatically.
- The frontend bundle is built exactly once per CI run instead of in both the static and frontend jobs.

### Negative / Trade-offs
- The `static` job now needs both a Python and a Node toolchain, so it is slower than the previous Python-only `lint-and-typecheck` job. The work is unchanged in total, only co-located.
- `--static` requires `ui/node_modules` (via `npm ci`/`npm install`) even for a backend-only change, because the frontend typecheck is part of the gate.
