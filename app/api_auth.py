from __future__ import annotations

import secrets

from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials

from app.auth_deps import credentials_token, http_bearer
from app.jwt_service import TokenError, verify_access

api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    scheme_name="LegacyApiKey",
    description="Legacy per-client API key (`amz_...`). JWT access tokens are preferred.",
)

ACCOUNT_PATHS = {"/v1/me", "/v1/usage", "/v1/usage/series", "/v1/history"}


async def require_api_client(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
    x_api_key: str | None = Security(api_key_header),
) -> dict:
    settings = request.app.state.settings
    api_store = request.app.state.api_store
    auth_store = request.app.state.auth_store
    bearer = credentials_token(credentials)

    # JWT access token path. A JWT has two dots; legacy keys are prefixed amz_.
    if bearer and bearer.count(".") == 2 and not bearer.startswith("amz_"):
        try:
            user, payload = await verify_access(bearer, settings, auth_store)
        except TokenError as exc:
            raise HTTPException(
                status_code=401,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        used = await api_store.count_events_today_user(user["id"])
        if request.url.path not in ACCOUNT_PATHS and used >= int(user["daily_quota"]):
            raise HTTPException(
                status_code=429,
                detail=f"Daily API quota exceeded ({used}/{user['daily_quota']})",
                headers={"Retry-After": "3600"},
            )
        principal = {
            "client_id": None,
            "user_id": user["id"],
            "key_id": None,
            "token_jti": payload.get("jti"),
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "daily_quota": user["daily_quota"],
            "auth_type": "jwt",
        }
        request.state.api_client = principal
        request.state.user = user
        return principal

    key = x_api_key or (bearer if bearer and bearer.startswith("amz_") else None)
    if key:
        if not settings.legacy_api_keys_enabled:
            raise HTTPException(
                status_code=401,
                detail="Legacy API keys are disabled; use a JWT access token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if settings.api_key and secrets.compare_digest(key, settings.api_key):
            principal = {
                "client_id": "legacy",
                "user_id": None,
                "key_id": None,
                "name": "Legacy API key",
                "role": "user",
                "daily_quota": 10**9,
                "auth_type": "legacy_global",
            }
            request.state.api_client = principal
            return principal

        record = await api_store.authenticate(key)
        if record is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid, revoked, or inactive API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        used = await api_store.count_events_today(record["client_id"])
        if request.url.path not in ACCOUNT_PATHS and used >= int(record["daily_quota"]):
            raise HTTPException(
                status_code=429,
                detail=f"Daily API quota exceeded ({used}/{record['daily_quota']})",
                headers={"Retry-After": "3600"},
            )
        principal = {
            "client_id": record["client_id"],
            "user_id": None,
            "key_id": record["key_id"],
            "key_prefix": record.get("key_prefix"),
            "name": record["name"],
            "role": "user",
            "daily_quota": record["daily_quota"],
            "auth_type": "legacy_api_key",
        }
        request.state.api_client = principal
        return principal

    if not settings.api_require_key:
        principal = {
            "client_id": "anonymous",
            "user_id": None,
            "key_id": None,
            "name": "Anonymous",
            "role": "user",
            "daily_quota": 10**9,
            "auth_type": "anonymous",
        }
        request.state.api_client = principal
        return principal

    if request.headers.get("authorization"):
        detail = "Authorization header must use the Bearer scheme: Authorization: Bearer <access_token>"
    else:
        detail = "Missing access token. Send Authorization: Bearer <JWT> or a legacy API key."
    raise HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )
