# Amazon.ae Product Resolver — Client/Technical Brief

**Basis and scope.** This brief reflects the current working tree on `master`, which includes uncommitted load-probe and client-kit files. Evidence used: `app/`, `alembic/`, `scripts/`, `tests/`, `docs/`, `README.md`, and `client-kit/`. Where docs and code disagree, code is treated as authoritative. Sensitive runtime files (`.env`, egress YAML, generated proxy configs) were not read or reproduced. No secrets, passwords, tokens, API keys, IPs, internal hostnames, or `.env` values appear below. Items that cannot be verified from the repository are marked **UNVERIFIED**.

---

## 1. PURPOSE

This is a self-hosted, API-only Amazon.ae product and variant resolver. It accepts an Amazon.ae product/variant URL, validates the host and extracts the ASIN, fetches **one** Amazon.ae product page through a pool of local VPN/proxy exits, and returns the selected variant’s title, price, discount, shipping, availability, rating, images, seller and fulfilment information, plus the variant labels, ASINs and swatch images found on that same page. It is positioned for applications and operators that need Amazon.ae product data without building their own scraping, proxy-rotation, caching and quota stack. The repository contains the backend API, auth, persistent jobs, admin API, operational scripts and sales collateral; it does **not** contain a customer-facing storefront, search/discovery API, or a production deployment manifest.

---

## 2. IMPLEMENTED FEATURES

### Features that work today

| Feature | Evidence | Test / verification notes |
|---|---|---|
| Amazon.ae URL validation and ASIN extraction | `app/parser/url.py` | Supports `/dp/ASIN`, `/gp/product/ASIN`, `/gp/aw/d/ASIN`, `/exec/obidos/ASIN/...`, `/o/ASIN/...`, and `?asin=`. Rejects non-Amazon.ae hosts, short links and embedded credentials. Covered by `tests/test_url.py`. |
| Single-page product parsing | `app/parser/amazon.py` | Extracts title, price/list price/discount, availability, rating, images, seller, fulfilled-by, shipping options and delivery location. Covered by `tests/test_parser.py` against a real Amazon.ae HTML fixture. |
| Selected variant and variant options | `app/parser/amazon.py`, `app/models.py` | Returns `selected`, `variant_dimensions`, `variant_options`, swatches and `variant_options_complete`. Only the selected variant has price/image; other options carry labels/ASIN/swatch. Covered by `tests/test_parser.py` and `tests/test_api.py`. |
| Curl-based egress pool | `app/fetchers/curl.py`, `app/fetchers/policy.py` | Groups local proxy ports by real exit IP, prefers configured geo, rotates on block, paces requests, applies jitter, cooldown and retirement, and persists exit state. Covered by `tests/test_exit_policy.py` and `tests/test_fetcher_curl.py`. |
| Block classification and cooldown | `app/fetchers/policy.py` | Detects automated-access, CAPTCHA, WAF challenge, rate-limit and soft-block responses. Cooldown ladder is 15 min → 1 h → 6 h → 24 h; CAPTCHA has a 6 h minimum; four consecutive blocks retire the exit. Covered by `tests/test_exit_policy.py`. |
| Product cache | `app/services/cache.py`, `app/services/redis_cache.py` | PostgreSQL is the source of truth; Redis is an optional read-through cache. TTL is configurable, default 10 minutes. Product rows track `fetched_at`, `last_attempt_at`, `last_error` and `fetch_count`. Covered by `tests/test_api.py`, `tests/test_redis.py`, `tests/test_products.py`. |
| Persistent job pipeline | `app/tasks.py`, `app/worker.py`, `app/services/job_store.py`, `app/services/job_executor.py`, `app/services/job_dispatch.py` | Jobs and attempts are stored in PostgreSQL; workers claim with leases, retry transient failures with backoff, mark exhausted jobs `dead`, and a sweeper requeues stale/queued work. Tests cover the executor, retries, dead-letter state and admin inspection. Real Celery broker/worker execution is **UNVERIFIED** in tests. |
| Batch import | `app/main.py` | `POST /v1/products/import` accepts up to 50 URLs, reserves quota all-or-nothing, creates jobs and returns 202. Covered by `tests/test_api.py` and `tests/test_jwt_auth.py`. |
| Idempotency | `app/services/idempotency.py`, `app/main.py` | Redis-backed idempotency for resolve/import. Same key replays the original response; concurrent duplicate returns 409; disabled when Redis is unavailable. Covered by `tests/test_redis.py` and `tests/test_jwt_auth.py`. |
| JWT authentication | `app/auth_routes.py`, `app/jwt_service.py`, `app/services/auth_store.py`, `app/api_auth.py` | Access/refresh token pairs, refresh rotation, reuse detection and family revocation, access-token blacklist, Argon2 password hashing, role checked against the database on every request. Covered by `tests/test_jwt_auth.py`. |
| Legacy API keys | `app/services/api_store.py`, `app/api_auth.py`, `app/admin/routes.py` | Per-client keys with SHA-256 hashes, prefixes, revocation and optional global legacy key. Covered by `tests/test_api_access.py`. |
| Daily quotas | `app/services/quota.py`, `app/main.py` | Per-user/per-client daily fetch quota with reservations, consumption and release; 429 with quota headers when exceeded. Covered by `tests/test_quota.py` and `tests/test_jwt_auth.py`. |
| Usage and analytics | `app/services/api_store.py`, `app/main.py`, `app/admin/routes.py` | Per-user and per-client request events, daily rollups, recent history and hour/day/month timeseries. Covered by `tests/test_jwt_auth.py`. |
| Admin API | `app/admin/routes.py` | Egress CRUD/test/discover/reset, usage history, block-probe results, load probes, users, tokens, API clients, keys, jobs, product catalog and analytics. Covered across `tests/test_admin.py`, `tests/test_jwt_auth.py`, `tests/test_products.py`, `tests/test_load_probe.py`. |
| Product catalog admin | `app/services/cache.py`, `app/admin/routes.py` | Search by ASIN/title, stale filter, payload inspection and manual refresh (queues a job and invalidates Redis). Covered by `tests/test_products.py`. |
| Block lab | `app/services/block_probe.py`, `scripts/block_probe.py`, `docs/BLOCK_TEST.md` | Read-only DB view of block-probe runs; the CLI script deliberately drives one proxy until blocked and records attempts/results. Store is covered by `tests/test_block_probe_store.py`; the live script is not end-to-end tested. |
| Timed load probes | `app/services/load_probe.py`, `app/admin/routes.py` | Latency and throughput tests, one active run per API process, stop endpoint, results persisted in PostgreSQL. Covered by `tests/test_load_probe.py`. |
| Egress config management | `app/admin/config_store.py`, `app/egress_config.py` | Validated YAML, atomic writes, `.bak` copy, mode `0600`, duplicate/remote-host rejection, credential masking. Covered by `tests/test_admin.py`. |
| Docs, health and OpenAPI | `app/main.py`, `docs/`, `scripts/export_openapi.py` | `/docs`, `/redoc`, `/openapi.json`, `/architecture`, `/api-guide`, `/public-api-guide`, `/healthz`. OpenAPI schema is checked in and tested for freshness. |
| Offline/mock fetcher | `app/fetchers/mock.py`, `tests/fixtures/` | Fixture-backed fetcher for tests and offline development. Used by the test suite. |

