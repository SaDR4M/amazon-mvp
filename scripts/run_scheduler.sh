#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p data
exec .venv/bin/celery -A app.celery_app.celery_app beat \
  --schedule "${CELERY_BEAT_SCHEDULE:-data/celerybeat-schedule}" \
  --loglevel="${CELERY_LOG_LEVEL:-INFO}"
