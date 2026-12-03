# Amazon.ae Product Resolver API

Version: `0.1.0`

Base URL (local): `http://127.0.0.1:8000`

Interactive documentation:

- Swagger UI: `/docs`
- ReDoc: `/redoc`
- OpenAPI schema: `/openapi.json`
- Offline schema: [`openapi.json`](./openapi.json)
- System design UI: `/architecture` (source: [`architecture.html`](./architecture.html))
- Admin UI (Next.js): `http://127.0.0.1:3000`

The service fetches **one Amazon.ae product page per request**. It returns the
selected variant's data plus the variant option labels/ASINs/swatches found on
that same page. It does not fetch every child variant.

## Authentication

`/v1` requires authentication (`API_REQUIRE_KEY=true` by default). JWT access
tokens are primary; legacy API keys remain while `LEGACY_API_KEYS_ENABLED=true`.

Get a token pair with `POST /auth/token` using the **username** (email is also
accepted for legacy accounts), then send the **access token**:

```bash
curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"username":"ada","password":"..."}'
```

```http
Authorization: Bearer <access_token>
```

Roles are `owner`, `admin`, and `user`. Only the owner can create users/admins
or change account access. Admin analytics/history/jobs are scoped to the
authenticated user; the owner can add `user_id` / `owner_user_id` filters.

Do not send the `refresh_token` to `/v1`; it is only valid at
`POST /auth/refresh`. Do not send a JWT in `X-API-Key`; that header is only for
legacy `amz_...` keys.

Access tokens last 15 minutes and refresh tokens 7 days by default. Refresh
tokens rotate on every use and reuse revokes the token family. Missing, invalid,
expired or revoked tokens return `401`; a user over their daily quota returns
`429`. Browser clients use `POST /auth/login`, which puts the refresh token in
an HttpOnly cookie.

### Authorizing in Swagger UI

Open `/docs`, click **Authorize**, and choose **HTTPBearer** for a JWT. Paste
only the `access_token` value; Swagger adds the `Bearer ` prefix. Use
**LegacyApiKey** only for legacy `X-API-Key: amz_...` credentials. If you use the
per-operation `authorization` header field instead, enter the full value:
`Bearer <access_token>`.

### Authentication troubleshooting

| Error detail | Cause | Fix |
|---|---|---|
| `Invalid, revoked, or inactive API key` | A JWT was sent in `X-API-Key`, or a legacy key is revoked/disabled. | Send the JWT as `Authorization: Bearer <access_token>`. |
| `Missing access token...` | No `Authorization` header, or the `Bearer ` scheme is missing. | Use `Authorization: Bearer <access_token>`. |
| `Invalid token` | Malformed token: quotes, an extra `Bearer ` prefix, a truncated copy, or a token signed with a different `JWT_SECRET` after a restart. | Copy only the JWT value; restart with the same `JWT_SECRET`; get a fresh token. |
| `Token expired` | The access token is older than `ACCESS_TOKEN_MINUTES`. | Call `POST /auth/refresh` and use the new `access_token`. |
| `Expected access token` | A refresh token was sent to `/v1`. | Use the `access_token` from the token pair, not the `refresh_token`. |
| `User is inactive or missing` | The account was disabled or deleted. | Ask an admin to reactivate the user or create a new one. |
| `Missing or invalid admin credentials` | A JWT was sent in `X-Admin-Token`. | Send admin JWTs as `Authorization: Bearer <access_token>`. |

Legacy clients can still send `X-API-Key: amz_...` or
`Authorization: Bearer amz_...`. See [`PUBLIC_API.md`](./PUBLIC_API.md) for the
JWT flow, user creation, RBAC/ABAC, quotas and examples.

## Conventions

- Request/response body: JSON (`application/json`).
- `POST /v1/products/resolve` waits up to `wait_ms`; if the fetch is not done it
  returns `202` and a `job_id`.
- Cached responses include `X-Cache: HIT`; fresh fetches include `X-Cache: MISS`
  and `X-ASIN`.