### Stubbed, half-done, TODO, or commented out

- **Variant enrichment is implemented as an opt-in feature.** `enrich_variants=true` fetches each non-selected variant page (max 10, 3 concurrent) and fills that variant's `price`, `image` and `availability`. It is N+1 fetches, cached for 10 minutes, and returns `enrichment: "variants"` or `"partial"` (`app/services/product.py`, `app/models.py`, `tests/test_api.py`).
- **Short Amazon links are explicitly unsupported.** `amzn.to`, `a.co` and `amzn.eu` return a validation error asking for the full Amazon.ae URL (`app/parser/url.py`).
- **Only amazon.ae is supported.** Other marketplaces are rejected; the marketplace/currency map contains only Amazon.ae/AED (`app/parser/url.py`).
- **No search, category, brand or discovery API exists.** The client-kit proposal mentions a “search/discovery add-on,” but there is no route or parser for it in `app/`.
- **No customer-facing frontend is in this repository.** README describes a separate Next.js admin console and lists its pages; that code is not present, so the UI, framework version and page behavior are **UNVERIFIED**. README also contradicts itself by calling it both a Next.js console and a “small self-hosted control panel (no framework, no external assets).”
- **Legacy in-memory `JobManager` remains but is unused.** `app/services/jobs.py` is imported only by `app/services/__init__.py`; the live API uses the persistent job store/executor.
- **`CurlFetcher.reload()` is never called.** Admin egress changes update the API process’s fetcher, but direct YAML edits are not watched, and the worker does not reload config; new egress config generally requires a worker restart.
- **`EGRESS_COOLDOWN_SECONDS` is effectively unused.** The cooldown ladder is hardcoded in `app/fetchers/policy.py`; the setting appears in `app/config.py` but is not used for the ladder.
- **Legacy residue.** SQLite files and old notes remain under `data/`; runtime code uses PostgreSQL, Redis and Celery. Keep `README.md`, `docs/API.md` and `docs/openapi.json` in sync when behavior changes.
- **No job or auth-token retention job.** `job_retention_seconds` is used only by the legacy in-memory manager; `AuthStore.cleanup_expired()` exists but is not scheduled.
- **`scripts/hourly_sweep.py` is a standalone experiment.** It writes JSONL and is not wired into the admin API.
- **No screenshots are present.** The only visual assets are an SVG architecture diagram and the proposal HTML/PDF.
- **The sales proposal overpromises in places.** Its plan table mentions “usage dashboard and alerts,” “up to 3 API keys,” “admin read-only access,” “custom quota and concurrency,” and “WordPress setup.” The code has no alerting, no read-only admin role, no per-user concurrency limit, no 3-key enforcement, and no WordPress integration.

---

## 3. USER FLOWS

### Actors

| Actor | Role in the system |
|---|---|
| API consumer (JWT user) | Calls `/v1` with a bearer access token; reads products, creates jobs, polls own jobs, views own usage/history, manages own tokens. |
| Legacy API client | Machine client using `X-API-Key: amz_...` or `Authorization: Bearer amz_...`; shares a per-client quota across its keys. |
| Admin | JWT user with `admin` role; full `/admin/api/*` access, including users, tokens, clients, proxies, jobs, products and analytics. Can also use the optional legacy `X-Admin-Token` for CLI scripts. |
| Celery worker | Claims persisted jobs, fetches/parses products, writes cache and job results. |
| Celery Beat / sweeper | Re-enqueues stale or undelivered jobs and releases expired quota reservations. |
| Operational CLI | Runs proxy checks, block probes, hourly sweeps, sing-box imports, OpenAPI export, local PostgreSQL helper. |
| External systems | Amazon.ae, local SOCKS/HTTP proxy ports supplied by VPN clients, PostgreSQL, Redis, and a public IP-echo service for exit discovery. |
| Separate admin frontend | README describes a Next.js console that proxies to `/api`, `/auth` and `/v1`; code is not in this repository, so its behavior is **UNVERIFIED**. |

### Main end-to-end flows

1. **Machine login.** Client calls `POST /auth/token` with email/password → receives access and refresh JWTs. Access token is used on `/v1`; refresh token is only valid at `/auth/refresh`.
2. **Resolve, cache miss.** Client calls `POST /v1/products/resolve` with an Amazon.ae URL → API authenticates, checks idempotency, validates the URL/ASIN, checks cache → on miss, reserves one quota unit, inserts a `jobs` row and enqueues the job ID to Celery → API waits up to `wait_ms` while polling PostgreSQL → worker claims the job, selects an available exit, fetches one page through a local proxy, parses it, upserts the product to PostgreSQL and Redis, marks the job succeeded and consumes quota → API returns `200` with the product, or `202` plus a `job_id` if the wait expires.
3. **Resolve, cache hit.** API finds a fresh product in Redis or PostgreSQL → returns `200` with `X-Cache: HIT`; no Amazon fetch and no quota reservation.
4. **Batch import.** Client calls `POST /v1/products/import` with up to 50 URLs → API validates all URLs, reserves quota for all jobs or none, creates jobs, returns `202` with job IDs → client polls each job.
5. **Job retry and dead-letter.** Transient upstream/block/timeout/budget errors cause `retrying` with a backoff or `Retry-After`-aware delay; after the configured attempts the job becomes `dead`. A sweeper re-enqueues stale/queued jobs, releases expired quota reservations and can mark lease-expired jobs dead.
6. **Admin proxy management.** Admin calls `/admin/api/egresses` to add/update/delete/test an egress or `/admin/api/discover` to refresh exit IPs → config is written atomically to the egress YAML → the API process reloads its fetcher state. The Celery worker does not automatically reload; new egress config normally requires a worker restart.
7. **Admin product refresh.** Admin calls `/admin/api/products/{marketplace}/{asin}/refresh` → API queues a refresh job, invalidates the Redis product key and returns a job ID. The product must already exist in the catalog.
8. **Token lifecycle.** Refresh rotates the refresh token and issues a new pair; reusing a rotated refresh token revokes the whole token family. Logout blacklists the current access token and revokes the refresh family. `logout-all` revokes all user tokens.
9. **Operational experiments.** `scripts/block_probe.py` deliberately drives one proxy until blocked and records block/release timings in PostgreSQL and JSON. The admin “Block lab” reads those results. Timed load probes run inside the API process, consume real proxy budget and can be stopped.

