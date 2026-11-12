#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

exec .venv/bin/celery -A app.celery_app.celery_app worker \
  -Q resolve,maintenance \
  -c "${CELERY_CONCURRENCY:-1}" \
  --loglevel="${CELERY_LOG_LEVEL:-INFO}" \
  -n "${CELERY_WORKER_NAME:-worker1}@%h"