- `202` responses include `Location: /v1/jobs/{job_id}`.
- Blocked/cooldown responses include `Retry-After` (seconds).
- Validation errors raised by the URL parser use:
  ```json
  {"error": {"code": "INVALID_URL", "message": "...", "retry_after": null}}
  ```
  FastAPI request-shape validation errors (missing/invalid fields) use the
  standard `{"detail": [...]}` form.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/products/resolve` | Resolve a product/variant URL |
| `GET` | `/v1/jobs/{job_id}` | Poll an async fetch job |
| `GET` | `/v1/products/{asin}` | Read a cached product |
| `POST` | `/v1/products/import` | Queue up to 50 URLs |
| `GET` | `/v1/egresses` | Egress health/cooldown/budget |
| `GET` | `/healthz` | Service health and stats |
| `GET` | `/` | Service info |

---

## POST `/v1/products/resolve`

Fetches one Amazon.ae product page and returns the selected variant plus
available variant options.

### Request

> **Per-variant prices:** set `enrich_variants: true`. This fetches each
> non-selected variant page (max 10, 3 concurrent) and fills each variant's
> `price`, `image` and `availability`. It is N+1 fetches and noticeably slower.

```json
{
  "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
  "wait_ms": 25000,
  "refresh": false,
  "enrich_variants": true
}
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `url` | string | yes | Full `amazon.ae` product URL. `/dp/ASIN`, `/gp/product/ASIN`, `/gp/aw/d/ASIN`, and `?asin=...` are supported. Short `amzn.to` links are not. |
| `wait_ms` | integer | no | Wait before returning `202`. Default `25000`, max `55000`. `0` returns a job immediately. |
| `refresh` | boolean | no | Bypass the 10-minute cache. Default `false`. |
| `enrich_variants` | boolean | no | Fill per-variant `price`, `image` and `availability` with one fetch per non-selected variant (max 10, 3 concurrent). Adds latency and proxy usage. |

### Response `200`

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
      "cost": {"amount": "0.00", "currency": "AED"},
      "delivery_time": "Friday, 13 November",
      "method": "standard",
      "prime_eligible": false,
      "prime_delivery_time": null,
      "options": [
        {
          "method": "standard",
          "price_text": "FREE",
          "free": true,
          "cost": {"amount": "0.00", "currency": "AED"},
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
    "rating": {"value": 4.5, "count": 4143},
    "images": [
      "https://m.media-amazon.com/images/I/61EtsD0mfLL._AC_SX679_.jpg"
    ],
    "seller": "EPOMAKER AE",
    "fulfilled_by": "Amazon",
    "attributes": {"Color": "Light Blue", "Size": "LEOBOG Reaper Switch"}
  },
  "variant_dimensions": [
    {
      "key": "color_name",
      "label": "Color",
      "values": [
        {"value": "Light Blue", "asin": "B0CNT61VMZ", "selected": true},
        {"value": "Green", "asin": "B0CNT2JSDH", "selected": false}
      ]
    },
    {
      "key": "size_name",
      "label": "Size",
      "values": [
        {"value": "LEOBOG Reaper Switch", "asin": "B0CNT61VMZ", "selected": true},
        {"value": "Ice Vein Switch", "asin": "B0CNVMG91X", "selected": false}
      ]
    }
  ],
  "variant_options": [
    {
      "asin": "B0CNT61VMZ",
      "attributes": {"Color": "Light Blue", "Size": "LEOBOG Reaper Switch"},
      "swatch_image_url": "https://m.media-amazon.com/images/I/41VXRZXVpUL._SS64_.jpg",
      "price": {
        "amount": "197.98",
        "currency": "AED",
        "list_amount": "293.99",
        "discount_amount": "96.01",
        "discount_percent": 33.0
      },
      "image": "https://m.media-amazon.com/images/I/61EtsD0mfLL._AC_SX679_.jpg",
      "availability": "In Stock",
      "selected": true
    },
    {
      "asin": "B0CNT2JSDH",
      "attributes": {"Color": "Green", "Size": "LEOBOG Reaper Switch"},
      "swatch_image_url": "https://m.media-amazon.com/images/I/41by44iYH6L._SS64_.jpg",
      "price": {
        "amount": "210.00",
        "currency": "AED",
        "list_amount": null,
        "discount_amount": null,
        "discount_percent": null
      },
      "image": "https://m.media-amazon.com/images/I/61Q6nL6hSXL._AC_SX679_.jpg",
      "availability": "In Stock",
      "selected": false
    }
  ],
  "variant_options_complete": true,
  "enrichment": "variants",
  "fetched_at": "2026-11-11T10:00:00+00:00",
  "cache_hit": false,
  "latency_ms": 5900
}
```

Notes:

- `price` can be `null` when Amazon exposes no buy-box offer for that
  session/location (for example, an out-of-stock or international-shipping view).
- `price.discount_amount` is `list_amount - amount`; `discount_percent` uses
  Amazon’s displayed savings percentage when present, otherwise computes it.
  Both are `null` when there is no list price or no discount.
- `shipping` can be `null` when the page has no delivery block. `shipping.free`
  and `shipping.cost` describe the primary delivery option; `shipping.options`
  lists standard/express alternatives. `price_text` preserves values like
  `FREE` and `Rush`, which are not always monetary.
- `shipping.prime_eligible` comes from the product-level `isPrime` flag or
  product-scoped Prime badge. It is `null` when unknown and is **not** inferred
  from `fulfilled_by=Amazon`.
- Only the selected variant has `price`/`image` populated in `variant_options`.
  Other options have labels, ASIN and swatch image only.
- `variant_options_complete` is `true` when the page exposed the full
  dimensions × values ASIN map. If Amazon only exposed per-dimension values, the
  fallback returns representative options and sets this to `false`.
- `variant_dimensions` is convenient for building selects/swatches; each value
  has its representative ASIN (when Amazon provides one).

### Response `202`

The job is still running (cold egress, Amazon challenge, or `wait_ms` expired).

```json
{
  "job_id": "4c1f...",
  "status": "running",
  "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
  "created_at": "2026-11-11T10:00:00+00:00",
  "started_at": "2026-11-11T10:00:00+00:00",
  "finished_at": null,
  "result": null,
  "error": null
}
```

Poll `GET /v1/jobs/{job_id}` until `status` is `succeeded` or `failed`.

### Example

```bash
ACCESS=$(curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"user@example.com","password":"your-password"}' | jq -r .access_token)

