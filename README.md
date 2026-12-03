# Amazon.ae Product Resolver — MVP

Self-hosted, API-only MVP. It accepts an Amazon.ae product/variant URL, fetches
**one product page**, and returns:

- the selected variant's title, price, list price, availability, rating, images,
  seller and fulfilment;
- the variant options that exist on that page (ASIN + labels + swatch image when
  present);
- no prices/images for unselected variants. When a user selects another variant,
  call the API again with that variant's ASIN/URL.

The service does **not** speak VLESS/AnyTLS/Snell. It expects one local SOCKS or
HTTP proxy port per VPN proxy. Your existing v2rayN / sing-box / mihomo client
supplies those ports.

Visual system design: [`docs/architecture.html`](docs/architecture.html), also
served at `http://127.0.0.1:8000/architecture` when the API is running.

## Quick start

```bash
cd /home/dante/Desktop/amazon-ae-mvp

# The virtualenv is already installed in this workspace.
./scripts/dev_postgres.sh start
./scripts/dev_postgres.sh migrate
cp -n config/egresses.example.yaml config/egresses.yaml

# Check one proxy (each check sends a real Amazon request).
.venv/bin/python scripts/check_egress.py --name ae-emirates

# In a separate terminal: start the imported sing-box proxy ports
./scripts/run_singbox.sh

# Run the API
./run.sh
# or: .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# In separate terminals: the background worker and scheduler
./scripts/run_worker.sh
./scripts/run_scheduler.sh
```

Start sing-box **before** the worker if you want the worker to discover all
10001–10060 exits at startup. If you start new proxy ports later, restart the
worker or run **Discover exit IPs** and then restart the worker.

The Celery worker must run on the host (not in a normal Docker network) because
it uses the local sing-box proxy ports on `127.0.0.1`.

The API uses PostgreSQL through async SQLAlchemy + `psycopg`. Configure the
split `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, and
`POSTGRES_PASSWORD` values in `.env`. The database name and password are
intentionally blank in `.env.example`; fill them yourself. The local
development helper starts a project cluster and creates the configured
databases:

```bash
./scripts/dev_postgres.sh start
./scripts/dev_postgres.sh migrate
```

Alembic is the schema source of truth. `DB_AUTO_CREATE=true` is convenient for
local development; for production run `alembic upgrade head` explicitly.

### Redis cache and idempotency

Redis is an optional hot cache in front of PostgreSQL. If Redis is unavailable,
the API continues to work from PostgreSQL and idempotency is disabled.

```bash
REDIS_HOST=127.0.0.1
REDIS_PORT=6379
REDIS_DB=0
REDIS_USERNAME=
REDIS_PASSWORD=
REDIS_ENABLED=true
REDIS_KEY_PREFIX=amz:dev
IDEMPOTENCY_TTL_SECONDS=86400
```

Keys are versioned and namespaced:

```text
amz:{env}:product:v1:{marketplace}:{asin}
amz:{env}:idem:{endpoint}:v1:{sha256(idempotency-key)}
```

Send `Idempotency-Key` on `POST /v1/products/resolve` or
`POST /v1/products/import` to make retries safe. The same key returns the
original response for `IDEMPOTENCY_TTL_SECONDS`; a concurrent duplicate gets
`409` while the first request is still in progress.

For durable idempotency and queue use, enable Redis AOF:

```conf
appendonly yes
appendfsync everysec
maxmemory-policy allkeys-lru
```

The product cache is always reconstructible from PostgreSQL; only idempotency
keys rely on Redis persistence.

### Persistent jobs (Celery + Redis)

Product fetches run through a durable job pipeline:

- `POST /v1/products/resolve` and `/v1/products/import` create rows in `jobs`.
- Celery publishes the job ID to Redis DB 1.
- Workers claim jobs with a lease, execute the fetch, and persist results and
  every attempt in `job_attempts`.
- Transient failures retry with backoff; permanent failures stop immediately.
- Exhausted retries become `dead` (application-level dead-letter state).
- `sweep_jobs` re-enqueues stale/running jobs and releases expired quota
  reservations. Run `scripts/run_scheduler.sh` for the Beat schedule.
- Job polling and admin inspection read PostgreSQL, not Celery result state.

```bash
JOB_BACKEND=celery
CELERY_BROKER_DB=1
CELERY_TASK_MAX_RETRIES=2
JOB_MAX_ATTEMPTS=3
JOB_LEASE_SECONDS=300
```

Set `JOB_BACKEND=inline` for tests or single-process development; it uses the
same persistent job tables and executor without Celery.

### Product catalog and freshness

Products are stored in PostgreSQL with one row per `(marketplace, variant ASIN)`.
There is no duplicate product row for repeated searches or URL forms.

Each row tracks:

- title, parent ASIN, canonical URL, and full JSONB payload
- `fetched_at`, `last_attempt_at`, `last_error`, and `fetch_count`
- Redis hot-cache entry `amz:{env}:product:v1:{marketplace}:{asin}`

`CACHE_TTL_SECONDS` controls freshness (default 10 minutes). A stale product is
a cache miss, so the next resolve queues a fresh Amazon fetch. A failed fetch
keeps the previous payload and `fetched_at`, records `last_error`, and does not
count against the user quota.

Admin APIs:

```text
GET  /admin/api/products?q=&stale=true
GET  /admin/api/products/{marketplace}/{asin}
POST /admin/api/products/{marketplace}/{asin}/refresh
```

The Next.js **Products** page supports ASIN/title search, stale filtering,
payload inspection, and manual refresh.

The example proxy config points at v2rayN's local SOCKS port:

```yaml
egresses:
  - name: proxy
    proxy: socks5h://127.0.0.1:10808
    geo: US
    enabled: true
    min_gap_seconds: 120
    daily_budget: 300
