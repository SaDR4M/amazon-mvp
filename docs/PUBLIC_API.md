# Public API

Base URL: `http://127.0.0.1:8000`

Interactive schema: `/docs` · ReDoc: `/redoc` · OpenAPI: `/openapi.json`

All public endpoints are under `/v1` and require authentication. JWT access
tokens are the primary mechanism; legacy per-client API keys are still accepted
while `LEGACY_API_KEYS_ENABLED=true`.

## Authentication

### Get tokens (machine client)

```bash
curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"user@example.com","password":"your-password"}'
```

The response contains:

```json
{
  "access_token": "<JWT>",
  "refresh_token": "<JWT>",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {"id": "usr_...", "email": "user@example.com", "role": "user"}
}
```

Send the **access token** on every `/v1` request:

```http
Authorization: Bearer <access_token>
```

Do not send the `refresh_token` to `/v1`; it is only valid at
`POST /auth/refresh`. Do not paste a JWT into the legacy `X-API-Key` header;
that header is only for `amz_...` keys.

Missing, invalid, expired, revoked, or blacklisted tokens return `401`. A user
over their daily quota returns `429`.

Access tokens live for **15 minutes** by default; refresh tokens live for
**7 days**. Both are configurable with `ACCESS_TOKEN_MINUTES` and
`REFRESH_TOKEN_DAYS`.

### Authorizing in Swagger UI

Open `http://127.0.0.1:8000/docs`, click **Authorize**, and choose
**HTTPBearer** for a JWT. Paste only the `access_token` value; Swagger adds the
`Bearer ` prefix. Use **LegacyApiKey** only for legacy `X-API-Key: amz_...`
credentials. If you use the per-operation `authorization` header field instead,
enter the full value: `Bearer <access_token>`.

### Refresh a token

```bash
curl -s -X POST http://127.0.0.1:8000/auth/refresh \
  -H 'content-type: application/json' \
  -d '{"refresh_token":"<refresh_token>"}'
```

Refresh tokens are single-use. Each successful refresh revokes the old refresh
token and issues a new pair. Reusing an already-rotated refresh token revokes the
entire token family.

### Browser clients

`POST /auth/login` accepts the same credentials but returns only the access token
and sets the refresh token as the HttpOnly cookie `amazon_ae_refresh` (default
name). The Next.js console uses this flow and calls `/auth/refresh` on reload.

### Logout and revocation

```bash
# revoke the current access token and refresh family
curl -s -X POST http://127.0.0.1:8000/auth/logout \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{"refresh_token":"<refresh_token>"}'

# revoke every session for the signed-in user
curl -s -X POST http://127.0.0.1:8000/auth/logout-all \
  -H "Authorization: Bearer $ACCESS"
```

Logging out blacklists the access-token `jti` until its natural expiry and
revokes the refresh-token family. Raw JWTs are never stored; the admin UI only
shows token metadata.

## RBAC and ABAC

- **RBAC**: `user` accounts can use `/v1` and their own `/auth` session data.
  `admin` accounts can additionally use `/admin/api/*` for users, tokens, and
  analytics.
- **ABAC**: every request also checks account `active`, token `type`, token
  revocation/blacklist state, ownership of the requested resource, and the
  daily quota. Usage and history endpoints always scope to the authenticated
  `user_id`.

## Manage users

Use the Next.js admin at `http://127.0.0.1:3000/users`, or the admin API with an
admin JWT:

```bash
# sign in as an admin
ADMIN_ACCESS=$(curl -s -X POST http://127.0.0.1:8000/auth/token \
  -H 'content-type: application/json' \
  -d '{"email":"admin@local","password":"..."}' | jq -r .access_token)

# create a user
curl -s -X POST http://127.0.0.1:8000/admin/api/users \
  -H "Authorization: Bearer $ADMIN_ACCESS" \
  -H 'content-type: application/json' \
  -d '{"email":"api@acme.test","name":"Acme","password":"change-me-now","role":"user","daily_quota":1000}'

# inspect active tokens
curl -s 'http://127.0.0.1:8000/admin/api/tokens?active_only=true' \
  -H "Authorization: Bearer $ADMIN_ACCESS"
```

