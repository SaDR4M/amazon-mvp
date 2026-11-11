# Public API

Base URL: `http://127.0.0.1:8000`

Interactive schema: `/docs` · ReDoc: `/redoc` · OpenAPI: `/openapi.json`

All public endpoints are under `/v1` and require a per-client API key.

## Authentication

Send the key in either header:

```http
X-API-Key: amz_xxxxxxxxxxxxxxxxxxxxxxxxx
```

or:

```http
Authorization: Bearer amz_xxxxxxxxxxxxxxxxxxxxxxxxx
```

Missing, invalid, revoked or inactive keys return `401`.
A client over its daily quota returns `429`.

The API sends CORS headers (`API_CORS_ORIGINS=*` by default), so browser clients
can send `Authorization`/`X-API-Key` after a normal preflight.

## Create a key

Use the Next.js admin at `http://127.0.0.1:3000/api-access`:

1. Create a client (name, email, daily quota).
2. Click **New key**.
3. Copy the full key — it is shown **only once**.

Or use the admin API directly:

```bash
# create client
curl -s -X POST http://127.0.0.1:8000/admin/api/clients \
  -H 'X-Admin-Token: <ADMIN_TOKEN>' \
  -H 'content-type: application/json' \
  -d '{"name":"Acme","email":"api@acme.test","daily_quota":1000}'

# create key for that client
curl -s -X POST http://127.0.0.1:8000/admin/api/clients/<client_id>/keys \
  -H 'X-Admin-Token: <ADMIN_TOKEN>' \
  -H 'content-type: application/json' \
  -d '{"label":"production"}'
```

The response contains `"key": "amz_..."` once. Store it securely.

## Endpoints

### POST `/v1/products/resolve`

Fetch one Amazon.ae page and return the selected variant plus variant options.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/products/resolve \
  -H 'X-API-Key: amz_...' \
  -H 'content-type: application/json' \
  -d '{
    "url":"https://www.amazon.ae/dp/B0CNT61VMZ",
    "wait_ms":25000,
    "refresh":false
  }'
```

- `200` — product returned.
- `202` — still queued; poll the returned `job_id`.
- `refresh=true` bypasses the 10-minute cache.
- `enrich_variants=true` is not implemented (`501`).
- The response includes `price.discount_amount` and `price.discount_percent`.
- `selected.shipping` includes delivery location, free/paid cost, delivery
  estimate, standard/express options, and `prime_eligible`/`prime_delivery_time`.

### GET `/v1/jobs/{job_id}`

Poll an async fetch job.

### GET `/v1/products/{asin}?marketplace=amazon.ae`

Return a cached product by ASIN. `404` if not cached.

### POST `/v1/products/import`

Queue up to 50 URLs:

```json
{"urls":["https://www.amazon.ae/dp/B0CNT61VMZ"]}
```

### GET `/v1/me`

Current client, key prefix, daily quota, requests used today, 1-day and 7-day usage.

### GET `/v1/usage?days=7`

Current client usage summary and its 50 most recent API requests.

Example:

```bash
curl -s http://127.0.0.1:8000/v1/me -H 'X-API-Key: amz_...'
curl -s 'http://127.0.0.1:8000/v1/usage?days=7' -H 'X-API-Key: amz_...'
```

## Quotas

- Daily quota is per client (`daily_quota`, default `1000`).
- Quota counts product, job and import requests for the current UTC day.
- `/v1/me` and `/v1/usage` do not consume quota.
- Amazon fetch pacing is still applied per exit IP; a large quota does not
  bypass the proxy pool limits.

## Response errors

```json
{
  "detail": "Missing API key. Send X-API-Key or Authorization: Bearer <key>."
}
```

| Status | Meaning |
|---|---|
| `401` | Missing/invalid/revoked/inactive API key |
| `404` | Product or job not found |
| `422` | Invalid URL/body |
| `429` | Daily quota exceeded |
| `502` | Amazon fetch/parse error |
| `503` | All exit IPs cooling/retired |
| `504` | Upstream timeout |

## Notes

- Only `amazon.ae` URLs are supported.
- Responses are cached for 10 minutes; repeated requests can be much faster.
- Job results are held in memory for one hour.
- Keep API keys private; revoke a key immediately if it leaks.
- Usage events are visible to admins in **API access** in the Next.js admin.