```

Add one entry per local proxy port. For 10 locations, expose 10 local ports
(for example 10001–10010) from your proxy clients and list them here. Prefer a
UAE proxy for UAE pricing. Set `PREFER_GEO=AE` in `.env` if you have one.

### Turning VLESS configs into local ports

If you have raw `vless://` configs, this helper generates an Xray config and
starts a local SOCKS port. It never prints the URL back:

```bash
.venv/bin/python scripts/vless_egress.py \
  --url "vless://..." \
  --port 10001 \
  --name usa-3 \
  --geo US \
  --run
```

It prints the matching `egresses.yaml` snippet. Run one instance per VLESS
config on a different port. For AnyTLS/Snell, use your existing sing-box or
mihomo client and add its local port instead.

The imported Sadra profile is generated at `config/singbox/sadra.json` with
ports 10001–10060. It must be running for those egresses to exist:

```bash
./scripts/run_singbox.sh
# or: ~/.local/share/v2rayN/bin/sing_box/sing-box run -c config/singbox/sadra.json
```

If only `socks5h://127.0.0.1:10808` is listening, the other egress entries will
be unavailable and discovery will report them as unreachable.

The service uses system `curl` as its HTTP transport. During testing, `curl`'s
TLS fingerprint was accepted by amazon.ae where default Python HTTP clients
received Amazon's "automated access" page. If `curl` is also blocked on a
proxy, that exit IP is flagged; rotate to another exit IP and wait for the cooldown.

## Admin UI — Next.js

The frontend is a separate repository at `../amazon-ae-admin`. It is a Next.js
16 console with JWT sign-in, role-based navigation, Overview, API analytics,
Users & tokens, Proxies, Exit IPs, Proxy usage, API tester, Block lab, plus personal
Dashboard, Request history, and My tokens pages for every signed-in user. It
proxies `/api/*` to the FastAPI admin API and `/auth/*` + `/v1/*` to the
corresponding backend routes.

```bash
cd ../amazon-ae-admin
./run.sh
# or: npm install && npm run dev
```

Open:

```
http://127.0.0.1:3000
```