Legacy API keys can still be created under the same admin API:
`POST /admin/api/clients` then `POST /admin/api/clients/{id}/keys`. Send them as
`X-API-Key: amz_...` or `Authorization: Bearer amz_...`. The full key is shown
once at creation.

## Endpoints

### POST `/v1/products/resolve`

Fetch one Amazon.ae page and return the selected variant plus variant options.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/products/resolve \
  -H "Authorization: Bearer $ACCESS" \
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
- `enrich_variants=true` fills per-variant prices/images by fetching each
  non-selected variant page (max 10, 3 concurrent); expect N+1 fetches and higher latency.
- The response includes `price.discount_amount` and `price.discount_percent`.
- `selected.shipping` includes delivery location, free/paid cost, delivery
  estimate, standard/express options, and `prime_eligible`/`prime_delivery_time`.

### GET `/v1/jobs/{job_id}`

Poll an async fetch job.

```bash
curl -s "http://127.0.0.1:8000/v1/jobs/$JOB_ID" \
  -H "Authorization: Bearer $ACCESS" | jq
```

### GET `/v1/products/{asin}?marketplace=amazon.ae`

Return a cached product by ASIN. `404` if not cached.

```bash
curl -s "http://127.0.0.1:8000/v1/products/B0CNT61VMZ?marketplace=amazon.ae" \
  -H "Authorization: Bearer $ACCESS" | jq
```

### POST `/v1/products/import`

Queue up to 50 URLs:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/products/import \
  -H "Authorization: Bearer $ACCESS" \
  -H 'content-type: application/json' \
  -d '{"urls":["https://www.amazon.ae/dp/B0CNT61VMZ"]}' | jq
```

### Account endpoints

| Endpoint | Returns |
| --- | --- |
| `GET /v1/me` | User, role, quota, usage today and 7-day summary |
| `GET /v1/usage?days=7` | Usage summary and 50 recent requests |
| `GET /v1/usage/series?bucket=hour\|day\|month` | Chart-ready timeseries |
| `GET /v1/history?limit=100` | Recent request history |
| `GET /auth/me` | JWT user and current token metadata |
| `GET /auth/tokens` | Current user's access/refresh token metadata |
| `POST /auth/tokens/{jti}/revoke` | Revoke one of the user's own tokens |

Example:

```bash
curl -s http://127.0.0.1:8000/v1/me -H "Authorization: Bearer $ACCESS"
curl -s 'http://127.0.0.1:8000/v1/usage?days=7' -H "Authorization: Bearer $ACCESS"
```

## Quotas

- Daily quota is per user (`daily_quota`, default `1000`).
- Quota counts authenticated `/v1` requests for the current UTC day.
- `/v1/me`, `/v1/usage`, `/v1/usage/series`, and `/v1/history` do not consume
  quota.
- Amazon fetch pacing is still applied per exit IP; a large quota does not
  bypass the proxy pool limits.

## Response errors

```json
{
  "detail": "Missing access token. Send Authorization: Bearer <JWT> or a legacy API key."
}
```

| Status | Meaning |
|---|---|
| `401` | Missing/invalid/expired/revoked token |
| `403` | Authenticated but not allowed (for example, non-admin on an admin route) |
| `404` | Product, job, or token not found |
| `422` | Invalid URL/body |
| `429` | Daily quota exceeded |
| `502` | Amazon fetch/parse error |
| `503` | All exit IPs cooling/retired |
| `504` | Upstream timeout |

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

## Notes

- Only `amazon.ae` URLs are supported.
- Responses are cached for 10 minutes; repeated requests can be much faster.
- Job results and attempts are persisted in PostgreSQL; polling reads the database.
- Keep refresh tokens and legacy API keys private; revoke immediately if leaked.
- Usage, active tokens, and charts are visible to admins in the Next.js console.
