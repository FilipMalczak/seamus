#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Ensure local test servers and ephemeral containers on loopback never route via HTTP_PROXY.
export NO_PROXY="${NO_PROXY:+${NO_PROXY},}127.0.0.1,localhost"
export no_proxy="${no_proxy:+${no_proxy},}127.0.0.1,localhost"

RUN_UI=false
RUN_BACKEND=false
RUN_E2E=false
RUN_RESTART=false
RUN_BENCHMARK=false
RUN_STATIC=false
ANY_SELECTED=false
PERSISTENCE_MODE=""
PERSISTENCE_EXPLICIT=false
PARALLEL="true"
PARALLEL_EXPLICIT=false
BENCHMARK_REPEAT="${SEAMUS_BENCHMARK_REPEAT:-1}"

usage() {
  cat <<EOF
Usage: $0 [[--ui] [--backend] [--e2e] [--restart] [--benchmark] [--static] | --all] [--docker | --in-memory] [--parallel true|false|N] [--repeat N]

Run Seamus test suites. With no suite flags, defaults to --backend.
With no persistence flag, defaults to --docker.
With no parallel flag, defaults to --parallel true (sequential for --benchmark).

Options:
  --ui                    Run frontend React tests (cd ui && npm test)
  --backend               Run backend unit and integration tests (uv run pytest)
  --e2e                   Run end-to-end tests only (uv run pytest tests/e2e --e2e)
  --restart               Run isolated Docker Compose container-lifecycle & restartability suite
  --benchmark             Run performance benchmark suite (uv run pytest tests/benchmark --benchmark)
  --static                Run all backend and frontend static analysis (ruff format --check,
                          ruff check, mypy, and the frontend TypeScript build/typecheck)
  --all                   Run --backend, --e2e, --ui, and (when not --in-memory) --restart
  --docker                Run Python tests against ephemeral Docker Gitea persistence (default)
  --in-memory             Run Python tests in-memory with Docker persistence disabled
                          (with --e2e, deselects @pytest.mark.gitea tests)
  --parallel true|false|N Control parallel execution for Python tests (default: true).
                          true maps to -n auto, false runs sequentially, N sets worker count.
                          Ignored with a warning if used without Python suites (--backend / --e2e / --benchmark).
  --repeat N              Number of iterations per scenario when running --benchmark (default: 1)
  -h, --help              Show this help message and exit
EOF
}

RUN_ALL_REQUESTED=false

while [ "$#" -gt 0 ]; do
  case "$1" in
    --ui)
      RUN_UI=true
      ANY_SELECTED=true
      shift
      ;;
    --backend)
      RUN_BACKEND=true
      ANY_SELECTED=true
      shift
      ;;
    --e2e)
      RUN_E2E=true
      ANY_SELECTED=true
      shift
      ;;
    --restart)
      RUN_RESTART=true
      ANY_SELECTED=true
      shift
      ;;
    --benchmark)
      RUN_BENCHMARK=true
      ANY_SELECTED=true
      shift
      ;;
    --static)
      RUN_STATIC=true
      ANY_SELECTED=true
      shift
      ;;
    --repeat)
      if [ "$#" -lt 2 ]; then
        echo "Error: --repeat requires a positive integer argument" >&2
        exit 1
      fi
      BENCHMARK_REPEAT="$2"
      shift 2
      ;;
    --repeat=*)
      BENCHMARK_REPEAT="${1#*=}"
      shift
      ;;
    --all)
      RUN_UI=true
      RUN_BACKEND=true
      RUN_E2E=true
      RUN_ALL_REQUESTED=true
      ANY_SELECTED=true
      shift
      ;;
    --docker)
      if [ "$PERSISTENCE_MODE" = "in-memory" ]; then
        echo "Cannot combine --docker and --in-memory" >&2
        exit 1
      fi
      PERSISTENCE_MODE="docker"
      PERSISTENCE_EXPLICIT=true
      shift
      ;;
    --in-memory)
      if [ "$PERSISTENCE_MODE" = "docker" ]; then
        echo "Cannot combine --docker and --in-memory" >&2
        exit 1
      fi
      PERSISTENCE_MODE="in-memory"
      PERSISTENCE_EXPLICIT=true
      shift
      ;;
    --parallel)
      if [ "$#" -lt 2 ]; then
        echo "Error: --parallel requires an argument (true, false, or a positive integer)" >&2
        exit 1
      fi
      PARALLEL="$2"
      PARALLEL_EXPLICIT=true
      shift 2
      ;;
    --parallel=*)
      PARALLEL="${1#*=}"
      PARALLEL_EXPLICIT=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ "$ANY_SELECTED" = false ]; then
  RUN_BACKEND=true