Sign in with an account created by an admin. For the first account, set
`BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in the backend `.env`
before starting it. The bootstrap user is created only when the email does not
already exist.

```bash
BOOTSTRAP_ADMIN_EMAIL=admin@local
BOOTSTRAP_ADMIN_PASSWORD='change-this-password'
```

The UI keeps access tokens in memory and refresh tokens in the HttpOnly
`amazon_ae_refresh` cookie. Light/dark themes are supported; the toggle is in
the sidebar footer and mobile header.

Backend URL override:

```bash
cp .env.example .env.local
# BACKEND_URL=http://127.0.0.1:8000
```

The page is a small self-hosted control panel (no framework, no external assets).
Rate limiting, cookies, cooldown and retirement are keyed by **real exit IP**,
not by proxy name; multiple local ports that share an exit IP share one budget.
It shows:

- **exit IPs**: real public IP behind each proxy, geo, status, requests vs
  per-IP cap, successes/blocks, consecutive blocks, cooldown/retirement;
- **reset** an exit IP (clears its cookies, cooldown and retirement);
- **discover exit IPs** through all configured proxies;
- every proxy: geo, proxy address, exit IP, health, cooldown, today's
  requests/budget, successes, blocks, last latency/status/error;
- **add proxy**: name, local proxy URL, geo, minimum gap, daily budget, enabled;
- **test** one proxy with a single real Amazon request;
- enable/disable/delete proxies;
- persisted daily usage history (7 days by default).

Config changes are written atomically to `config/egresses.yaml` with a
`.bak` copy and mode `0600`. The fetcher hot-reloads; stats survive the reload.
The UI rewrites the YAML, so comments in the file are not preserved.

Security:

- The console requires an `admin` JWT. Admin API calls also accept
  `X-Admin-Token` when `ADMIN_TOKEN` is set (for CLI scripts). There is no
  unauthenticated loopback bypass.
- The UI only accepts **local** `socks5h://`, `socks5://`, `http://`, or
  `https://` proxy ports. Remote proxy hosts are rejected unless
  `ALLOW_REMOTE_PROXY=true`.
- Proxy URLs are returned only in masked form (`proxy_display`); credentials are
  replaced with `***@`.

### Sadra sing-box import

The active Sadra profile was imported with `scripts/import_singbox.py`:

- 60 Snell/AnyTLS outbounds → local SOCKS ports `10001–10060`
- the existing local v2rayN port is kept as proxy **`proxy`** (`10808`)
- total: **61 proxies** in `config/egresses.yaml`
- generated sing-box config: `config/singbox/sadra.json` (mode `0600`,
  gitignored; it contains credentials)
- sing-box runs with:

```bash
.venv/bin/python scripts/import_singbox.py --run
```

Stop it with:

```bash
pkill -f 'sing-box run -c .*sadra.json'
```

Proxy names are sanitized from the tags, for example `ae-emirates`, `us-usa-01`,
`nl-nld-01`, `gr-greece`. The service prefers `geo=AE` first and rotates on a
block. In a live test, the AE proxy and `proxy` were blocked, and the service
successfully fell back to `gr-greece`, returning AED 197.98 in ~4.97 s.

Not every imported outbound is healthy; check individual proxies with:

```bash
.venv/bin/python scripts/check_egress.py --name ae-emirates
```

### Block lab

The admin page runs timed load tests (no cache) and shows live and persisted
results. Each test uses real Amazon fetches through the proxy pool, so it
consumes daily budgets and may trigger cooldowns:

- **Latency · 5 minutes** — sequential fetches; reports average, p50 and p95
  response time. Runs inside the API process.
- **Load test · custom duration** — sustained fetches at a target rate
  (max 30/min) for 1–48 hours. Choose the **durable** runner (recommended) or
  the API process. Durable runs are persisted in `load_probe_runs`, claimed by
  the `amazon-ae-soak` service (`scripts/soak.py --control`), survive API
  restarts, and can be stopped from the UI.

The form also selects the **marketplace**: `Amazon.ae`, `Amazon.com`, or
`Mixed` (alternating AE/COM). The pools come from `BLOCK_PROBE_URLS_AE`
(falling back to `BLOCK_PROBE_URLS`) and `BLOCK_PROBE_URLS_COM`; the UI shows
how many products each pool has. The run stores the exact URL snapshot and
per-marketplace counters, so a retired/resumed run keeps the same products and
the results show AE vs COM success/block rates separately.

The form previews the projected fetch count against the exit-pool daily cap.
Only one run can be live at a time (API or durable), and it can be stopped
from the UI. The list endpoint returns run summaries only; the **Details**
button loads the latest attempts for one run, so a 24-hour test with thousands
of attempts does not slow the 3-second poll.

Amazon.com generally has stricter bot mitigation than Amazon.ae, especially
from non-US exits. The `.com` pool prefers US exits, but the pool has only a
few of them; expect a different block rate than `.ae`.

