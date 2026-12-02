#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load_env.sh
. ./scripts/load_env.sh

PG_BIN="${POSTGRES_BIN:?Set POSTGRES_BIN in .env}"
PGDATA="${POSTGRES_DATA_DIR:?Set POSTGRES_DATA_DIR in .env}"
PGPORT="${POSTGRES_PORT:?Set POSTGRES_PORT in .env}"
PGHOST="${POSTGRES_HOST:-127.0.0.1}"
PGSOCKET="${POSTGRES_SOCKET_DIR:?Set POSTGRES_SOCKET_DIR in .env}"
PGLOG="${POSTGRES_LOG_FILE:?Set POSTGRES_LOG_FILE in .env}"
DB_NAME="${POSTGRES_DB:?Set POSTGRES_DB in .env}"
DB_USER="${POSTGRES_USER:?Set POSTGRES_USER in .env}"
DB_PASSWORD="${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}"
TEST_DB_NAME="${POSTGRES_TEST_DB:-}"

tune_conf() {
  local marker="# --- memory-tuned (amazon-ae-mvp) ---"
  if grep -qF "$marker" "$PGDATA/postgresql.conf" 2>/dev/null; then
    return 0
  fi
  {
    echo
    echo "$marker"
    echo "max_connections = 40"
    echo "shared_buffers = 128MB"
    echo "work_mem = 4MB"
    echo "maintenance_work_mem = 32MB"
    echo "effective_cache_size = 256MB"
    echo "wal_buffers = 8MB"
    echo "temp_buffers = 8MB"
    echo "max_wal_size = 512MB"
    echo "min_wal_size = 80MB"
    echo "checkpoint_completion_target = 0.9"
    echo "random_page_cost = 1.1"
  } >> "$PGDATA/postgresql.conf"
}

start() {
  mkdir -p "$PGSOCKET" "$(dirname "$PGLOG")"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    "$PG_BIN/initdb" -D "$PGDATA" -U postgres --auth-local=trust --auth-host=trust --encoding=UTF8
  fi
  tune_conf
  "$PG_BIN/pg_ctl" -D "$PGDATA" -o "-p $PGPORT -h $PGHOST -k $PGSOCKET" -l "$PGLOG" start
  psql -h "$PGSOCKET" -p "$PGPORT" -U postgres -d postgres \
    -v ON_ERROR_STOP=1 -v role="$DB_USER" -v pass="$DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'role', :'pass')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'role')\gexec
SQL
  for name in "$DB_NAME" ${TEST_DB_NAME:+"$TEST_DB_NAME"}; do
    if ! psql -h "$PGSOCKET" -p "$PGPORT" -U postgres -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='$name'" | grep -q 1; then
      createdb -h "$PGSOCKET" -p "$PGPORT" -U postgres -O "$DB_USER" "$name"
    fi
  done
  echo "PostgreSQL ready on $PGHOST:$PGPORT (databases: $DB_NAME${TEST_DB_NAME:+, $TEST_DB_NAME})"
}

stop() {
  "$PG_BIN/pg_ctl" -D "$PGDATA" stop
}

status() {
  "$PG_BIN/pg_ctl" -D "$PGDATA" status
}

migrate() {
  .venv/bin/alembic upgrade head
}

case "${1:-start}" in
  init|start) start ;;
  stop) stop ;;
  status) status ;;
  migrate) migrate ;;
  *)
    echo "usage: $0 {init|start|stop|status|migrate}" >&2
    exit 2
    ;;
esac
