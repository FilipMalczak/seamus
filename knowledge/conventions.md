# Conventions

Project-specific implementation, tooling, and development conventions not fully enforced by tooling.

## Python Standards
- Python 3.12+ language features (e.g., standard generic type annotations, pattern matching where appropriate).
- Avoid suppression of linter (`# noqa`) or type-checker (`# type: ignore`) warnings without explicit, documented rationale.
- Line length: 100 characters (enforced by `ruff`).

## REST API Conventions
- Base path prefix is `/api/v-alpha/`.
- Paths accept both UUID strings and slug names for identifiers `<A>`, `<S>`, and `<T>`.
- Slugs match `^[a-z0-9]+(?:-[a-z0-9]+)*$` and are unique within their parent scope.
- Entity configuration updates are performed via `POST` sending the full updated object to the entity route (`POST .../config-template`, `POST .../agent/<A>`, `POST .../session/<S>`, `POST .../thread/<T>`). Passing `null` explicitly clears optional fields. Targeted live controls use `PATCH` (`PATCH .../inspector/tools`, `PATCH .../steerable/{instance_id}/strategy`) and `PUT` (`PUT .../steerable/{instance_id}/responses`).
- A route that collects an agent's sessions as a *list* lives at the plural `.../agent/<A>/sessions/<action>` path (`POST .../sessions/order`), because `.../session/<S>` already captures the singular segment. Collection mutations answer `204 No Content`.
- Cross-entity ownership changes never ride on the ordinary entity-update route. Moving a session between agents is `POST .../agent/<A>/session/<S>/move` with a `{target_agent_id}` body, and the ownership rewrite happens only in the dedicated repository helper (see [INV-091](./invariants.md#inv-091-session-ownership-is-a-single-replicated-fact)).
- HTTP `DELETE` is restricted strictly to Agent (`DELETE .../agent/<A>`) and Session (`DELETE .../agent/<A>/session/<S>`) lifecycle hard deletion (gated in the Web UI by `SystemSettings.enable_delete`), plus deletion of a single user-authored thread comment (`DELETE .../thread/<T>/comments/<C>` and `DELETE .../session/<S>/comments/<C>`); all other resources prohibit `DELETE` ([INV-007](./invariants.md#inv-007-scoped-resource-deletion-invariant)).
- User-only metadata and inline comments are mutated through `PATCH .../metadata` and `GET/POST/PATCH/DELETE .../comments`; they are never part of an entity's `POST` replacement object, because they are not configuration ([INV-094](./invariants.md#inv-094-metadata-and-comments-are-user-only-never-agent-visible)).
- User chat input is dispatched via `POST .../session/<S>/input`. If the session agent is not in the `AWAITING_USER` state, return HTTP 409 Conflict.
- Session thread shortcut `GET .../session/<S>/thread` redirects with `307 Temporary Redirect` to the active open thread `.../thread/<T_open>`.
- Thread message streaming `GET .../thread/<T>` uses `text/event-stream` (SSE), first replaying past events from memory and then streaming live AG-UI events.

## Frontend & UI Conventions
- Single-page application housed under `ui/` using React 19, TypeScript, and Vite.
- All backend communication routed through `/api/v-alpha/` and `/health`.
- Tree hierarchy reflects Agent $\to$ Session $\to$ Thread containment.
- In-browser JSON config editor provides raw JSON inspection and modification, formatting, and syntax validation before sending full-object updates.
- Real-time event consumption uses standard SSE, gracefully handling past event replay and live event broadcast.

## UI Design Rules
- `./design.md` is the durable UI rulebook (`UI-001`…). New and changed UI complies with the rule covering its surface; a change that must break a rule needs a decision entry, and a surface that is non-compliant but out of scope is recorded in `./backlog.md`.
- Branch names are rendered through the shared `BranchName` component (`ui/src/components/BranchName.tsx`), which pairs the `GitBranch` icon and monospace token with the copy quick action ([UI-001](./design.md#ui-001-branch-names)).
- Styling uses semantic area classes in `ui/src/App.css` and `:root` tokens; the UI ships no utility CSS framework.

## Container Orchestration & Launch Conventions
- Docker Compose defines `backend` (FastAPI), `frontend` (Nginx), `opensandbox` (local OpenSandbox lifecycle server with `/var/run/docker.sock` mounted), `sandbox-image` (first-party `seamus-sandbox:latest` builder), `gitea` (Git persistence service on port 3001) + `gitea-init`, `postgres` (backing Gitea, OpenBao, and Seamus's operational SQL tier via `DATABASE_URL`) + `seamus-db-init` + `openbao-db-init`, `openbao` (self-unsealing KV v2 secrets vault via `openbao/entrypoint.sh`) + `openbao-init`, and `ollama` (local model provider in CPU mode).
- `./run.sh` provides 1-click startup and opens UI in the default browser.
- `./run.sh --restart` (`-r`) rebuilds application container images (`opensandbox`, `sandbox-image`, `backend`, `frontend`) and recreates running application containers to apply code updates while preserving infrastructure containers (`postgres`, `gitea`, `openbao`, `ollama`) and persistent data volumes.
- `./run.sh --clean` (`-c`) removes `frontend`, `backend`, `opensandbox`, `gitea`, `gitea-init`, and orphaned `sandbox-*` containers, purges Gitea/workspace/OpenSandbox volumes (`gitea-data`, `seamus-workspaces`, `opensandbox-data`, `opensandbox-auth`), and drops all tables/sequences in both the Gitea (`gitea`) and Seamus (`seamus`) Postgres databases, while preserving `postgres-data` (specifically the `openbao` database), `openbao-auth`, and `ollama-data`.
- OpenSandbox API authentication is autogenerated and managed internally by the runtime (`/var/run/seamus-opensandbox/api_key` or `.seamus/opensandbox/api_key`) and must never be exposed in `.env.template` or user-facing APIs.
- Sandbox toolchain edits start from `opensandbox/toolchains.json`: it pins the manager versions and the Java/Python/Node defaults, is consumed at image build time by `seamus-toolchains ensure` (which the build then re-checks with `verify`), and is regenerated into `/etc/seamus-sandbox.json`. `ToolchainManifest` defaults and `test_toolchains_json_matches_model_defaults` must stay in lockstep with it, and the image `ENV PATH` must equal `SANDBOX_PATH` verbatim (`test_dockerfile_path_matches_harness_constant`). Never add a native `git` client or apt `python3*`/`nodejs`/`npm` package back to the image; managers must be installed from archives or release scripts rather than checkouts.
- Operator tooling under `src/seamus/ops/` and `scripts/` is strictly standard-library only and must not import the FastAPI application, Pydantic, or SQLAlchemy, so `python3 scripts/dump_state.py`/`restore_state.py` run under a plain interpreter. These tools discover the target installation through `docker compose ... config --format json`, run every external process through the injectable `CommandRunner` seam (`SubprocessRunner` in production, `FakeCommandRunner` in tests) rather than `subprocess` directly, and force `COMPOSE_ENV_FILES=/dev/null` on compose invocations so ambient `.env` files cannot retarget them. They must never archive the OpenBao database or volume, `seamus-workspaces`, `ollama-data`, OpenSandbox volumes, or `.env`.

## Persistence & Ownership Conventions
- When any code path changes an entity's owning agent, it must rewrite **every** facet in one transaction: the SQL row, the workspace path, the Gitea organization of each repository, the sandbox subPath, the usage-ledger rows, `git_sync_state`, and any pending `git_outbox` payload that embeds `agent_id`/`repo_path`. An outbox payload that still names the old agent will happily push to the wrong organization later, so payload rewriting is not optional ([INV-091](./invariants.md#inv-091-session-ownership-is-a-single-replicated-fact)).
- `upsert_session()` writes ownership and ordering columns only when the caller explicitly supplies them; routine checkpoint traffic must never resurrect an old `agent_id` or reset a user-chosen `position` ([INV-092](./invariants.md#inv-092-ordering-participation-and-reorder-exactness)).
- Per-agent cost aggregation must derive the agent from `sessions.agent_id` at query time rather than trusting `llm_usage.agent_id` alone, so spend follows the session even if a row is stale.


## Git and Workflow Conventions
- Feature branches formatted as `NNNN-short-task-description` branched from `master`.
- Numbering checked against decisions and local/remote branches.
- Commits require explicit user instruction or authorization in approved plan.
- All production and `./knowledge/` modifications staged prior to review.
- In agent repositories, commits are strictly partitioned by prefix: `config:` for agent/session configuration updates on `agent/config/**`, `checkpoint:` for automated checkpoint workspace commits on `data/` and `agent/state/**`, and `state:` for turn-completion thread event updates.

## Event & Stream Handling Conventions
- Every AG-UI consumer (backend aggregation, coalescing, persistence, checkpoint rewind, and the `useThreadStream` reducer) must classify an event's subagent lane (`subagent_run_id` / `subagentRunId`) **before** any last-message or `message_id` fallback. Lane traffic is appended to its `ToolCallRecord.subagent.parts` and must never reach parent text, `activeToolGroupId`, `sawTextInRun`, naming, or exchange accounting ([0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md), [INV-083](./invariants.md#inv-083-subagent-lane-isolation-attribution-fidelity-and-persistence-neutrality)).
- Read wire casing defensively: live SSE is camelCase (`EventEncoder`), REST `/messages` and persisted events are snake_case, so consumers accept both spellings. Treat `SUBAGENT_FINISHED.result` and `SUBAGENT_ERROR.message` as the only terminal payload fields, and correlate terminals by lane id alone — `SUBAGENT_FINISHED` / `SUBAGENT_ERROR` carry no `parent_tool_call_id`.
- Never derive subagent history from `MESSAGES_SNAPSHOT`; Seamus sends no message echo, so snapshots drop subagent messages after the first turn. The persisted event log is the single source of truth.
- Background daemon LLM calls (`invoke_daemon`) routinely run inside LangGraph middleware hooks. They must be invoked through `_ainvoke_isolated` in `harness/daemons/engine.py`, which clears `var_child_runnable_config` and passes empty callbacks; otherwise the daemon inherits the outer `astream_events` handler and its output leaks into the session's agent stream.
- Daemon answers are surfaced only through `Runner._emit_daemon_answer(...)` at the call site, which builds `system`-role events with `metadata.daemon` via `harness/daemon_messages.py`. Never route daemon output through inherited callbacks, never reuse `assistant` or `user` roles, and never add a text prefix: origin is structural ([0113-daemon-answer-bubbles.md](../decisions/0113-daemon-answer-bubbles.md), [INV-089](./invariants.md#inv-089-daemon-answer-single-bubble-boundary-and-presentation-only-visibility)).
- Toggles that only affect presentation (`showSubagents`, `showDaemons`, `showReasoning`, `showToolCalls`) gate rendering inside components. They must never be passed into `extractBubblesFromMessages`, `_extract_typed_bubbles`, or `computeCompactGaps`, so bubble counts and hidden-content pixel traces stay invariant.

## Testing Conventions
- Pytest test files named `test_*.py` located under `tests/`.
- Test observable behaviors and edge cases rather than private implementation details.
- Avoid external network calls during unit and integration test runs by using test doubles or mock run providers.
- E2E `make_session` disables Chat supervision by default (`chat_supervision=False`) because the scripted steerable daemons have no queued responses; tests that exercise it opt in with `chat_supervision=True` and script `chat_prompt_prep` / `chat_supervisor` daemon instances. Tests asserting the git author fallback must isolate git config (`GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`).
- Test suite execution is driven by `./test.sh` (`--backend`, `--e2e`, `--ui`, `--restart`, `--benchmark`, `--static`, `--repeat N`, `--all`).
- Static verification is driven by `./test.sh --static`, which runs `uv run ruff format --check`, `uv run ruff check`, `uv run mypy`, and `npm run build` (`tsc -b && vite build`) in `ui/`. It is a selection flag independent of `--all`, which remains limited to the dynamic suites.
- Python test suites parallelize by default via `pytest-xdist` (`--parallel true`, mapping to `-n auto`). Local debugging or sequential trace inspection uses `--parallel false` (omitting `-n`), and custom worker concurrency uses `--parallel N` (mapping to `-n N`).
- Containerized persistence execution uses an ephemeral, dedicated Gitea container (`tests/conftest.py`) with SQLite and dynamic port assignment, completely shielding the live development stack (`http://localhost:3001`, `.seamus/workspaces`) from test pollution and coordinating across parallel workers via file locking and cached runtime detection.
- Logfire test assertions use `TestExporter` and `SimpleSpanProcessor` with `send_to_logfire=False`.
- Frontend builds verified with `npm run build` in `ui/`.
- End-to-end tests live under `tests/e2e/` and drive the real harness stack over the public HTTP API. Only two substitutions are permitted: the live inference provider (replaced by the `steerable` scripted provider) and the OpenSandbox container (replaced by the in-process host-filesystem stub in `tests/e2e/stub_sandbox.py`). No API key, network access, or live container may be required.
- End-to-end tests are organised around user-observable behaviour (conversation streaming, plan and artifact lifecycles, session termination, branching, mode switching, thread acceptance, Sync PR lifecycle, inspector reporting, telemetry span hierarchy), not around line coverage.
- A specified-but-unimplemented behaviour is recorded as a non-strict `xfail` test whose reason names the backlog entry tracking it. Existing tests are never weakened or removed to accommodate a gap.
- Frontend component tests live under `ui/tests/` and run on Node's native test runner (`npm test`). They load real production components from `ui/src` (bundled with esbuild) and assert on rendered output, so a test can never drift from the implementation. `npm run test:junit` uses the same test selection with Node's JUnit reporter for `test.sh --ui`; `test.sh` normalizes the emitted XML into a suite-nested JUnit document for GitHub reporting.

## Continuous Integration Conventions
- Correctness CI is maintained under `.github/workflows/ci.yml`; it triggers on `push` and `pull_request` across all branches with `concurrency` cancellation of prior in-flight correctness runs (`cancel-in-progress: true`). A leading `gate` job (`permissions: pull-requests: read`) keeps a single authoritative run per commit: `pull_request` events and pushes to the default branch always run, while a push to any other branch is skipped when the GitHub API reports an open pull request for that branch, since the `pull_request` run already covers the commit. The probe fails open (warning plus run) so an API outage cannot leave code unverified. A pull request opened after its push run has already started may therefore produce one overlapping push run that the gate could not have cancelled; that is accepted. The six correctness jobs declare `needs: gate` and only run when the gate allows them.
- `static` runs on `ubuntu-latest` with Python 3.12 and Node 22, installs via `uv sync --frozen` and `npm ci`, then executes `./test.sh --static` for backend formatting, linting, type checking, and frontend production build. Static analysis stays delegated to the script ([0084-unified-static-checks.md](../decisions/0084-unified-static-checks.md)).
- The `frontend`, `test-docker`, `test-in-memory`, `test-e2e`, and `test-restart` jobs run their corresponding `./test.sh` suite selections on Linux; Python tests retain their existing parallel arguments and restart tests use an isolated Docker Compose stack.
- Backend, E2E, UI, static, and restart suite selections emit JUnit XML under ignored `test-results/`. CI publishes available reports as GitHub checks and uploads them as artifacts even when the suite step fails. Static checks emit one testcase per command; restartability emits one testcase per recovery scenario, marking unreached scenarios skipped after an earlier failure.
- Benchmarks are maintained separately under `.github/workflows/benchmarks.yml` and run only on pushes to `master`. Docker and in-memory modes are independent jobs, retain the 3x and 25x repeat counts and sequential execution, and each has a 120-minute timeout. Do not add cancellation concurrency to the benchmark workflow; each master push should be allowed to finish. JSON and CSV outputs are retained as artifacts and summarized by a downstream job.
- Cross-platform macOS and Windows runner support is deferred and tracked as technical debt.
- Package publishing and deployment stages are omitted.

## Telemetry & Tracing Conventions
- Use `f"agent {agent_identifier}"`, `f"session {session_identifier}"`, and `f"thread {thread_identifier}"` for span naming so spans are immediately distinguishable in traces.
- Spans must include entity IDs, names, and operational attributes (`agent_id`, `session_id`, `thread_id`, `model`, `run_id`).
- Standard logfire scrubbing callback must preserve Seamus domain `session` attributes while redacting secrets.

## Cross-References
- [0001-project-initialization.md](../decisions/0001-project-initialization.md)
- [0002-SUPERSEDED-harness-server-mvp.md](../decisions/0002-SUPERSEDED-harness-server-mvp.md)
- [0003-SUPERSEDED-react-web-ui.md](../decisions/0003-SUPERSEDED-react-web-ui.md)
- [0004-inline-tree-editing-session-status.md](../decisions/0004-inline-tree-editing-session-status.md)
- [0005-logfire-integration.md](../decisions/0005-logfire-integration.md)
- [0006-external-system-links.md](../decisions/0006-external-system-links.md)
- [0007-agui-reasoning-and-trace-messages.md](../decisions/0007-agui-reasoning-and-trace-messages.md)
- [0008-SUPERSEDED-git-persistence.md](../decisions/0008-SUPERSEDED-git-persistence.md)
- [0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md](../decisions/0010-SUPERSEDED-opensandbox-filesystem-sandboxing.md)
- [0017-dedicated-test-gitea.md](../decisions/0017-dedicated-test-gitea.md)
- [0023-github-actions-ci-pipeline.md](../decisions/0023-github-actions-ci-pipeline.md)
- [0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md](../decisions/0031-SUPERSEDED-migrate-a2ui-to-adaptive-cards.md)
- [0034-SUPERSEDED-mature-a2ui-artifacts-model.md](../decisions/0034-SUPERSEDED-mature-a2ui-artifacts-model.md)
- [0057-e2e-test-suite.md](../decisions/0057-e2e-test-suite.md)
- [0082-composer-auto-grow-textarea.md](../decisions/0082-composer-auto-grow-textarea.md)
- [0084-unified-static-checks.md](../decisions/0084-unified-static-checks.md)
- [0091-sandbox-toolchain-images.md](../decisions/0091-sandbox-toolchain-images.md)
- [0098-state-dump-and-restore.md](../decisions/0098-state-dump-and-restore.md)
- [0103-subagent-visibility.md](../decisions/0103-subagent-visibility.md)
- [0115-session-movability-and-manual-ordering.md](../decisions/0115-session-movability-and-manual-ordering.md)
- [0119-ui-design-rules-and-branch-name-copy.md](../decisions/0119-ui-design-rules-and-branch-name-copy.md)
- [artifacts.md](./artifacts.md)
- [design.md](./design.md)
- [abstractions.md](./abstractions.md)
- [backlog.md](./backlog.md)
- [invariants.md](./invariants.md)