---

## 4. ARCHITECTURE

### Components and responsibilities

| Component | Responsibility | Evidence |
|---|---|---|
| FastAPI application | HTTP routing, auth dependencies, CORS, lifespan wiring, `/v1`, `/auth`, `/admin`, health, docs and static guides. | `app/main.py`, `app/auth_routes.py`, `app/admin/routes.py` |
| Auth subsystem | JWT issue/verify/rotate, access-token blacklist, refresh-family revocation, Argon2 passwords, legacy API keys, admin token. | `app/jwt_service.py`, `app/services/auth_store.py`, `app/api_auth.py`, `app/auth_deps.py` |
| Product service and parser | URL validation, cache lookup, fetch orchestration, single-page parsing, product response construction. | `app/services/product.py`, `app/parser/` |
| Curl fetcher | Selects exits, applies pacing/cooldown, runs system `curl` through local proxies, classifies responses, maintains per-exit state. | `app/fetchers/curl.py`, `app/fetchers/policy.py` |
| Egress config store | Validates and atomically writes the egress YAML; masks proxy credentials in API output. | `app/admin/config_store.py`, `app/egress_config.py` |
| PostgreSQL | System of record for users, tokens, clients, keys, events, usage, quotas, jobs, attempts, products, exit state and probe results. | `app/db/models.py`, `app/db/engine.py`, `alembic/` |
| Redis | Optional product cache and idempotency store; also the default Celery broker (separate logical DB). | `app/services/redis_cache.py`, `app/services/idempotency.py`, `app/celery_app.py` |
| Celery worker | Executes persisted jobs through the same executor used by inline mode. | `app/worker.py`, `app/tasks.py`, `app/services/job_executor.py` |
| Celery Beat | Sends the periodic `sweep_jobs` maintenance task. | `app/celery_app.py`, `scripts/run_scheduler.sh` |
| Admin API | Egress, usage, jobs, products, users, tokens, clients, keys, block-probe and load-probe endpoints. | `app/admin/routes.py` |
| Admin UI | Separate Next.js console referenced by README; not in this repository. | README only — **UNVERIFIED** |
| CLI/probe tooling | Proxy checks, block probes, hourly sweeps, sing-box import, VLESS helper, OpenAPI export, local PostgreSQL helper. | `scripts/` |
| Client kit | Sales proposal/PDF, architecture SVG and intro email generator; not runtime. | `client-kit/` |

### Data flow, in order

1. Client obtains a JWT or presents a legacy API key.
2. `POST /v1/products/resolve` authenticates the principal and checks idempotency.
3. The URL is parsed and constrained to Amazon.ae; the ASIN is extracted.
4. The product cache is checked: Redis first, then PostgreSQL with TTL enforcement.
5. On a cache hit, the API returns immediately with `X-Cache: HIT`; no Amazon fetch or quota reservation.
6. On a miss, the API reserves quota, creates a `jobs` row and publishes the job ID to the Celery broker.
7. A Celery worker claims the job with a lease, then re-checks the product cache (unless `refresh=true`).
8. The curl fetcher selects an available exit IP, acquires the shared pacing slot, runs `curl` through the local proxy, classifies the response and updates exit/usage state. On a block, it cools down or retires that exit and tries the next distinct exit.
9. The parser builds the product response; the cache upserts PostgreSQL and Redis; the worker marks the job succeeded and consumes quota.
10. The API sees the terminal job state and returns `200`; otherwise it returns `202` with a job ID. The client polls `GET /v1/jobs/{job_id}` (ownership-scoped).
11. Admin and CLI flows read/write the same PostgreSQL state, manage egress YAML, and run probes.

### Deployment setup found in the repository

- **No Docker, Docker Compose, Kubernetes, Terraform, systemd unit, Procfile, or CI/CD configuration exists.** The repo contains only Python packaging, shell scripts and application config.
- Deployment is manual and host-based: create a Python virtualenv, install the package, provide PostgreSQL and Redis, install system `curl`, run the API with Uvicorn, run a Celery worker and Beat, and run a local proxy/VPN client that exposes SOCKS/HTTP ports.
- README explicitly says the Celery worker must run on the host, not inside a normal Docker network, because it uses local proxy ports.
- The API binds to loopback by default. TLS termination, reverse proxy, process supervision, backups and monitoring are not included; production hosting details are **UNVERIFIED**.
- Alembic is the schema source of truth; `DB_AUTO_CREATE` defaults to true for local development. README instructs running Alembic explicitly in production.
- Startup performs exit-IP discovery for configured proxies, with a timeout; startup can therefore be delayed by slow or unavailable proxies.
- The separate admin UI is referenced by README but absent from this repository; deploying it is **UNVERIFIED**.

### Diagram

