#!/usr/bin/env bash
# Isolated container-lifecycle restartability test suite for Seamus.
# Never touches the live 'seamus' Compose project, ports 3000/3001/8000/8200,
# or the 'seamus-workspaces' volume (INV-026).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "Error: Docker daemon is required to run the --restart container lifecycle suite." >&2
  exit 1
fi

RUN_ID="$$-$RANDOM"
export COMPOSE_PROJECT_NAME="seamus-restart-test-${RUN_ID}"
export SEAMUS_WORKSPACES_VOLUME="seamus-restart-test-${RUN_ID}-workspaces"
export OPENSANDBOX_IMAGE="seamus-sandbox-restart-test:latest"

# Allocate 4 distinct ephemeral host ports
read -r FRONTEND_PORT BACKEND_PORT GITEA_PORT OPENBAO_PORT < <(
  uv run python - <<'PY'
import socket
socks = []
for _ in range(4):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    socks.append(s)
ports = [str(s.getsockname()[1]) for s in socks]
for s in socks:
    s.close()
print(" ".join(ports))
PY
)

export FRONTEND_PORT
export BACKEND_PORT
export GITEA_PORT
export OPENBAO_PORT
export GITEA_ROOT_URL="http://localhost:${GITEA_PORT}/"
export GITEA_EXTERNAL_URL="http://localhost:${GITEA_PORT}"
export OPENBAO_EXTERNAL_URL="http://localhost:${OPENBAO_PORT}"

COMPOSE_CMD=(
  docker compose
  -p "$COMPOSE_PROJECT_NAME"
  -f docker-compose.yml
  -f tests/restart/docker-compose.restart.yml
)

cleanup() {
  local exit_code=$?
  echo "[restart-suite] Tearing down isolated stack ${COMPOSE_PROJECT_NAME} (exit=${exit_code})..."
  if [ "$exit_code" -ne 0 ]; then
    echo "[restart-suite] Failure detected; dumping container status and recent logs..."
    "${COMPOSE_CMD[@]}" ps -a || true
    "${COMPOSE_CMD[@]}" logs --tail=80 backend openbao gitea frontend opensandbox || true
  fi

  # Remove only sandbox containers mounting THIS test run's isolated workspace volume
  local test_sandboxes
  test_sandboxes="$(docker ps -aq --filter "volume=${SEAMUS_WORKSPACES_VOLUME}" 2>/dev/null || true)"
  if [ -n "$test_sandboxes" ]; then
    # Filter out the backend container itself (compose down handles it) if included, or rm -f all
    # before compose down -v releases the named volume cleanly.
    echo "$test_sandboxes" | xargs -r docker rm -f >/dev/null 2>&1 || true
  fi

  "${COMPOSE_CMD[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo "[restart-suite] Project=${COMPOSE_PROJECT_NAME} Volume=${SEAMUS_WORKSPACES_VOLUME}"
echo "[restart-suite] Ports: frontend=${FRONTEND_PORT} backend=${BACKEND_PORT} gitea=${GITEA_PORT} openbao=${OPENBAO_PORT}"
echo "[restart-suite] Building and starting isolated Seamus stack..."

"${COMPOSE_CMD[@]}" up -d --build --wait

echo "[restart-suite] Stack online; executing 7-scenario container chaos driver..."
uv run python tests/restart/driver.py
echo "[restart-suite] All 7 container restartability scenarios passed!"

