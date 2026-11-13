#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load_env.sh
. ./scripts/load_env.sh

mkdir -p "$(dirname "${CELERY_BEAT_SCHEDULE:?Set CELERY_BEAT_SCHEDULE in .env}")"
exec "${CELERY_BIN:?Set CELERY_BIN in .env}" \
  -A "${CELERY_APP:?Set CELERY_APP in .env}" beat \
  --schedule "${CELERY_BEAT_SCHEDULE}" \
  --loglevel="${CELERY_LOG_LEVEL:-INFO}"
