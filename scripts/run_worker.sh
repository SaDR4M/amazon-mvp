#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load_env.sh
. ./scripts/load_env.sh

exec "${CELERY_BIN:?Set CELERY_BIN in .env}" \
  -A "${CELERY_APP:?Set CELERY_APP in .env}" worker \
  -Q "${CELERY_QUEUES:?Set CELERY_QUEUES in .env}" \
  -c "${CELERY_CONCURRENCY:-1}" \
  --loglevel="${CELERY_LOG_LEVEL:-INFO}" \
  -n "${CELERY_WORKER_NAME:-worker1}@%h"
