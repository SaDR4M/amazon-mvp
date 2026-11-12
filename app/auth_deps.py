from __future__ import annotations

from fastapi import Header, HTTPException, Request

from app.jwt_service import TokenError, verify_access


def extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def try_access_user(request: Request, authorization: str | None) -> dict | None:
    token = extract_bearer(authorization)
    if not token:
        return None
    try:
        user, payload = verify_access(token, request.app.state.settings, request.app.state.auth_store)
    except TokenError as exc:
        request.state.auth_error = str(exc)
        return None
    return {"user": user, "payload": payload}


async def require_access_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict:
    principal = try_access_user(request, authorization)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail=request.state.auth_error if hasattr(request.state, "auth_error") else "Missing or invalid access token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.user = principal["user"]
    request.state.jwt_payload = principal["payload"]
    return principal


async def require_admin_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict:
    principal = await require_access_user(request, authorization)
    if principal["user"].get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")
    return principal