curl -s -X POST http://127.0.0.1:8000/v1/products/resolve \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{"url":"https://www.amazon.ae/dp/B0CNT61VMZ"}' | jq
```

---

## GET `/v1/jobs/{job_id}`

Returns the current job state. Job results and attempts are persisted in PostgreSQL; polling reads the database.

```json
{
  "job_id": "4c1f...",
  "status": "succeeded",
  "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
  "created_at": "2026-11-11T10:00:00+00:00",
  "started_at": "2026-11-11T10:00:00+00:00",
  "finished_at": "2026-11-11T10:00:06+00:00",
  "result": {"requested_asin": "B0CNT61VMZ", "...": "..."},
  "error": null
}
```

Statuses: `queued`, `running`, `succeeded`, `failed`.

```bash
curl -s "http://127.0.0.1:8000/v1/jobs/$JOB_ID" \
  -H "Authorization: Bearer $ACCESS" | jq
```

---

## GET `/v1/products/{asin}`

Returns a cached product by ASIN.

- Query: `marketplace=amazon.ae` (default; only supported value).
- Returns `404` if the ASIN is not in the cache.
- Cached entries expire after 10 minutes.

```bash
curl -s http://127.0.0.1:8000/v1/products/B0CNT61VMZ \
  -H "Authorization: Bearer $ACCESS" | jq
```

---

## POST `/v1/products/import`

Queues up to 50 URLs. Returns `202` immediately.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/products/import \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{
    "urls": [
      "https://www.amazon.ae/dp/B0CNT61VMZ",
      "https://www.amazon.ae/dp/B0CNT2JSDH"
    ],
    "refresh": false
  }' | jq
```

Response:

```json
{
  "jobs": [
    {
      "job_id": "4c1f...",
      "status": "queued",
      "url": "https://www.amazon.ae/dp/B0CNT61VMZ",
      "asin": "B0CNT61VMZ"
    }
  ]
}
```

---

## GET `/v1/egresses`

Shows configured egresses, cooldown state, daily budget and counters. Proxy URLs
are never returned; only `proxy_configured`.

```bash
curl -s http://127.0.0.1:8000/v1/egresses \
  -H "Authorization: Bearer $ACCESS" | jq
```

```json
{
  "egresses": [
    {
      "name": "uae-1",
      "geo": "AE",
      "enabled": true,
      "available": true,
      "proxy_configured": true,
      "cooldown_remaining_seconds": 0,
      "requests_today": 12,
      "daily_budget": 300,
      "successes": 11,
      "blocks": 1,
      "last_latency_ms": 5700,
      "last_status": 200,
      "last_error": null
    }
  ]
}
```

Use this to see which VPN ports are healthy and which are cooling down.

---

## GET `/healthz`

Public; no authentication required.

```json
{
  "status": "ok",
  "backend": "curl",
  "cache_entries": 24,
  "stats": {
    "uptime_seconds": 600,
    "requests_total": 30,
    "cache_hits": 6,
    "cache_misses": 24,
    "fetch_success": 22,
    "fetch_blocked": 2,
    "fetch_errors": 0,
    "jobs_created": 24,
    "jobs_succeeded": 22,
    "jobs_failed": 2,
    "avg_latency_ms": 6100,
    "p95_latency_ms": 7800
  },
  "egresses": [{"name": "uae-1", "...": "..."}]
}
```

