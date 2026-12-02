# Production deployment (host `162.35.124.145`)

This directory holds the systemd units for the API-side services. The Next.js
unit lives in the frontend repo at `amazon-ae-admin/deploy/`.

## Layout on the host

```
/opt/amazon-ae/                 backend code + .venv + .env + data/
/opt/amazon-ae/bin/sing-box     sing-box binary (v1.14.3)
/opt/amazon-ae/config/          egresses.yaml + singbox/sadra.json
/opt/amazon-ae/data/            runtime state (raw, tmp, cookies, soak, ...)
/opt/amazon-ae-next/            Next.js standalone build (server.js)
/etc/systemd/system/amazon-ae-*.service
```

Dedicated no-login user: `amazon-ae` (uid/gid created by the installer).

## Services

| Unit | Binds | Purpose |
|---|---|---|
| `amazon-ae-singbox` | `127.0.0.1:10001-10059` | egress proxies |
| `amazon-ae-api` | `127.0.0.1:8021` | FastAPI resolver + admin API |
| `amazon-ae-next` | `127.0.0.1:3002` | admin UI (Next.js standalone) |
| `amazon-ae-soak` | — | durable load-test runner (queued from Block lab) |
| `amazon-ae-worker` | — | Celery worker (optional; not needed for the soak) |
| `amazon-ae-beat` | — | Celery beat (optional; not needed for the soak) |

Ports `8021` and `3002` were chosen because `8000`/`3000` are already used by
other services on this host. Redis uses DB `4` (cache) and DB `5` (broker) with
the `amz:prod` key prefix so it does not collide with the other apps on the box.

## Host tuning

- 2 GB swapfile at `/swapfile` (plus the existing 1 GB swap partition).
- `.env` -> `vm.swappiness=10`.
- PostgreSQL 18 tuned via `/etc/postgresql/18/main/conf.d/99-amazon-ae.conf`
  (`max_connections=40`, `shared_buffers=128MB`).

## Common commands

```bash
# status
systemctl status amazon-ae-api amazon-ae-singbox amazon-ae-soak --no-pager
ae-health                     # API status + available exits

# manage
systemctl restart amazon-ae-api
systemctl restart amazon-ae-singbox
systemctl restart amazon-ae-soak

# logs
journalctl -u amazon-ae-api -f
journalctl -u amazon-ae-soak -f
```

## Durable load tests (hours / RPM set from the UI)

The runner runs outside the API process, so API restarts or crashes do not lose
a run. Each attempt is written to `load_probe_runs` / `load_probe_attempts`, so
the admin **Block lab** page shows live progress, and to
`data/soak/run_<id>.jsonl`. A state file (`data/soak/state.json`) is kept for
compatibility; the database row is the source of truth, and a runner restart
resumes a running durable run.

The unit runs `scripts/soak.py --control`: it polls for queued runs created by
the admin UI, claims one atomically, and stops when the UI sets
`stop_requested`. It does **not** auto-start a test on boot.

```bash
soak-status                   # current progress + last attempts (any time)
soak-log                      # follow the live log
cat /opt/amazon-ae/data/soak/latest.json

# restart the runner (queued/running tests are preserved)
systemctl restart amazon-ae-soak

# stop / start the runner
systemctl stop amazon-ae-soak
systemctl start amazon-ae-soak
```

A test is started from **Block lab → Load test · custom duration**: set
requests/minute (1–30), duration (1–48 h), and choose **Durable**. Example:
5/min × 24 h = 7,200 fetches, inside a ~60-exit pool cap of ~9,000/day. Stop it
from the UI; the runner finishes the current in-flight requests and marks the
run `stopped`.

Apply the schema before the first start:

```bash
cd /opt/amazon-ae && .venv/bin/alembic upgrade head
systemctl restart amazon-ae-api amazon-ae-soak
```

## Admin UI access

The UI is bound to localhost. Reach it through an SSH tunnel from your machine:

```bash
ssh -L 3002:127.0.0.1:3002 root@162.35.124.145
# then open http://127.0.0.1:3002
```

Bootstrap admin: `mjanloo83@gmail.com` (password stored in `/opt/amazon-ae/.env`
as `BOOTSTRAP_ADMIN_PASSWORD`; change it after first login).

> Do not add an nginx vhost on this host without approval: ports 80/443 serve
> live, unrelated sites.

## Deploying updates

```bash
rsync -az --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude '.git' \
  --exclude 'data' --exclude '.env' --exclude '*.log' --exclude 'bin' \
  ./ root@162.35.124.145:/opt/amazon-ae/
systemctl restart amazon-ae-api
```

Frontend: build locally with `output: "standalone"`, then copy
`.next/standalone` + `.next/static` to `/opt/amazon-ae-next` and restart
`amazon-ae-next`.
