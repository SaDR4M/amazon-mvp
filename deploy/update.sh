#!/usr/bin/env bash
# Pull the latest backend code from GitHub and restart the app services.
# Run as root on the production host:
#   /opt/amazon-ae/deploy/update.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/amazon-ae}"
BRANCH="${BRANCH:-main}"

cd "$APP_DIR"

echo "==> pulling origin/$BRANCH"
git fetch --prune origin
git pull --ff-only origin "$BRANCH"

echo "==> applying database migrations"
sudo -u amazon-ae .venv/bin/alembic upgrade head

echo "==> installing the durable load-test runner unit"
install -m 644 deploy/amazon-ae-soak.service /etc/systemd/system/amazon-ae-soak.service
systemctl daemon-reload

echo "==> restarting application services"
systemctl restart amazon-ae-api amazon-ae-worker amazon-ae-beat amazon-ae-soak

sleep 2
systemctl --no-pager --lines=0 status \
  amazon-ae-api amazon-ae-worker amazon-ae-beat amazon-ae-soak

echo "==> health"
curl -fsS http://127.0.0.1:8021/healthz >/dev/null && echo "API health OK"