The admin **System health** page shows live host CPU/memory and per-service
CPU/memory for `amazon-ae-api`, `amazon-ae-worker`, `amazon-ae-beat`,
`amazon-ae-next`, and `amazon-ae-soak`, sampled from cgroup v2 (including Celery
child processes) with a `systemctl show` fallback.

The page also shows read-only results from `scripts/block_probe.py`. That
script deliberately drives one proxy until Amazon blocks it, then probes until
the block clears:

```bash
.venv/bin/python scripts/block_probe.py \
  --egress proxy \
  --marketplace ae \
  --interval 60 \
  --max-requests 20 \
  --release \
  --release-interval 120 \
  --yes
```

Use `--marketplace com` (or `mixed`) to select the other pool. The script
writes the marketplace to the run and the Block lab results table shows it.

It writes raw attempts and a summary to PostgreSQL (`block_probe_runs` and
`block_probe_attempts`) and `data/block_probe/<run-id>.json`, and the results appear in the **Block lab**
section of the Next.js admin (`:3000`). It does not update the service's own cooldown or usage
counters — it is a separate experiment. Full methodology:
[`docs/BLOCK_TEST.md`](docs/BLOCK_TEST.md).

Useful fields: `successes_before_block`, `attempts_before_block`,
`first_block_at`, `released_at`, `block_duration_s`, and the per-attempt
classification (`success` / `blocked` / `error`).

## API

Full human-readable docs: [`docs/API.md`](docs/API.md). Offline OpenAPI schema:
[`docs/openapi.json`](docs/openapi.json).

When the service is running:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`
- Architecture / system design UI: `http://127.0.0.1:8000/architecture`
- Admin UI (Next.js): `http://127.0.0.1:3000`
- Markdown API guide: `http://127.0.0.1:8000/api-guide`

Regenerate the offline schema after changing endpoints:

```bash
.venv/bin/python scripts/export_openapi.py
```

### Resolve a product/variant URL

```bash
# Get an access token first (see Authentication below).
ACCESS=$(curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"user@example.com","password":"your-password"}' | jq -r .access_token)

curl -s -X POST http://127.0.0.1:8000/v1/products/resolve \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{"url":"https://www.amazon.ae/dp/B0CNT61VMZ"}' | jq
```

Every `/v1` route requires that `Authorization: Bearer <access_token>` header.
`/healthz`, `/docs`, and `/` are public.

Response: `200` with the product, or `202` with a job ID if the fetch is still
running (cold/blocked proxy, or `wait_ms` elapsed).

```json
{
  "requested_asin": "B0CNT61VMZ",
  "parent_asin": "B0CR5WGJVY",
  "marketplace": "amazon.ae",
  "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
  "selected": {
    "asin": "B0CNT61VMZ",
    "title": "EPOMAKER x AULA F75 Gasket Mechanical Keyboard with Knob",
    "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
    "price": {
      "amount": "197.98",
      "currency": "AED",
      "list_amount": "293.99",
      "discount_amount": "96.01",
      "discount_percent": 33.0
    },
    "shipping": {
      "delivery_location": "Dubai",
      "free": true,
      "cost": { "amount": "0.00", "currency": "AED" },
      "delivery_time": "Friday, 13 November",
      "method": "standard",
      "prime_eligible": false,
      "prime_delivery_time": null,
      "options": [
        {
          "method": "standard",
          "price_text": "FREE",
          "free": true,
          "cost": { "amount": "0.00", "currency": "AED" },
          "delivery_time": "Friday, 13 November",
          "program": "cfs"
        },
        {
          "method": "express",
          "price_text": "Rush",
          "free": null,
          "cost": null,
          "delivery_time": "Today by 4:31 PM",
          "program": "express"
        }
      ]
    },
    "availability": "in_stock",
    "rating": { "value": 4.5, "count": 4143 },
    "images": ["https://m.media-amazon.com/images/I/61EtsD0mfLL._AC_SX679_.jpg"],
    "seller": "EPOMAKER AE",
    "fulfilled_by": "Amazon",
    "attributes": { "Color": "Light Blue", "Size": "LEOBOG Reaper Switch" }
  },
  "variant_dimensions": [
    {
      "key": "color_name",
      "label": "Color",
      "values": [
        { "value": "Light Blue", "asin": "B0CNT61VMZ", "selected": true }
      ]
    }
  ],
  "variant_options": [
    {
      "asin": "B0CNT61VMZ",
      "attributes": { "Color": "Light Blue", "Size": "LEOBOG Reaper Switch" },
      "swatch_image_url": "https://m.media-amazon.com/images/I/41VXRZXVpUL._SS64_.jpg",
      "price": {
        "amount": "197.98",
        "currency": "AED",
        "list_amount": "293.99",
        "discount_amount": "96.01",
        "discount_percent": 33.0
      },
      "image": "https://m.media-amazon.com/images/I/61EtsD0mfLL._AC_SX679_.jpg",
      "selected": true
    }
  ],
  "variant_options_complete": true,
  "enrichment": "none",
  "fetched_at": "2026-11-11T10:00:00+00:00",
  "cache_hit": false,
  "latency_ms": 5900
}
```