```mermaid
flowchart LR
  subgraph Consumers["Consumers"]
    APIUSER["API consumer<br/>JWT user or legacy key"]
    ADMINUSER["Admin user"]
    ADMINUI["Next.js admin console<br/>separate repo, UNVERIFIED"]
  end

  subgraph App["FastAPI service"]
    API["FastAPI API<br/>/v1, /auth"]
    ADMINAPI["Admin API<br/>/admin/api"]
    DOCS["Swagger / ReDoc / OpenAPI<br/>architecture page"]
  end

  subgraph State["State"]
    PG[("PostgreSQL<br/>catalog, jobs, users, usage")]
    REDIS[("Redis<br/>product cache + idempotency")]
    BROKER[("Redis DB 1<br/>Celery broker")]
  end

  subgraph Jobs["Background processing"]
    WORKER["Celery worker<br/>resolve queue"]
    BEAT["Celery Beat<br/>periodic sweeper"]
    FETCH["CurlFetcher<br/>exit selection, pacing, cooldowns"]
  end

  subgraph External["External / host-local"]
    PROXY["Local SOCKS/HTTP proxy ports<br/>sing-box, v2rayN, mihomo"]
    AMZ["Amazon.ae product pages"]
    IPECHO["Public IP-echo service"]
    CLI["Operational CLI scripts"]
    EGRESS["Egress config YAML"]
  end

  APIUSER -->|"HTTPS JSON + bearer"| API
  ADMINUSER -->|"JWT"| ADMINAPI
  ADMINUI -->|"HTTP, per README"| ADMINAPI
  API --> DOCS
  API <--> PG
  API <--> REDIS
  API -->|"enqueue job id"| BROKER
  BROKER --> WORKER
  BEAT -->|"sweep task"| BROKER
  WORKER <--> PG
  WORKER <--> REDIS
  WORKER --> FETCH
  FETCH -->|"system curl"| PROXY
  PROXY --> AMZ
  FETCH -->|"exit IP lookup"| IPECHO
  ADMINAPI <--> PG
  ADMINAPI -->|"atomic write"| EGRESS
  EGRESS --> FETCH
  CLI --> PROXY
  CLI <--> PG
```

---

## 5. TECH STACK

| Layer | Technology | Version / pinning |
|---|---|---|
| Language | Python | `requires-python >=3.11`; current workspace venv is Python 3.13.15 |
| API framework | FastAPI | `>=0.115` (current venv 0.162.4) |
| ASGI server | Uvicorn | `>=0.30` (current venv 0.54.0) |
| Data models / settings | Pydantic, pydantic-settings | `>=2.8`, `>=2.4` |
| HTTP transport for Amazon | System `curl` | Not pinned; external runtime dependency. README says curl’s TLS fingerprint was accepted where default Python clients were blocked. |
| Python HTTP client | httpx | `>=0.28`; used by the test client, not the live Amazon fetcher |
| HTML parsing | BeautifulSoup | `>=4.12` (current venv 4.15.0) |
| Database | PostgreSQL | Server version not declared in the repo |
| ORM / driver / migrations | SQLAlchemy, psycopg, Alembic | `>=2.0`, `>=3.2`, `>=1.14` |
| Cache / broker client | redis-py | `>=5.0` (current venv 8.1.0); Redis server version not declared |
| Background jobs | Celery | `>=5.4` (current venv 5.7.0); Redis broker, no result backend |
| Auth | PyJWT, argon2-cffi | `>=2.10`, `>=25.1` |
| Config parsing | PyYAML | `>=6.0` |
| Admin frontend | Next.js per README | Version/behavior **UNVERIFIED**; not in this repo |
| Proxy/VPN clients | sing-box, v2rayN, mihomo | External, not vendored; versions not pinned |
| Tests | pytest, pytest-asyncio | `>=8.0`, `>=0.24` |
| API schema | OpenAPI | 3.1.0, 56 paths in `docs/openapi.json` |
| Packaging | setuptools | `>=68`; no lockfile |

There is **no dependency lockfile**, so the declared constraints are lower bounds, not an exact production pin. The versions above in parentheses are what the current workspace virtualenv resolves to, not a deployment guarantee.

---

## 6. DATA MODEL (high level)

| Entity | Purpose and key relationships |
|---|---|
| `User` | JWT user with email, name, Argon2 password hash, role (`admin`/`user`), active flag and daily quota. Has many `AuthToken` rows. |
| `AuthToken` | Access or refresh token metadata: JTI, user, family, issued/expiry/revoked timestamps, user agent, IP. Refresh rotation and family revocation rely on this. |
| `RevokedAccessToken` | Access-token blacklist keyed by JTI, with expiry. |
| `ApiClient` | Legacy API client/machine identity with name, active flag and daily quota. Has many `ApiKey` rows. |
| `ApiKey` | Hashed legacy key (`key_hash`), prefix, label, creation/revocation timestamps. Raw key is returned only once at creation. |
| `ApiEvent` | Per-request analytics: client/user/key, timestamp, method, path, status, latency, ASIN, cache-hit flag. |
| `ApiUsageDaily` | Daily rollup per subject (`user`/`client`) with request/success/error/cache-hit counts and quota used/reserved counters. |
| `QuotaReservation` | Per-job quota reservation with status `reserved`/`consumed`/`released`, day and expiry. References jobs by string ID, not a foreign key. |
| `JobRecord` | Persistent fetch job: URL, marketplace, ASIN, refresh flag, status, attempts, max attempts, owner user/client, result/error JSONB, lease fields and timestamps. Has many `JobAttempt` rows. |
| `JobAttempt` | Per-attempt status, worker ID, start/finish times and error code/message. |
| `Product` | Product catalog keyed by `(marketplace, asin)`, with parent ASIN, title, canonical URL, full response JSONB, `fetched_at`, `last_attempt_at`, `last_error` and `fetch_count`. |
| `ExitStateRow` | Persisted state per real exit IP key: cooldown, retirement, consecutive blocks, last block kind/error, next allowed time. |
| `EgressUsage` | Daily counters per configured egress: requests, successes, blocks, errors and last latency. |
| `BlockProbeRun` / `BlockProbeAttempt` | Block-lab experiment runs and per-attempt classifications/timings. |
| `LoadProbeRun` / `LoadProbeAttempt` | Timed latency/throughput runs and per-request attempts. |

Important model characteristics:

- The product catalog stores **one row per `(marketplace, variant ASIN)`** and only the latest payload. There is no price/availability history table.
- There is no tenant table. Users and API clients share one product catalog and one proxy pool; ownership checks isolate jobs and usage, not catalog data.
- There is no admin audit table. Admin actions are not recorded as events.
- Job results remain in JSONB; there is no job purge/retention implementation.

---

## 7. INTEGRATIONS

