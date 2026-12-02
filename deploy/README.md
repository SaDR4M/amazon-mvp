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
| `amazon-ae-soak` | — | durable 24-48h soak test |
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

## Soak test (24-48h stability / durability)

The soak runs outside the API process, so API restarts or crashes do not lose
the run. Each attempt is written to `load_probe_runs` / `load_probe_attempts`,
so the admin **Block lab** page shows it, and to `data/soak/run_<id>.jsonl`.
A state file (`data/soak/state.json`) makes it resume after a crash.

```bash
soak-status                   # current progress + last attempts (any time)
soak-log                      # follow the live log
cat /opt/amazon-ae/data/soak/latest.json

# change duration / rate, then restart
systemctl edit amazon-ae-soak     # or edit the unit ExecStart
systemctl restart amazon-ae-soak

# stop / start
systemctl stop amazon-ae-soak
systemctl start amazon-ae-soak
```

Default: 48 hours at 2 requests/minute (~5,760 attempts), which stays inside the
per-exit daily budget.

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
