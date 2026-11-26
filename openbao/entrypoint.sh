#!/usr/bin/dumb-init /bin/sh
set -e

PG_HOST="${OPENBAO_PG_HOST:-postgres}"
PG_PORT="${OPENBAO_PG_PORT:-5432}"

mkdir -p /var/run/seamus-openbao

echo "[openbao-entrypoint] Waiting for PostgreSQL at ${PG_HOST}:${PG_PORT}..."
while ! nc -z "$PG_HOST" "$PG_PORT" >/dev/null 2>&1; do
  sleep 1
done

# Background guardian: initialize on first boot and auto-unseal on every container restart
(
  export BAO_ADDR="http://127.0.0.1:8200"
  while true; do
    if /bin/sh /init.sh; then
      break
    fi
    sleep 2
  done

  while true; do
    sleep 5
    set +e
    bao status >/dev/null 2>&1
    rc=$?
    set -e
    if [ "$rc" -eq 2 ]; then
      echo "[openbao-entrypoint] Detected sealed OpenBao instance; re-running unseal..."
      /bin/sh /init.sh || true
    fi
  done
) &

if [ "$(id -u)" = "0" ]; then
  mkdir -p /openbao/logs /openbao/file
  chown -R openbao:openbao /openbao/logs /openbao/file 2>/dev/null || true
  exec su-exec openbao bao server -config=/openbao/config
fi

exec bao server -config=/openbao/config

