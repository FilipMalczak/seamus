# Seamus

[![CI](https://github.com/FilipMalczak/seamus/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/FilipMalczak/seamus/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/FilipMalczak/seamus)](LICENSE)
[![Success stories](https://img.shields.io/github/issues-search/FilipMalczak/seamus?query=is%3Apr%20is%3Amerged%20label%3Aseamus%20-label%3Afailure&label=success%20stories)](https://github.com/FilipMalczak/seamus/pulls?q=is%3Apr+label%3Aseamus+is%3Amerged+-label%3Afailure)

A deep agent harness that I fully own and can customize.

Seamus runs LLM agents in disposable sandbox containers, records their work in Git, and gates real changes behind a Discuss → Make → Execute plan workflow. It is self-hosted: the whole stack runs on your machine.

> Success story: a task that was integrated into Seamus while also being developed by an agent driven via Seamus.

## Quick start

```bash
cp .env.template .env
./run.sh                # builds and starts the stack, opens http://localhost:3000
```

Then configure everything else in the UI: inference provider and API key (Settings → Credentials), agents, skills, and the rest. Environment variables are only needed for infrastructure and bootstrap; see [FEATURES.md → Configuration & Reference](./FEATURES.md#configuration--reference) if you need them.

| Requirement | Needed for |
| :--- | :--- |
| Linux | Supported platform (macOS and Windows are tracked as technical debt) |
| Docker with Compose v2 | Running the stack (`./run.sh`, `docker compose`) |
| Python 3.12+ and [uv](https://docs.astral.sh/uv/) | Local backend development and tests |
| Node.js 20+ and npm | Local frontend development and UI tests |

## Concepts

| Term | Meaning |
| :--- | :--- |
| **Agent** | A configured identity (persona, model, tools, daemons). Owns a Gitea organization. |
| **Session** | One user intent. Owns its own Git repository and Sync PR. |
| **Attempt** | A runtime attempt inside a session (initial, retry, reconfigure, recovery). |
| **Thread** | A segment of a session in one mode or phase (`chat`, `plan/discuss`, `plan/make`, `plan/execute`). |

Full feature list: [FEATURES.md](./FEATURES.md). Architectural decisions: [decisions/](./decisions/). Durable implementation knowledge: [knowledge/](./knowledge/).

## Services

| Service | Host port | Role |
| :--- | :---: | :--- |
| `frontend` | 3000 | React SPA behind Nginx |
| `backend` | 8000 | FastAPI agent runtime, Swagger UI at `/docs` |
| `gitea` | 3001 | Git server: agent orgs, session repos, Sync PRs |
| `openbao` | 8200 | Secrets vault (KV v2) |
| `opensandbox` | internal 8080 | Container lifecycle for agent sandboxes |
| `postgres` | internal 5432 | Backing database for Gitea and OpenBao |
| `ollama` | internal 11434 | Optional local inference |

## Running

### Option 1: Stack script (recommended)

```bash
./run.sh             # start or reuse the stack and open the UI
./run.sh --restart   # rebuild application containers, keep data (-r)
./run.sh --clean     # reset Gitea, Seamus DB, workspaces, sandbox state; keep OpenBao secrets and Ollama models (-c)
./run.sh --help      # usage (-h)
```

Full behaviour of each flag: [FEATURES.md → Configuration & Reference](./FEATURES.md#configuration--reference).

### Option 2: Docker Compose

```bash
docker compose up -d --build     # all services, detached
docker compose down              # stop, keep volumes
docker compose down -v           # stop and delete volumes
```

### Option 3: Local development (backend and UI on the host)

```bash
# Infrastructure the backend depends on
docker compose up -d postgres gitea gitea-init openbao openbao-init openbao-db-init seamus-db-init sandbox-image opensandbox

# Backend (terminal 1)
cp .env.template .env
uv sync
uv run uvicorn seamus.server.app:create_app --factory --reload --host 127.0.0.1 --port 8000

# Frontend (terminal 2), proxies /api and /health to 127.0.0.1:8000
cd ui && npm install && npm run dev
```

### Option 4: Single process (serve built UI from the backend)

```bash
cd ui && npm install && npm run build && cd ..
uv run uvicorn seamus.server.app:create_app --factory --host 0.0.0.0 --port 8000
```

Then open http://localhost:8000.

## Testing

```bash
./test.sh                        # backend tests, Docker persistence, parallel (default)
./test.sh --backend --in-memory  # backend tests without container Gitea
./test.sh --e2e                  # end-to-end tests
./test.sh --ui                   # frontend React tests
./test.sh --static               # ruff format/check, mypy, TypeScript build and typecheck
./test.sh --restart              # container lifecycle and restartability suite
./test.sh --benchmark --repeat 3 # performance benchmarks
./test.sh --all                  # backend, e2e, ui, plus restart unless --in-memory
./test.sh --help                 # all flags
```

`./test.sh --static` is the single static-verification entrypoint; CI calls it. To auto-fix Python formatting and lint findings:

```bash
uv run ruff format .
uv run ruff check --fix .
```

Test-runner details (persistence modes, parallelism, worker counts) live in [FEATURES.md](./FEATURES.md#configuration--reference).

## Configuration

| Where | What it holds |
| :--- | :--- |
| [`.env.template`](./.env.template) | Commonly used environment variables. Not exhaustive. |
| [`src/seamus/config/models.py`](./src/seamus/config/models.py) | Agent, inference, daemon, health, and budget configuration models |
| [`src/seamus/config/settings.py`](./src/seamus/config/settings.py) | Runtime settings |
| [`docker-compose.yml`](./docker-compose.yml) | Service topology, ports, and per-service environment |
| [FEATURES.md → Configuration & Reference](./FEATURES.md#configuration--reference) | Summary of the flags, environment variables, and config fields above |

If the summary disagrees with the code, the code wins.

## Repository layout

```
.
├── AGENTS.md            # Working rules for agents and contributors
├── FEATURES.md          # Feature reference and configuration summary
├── decisions/           # Append-only architectural decision records
├── knowledge/           # Durable implementation knowledge and backlog
├── benchmarks/          # Benchmark baselines
├── examples/steerable/  # Scripted steerable-model scenarios for manual testing
├── openbao/             # Vault init and entrypoint scripts
├── opensandbox/         # Sandbox image and OpenSandbox configuration
├── scripts/             # State dump/restore, benchmark and report tools
├── src/seamus/          # Python backend
│   ├── config/  credentials/  domain/  export/  forges/  git/
│   ├── harness/  ops/  persistence/  providers/  server/  skills/
│   ├── vault/  telemetry.py
├── tests/               # Python tests (unit, integration, e2e, benchmark, restart)
├── ui/                  # React 19 + TypeScript + Vite frontend
│   ├── src/api/  src/components/  src/hooks/  src/utils/
│   └── tests/
├── docker-compose.yml   # Service topology
├── run.sh               # Stack launcher
├── test.sh              # Test and static-analysis runner
├── Dockerfile           # Backend image
└── pyproject.toml       # Python project, Ruff, mypy, pytest configuration
```

## Working with agents

Agents operate on Seamus sessions through a Git-backed workspace (`/workspace`) and optional mounted repositories (`/projects/<name>`). Skill discovery, checkpointing, and Git credential handling are documented in [FEATURES.md](./FEATURES.md).
