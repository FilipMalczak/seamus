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
PYTEST_TARGETS=()

usage() {
  cat <<EOF
Usage: $0 [[--ui] [--backend] [--e2e] [--restart] [--benchmark] [--static] | --all] [--docker | --in-memory] [--parallel true|false|N] [--repeat N] [--] [PYTEST_TARGET ...]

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
    --)
      shift
      PYTEST_TARGETS+=("$@")
      break
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      PYTEST_TARGETS+=("$1")
      shift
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
    PYTEST_PARALLEL_ARGS=("-n" "0")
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

REPORT_DIR="$SCRIPT_DIR/test-results"
mkdir -p "$REPORT_DIR"
RUN_FAILURE=0

run_reported() {
  local suite="$1"
  local report="$2"
  shift 2
  if python3 "$SCRIPT_DIR/scripts/junit_report.py" --report "$REPORT_DIR/$report" --suite "$suite" -- "$@"; then
    return 0
  else
    RUN_FAILURE=1
    return 0
  fi
}

if [ "$RUN_STATIC" = true ]; then
  rm -f "$REPORT_DIR/static.xml"
  echo "==> Running backend static analysis..."
  run_reported static static.xml uv run ruff format --check
  run_reported static static.xml uv run ruff check
  run_reported static static.xml uv run mypy
  echo "==> Running frontend static analysis (TypeScript typecheck + production build)..."
  run_reported static static.xml bash -c 'cd ui && npm run build'
fi

if [ "$RUN_BACKEND" = true ]; then
  rm -f "$REPORT_DIR/backend.xml"
  echo "==> Running backend tests (persistence: $PERSISTENCE_MODE, parallel: $PARALLEL_DISPLAY)..."
  BACKEND_ARGS=(${PYTEST_TARGETS[@]+"${PYTEST_TARGETS[@]}"} ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"})
  if ! uv run pytest ${BACKEND_ARGS[@]+"${BACKEND_ARGS[@]}"} --junitxml="$REPORT_DIR/backend.xml"; then
    RUN_FAILURE=1
  fi
fi

if [ "$RUN_E2E" = true ]; then
  rm -f "$REPORT_DIR/e2e.xml"
  echo "==> Running end-to-end tests (persistence: $PERSISTENCE_MODE, parallel: $PARALLEL_DISPLAY)..."
  if [ "${#PYTEST_TARGETS[@]}" -gt 0 ]; then
    E2E_TARGETS=("${PYTEST_TARGETS[@]}")
  else
    E2E_TARGETS=(tests/e2e)
  fi
  if [ "$PERSISTENCE_MODE" = "in-memory" ]; then
    E2E_ARGS=("${E2E_TARGETS[@]}" --e2e ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"} -m "not gitea")
  else
    E2E_ARGS=("${E2E_TARGETS[@]}" --e2e ${PYTEST_PARALLEL_ARGS[@]+"${PYTEST_PARALLEL_ARGS[@]}"})
  fi
  if ! uv run pytest "${E2E_ARGS[@]}" --junitxml="$REPORT_DIR/e2e.xml"; then
    RUN_FAILURE=1
  fi
fi

if [ "$RUN_UI" = true ]; then
  rm -f "$REPORT_DIR/ui.xml"
  echo "==> Running UI tests..."
  if ! (cd ui && npm run test:junit); then
    RUN_FAILURE=1
  fi
  if [ -s "$REPORT_DIR/ui.xml" ]; then
    python3 "$SCRIPT_DIR/scripts/junit_report.py" \
      --report "$REPORT_DIR/ui.xml" --suite ui --normalize-node
  fi
fi

if [ "$RUN_RESTART" = true ]; then
  echo "==> Running container-lifecycle restartability suite..."
  rm -f "$REPORT_DIR/restart.xml"
  if python3 "$SCRIPT_DIR/scripts/junit_report.py" \
    --report "$REPORT_DIR/restart.xml" --suite restart --restart-scenarios -- \
    ./tests/restart/run_restart_suite.sh; then
    :
  else
    RUN_FAILURE=1
  fi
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

if [ "$RUN_FAILURE" -ne 0 ]; then
  echo "==> One or more selected test suites failed. JUnit reports are in $REPORT_DIR."
  exit 1
fi

echo "==> All selected test suites passed successfully!"