## Error codes

| HTTP | `code` | Meaning |
|---|---|---|
| 401 | — | Missing/invalid/expired/revoked token |
| 403 | — | Authenticated but not allowed (RBAC/ABAC) |
| 429 | — | User daily API quota exceeded |
| 404 | `PRODUCT_NOT_FOUND` | Amazon returned 404, or ASIN not cached |
| 422 | `INVALID_URL` | URL has no ASIN, is empty/too long, or is a short link |
| 422 | `UNSUPPORTED_MARKETPLACE` | Host is not `amazon.ae` |
| 502 | `PARSE_ERROR` | Page fetched but expected product fields were missing |
| 502 | `UPSTREAM_ERROR` | curl/Amazon upstream failure |
| 503 | `BLOCKED` | A single egress was blocked |
| 503 | `ALL_EGRESSES_BLOCKED` | All egresses are cooling/over budget; see `Retry-After` |
| 503 | `EGRESS_BUDGET_EXCEEDED` | Per-egress daily request budget reached |
| 504 | `UPSTREAM_TIMEOUT` | curl timed out |

Example:

```json
{
  "error": {
    "code": "ALL_EGRESSES_BLOCKED",
    "message": "Amazon blocked egress uae-1; cooling down",
    "retry_after": 1800
  }
}
```

---

## Admin API (JWT)

The admin console is the separate Next.js frontend at `http://127.0.0.1:3000`.
Admin API calls require an admin JWT. `X-Admin-Token` is also accepted when
`ADMIN_TOKEN` is set, for CLI scripts. There is no unauthenticated loopback
bypass. In Swagger UI, use **HTTPBearer** for an admin JWT; **AdminToken** is
only for the legacy `X-Admin-Token` value.

```text
GET    /admin/api/overview
GET    /admin/api/egresses
POST   /admin/api/egresses
PATCH  /admin/api/egresses/{name}
DELETE /admin/api/egresses/{name}
POST   /admin/api/egresses/{name}/test
GET    /admin/api/usage?days=7
GET    /admin/api/block-probes?limit=20
GET    /admin/api/load-probes?limit=20
GET    /admin/api/load-probes/{run_id}?attempts_limit=200
POST   /admin/api/load-probes
POST   /admin/api/load-probes/{run_id}/stop
GET    /admin/api/system/metrics
GET    /admin/api/exits
POST   /admin/api/exits/{key}/reset
POST   /admin/api/discover
GET    /admin/api/clients
POST   /admin/api/clients
PATCH  /admin/api/clients/{client_id}
GET    /admin/api/clients/{client_id}/keys
POST   /admin/api/clients/{client_id}/keys
POST   /admin/api/keys/{key_id}/revoke
GET    /admin/api/clients/{client_id}/usage?days=7
GET    /admin/api/activity?limit=50
GET    /admin/api/api-overview
GET    /admin/api/users
POST   /admin/api/users
PATCH  /admin/api/users/{user_id}
POST   /admin/api/users/{user_id}/password
GET    /admin/api/users/{user_id}/tokens
POST   /admin/api/users/{user_id}/tokens/revoke-all
GET    /admin/api/tokens?active_only=true
POST   /admin/api/tokens/{jti}/revoke
GET    /admin/api/analytics/usage?bucket=hour|day|month
GET    /admin/api/analytics/summary
GET    /admin/api/jobs
GET    /admin/api/jobs/stats
GET    /admin/api/jobs/{job_id}
POST   /admin/api/jobs/{job_id}/retry
POST   /admin/api/jobs/{job_id}/cancel
POST   /admin/api/jobs/sweep
GET    /admin/api/products?q=&stale=true
GET    /admin/api/products/{marketplace}/{asin}
POST   /admin/api/products/{marketplace}/{asin}/refresh
```

Product jobs are persisted in PostgreSQL and executed by Celery workers using
Redis as the broker. Transient failures retry with backoff; exhausted jobs end
as `dead`. `job_attempts` stores each worker attempt and error.

Admin user endpoints return token metadata only, never raw JWTs. Access-token
revocation adds the `jti` to the blacklist until expiry; refresh revocation uses
the token family. Usage analytics are available per hour, day, or month and can
be filtered by `user_id`.

API-client endpoints support the legacy public API access path. The full legacy
key is returned only once by `POST /admin/api/clients/{client_id}/keys`.

`GET /admin/api/exits` returns the real exit-IP view: geo, ports grouped under
the IP, requests vs per-IP cap, successes/blocks, consecutive blocks, cooldown,
retirement and last block kind. `POST /admin/api/exits/{key}/reset` clears that
exit's cookies, cooldown and retirement. `POST /admin/api/discover` refreshes the
exit IP behind every configured proxy.