| Integration | Direction | Why it exists | Evidence |
|---|---|---|---|
| Amazon.ae product pages | Outbound HTTP through proxies | Source of product/variant data. The service scrapes HTML; it does not use an official Amazon API. | `app/fetchers/curl.py`, `app/parser/amazon.py` |
| Local SOCKS5/HTTP proxy ports | Outbound from worker/API | Per-IP egress rotation, pacing and block avoidance. The service does not speak VLESS/AnyTLS/Snell itself; it expects local proxy ports from sing-box, v2rayN or mihomo. | `app/fetchers/curl.py`, README |
| Public IP-echo service | Outbound | Discovers the real public exit IP behind each proxy so ports sharing an IP share one budget. Endpoint is configurable. | `app/fetchers/curl.py`, `app/config.py` |
| PostgreSQL | Bidirectional | Durable system of record for catalog, jobs, users, tokens, usage, quotas and probe results. | `app/db/`, `app/services/` |
| Redis | Bidirectional | Optional product cache, idempotency keys and default Celery broker. | `app/services/redis_cache.py`, `app/services/idempotency.py`, `app/celery_app.py` |
| Celery | Internal | Worker/Beat/queue processing. | `app/tasks.py`, `app/worker.py`, `app/celery_app.py` |
| Separate Next.js admin console | Inbound HTTP | README says it proxies `/api/*`, `/auth/*` and `/v1/*` to the backend. Not present in this repo; **UNVERIFIED**. | README |
| sing-box / Xray / VLESS tooling | Optional local setup | Helper scripts generate local proxy ports and egress YAML. | `scripts/import_singbox.py`, `scripts/vless_egress.py` |
| Amazon product image host | Outbound by client | Product responses contain external Amazon image URLs; clients load them directly. | `app/parser/amazon.py` |

There is **no** integration with Amazon SP-API/Product Advertising API, payment/billing, email/SMS, CRM, analytics SaaS, CAPTCHA-solving service, or webhook delivery. Clients must poll jobs.

---

## 8. NON-FUNCTIONAL CHARACTERISTICS (evidence only)

### Authentication and authorization

- **JWT is the primary auth path.** HS256 tokens with issuer/audience checks; access tokens default 15 minutes, refresh tokens 7 days. Access tokens are checked against a blacklist and the `auth_tokens` table on every request; the user’s role, active flag and quota are re-read from PostgreSQL.
- **Refresh tokens rotate on every use.** Reusing a rotated refresh token revokes the entire token family. Logout blacklists the current access token and revokes the refresh family; `logout-all` revokes all user tokens.
- **Passwords use Argon2.** Legacy API keys use SHA-256 hashes and only a prefix is stored; raw keys are shown once.
- **RBAC:** `user` can use `/v1` and own account endpoints; `admin` can additionally use `/admin/api/*`.
- **ABAC-style checks:** ownership of jobs, tokens and events; active account; token type; revocation state; daily quota. README calls this RBAC + ABAC.
- **Admin API protection:** admin JWT or optional `X-Admin-Token`; no unauthenticated loopback bypass (covered by `tests/test_jwt_auth.py`).
- **Public endpoints:** `/`, `/healthz`, `/docs`, `/redoc`, `/openapi.json`, `/architecture`, `/api-guide`, `/public-api-guide`. `/healthz` returns an egress snapshot that includes egress names and exit IPs; this is publicly readable.
- **Not present:** MFA, SSO/OIDC, self-service signup, self-service password reset, login rate limiting/account lockout, CSRF tokens, secret-manager integration, TLS termination.

### Error handling, retries, idempotency, logging and monitoring

- **Error taxonomy:** `AppError` subclasses map to 404/422/502/503/504 and support `Retry-After` (`app/errors.py`). Application errors use `{"error": {...}}`; FastAPI validation/HTTPException responses use `{"detail": ...}`, so the error shape is not uniform.
- **Transport timeouts:** system curl gets connect and total timeouts; job tasks have soft/hard time limits; workers use leases. Defaults are configurable.
- **Retries:** only upstream/timeout/blocked/all-egress-blocked/budget errors are retryable. Backoff is exponential with jitter, respects `Retry-After`, and stops at the configured max attempts. Exhausted retryable jobs become `dead`; non-retryable failures become `failed`. Parse errors and 404s are not retried.
- **Idempotency:** Redis-backed for resolve/import, default 24-hour TTL. Concurrent duplicate returns 409; completed duplicate replays the original status/body. If Redis is unavailable, idempotency is disabled rather than failing requests.
- **Sweeper:** Celery Beat runs `sweep_jobs` periodically to requeue stale/queued jobs, reconcile expired leases and release expired quota reservations.
- **Logging:** Python standard logging configured at startup. Request analytics and job attempts are stored in PostgreSQL. There is no structured logging, request correlation ID, metrics endpoint, distributed tracing, error tracking, or alerting.
- **Health:** `/healthz` reports service status, fetch backend, cache count, in-memory stats and egress snapshot. It does **not** verify Redis, Celery worker health, Beat health or queue depth. It also queries PostgreSQL for the product count, so a DB outage can break it.

### Scalability and reliability

- **Indexes** exist on users’ role/active, auth-token user/type/family/expiry, API events by user/client/time/status/ASIN, jobs by status/created/owner/lock/marketplace/ASIN, products by fetched/parent/marketplace, and probe runs. This supports the main read paths.
- **Caching:** Redis read-through cache in front of PostgreSQL; cache hits bypass Amazon and the proxy budget. Direct cache hits are quota-free.
- **Locking:** per-exit `asyncio.Lock`; PostgreSQL `SELECT ... FOR UPDATE` for job claims and quota counters; an atomic `acquire_exit_slot` row in PostgreSQL coordinates pacing across processes.
- **Background processing:** Celery workers, leases, retries and a Beat sweeper. The default worker concurrency is 1; job tasks use late acknowledgements and are rejected on worker loss.
- **Bottleneck:** the proxy pool, not the API. Defaults imply 120 s per exit IP with ±30% jitter and 150 requests/day/IP. With roughly 50 healthy exits, that is about 25 fresh fetches/minute as a pacing ceiling and about 7,500 fresh fetches/day as a daily cap (arithmetic from the defaults, not a benchmark).
- **API waiting:** `/v1/products/resolve` can hold an HTTP request for up to 55 s while polling PostgreSQL. Under load this consumes API workers/connections.
- **Per-process state:** in-memory stats, load-probe state, in-flight request coalescing and exit counters are per process. Multiple API instances will not share these consistently.
- **Daily cap across processes:** shared pacing is atomic in PostgreSQL, but each process tracks `requests_today` in memory and does not re-read the daily count per fetch. Multiple worker/API processes can therefore overshoot the per-IP daily cap.
- **Duplicate work:** `ProductService` coalesces only within one API process. Multiple workers can fetch the same ASIN concurrently; there is no cross-worker per-ASIN lock or negative cache.
- **Quota edge cases:** import reserves all-or-nothing. A queued job that later resolves from cache still consumes its reservation because the worker consumes quota on any successful job. Reservations expire after roughly the configured job retention plus five minutes, so a long-queued job can succeed without consuming quota.
- **No retention:** jobs, API events, auth-token metadata, blacklist rows and probe results grow without a scheduled purge. `AuthStore.cleanup_expired()` is defined but not called.

