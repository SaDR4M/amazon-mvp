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

# The API performs exit-IP discovery during startup, so it can take a minute
# before it starts accepting connections. Poll instead of checking once.
echo "==> waiting for API health"
healthy=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8021/healthz >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 3
done
if [ "$healthy" -ne 1 ]; then
  echo "API did not become healthy in time" >&2
  journalctl -u amazon-ae-api -n 30 --no-pager -o cat >&2 || true
  exit 1
fi
echo "API health OK"
