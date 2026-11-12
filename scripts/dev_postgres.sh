#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

PG_BIN="${PG_BIN:-/usr/lib/postgresql/18/bin}"
PGDATA="${PGDATA:-data/postgres}"
PGPORT="${PGPORT:-55432}"
PGSOCKET="${PGSOCKET:-/tmp/opencode/pgsock}"
DB_NAME="${DB_NAME:-amazon_ae}"
TEST_DB_NAME="${TEST_DB_NAME:-amazon_ae_test}"
DB_USER="${DB_USER:-amazon_ae}"
DB_PASSWORD="${DB_PASSWORD:-amazon_ae}"

start() {
  mkdir -p "$PGSOCKET"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    "$PG_BIN/initdb" -D "$PGDATA" -U postgres --auth-local=trust --auth-host=trust --encoding=UTF8
  fi
  "$PG_BIN/pg_ctl" -D "$PGDATA" -o "-p $PGPORT -h 127.0.0.1 -k $PGSOCKET" -l "$PGDATA.log" start
  psql -h "$PGSOCKET" -p "$PGPORT" -U postgres -d postgres -v ON_ERROR_STOP=1 <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$DB_USER') THEN
    CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASSWORD';
  END IF;
END \$\$;
SQL
  for name in "$DB_NAME" "$TEST_DB_NAME"; do
    if ! psql -h "$PGSOCKET" -p "$PGPORT" -U postgres -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='$name'" | grep -q 1; then
      createdb -h "$PGSOCKET" -p "$PGPORT" -U postgres -O "$DB_USER" "$name"
    fi
  done
  echo "PostgreSQL ready on 127.0.0.1:$PGPORT (databases: $DB_NAME, $TEST_DB_NAME)"
}

stop() {
  "$PG_BIN/pg_ctl" -D "$PGDATA" stop
}

status() {
  "$PG_BIN/pg_ctl" -D "$PGDATA" status
}

migrate() {
  DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://$DB_USER:$DB_PASSWORD@127.0.0.1:$PGPORT/$DB_NAME}" \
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