### Tests

- **74 test functions across 15 files** under `tests/`.
- Coverage areas: URL validation, parser and real-page fixture parsing, block-page detection, API resolve/cache/import/jobs, health and architecture page, JWT login/refresh/reuse/logout, RBAC/ABAC and quotas, legacy API keys, admin API CRUD, egress config/backup/masking, exit classification/cooldown/retirement/persistence, shared pacing slot, curl fetcher against a local test server, job retry/dead-letter/Celery config, quota lifecycle, Redis cache/idempotency/fallback, product catalog metadata/search/stale/refresh, block-probe store, load probes, and OpenAPI freshness/security.
- Tests require PostgreSQL and Redis; the suite resets the configured test schema and Redis test DB. They use a mock fetcher and real Amazon.ae HTML fixtures.
- **No CI configuration exists.** Tests are manual.
- **No live Amazon, live proxy, or real Celery broker/worker end-to-end test exists.** Celery configuration is asserted, but execution is tested through the inline job backend.
- **No screenshots/UI tests exist**, because the admin frontend is not in this repository.

### Repo-recorded performance observations

These are historical measurements stored in the repository, not guarantees:

| Run | Evidence | Result |
|---|---|---|
| 5-minute API load | `data/api_load_5m_20261111T175214Z.json`, README | 150 requests: 66 immediate `200`, 81 `202` at the wait ceiling, 2 `503`, 1 `502`; wall time 353.2 s. README reports 80 of the queued jobs later succeeded, i.e. **146/150 eventual success (97.3%)**. |
| 1-hour proxy sweep | `data/hourly_sweep/summary.json` | 3,600 planned/3,600 total; 1,852 success, 1,628 blocked, 119 network errors, 1 invalid; **51.44% success rate**; wall time 3,604.6 s. |
| 60-proxy sweep | `data/proxy_sweep_20261111T154810Z.json` | 48 success, 5 blocked, 7 network errors. |

Caveats: these are environment-specific and historical. README and `docs/API.md` contain conflicting single-run latency anecdotes (about 3.49 s vs about 5.7 s), which should not be presented as an SLA. There is **no benchmark for cached-response latency**; the client-kit’s “10–30 ms cached response” claim is **UNVERIFIED**. The script that produced the 5-minute API load file is not checked in, so that run is not reproducible from this repo alone.

---

## 9. LIMITATIONS AND RISKS

**Legal and compliance**
- Amazon’s Conditions of Use prohibit automated data collection per README. The repo explicitly says the ToS/legal risk stays with the operator. Legal approval for a client deployment is **UNVERIFIED**.
- Product data, images and titles may be subject to Amazon’s terms and copyright. No data-licensing terms or client contract are in the repo.
- No LICENSE file exists; licensing terms for the software itself are **UNVERIFIED**.

**Product scope**
- Only `amazon.ae` is supported. Other marketplaces, short links and non-AED pricing are not implemented.
- No search, category, brand, recommendation or discovery API. The proposal’s “search/discovery add-on” is not code.
- Variant enrichment is opt-in: `enrich_variants=true` fills non-selected variant prices/images (max 10, 3 concurrent), at the cost of one extra fetch per variant.
- No price/availability history; the catalog overwrites the latest payload.
- No webhooks or push notifications; clients must poll jobs.
- No official Amazon API/SP-API integration; this is HTML scraping.
- No headless browser or JavaScript execution; the parser relies on static HTML and embedded twister data. Amazon markup changes can break parsing.
- Prices, availability and shipping depend on the exit IP’s geography and Amazon session; a non-UAE exit may show unavailable or international-shipping pricing. Prime is not inferred from “Fulfilled by Amazon.”

**Reliability and scale**
- The proxy pool is the hard bottleneck. Blocks, cooldowns, retirement and shared exit IPs limit throughput. Default pacing is conservative, and all exits can be cooling/retired, producing `503`.
- If exit-IP discovery fails and unverified exits are disallowed by default, no exit is usable; the API returns `503`. The startup log saying it will “use port-based exits” is misleading because those exits have no verified IP and are not selectable.
- Within an exit-IP group, the fetcher always picks the first enabled port; there is no port-level failover inside the group.
- Daily request counts are tracked per process, so multiple API/worker processes can exceed the per-IP daily cap even though pacing slots are shared.
- There is no cross-worker per-ASIN lock; duplicate jobs can fetch the same product concurrently.
- Job enqueue is best-effort. If Redis/Celery is unavailable, the API can return `202` while the job remains queued; recovery depends on Beat running.
- If Beat is not running, stale jobs and expired quota reservations are not swept, and jobs can remain stuck.
- The API can hold requests for up to 55 s; there is no per-minute API rate limit, no per-user concurrency limit and no queue fairness.
- Inline job mode has no background sweeper and is suitable for tests/single-process development, not durable production processing.
- No job/token/event retention or purge. Tables grow indefinitely.
- `AuthStore.cleanup_expired()` exists but is never called, so expired token and blacklist rows accumulate.
- Multi-instance use is not coherent: egress YAML changes update only the handling API process; workers do not reload; load probes are per process; admin startup marks all running probes stopped; config file writes use only a process-local lock.

