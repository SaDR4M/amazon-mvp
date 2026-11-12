#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

exec .venv/bin/celery -A app.celery_app.celery_app beat \
  --loglevel="${CELERY_LOG_LEVEL:-INFO}"
