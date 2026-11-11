from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, Request, Security
from fastapi.security import APIKeyHeader

api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="Per-client API key. Create one in the admin UI.",
)


async def require_api_client(
    request: Request,
    x_api_key: str | None = Security(api_key_header),
    authorization: str | None = Header(default=None),
) -> dict:
    settings = request.app.state.settings
    store = request.app.state.api_store

    key = x_api_key
    if not key and authorization and authorization.lower().startswith("bearer "):
        key = authorization[7:].strip()

    if key:
        if settings.api_key and secrets.compare_digest(key, settings.api_key):
            client = {
                "client_id": "legacy",
                "key_id": None,
                "key_prefix": "legacy",
                "name": "Legacy API key",
                "daily_quota": 10**9,
            }
            request.state.api_client = client
            return client

        record = store.authenticate(key)
        if record is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid, revoked, or inactive API key",
                headers={"WWW-Authenticate": "ApiKey"},
            )
        used = store.count_events_today(record["client_id"])
        if used >= int(record["daily_quota"]):
            raise HTTPException(
                status_code=429,
                detail=f"Daily API quota exceeded ({used}/{record['daily_quota']})",
                headers={"Retry-After": "3600"},
            )
        request.state.api_client = record
        return record

    if not settings.api_require_key:
        client = {
            "client_id": "anonymous",
            "key_id": None,
            "key_prefix": None,
            "name": "Anonymous",
            "daily_quota": 10**9,
        }
        request.state.api_client = client
        return client

    raise HTTPException(
        status_code=401,
        detail="Missing API key. Send X-API-Key or Authorization: Bearer <key>.",
        headers={"WWW-Authenticate": "ApiKey"},
    )
