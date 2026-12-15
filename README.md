# Seamus

[![CI](https://github.com/FilipMalczak/seamus/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/FilipMalczak/seamus/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/FilipMalczak/seamus)](LICENSE)
[![Success stories](https://img.shields.io/github/issues-search/FilipMalczak/seamus?query=is%3Apr%20is%3Amerged%20label%3Aseamus%20-label%3Afailure&label=success%20stories)](https://github.com/FilipMalczak/seamus/pulls?q=is%3Apr+label%3Aseamus+is%3Amerged+-label%3Afailure)

A deep agent harness that I fully own and can customize.

> Success story is a task that was integrated into Seamus while also being developed by an agent driven via Seamus.

## Prerequisites

- **Operating System**: Linux (primary and required; macOS and Windows compatibility is tracked as technical debt).
- **Python**: 3.12+
- **uv**: Fast Python package and environment manager
- **Node.js**: v20+ and npm (for frontend development)
- **Docker & Docker Compose**: Required for containerized multi-service deployment (PostgreSQL, Gitea, OpenSandbox, backend, and frontend) and for the 1-click launch script (`./run.sh`).

---

## Running Seamus

Seamus comprises a full agent execution and management stack:
- **FastAPI Backend**: DeepAgent runtime, AG-UI event streaming (`/api/v-alpha/`), Git-backed workspace persistence, and OpenSandbox execution manager.
- **React Frontend**: Single-page UI with tree navigation (agents, sessions, threads), interactive markdown rendering, collapsible reasoning/tool traces, and configuration modals.
- **OpenSandbox**: Isolated Linux container environment for sandboxed command and filesystem operations.
- **Gitea & PostgreSQL**: Version-controlled Git repository service maintaining commit logs, branches, and audit histories for all agents and sessions.

### Option 1: 1-Click Launch Script (`./run.sh`)

Ensure the entire application stack is running and open it in your default browser:

```bash
# Ensure services are up and open browser
./run.sh

# Rebuild and restart application containers while preserving data
./run.sh --restart
# or: ./run.sh -r

# Full clean start: wipe all containers, volumes, and workspace storage
./run.sh --clean
# or: ./run.sh -c

# Show usage and available flags
./run.sh --help
# or: ./run.sh -h
```

#### Script Flags & Behavior

- **Default (`./run.sh`)**:
  - Checks whether the UI (`http://localhost:3000`), backend health endpoint (`http://localhost:8000/health`), and Gitea health endpoint (`http://localhost:3001/api/v1/version`) are all running and responsive.
  - **Already running**: No-op container rebuild; immediately opens `http://localhost:3000` in your default browser.
  - **Not running or degraded**: Starts all stack services (`postgres`, `gitea`, `gitea-init`, `opensandbox`, `backend`, `frontend`) in background detached mode with image rebuilding via `docker compose up -d --build`.
  - Polls health checks until all services are healthy (up to a 60-second timeout).
  - Ensures the default Gitea administrator user (`seamus`) exists.
  - Opens `http://localhost:3000` in the system default browser (supporting Linux `xdg-open` / `sensible-browser`, macOS `open`, and Windows/WSL `powershell.exe` / `cmd.exe`).

- **Restart (`-r`, `--restart`)**:
  - Rebuilds and recreates only the application containers for which Seamus owns the Docker image (`backend`, `frontend`, `opensandbox`, `sandbox-image`) via `docker compose up -d --build opensandbox sandbox-image backend frontend`.
  - Updates application code changes immediately while preserving all persistent data volumes and infrastructure services (`gitea`, `postgres`).
  - Waits for service health checks and opens the UI in your browser.

- **Clean (`-c`, `--clean`)**:
  - Performs a reset to a fresh state while preserving OpenBao secrets and downloaded Ollama models.
  - Stops and removes application/Gitea containers (`frontend`, `backend`, `opensandbox`, `gitea`, `gitea-init`) and orphaned `sandbox-*` containers, and removes `gitea-data`, `seamus-workspaces`, `opensandbox-data`, and `opensandbox-auth` volumes.
  - Drops all tables and sequences in both the `gitea` and `seamus` PostgreSQL databases while keeping the `openbao` database, `openbao-auth`, and `ollama-data` intact.
  - Deletes local filesystem clone directories (`${SEAMUS_WORKSPACE_DIR:-.seamus/workspaces}`) and runtime auth state (`.seamus/opensandbox`).
  - Rebuilds and launches all services from scratch (`docker compose up -d --build`).
  - Waits for health checks, provisions the default Gitea admin user, and opens the UI in your browser.

- **Help (`-h`, `--help`)**:
  - Prints command usage instructions and option descriptions, then exits immediately.

### Option 2: Multi-Service Docker Compose

Run all services in containers:

```bash
# Build and start all services in the foreground
docker compose up --build

# Or run in the background (detached)
docker compose up -d --build

# Stop running services
docker compose down

# Stop running services and remove persistent data volumes
docker compose down -v
```

**Service Endpoints:**
- **Frontend (UI)**: [http://localhost:3000](http://localhost:3000)
- **Backend API & Swagger Docs**: [http://localhost:8000/docs](http://localhost:8000/docs)
- **Backend Health Check**: [http://localhost:8000/health](http://localhost:8000/health)
- **Gitea Web Interface & Git Server**: [http://localhost:3001](http://localhost:3001) (default admin: `seamus` / `seamus-password-123`)
- **OpenSandbox**: Internal port `8080` (managed by the backend via shared auth key)
- **PostgreSQL**: Internal port `5432` (database backing Gitea)

### Option 3: Local Development (Side-by-Side)

When developing the backend or frontend locally without containerizing them:

1. **Start backing infrastructure (PostgreSQL, Gitea, OpenSandbox):**
   ```bash
   docker compose up -d postgres gitea gitea-init opensandbox
   ```

2. **Configure environment variables:**
   ```bash
   cp .env.template .env
   # Edit .env with your OPENROUTER_API_KEY, LOGFIRE_TOKEN, etc.
   ```

3. **Terminal 1 — Backend Server:**
   ```bash
   # Synchronize Python virtual environment
   uv sync

   # Run FastAPI backend with live reload
   uv run uvicorn seamus.server.app:create_app --factory --reload --host 127.0.0.1 --port 8000
   ```

4. **Terminal 2 — React Frontend:**
   ```bash
   cd ui
   npm install
   npm run dev
   ```

   The Vite dev server will start at [http://localhost:3000](http://localhost:3000) and automatically proxy all `/api` and `/health` requests to `http://127.0.0.1:8000`.

### Option 4: Unified Production Serving (Single Process)

The backend server is configured to serve the compiled React SPA directly at root `/`:

```bash
# 1. Compile React production bundle
cd ui && npm install && npm run build && cd ..

# 2. Run backend (serves both API and UI static assets)
uv run uvicorn seamus.server.app:create_app --factory --host 0.0.0.0 --port 8000
```

Navigate to [http://localhost:8000](http://localhost:8000) to view the application.

---

## Agent Skills (Anthropic Skills)

Seamus supports modular agent skills following the [Anthropic Agent Skills standard](https://docs.langchain.com/oss/python/deepagents/skills) via LangChain's DeepAgents `SkillsMiddleware`. Skills package instructions, workflows, and tools into directories containing a `SKILL.md` file with YAML frontmatter.

### Agent-Level Skills (Recommended)

Store session-specific skills inside the agent's Git-tracked repository under:
```
<workspace>/data/.skills/<skill-name>/SKILL.md
```
Inside the isolated sandbox container, this directory is accessible at `/workspace/.skills`. Agent-level skills are automatically versioned, committed to Git branches, pushed to Gitea, and preserved with complete session provenance.

### Project-Level Skills

When external repositories are mounted under `/projects/{name}`, skills placed in `<project>/skills` or `<project>/.skills` are automatically discovered and loaded into the agent's environment.

### System-Wide Skills (Disrecommended)

System-wide skill directories can be configured in system settings (`/settings` API) and are mounted live into the agent's sandbox container as read-only volumes (`readOnly=True`).

> [!WARNING]
> ### System-Level Skills are DISRECOMMENDED and Subject to Removal
> System-level skills allow mounting external host directories directly into agent sandboxes outside Git versioning and provenance tracking. This directly conflicts with Seamus's core design tenets of **heavy isolation, reproducible state, and Git-backed provenance**.
>
> System-level skills are provided strictly as an escape hatch for local development and rapid experimentation, but they are **strongly disrecommended** and subject to future deprecation and removal. Always prefer agent-level skills stored in `<workspace>/data/.skills/`.

---

## Mounted External Git Repositories (`/projects`)

Seamus supports mounting an arbitrary number of external Git repositories into an agent's sandbox container under `/projects/{name}`. This allows agents to inspect, develop, test, and commit code directly on existing repositories without treating them as part of the agent's internal workspace repository.

### Workspace vs. Projects Layout

- `/workspace`: The agent's dedicated operational workspace, backed by `agent-{agent_id}` in Gitea. Holds agent deliverables and research notes.
- `/projects/{name}`: Independent external Git repositories, each containing a fully functional Git working tree and ordinary `.git/` directory.

Inside `/projects/{name}`, agents can run standard Git commands:
```bash
git status
git diff
git diff --cached
git add .
git commit -m "feat: implement payment webhook handler"
git branch
git switch -c feature/payments
```

### Dual-Index Persistence & Snapshot Isolation

Seamus automatically snapshots working copies to internal Gitea storage (`project-{project_id}`) at every checkpoint using an alternate, out-of-tree Git index (`GIT_INDEX_FILE`):
- **Clean Project History**: Automatic Seamus snapshots never create ordinary commits on the project's semantic branches and never advance `HEAD`.
- **Intact Agent Index**: The agent's normal staged index (`.git/index`) and working tree remain completely untouched by checkpointing. `git status` inside the sandbox accurately reflects only the changes made by the agent.
- **Gitignore Compliance**: Project `.gitignore` rules apply to checkpoint snapshots; ignored files remain ephemeral and are not snapshotted.
- **Unmount / Remount Semantics**: If a repository is unmounted from a session and later remounted, uncommitted working-tree modifications are discarded and the repository restarts clean from its semantic branch.
- **OpenBao Credential Safety**: Git checkout credentials use OpenBao symbolic secret references (`${secret('/path')}`), resolved strictly in memory on the host and never written to container environment variables or `.git/config`.

---

## Code Quality & Verification

Run test suites via `./test.sh` (defaults to `--backend`, `--docker`, and `--parallel true` when omitted) and static checks via `./test.sh --static`:

```bash
# Backend unit and integration tests (default: --backend --docker --parallel true)
./test.sh
./test.sh --backend --docker

# Backend unit and integration tests in-memory (no Docker/container Gitea required)
./test.sh --backend --in-memory

# Parallelism control (--parallel true|false|N, default: true -> -n auto)
./test.sh --parallel true          # Default: parallel execution (-n auto)
./test.sh --parallel false         # Sequential execution without pytest-xdist
./test.sh --parallel 4             # Custom concurrency (-n 4)

# End-to-end test suite only (--in-memory deselects @pytest.mark.gitea tests)
./test.sh --e2e
./test.sh --e2e --docker
./test.sh --e2e --in-memory

# Frontend React tests (Node test runner)
./test.sh --ui

# All dynamic test suites (--backend and --e2e run with specified concurrency, --ui runs sequentially)
./test.sh --all
./test.sh --all --docker
./test.sh --all --in-memory
./test.sh --all --parallel 4

# All static analysis: Python formatting, linting, and strict typing, plus the
# frontend TypeScript typecheck and production build
./test.sh --static
```

`./test.sh --static` is the single entrypoint for static verification; CI invokes it instead of calling the analyzers directly. To auto-fix Python formatting and lint findings:

```bash
uv run ruff format .
uv run ruff check --fix .
```

### Persistence Modes

- **`--docker` (default)**: Tests run against an ephemeral containerized Gitea persistence layer. Supports Docker, Podman, and containerd (`nerdctl`/`ctr`), probing candidate runtimes automatically and coordinating a single container across `pytest-xdist` parallel workers.
- **`--in-memory`**: Tests run completely in memory without starting container infrastructure. In E2E runs, tests tagged with `@pytest.mark.gitea` (such as Sync PR lifecycle assertions) are automatically deselected.

### Parallelism & Concurrency Control

- **`--parallel true` (default)**: Python test suites (`--backend` and `--e2e`) run concurrently with `pytest-xdist -n auto`.
- **`--parallel false`**: Runs Python test suites sequentially (without `-n`), useful for local debugging or step-by-step trace inspection.
- **`--parallel <N>`**: Runs Python test suites with a specific worker count (`pytest-xdist -n N`).
- Note: `--parallel` controls Python test suites (`--backend`, `--e2e`, or `--all`). If used with only `--ui` or `--static`, it is ignored with a warning since those suites run sequentially.

---

## Repository Structure

```
├── AGENTS.md            # Repository guidelines, git workflows, and development rules
├── README.md            # Setup, execution, and architecture guide
├── LICENSE              # MIT License
├── Dockerfile           # Backend container build specification
├── docker-compose.yml   # Multi-service container orchestration (frontend, backend, opensandbox, gitea, postgres)
├── run.sh               # One-click health check, launch, and browser opening script
├── test.sh              # Unified test & static-analysis runner (--backend, --e2e, --ui, --static, --all)
├── pyproject.toml       # Python dependencies, Ruff, Mypy, and Pytest configuration
├── uv.lock              # Deterministic Python lockfile
├── .env.template        # Environment configuration template
├── decisions/           # Architectural and project-direction decision records (ADRs)
├── knowledge/           # Durable implementation knowledge (abstractions, architecture, design rules, etc.)
├── opensandbox/         # OpenSandbox container configuration and Dockerfile
├── src/
│   └── seamus/          # Python backend package
│       ├── config/      # Singleton ConfigTemplate and AgentConfig models
│       ├── domain/      # Entities (Agent, Session, Thread, Status) and slug resolution
│       ├── harness/     # DeepAgent runner, checkpointer, and event broadcaster
│       ├── persistence/ # Git persistence provider, Gitea API client, and workspace manager
│       ├── server/      # FastAPI application, REST endpoints (/api/v-alpha/), and schemas
│       └── spike/       # Experimental prototypes and spikes
├── tests/               # Python test suite
└── ui/                  # React 19 + TypeScript + Vite frontend
    ├── Dockerfile       # Frontend container build specification (Nginx)
    ├── nginx.conf       # Reverse-proxy configuration for SPA and SSE buffering
    ├── package.json     # Node.js dependencies (lucide-react, react-markdown)
    ├── src/
    │   ├── api/         # Typed API client and SSE stream reader
    │   ├── components/  # Sidebar (tree navigation), ChatArea, MarkdownRenderer, ConfigModal, etc.
    │   └── hooks/       # useAgentsTree and useThreadStream hooks
    └── vite.config.ts   # Vite dev server and proxy configuration
```

---

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