fi

if [ -z "$PERSISTENCE_MODE" ]; then
  PERSISTENCE_MODE="docker"
fi

if [ "$RUN_ALL_REQUESTED" = true ] && [ "$PERSISTENCE_MODE" != "in-memory" ]; then
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    RUN_RESTART=true
  fi
fi

if [ "$RUN_RESTART" = true ] && [ "$PERSISTENCE_MODE" = "in-memory" ] && [ "$PERSISTENCE_EXPLICIT" = true ]; then
  if [ "$RUN_BACKEND" = false ] && [ "$RUN_E2E" = false ]; then
    echo "Cannot combine --restart with --in-memory (container restart suite requires Docker)" >&2
    exit 1
  fi
fi

if [ "$PERSISTENCE_MODE" = "in-memory" ]; then
  export SEAMUS_TEST_IN_MEMORY="true"
else
  export SEAMUS_TEST_IN_MEMORY="false"
fi

case "$PARALLEL" in
  true|True|TRUE)
    PYTEST_PARALLEL_ARGS=("-n" "auto")
    PARALLEL_DISPLAY="auto"
    ;;
  false|False|FALSE)
    PYTEST_PARALLEL_ARGS=()
    PARALLEL_DISPLAY="sequential"
    ;;
  *)
    if [[ "$PARALLEL" =~ ^[1-9][0-9]*$ ]]; then
      PYTEST_PARALLEL_ARGS=("-n" "$PARALLEL")
      PARALLEL_DISPLAY="$PARALLEL workers"
    else
      echo "Error: Invalid value for --parallel: '$PARALLEL' (expected 'true', 'false', or a positive integer)" >&2
      exit 1
    fi
    ;;
esac

if [ "$PARALLEL_EXPLICIT" = true ] && [ "$RUN_BACKEND" = false ] && [ "$RUN_E2E" = false ] && [ "$RUN_BENCHMARK" = false ]; then
  echo "Warning: --parallel has no effect because no pytest suites (--backend, --e2e, --benchmark, or --all) were selected." >&2
fi

if ! [[ "$BENCHMARK_REPEAT" =~ ^[1-9][0-9]*$ ]]; then
  echo "Error: Invalid value for --repeat: '$BENCHMARK_REPEAT' (expected a positive integer)" >&2
  exit 1
fi
export SEAMUS_BENCHMARK_REPEAT="$BENCHMARK_REPEAT"

if [ "$RUN_STATIC" = true ]; then
  echo "==> Running backend static analysis..."
  uv run ruff format --check
  uv run ruff check
  uv run mypy
  echo "==> Running frontend static analysis (TypeScript typecheck + production build)..."
  (cd ui && npm run build)
fi

if [ "$RUN_BACKEND" = true ]; then
  echo "==> Running backend tests (persistence: $PERSISTENCE_MODE, parallel: $PARALLEL_DISPLAY)..."
  uv run pytest ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"}
fi

if [ "$RUN_E2E" = true ]; then
  echo "==> Running end-to-end tests (persistence: $PERSISTENCE_MODE, parallel: $PARALLEL_DISPLAY)..."
  if [ "$PERSISTENCE_MODE" = "in-memory" ]; then
    uv run pytest tests/e2e --e2e ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"} -m "not gitea"
  else
    uv run pytest tests/e2e --e2e ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"}
  fi
fi

if [ "$RUN_UI" = true ]; then
  echo "==> Running UI tests..."
  (cd ui && npm test)
fi

if [ "$RUN_RESTART" = true ]; then
  echo "==> Running container-lifecycle restartability suite..."
  ./tests/restart/run_restart_suite.sh
fi

if [ "$RUN_BENCHMARK" = true ]; then
  BENCH_PARALLEL_ARGS=()
  BENCH_PARALLEL_DISPLAY="sequential"
  if [ "$PARALLEL_EXPLICIT" = true ]; then
    BENCH_PARALLEL_ARGS=(${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"})
    BENCH_PARALLEL_DISPLAY="$PARALLEL_DISPLAY"
  fi
  echo "==> Running benchmark suite (persistence: $PERSISTENCE_MODE, parallel: $BENCH_PARALLEL_DISPLAY, repeat: $BENCHMARK_REPEAT)..."
  uv run pytest tests/benchmark --benchmark ${BENCH_PARALLEL_ARGS[@]+"${BENCH_PARALLEL_ARGS[@]}"}
fi

echo "==> All selected test suites passed successfully!"
