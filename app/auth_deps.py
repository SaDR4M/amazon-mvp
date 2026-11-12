from __future__ import annotations

from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.jwt_service import TokenError, verify_access

http_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="HTTPBearer",
    description=(
        "JWT access token from POST /auth/token or POST /auth/login. "
        "Paste only the access_token value; Swagger adds the 'Bearer ' prefix. "
        "Refresh tokens are only valid at POST /auth/refresh."
    ),
)


def extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def credentials_token(credentials: HTTPAuthorizationCredentials | None) -> str | None:
    if credentials is None:
        return None
    if credentials.scheme.lower() != "bearer":
        return None
    token = credentials.credentials.strip()
    return token or None


async def try_access_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> dict | None:
    token = credentials_token(credentials)
    if token is None:
        if request.headers.get("authorization"):
            request.state.auth_error = (
                "Authorization header must use the Bearer scheme: "
                "Authorization: Bearer <access_token>"
            )
        return None
    try:
        user, payload = await verify_access(
            token, request.app.state.settings, request.app.state.auth_store
        )
    except TokenError as exc:
        request.state.auth_error = str(exc)
        return None
    return {"user": user, "payload": payload}


async def require_access_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
) -> dict:
    principal = await try_access_user(request, credentials)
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
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
) -> dict:
    principal = await require_access_user(request, credentials)
    if principal["user"].get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")
    return principal