**Security**
- `/healthz` is public and exposes egress names and `exit_ip` values. Any authenticated `/v1` user can call `/v1/egresses` and see all egress names, exit IPs, geo, budgets and health.
- No login rate limiting, lockout, MFA or SSO. No explicit CSRF token for the cookie-based refresh flow; safety depends on SameSite/cookie settings.
- CORS defaults to wildcard. `AUTH_COOKIE_SECURE` defaults to false; production must set it for HTTPS.
- JWT uses HS256 with a shared secret; no key rotation/JWKS. Rotating the secret invalidates all sessions.
- Legacy API keys and an optional global legacy key remain enabled by default; the global key has an effectively unlimited quota. `X-Admin-Token` legacy admin access has no per-user attribution or quota.
- The URL allowlist is enforced on the input URL, but curl follows up to five redirects without re-checking the target host. This is a potential SSRF gap if Amazon or an intermediary redirects elsewhere.
- Proxy credentials are masked in API responses and the YAML is written `0600`, but egress config, cookie jars, optional raw HTML and local runtime data remain filesystem-protected only. There is no secret manager.
- No admin audit log; admin actions are not attributable after the fact.
- No data deletion/export APIs for users or products; no documented retention policy for API events, token IPs/user agents or probe data.

**Operations and delivery**
- No Docker/Compose, Kubernetes, Terraform, systemd unit, Procfile, reverse-proxy config, TLS config, backup/restore script or CI/CD. Production deployment is manual and **UNVERIFIED**.
- No monitoring, alerting, tracing, metrics endpoint, error tracking or queue-depth health check. `/healthz` can be OK while Celery/Beat are down.
- No dependency lockfile; builds are not reproducible at exact versions.
- No seed script for a demo catalog; only a bootstrap admin path and test fixtures.
- The separate Next.js admin console is not in the repository. README also contradicts itself about whether it uses a framework. UI delivery, version and pages are **UNVERIFIED**.
- The client-kit proposal contains commercial promises not backed by code (alerts, read-only admin, custom concurrency, 3-key limit, WordPress setup). Do not reuse those claims without qualification.

**Documentation and testing**
- `docs/architecture.html` has been updated for PostgreSQL, Redis and Celery; SQLite files under `data/` are legacy residue.
- `docs/API.md` now documents the 120 s pacing and the 15 min/1 h/6 h/24 h cooldown ladder; verify it against code whenever those values change.
- Tests do not cover live Amazon, live proxies, real Celery workers, the admin UI, or the client-kit build. There is no CI.

---

## 10. CONFIGURABILITY

### Configurable per deployment/client

| Area | What can be changed | Where |
|---|---|---|
| Runtime paths and services | PostgreSQL and Redis connection settings, data/temp/cookie/raw/probe paths, egress YAML path, sing-box paths | Environment settings in `app/config.py`; documented in `.env.example` |
| Fetch behavior | Fetch backend (curl/mock), request timeout, minimum gap, jitter, per-egress/per-IP daily budgets, block-retire count, prefer-geo, unverified-exit allowance, warmup, user agent, Accept-Language | `app/config.py` |
| Egress pool | Per-egress name, local proxy URL, geo, enabled flag, minimum gap, daily budget | `config/egresses.yaml` or admin API; validated by `app/egress_config.py` |
| Cache and jobs | Cache TTL, job backend (Celery/inline), Celery broker DB, retry counts, lease, sweep interval, task time limits | `app/config.py` |
| Auth | JWT secret/algorithm/issuer/audience, access/refresh lifetimes, cookie name/secure/SameSite, bootstrap admin, admin token, legacy API key settings, CORS origins | `app/config.py` |
| Quotas | Per-user and per-client daily quota values | Admin API / database; defaults in models |
| API behavior | Default/maximum wait, public API URL, admin UI URL, admin test URL, block/load probe URL lists, load-probe durations/rates | `app/config.py` |
| Users and clients | Users, roles, active flags, quotas, API clients, keys, revocation | Admin API |
| Product catalog | Manual refresh, stale filtering, search | Admin API |

### Hardcoded or not available

- **Marketplace and currency:** Amazon.ae only; AED default. Host allowlist, ASIN regex and path patterns are hardcoded in `app/parser/url.py`.
- **Parser rules:** CSS selectors, twister keys, block markers and Arabic-digit/currency handling are hardcoded in `app/parser/amazon.py` and `app/fetchers/policy.py`.
- **Cooldown policy:** the 15 min → 1 h → 6 h → 24 h ladder, CAPTCHA minimum and retire-after behavior are in `app/fetchers/policy.py`; `EGRESS_COOLDOWN_SECONDS` is not used for the ladder.
- **API identity:** the OpenAPI title/description and version (`0.1.0`) are hardcoded; runtime branding/logo/theme is not configurable.
- **Limits:** import max 50 URLs, idempotency-key max 200 characters, `wait_ms` Pydantic maximum 55 s, page-size caps, and job queue/task names are hardcoded.
- **Languages:** no UI/localization framework. The parser handles Arabic digits and the Arabic currency sign, and Accept-Language is configurable, but full Arabic content parsing/localized output is **UNVERIFIED**.
- **Plans:** no plan, subscription, billing or invoice model. The only commercial control is `daily_quota`; the client-kit pricing is a separate template, not runtime billing.
- **Tenancy:** no tenant entity, per-tenant branding, per-tenant proxy pool or per-tenant catalog. A new client generally means a separate deployment; whether shared deployment is intended is **UNVERIFIED**.
- **Frontend:** the admin UI is a separate repository; this backend only exposes JSON APIs and static docs.

---

## 11. SETUP EFFORT

Deploying this for a new client is a **manual, operator-heavy** process; there is no one-command production deploy.

1. **Provision the host.** Python 3.11+, PostgreSQL, Redis, system `curl`, and a local proxy/VPN client that exposes SOCKS5/HTTP ports. The worker must run where it can reach those local ports.
2. **Install the application.** Create a virtualenv and install the package with its dev extras. There is no lockfile, so pin/verify versions for production.
3. **Configure the environment.** Set database/Redis connectivity, JWT secret, CORS, public/admin URLs, cookie security, quotas, pacing and budget settings. Keep the API on loopback behind a TLS reverse proxy; the repo does not provide that proxy.
4. **Initialize the schema.** Use Alembic in production. `DB_AUTO_CREATE` defaults to true for development; set it appropriately for production to avoid mixing auto-create with Alembic.
5. **Configure and start proxies.** Create the egress YAML from the example, start the local proxy client, run exit-IP discovery/validation, and confirm enough healthy exits. This is the main operational effort and the main capacity constraint.
6. **Start processes.** API (`run.sh`), Celery worker (`scripts/run_worker.sh`), Celery Beat (`scripts/run_scheduler.sh`), and the proxy client. No systemd/unit files are included, so supervision is **UNVERIFIED**.
7. **Create access.** Bootstrap the first admin via environment settings, then create users/API clients/keys and set quotas through the admin API. There is no seed data or sample catalog.
8. **Optional admin UI.** Deploy the separate Next.js console; its repository, setup and version are not in this repo and are **UNVERIFIED**.
9. **Validate.** Run the test suite with isolated test PostgreSQL/Redis, check proxies, resolve sample URLs, verify jobs/cache/quota, and decide whether to run the opt-in block/load probes.