Other endpoints:

```text
GET  /v1/products/{asin}?marketplace=amazon.ae   cached product
GET  /v1/jobs/{job_id}                            job status/result
POST /v1/products/import                          {"urls":[...]} max 50
GET  /v1/egresses                                 proxy health
GET  /healthz                                     service stats
```

### Authentication

JWT authentication is the primary path. Access tokens are short-lived bearer
tokens; refresh tokens rotate on every use.

| Endpoint | Purpose |
| --- | --- |
| `POST /auth/token` | Machine login; returns access + refresh tokens in JSON |
| `POST /auth/login` | Browser login; refresh token is set as an HttpOnly cookie |
| `POST /auth/refresh` | Rotate the refresh token and issue a new access token |
| `POST /auth/logout` | Revoke the current access token and refresh family |
| `POST /auth/logout-all` | Revoke every token for the signed-in user |
| `GET /auth/me` | Current JWT user and token metadata |
| `GET /auth/tokens` | Current user's token metadata |
| `POST /auth/tokens/{jti}/revoke` | Revoke one of the user's own tokens |

Get a token pair:

```bash
curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"user@example.com","password":"your-password"}'
```

Use the **access token** on every `/v1` request:

```http
Authorization: Bearer <access_token>
```

Do not use the `refresh_token` for `/v1` calls, and do not paste a JWT into the
legacy `X-API-Key` header.

#### Authorizing in Swagger UI

Open `http://127.0.0.1:8000/docs`, click **Authorize**, and choose
**HTTPBearer** for a JWT. Paste only the `access_token` value; Swagger adds the
`Bearer ` prefix. **LegacyApiKey** (`X-API-Key`) is only for legacy `amz_...`
keys, not JWTs. If you use the per-operation `authorization` header field
instead, enter the full value: `Bearer <access_token>`.

If a `/v1` call returns `401 Token expired`, refresh the token or sign in again.
A refresh token is only valid at `POST /auth/refresh`.

Refresh before or after the 15-minute access token expires:

```bash
curl -s -X POST http://127.0.0.1:8000/auth/refresh \
  -H 'content-type: application/json' \
  -d '{"refresh_token":"<refresh_token>"}'
```

Defaults: access token **15 minutes**, refresh token **7 days**. Change them with
`ACCESS_TOKEN_MINUTES` and `REFRESH_TOKEN_DAYS`. Refresh tokens are single-use;
reusing a rotated token revokes the whole token family. Logging out also adds
the current access-token `jti` to a blacklist until its natural expiry.

### RBAC and ABAC

Both policies are enforced in the backend, not just the UI.

**RBAC (role-based access control)** decides which route families a principal
may use:

- `owner` — the single account named by `BOOTSTRAP_ADMIN_EMAIL`. Full access:
  users, admins, proxies, exits, overview, products, testing tools, and
  per-user filters. Only the owner can create users/admins or disable accounts.
- `admin` — product lookup, global products, own dashboard/history/analytics,
  proxies, exit IPs, proxy usage, Block lab, API tester, System health, and own
  jobs. Cannot manage users, see Overview, or create admins.
- `user` — product lookup, global products, own dashboard/history/analytics,
  and docs.

Login is by **username** (email is optional/legacy and can also be used as the
login identifier). The role is a signed JWT claim and is re-checked against the
`users` table on every request, so changing a role or disabling an account takes
effect immediately.

**ABAC (attribute-based access control)** decides what a request may touch and
how much it may consume:

- **Subject attributes**: `active`, `role`, `daily_quota`, and the token's
  `type` (`access` vs `refresh`) and `jti`.
- **Resource attributes**: token ownership (`user_id`), event ownership
  (`api_events.user_id`), and the resource being read (`/v1/me`,
  `/v1/usage`, `/v1/history` always scope to the authenticated `user_id`).
- **Action/environment attributes**: the requested route, the token's
  revocation/blacklist state, and the user's request count for the current UTC
  day.

Examples: a user cannot read another user's tokens or history even if they know
the ID; a disabled account is rejected on both access and refresh; an access
token cannot be used at `/auth/refresh`; and a request over
`daily_quota` returns `429`. Admin-only routes combine RBAC (role) with ABAC
(active account and valid, unrevoked access token).

### Public API access

`/v1` requires authentication (`API_REQUIRE_KEY=true` by default). JWT access
tokens are preferred; legacy per-client API keys remain available while
`LEGACY_API_KEYS_ENABLED=true`.

- Send `Authorization: Bearer <JWT>`.
- In Swagger UI, use **HTTPBearer** for JWTs; **LegacyApiKey** is only for
  `amz_...` keys.
- Create users and inspect active tokens in the Next.js admin under
  **Users & tokens**.
- Each user has a daily quota; usage and recent requests are tracked per
  `user_id`.
- Users can inspect themselves with `GET /v1/me`, `GET /v1/usage`,
  `GET /v1/usage/series`, and `GET /v1/history`.
- Admins see all users, active tokens, and charts under **API analytics**.

Legacy clients can still send `X-API-Key: amz_...` or
`Authorization: Bearer amz_...`. Disable the legacy path with
`LEGACY_API_KEYS_ENABLED=false` once all clients have migrated. The optional
global `API_KEY` env var is also still accepted.

## Behaviour and limits

- **One page per normal request.** The variant list comes from the page's
  `twister` data; selected price/images come from the same page. No child fetches.
- **Variant enrichment is opt-in.** `enrich_variants=true` fetches each
  non-selected variant page (up to 10, 3 concurrent) to fill that variant's
  `price`, `image` and `availability`. It is N+1 fetches and noticeably slower;
  results are cached for 10 minutes and the selected variant is always free.
- **Shipping and Prime:** the selected page returns delivery location, free/paid
  shipping, delivery estimate, standard/express options, and Prime eligibility.
  Prime comes from the product-level `isPrime` flag or product-scoped badges; it
  is not inferred from “Fulfilled by Amazon”. Unknown Prime state is `null`.
- **Discount:** `discount_amount` is computed from list/current price;
  `discount_percent` uses Amazon’s displayed percentage when present, otherwise
  computes it.
- **Cache:** 10 minutes per ASIN. Repeat requests and variant switches are cache
  hits.
- **Latency:** a warm live fetch took **3.49 s** through the AE exit, plus
  ~0.15 s parsing. `202 + polling` covers cold/blocked cases.
- **Blocking:** the block kind is classified (`automated_access`, `captcha`,
  `waf_challenge`, `rate_limited`, `soft_block`). The exit IP is cooled down with
  an escalation ladder **15 min → 1 h → 6 h → 24 h**, its cookie jar is deleted,
  and it is **retired** after 4 consecutive blocks. The next distinct exit IP is
  tried. If all are cooling/retired, the API returns `503` with `Retry-After`.
- **Pacing:** default **120 s per real exit IP** with **±30% jitter**, one
  request in flight per exit, and a **150 requests/day per-IP cap**. Multiple
  local ports that share an exit IP share this budget. The per-port
  `daily_budget` still caps its own contribution. A one-hour stress test at
  60 s/port without cooldown showed ~51% success; the service's cooldown and
  rotation are designed to avoid that sustained state.
- **Capacity:** with ~50 healthy exit IPs at 120 s each, the ceiling is about
  **25 fresh fetches/minute**. A 5-minute test at 30/min accepted 150 requests,
  but only 66 returned 200 immediately; 81 were queued as 202 and 3 failed.
  Of the queued jobs, 80 succeeded later: **146/150 eventual success (97.3%)**.
  Use **20–25/min** as the safe sustained target; 30/min creates a backlog.
  Cache hits bypass this limit.
