# Changelog

## 2026-12-03 (owner + multi-user)

### Added

- Unique **usernames** for login (email remains an optional/legacy identifier).
- `owner` role. The `BOOTSTRAP_ADMIN_EMAIL` account becomes the single owner on
  startup; only the owner can create admins, manage users, or disable accounts.
- Owner-only user management, proxies/exit IPs/overview, and API access.
- Per-user scoping for analytics, history, jobs, and Block-lab runs; the owner
  can filter those sections by user.
- Owner dashboard filter ("My dashboard" vs a selected user).
- Docs page in the console and backend doc rewrites (`/api-guide`, `/redoc`,
  `/openapi.json`, `/architecture`).
- Global product catalog is readable by every signed-in user; refresh remains
  staff-only.

### Changed

- Removed the token/API-key management pages from the console. Login/session
  tokens still work internally; future API-key management will be a separate
  feature.
- Branding is now **amazon-resolver** (sidebar, login, page title).
- Owner-only users; admin pages for Block lab/API tester/System health remain.
- Worker runtime starts lazily; exit discovery no longer blocks Celery fork
  startup (fixes the SIGKILL crash loop).

### Migration

- `d4e5f6a7b8c9` adds `users.username`, backfills it, makes it unique, and
  expands the role check to `owner|admin|user`.

## 2026-12-03 (marketplace probes)

### Added

- **Marketplace selector for load tests:** `POST /admin/api/load-probes` accepts
  `marketplace: "ae" | "com" | "mixed"`. Pools come from
  `BLOCK_PROBE_URLS_AE` (falling back to `BLOCK_PROBE_URLS`) and
  `BLOCK_PROBE_URLS_COM`; a default 10-product `.com` pool is included.
- **Per-marketplace results:** runs store their exact URL snapshot and
  `by_marketplace` counters; attempts store their marketplace. The Block lab
  shows AE/COM success and block rates separately and the marketplace selector
  shows pool counts.
- **Block probe marketplace:** `scripts/block_probe.py --marketplace
  ae|com|mixed` selects the pool and records the marketplace.

### Fixed

- `LoadProbeManager` now passes the parsed marketplace to the fetcher, so
  `.com` requests use the COM exit preference and referer/Accept-Language.
- The pool daily cap is calculated from exit-state caps (previously it always
  returned `None` because port snapshots do not carry `daily_cap`).

### Migration

- `c3d4e5f6a7b8` adds `load_probe_runs.marketplace`, `.urls`,
  `.by_marketplace`, `load_probe_attempts.marketplace`, and
  `block_probe_runs.marketplace`.

## 2026-12-03

### Added

- **Durable load tests:** `POST /admin/api/load-probes` accepts
  `runner: "api" | "durable"` and any duration up to 48 hours. Durable runs are
  queued in `load_probe_runs`, claimed by `scripts/soak.py --control`, survive
  API restarts, and can be stopped from the Block lab. A 5/min × 24 h test is
  supported from the UI.
- **System health page:** `GET /admin/api/system/metrics` reports host CPU and
  memory plus per-service CPU/memory for the API, worker, beat, admin UI, and
  load runner (cgroup v2, with a `systemctl show` fallback). The admin has a
  new **System health** page.

### Changed

- Block lab stop is now ownership-aware: stopping an external durable run sets
  `stop_requested` instead of returning “Load probe not found or already
  finished”. A finished run returns 409; an unknown ID returns 404.
- `GET /admin/api/load-probes` returns run summaries only; attempts are loaded
  per run from `GET /admin/api/load-probes/{run_id}`. This keeps the 3-second
  poll cheap during multi-day tests with thousands of attempts.
- `load_probe_runs` adds `runner`, `stop_requested`, and `requested_by`
  (Alembic `b7c1d2e3f4a5`).

### Fixed

- Product lookup: variant selection and the variant-options grid are clearer,
  shipping options/Prime/discount/attributes are shown, currency is no longer
  hard-coded to AED, and the image gallery no longer resets on unrelated
  re-renders.
- `deploy/nginx-amazon.conf` hostname typo (`aghjanloo` → `aghajanloo`).

## 2026-11-14

### Added

- **Per-variant enrichment:** `POST /v1/products/resolve` with
  `enrich_variants: true` now fetches each non-selected variant page (max 10,
  3 concurrent) and fills the variant's `price`, `image` and `availability`.
  Results are cached for 10 minutes and return `enrichment: "variants"` or
  `"partial"`. This is opt-in and adds N+1 fetches.
- **Timed load probes in the Block lab:** 5-minute latency test and 1-hour
  throughput test, with start/stop, live progress, history and a projected
  daily capacity. Results persist in `load_probe_runs` / `load_probe_attempts`.
- **API tester page:** `/api-tester` in the admin console sends a real
  `/v1/products/resolve` request with `wait_ms`, `refresh` and
  `enrich_variants`, and shows the JSON response, status and cache headers.

### Changed

- Variant data is no longer documented as “not implemented / 501”.
- Docs now reflect the current **120 s per-exit pacing** and
  **15 min → 1 h → 6 h → 24 h** cooldown ladder.

### Documentation updated in the same change

- `README.md`
- `docs/API.md`
- `docs/PUBLIC_API.md`
- `docs/CLIENT_BRIEF.md`
- `docs/architecture.html`
- `docs/openapi.json`

### API additions

- `GET /admin/api/load-probes`
- `POST /admin/api/load-probes`
- `POST /admin/api/load-probes/{run_id}/stop`