The code installation itself is relatively small. The dominant effort is proxy-pool procurement/validation, Amazon blocking behavior, legal/ToS review, and production operations (TLS, process supervision, monitoring, backups, retention). The repo provides no backup/restore, monitoring or incident runbook.

---

## 12. DEMO MATERIAL AVAILABLE

**API documentation and interactive surfaces**
- `docs/openapi.json` — OpenAPI 3.1.0, 56 paths, including `/v1`, `/auth` and `/admin/api`; security schemes `HTTPBearer`, `LegacyApiKey`, `AdminToken`.
- Running service serves `/docs` (Swagger UI), `/redoc`, `/openapi.json`, `/api-guide`, `/public-api-guide`, `/architecture`, `/healthz`.
- `scripts/export_openapi.py` regenerates the checked-in schema.
- `docs/API.md`, `docs/PUBLIC_API.md`, `docs/BLOCK_TEST.md` — human-readable guides.

**Client-facing collateral**
- `client-kit/proposal.html` — 4-page proposal template with placeholders.
- `client-kit/out/Amazon-AE-Product-API-Proposal.pdf` — generated PDF already present.
- `client-kit/out/Amazon-AE-Product-API-Proposal.html` — generated HTML.
- `client-kit/architecture.svg` and `client-kit/out/architecture.svg` — editable architecture diagram.
- `client-kit/intro-email.md` — intro email template.
- `client-kit/config.json` — client name, contact and pricing placeholders.
- `client-kit/build.py` — fills placeholders and optionally renders PDF via WeasyPrint.

**Sample data and fixtures**
- `tests/fixtures/amazon_ae_product.html.gz` — real Amazon.ae product-page fixture used by parser/API tests.
- `tests/fixtures/amazon_ae_blocked.html` — block-page fixture.
- `data/api_load_5m_20261111T175214Z.json` — stored 5-minute API load results.
- `data/hourly_sweep/summary.json` and the JSONL run — stored 1-hour proxy sweep.
- `data/proxy_sweep_20261111T154810Z.json` — stored 60-proxy sweep.
- `data/block_probe/*.json` and `latest.json` — stored block-probe runs.
- No database seed script or sample product catalog is included.

**Useful demo commands**
```bash
# Start the API (after dependencies/configuration are in place)
./run.sh

# Start background processing
./scripts/run_worker.sh
./scripts/run_scheduler.sh

# Generate/inspect the OpenAPI schema
.venv/bin/python scripts/export_openapi.py

# Rebuild client-kit HTML/PDF
python3 client-kit/build.py

# Check a configured proxy (sends a real Amazon request)
.venv/bin/python scripts/check_egress.py --name <egress-name>
```

For API demos, use the running `/docs` page or:
```bash
curl -s -X POST "$API_BASE/auth/token" \
  -H 'content-type: application/json' \
  -d '{"email":"<email>","password":"<password>"}'

curl -s -X POST "$API_BASE/v1/products/resolve" \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{"url":"https://www.amazon.ae/dp/<ASIN>"}'
```

**Demo caveats**
- **No screenshots exist in the repository.** The admin console is a separate repo and is **UNVERIFIED**; the only UI-like assets are API docs, the architecture page and the proposal.
- `docs/architecture.html` is stale and should not be shown as current without updating it first.
- The proposal’s “10–30 ms cached response,” “4–5k safe lookups/day,” alerts, read-only admin, custom concurrency and 3-key limits are commercial/derived claims, not all verified by code or benchmarks.
- The API can return `202` and require polling; a live demo should account for that and for proxy cooldowns/503 unavailability.

---

## Questions I could not answer from the code

1. Who is the intended buyer/user segment, and what daily lookup volume and latency do they actually need?
2. Is the commercial model a hosted API, a self-hosted license, or a managed service? No billing/subscription code exists.
3. What pricing, SLA, support tier and data-licensing terms apply? The client kit contains placeholders only.
4. Is the separate Next.js admin console included in the client deliverable? Which version and pages are actually shipped? **UNVERIFIED.**
5. Is search/category/brand discovery in scope? It is mentioned in the proposal but not implemented.
6. Are marketplaces other than Amazon.ae required? Only Amazon.ae is supported.
7. Is per-variant price/image enrichment required? It is implemented behind `enrich_variants=true`; enabling it increases latency and proxy usage.
8. Who owns and operates the proxy/VPN pool? Are exits dedicated or shared, and which geographies are contractually required?
9. Is Amazon scraping legally approved for the client’s jurisdiction and use case? The repo only warns about Amazon’s terms.
10. What is the production hosting target (cloud, on-prem, region) and who handles TLS, process supervision, backups and incident response? No deployment manifests exist.
11. What are the expected traffic, concurrency and SLO targets? The only numbers are historical test files and derived capacity arithmetic.
12. What data-retention, privacy and deletion requirements apply? No retention/deletion implementation exists.
13. Are legacy API keys or the global legacy key required, or should JWT-only be enforced? Defaults still enable legacy access.
14. Is branding/localization required (Arabic UI, logo, domain, themes)? The backend has no branding/i18n layer.
15. Is multi-tenant isolation required, or is one deployment per client acceptable? No tenant model exists.
16. Is the current working tree (including uncommitted load-probe and client-kit changes) the intended release baseline?
17. Which PostgreSQL, Redis, curl and Celery versions will be supported in production? Versions are not pinned.
18. Is public exposure of `/healthz` and `/v1/egresses` (egress names/exit IPs) acceptable, or must those fields be removed/restricted?
19. Is the public IP-echo service approved for the client environment, or should a private endpoint be used?
20. Is a software license or commercial agreement required? No LICENSE file exists.