- **Unverified exits:** if exit-IP discovery fails, that proxy is skipped by
  default (`ALLOW_UNVERIFIED_EXITS=false`) so dead ports do not add latency.
- **Not implemented:** short links (`amzn.to`) and other marketplaces.
  Variant enrichment is available via `enrich_variants=true`. Product jobs are
  persistent Celery jobs with retry/dead-letter handling; products, usage, and
  job attempts live in PostgreSQL.

## Tests

```bash
.venv/bin/pytest -q
```

Tests read `TEST_POSTGRES_*` and `TEST_REDIS_*` environment variables. They
default to the local development cluster (`127.0.0.1:55432`, database
`amazon_ae_test`) and Redis DB 15. The schema and Redis test DB are reset
between runs. Start the local cluster first with
`./scripts/dev_postgres.sh start`.

The parser tests use a real Amazon.ae HTML fixture captured for ASIN
`B0CNT61VMZ`, plus an Amazon block-page fixture.

## Project layout

```text
app/
  main.py              FastAPI app + routes
  config.py            settings (.env)
  models.py            API/domain models
  errors.py            error taxonomy
  egress_config.py     validated egress config model
  db/
    engine.py          async psycopg engine + session factory
    models.py          SQLAlchemy ORM schema
  alembic/             migrations
  admin/
    config_store.py    atomic YAML read/write + backup + 0600
    routes.py          /admin API
  parser/url.py        ASIN extraction and SSRF-safe allow-list
  parser/amazon.py     single-page parser + twister variant extraction
  fetchers/curl.py     egress pool, curl transport, pacing, cooldown, hot reload
  fetchers/mock.py     fixture-backed fetcher for tests
  api_auth.py          JWT + legacy API key auth, quota enforcement
  auth_deps.py          access/admin dependencies
  auth_routes.py        login, refresh, logout, me, token listing
  jwt_service.py        issue, verify, rotate and reuse detection
  services/auth_store.py users, token families, access-token blacklist
  services/api_store.py clients, keys, event tracking
  services/quota.py     daily fetch quota + reservation lifecycle
  services/redis_cache.py Redis product cache wrapper
  services/idempotency.py Redis request idempotency
  services/job_store.py persistent job + attempt repository
  services/job_executor.py retry/quota-aware job execution
  services/job_dispatch.py Celery/inline dispatchers
  celery_app.py         Celery configuration and Beat schedule
  tasks.py              resolve_product and sweep_jobs tasks
  worker.py             per-process async worker runtime
  services/            cache, jobs, product service, stats, usage, block-probe reader
  services/cache.py    PostgreSQL catalog + Redis product cache
  services/usage.py    egress counters + persisted exit state
../amazon-ae-admin/    Next.js admin console (separate repo)
config/egresses.example.yaml
config/singbox/       generated sing-box config (gitignored, 0600)
scripts/check_egress.py
scripts/block_probe.py
scripts/dev_postgres.sh
scripts/run_worker.sh
scripts/run_scheduler.sh
scripts/run_singbox.sh
scripts/import_singbox.py
tests/fixtures/        real product page + block page
```

## Security / operations

- Bind to `127.0.0.1` by default. The service accepts arbitrary user URLs, so the
  parser enforces an `amazon.ae` host allow-list and rejects embedded credentials.
- Set a strong `JWT_SECRET` before exposing the API. Rotating it invalidates all
  existing JWT sessions.
- Set `AUTH_COOKIE_SECURE=true` when the frontend is served over HTTPS.
- Proxy ports should listen on localhost only. Do not expose them publicly.
- Do not commit `config/egresses.yaml` or `.env`; both are gitignored.
- The VLESS URL pasted into the chat was **not** written to this project. Treat it
  as exposed and rotate it.
- Amazon's Conditions of Use prohibit automated data collection. This is a
  self-hosted implementation, so the ToS/legal risk stays with you. Keep volume
  low and private.

## Next steps

1. Open the Next.js admin at `http://127.0.0.1:3000`, add your local proxy ports, and test each one.
2. Run `scripts/check_egress.py` until you have 3+ healthy proxies.
3. Start `./run.sh` and resolve 20 real product URLs.
4. Use `enrich_variants=true` only when per-variant prices matter; it adds one
   fetch per variant and is best run as a background/async job.