`GET /admin/api/block-probes` returns read-only results from
`scripts/block_probe.py`: successes before block, attempts before block, first
block time, release time, block duration, and per-attempt classifications.
Methodology: [`BLOCK_TEST.md`](./BLOCK_TEST.md).

Timed load probes are started from the admin UI or with:

```bash
# 5-minute successful-fetch latency sample (no cache)
curl -s -X POST http://127.0.0.1:8000/admin/api/load-probes \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"latency"}'

# Durable 24-hour Amazon.ae load test at 5 requests/minute
curl -s -X POST http://127.0.0.1:8000/admin/api/load-probes \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"throughput","runner":"durable","marketplace":"ae","requests_per_minute":5,"duration_seconds":86400}'

# Amazon.com, or "mixed" to alternate AE/COM
curl -s -X POST http://127.0.0.1:8000/admin/api/load-probes \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"throughput","runner":"durable","marketplace":"com","requests_per_minute":5,"duration_seconds":86400}'
```

`POST` accepts `runner: "api" | "durable"`, `duration_seconds` (1…172800), and
`marketplace: "ae" | "com" | "mixed"`. Pools come from `BLOCK_PROBE_URLS_AE`
(falling back to `BLOCK_PROBE_URLS`) and `BLOCK_PROBE_URLS_COM`. Durable runs
are queued and claimed by the `amazon-ae-soak` service; the API returns
immediately with `status: "queued"`. `stop` accepts a run owned by the API
process or a durable run (it sets `stop_requested`); it returns 409 when the run
already finished and 404 only when the ID does not exist.

`GET /admin/api/load-probes` returns run summaries only (no attempts) so a long
run does not make the list slow. Use `GET /admin/api/load-probes/{run_id}` for
the latest attempts. A run has `status`, `runner`, `marketplace`,
`product_count`, `stop_requested`, `total_requests`, `successes`, `blocks`,
`errors`, `avg_latency_ms`, `p50_latency_ms`, `p95_latency_ms`, per-marketplace
counters in `by_marketplace` (`ae` and/or `com`), and, for throughput tests,
`projected_daily` plus `pool_daily_cap`. The list response also includes
`product_pools` (`{"ae": 8, "com": 10}`).

`GET /admin/api/system/metrics` returns host CPU/memory and per-service CPU and
memory for the five systemd units (`amazon-ae-api`, `-worker`, `-beat`,
`-next`, `-soak`). It reads cgroup v2 with a `systemctl show` fallback.

Add an egress:

```bash
ADMIN_ACCESS=$(curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"admin@local","password":"..."}' | jq -r .access_token)

curl -X POST http://127.0.0.1:8000/admin/api/egresses \
  -H "Authorization: Bearer $ADMIN_ACCESS" \
  -H 'content-type: application/json' \
  -d '{
    "name":"uae-1",
    "proxy":"socks5h://127.0.0.1:10001",
    "geo":"AE",
    "enabled":true,
    "min_gap_seconds":120,
    "daily_budget":300,
    "test_first":false
  }'
```

Only loopback/private proxy hosts are accepted by default
(`ALLOW_REMOTE_PROXY=false`). Config writes are atomic, mode `0600`, with a
`.bak` copy. The fetcher hot-reloads without restarting the service.

---

## Behaviour and limits

- **One page per normal request.** Variant options are parsed from the page's
  twister data. Set `enrich_variants=true` to fetch each non-selected variant
  page (max 10, 3 concurrent) and fill its `price`, `image` and `availability`;
  this is optional, N+1, and cached for 10 minutes.
- **Price/availability depend on egress location.** A non-UAE egress can show
  "Currently unavailable" or international-shipping pricing. Use a UAE egress
  for UAE-local prices.
- **Latency target:** ~3–5 seconds on a healthy egress. A live test fetched a
  full page in ~3.5 s; parsing adds ~0.15 s. Cold/blocked cases return `202` or
  `503`, and `enrich_variants=true` adds one fetch per variant.
- **Blocking:** Amazon's automated-access page is detected; the exit IP enters
  the cooldown ladder **15 min → 1 h → 6 h → 24 h** (captcha at least 6 h) and
  is retired after four consecutive blocks. The next exit is tried. Use the
  default **120 s per-exit gap** with jitter.
- **Cache:** 10 minutes per ASIN. `refresh=true` bypasses it.
- **Jobs:** persistent Celery jobs with Redis broker, PostgreSQL state, retries,
  leases, and dead-letter status. Cache and usage: PostgreSQL + Redis.
