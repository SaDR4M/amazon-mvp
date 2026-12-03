from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from app.auth_deps import extract_bearer, require_access_user
from app.config import Settings
from app.jwt_service import (
    TokenError,
    decode_token,
    issue_pair,
    rotate_refresh,
    verify_access,
)
from app.models import LoginRequest, PasswordUpdate, RefreshRequest, UserCreate, UserUpdate
from app.services.auth_store import AuthStore

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _user_agent(request: Request) -> str | None:
    value = request.headers.get("user-agent")
    return value[:300] if value else None


def _set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.refresh_token_days * 86400,
        path="/",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(key=settings.auth_cookie_name, path="/")


def _login_payload(user: dict, access_token: str, expires_in: int, refresh_token: str | None = None) -> dict:
    payload = {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": user,
    }
    if refresh_token:
        payload["refresh_token"] = refresh_token
    return payload


def _store(request: Request) -> AuthStore:
    return request.app.state.auth_store


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _as_datetime(value: str | datetime | None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if value:
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


@router.post("/login", summary="Browser login (refresh token in HttpOnly cookie)")
async def login(payload: LoginRequest, request: Request, response: Response):
    settings = _settings(request)
    store = _store(request)
    user = await store.verify_password(payload.identifier, payload.password)
    if user is None or not user["active"]:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    pair = await issue_pair(
        settings=settings,
        store=store,
        user=user,
        user_agent=_user_agent(request),
        ip=_client_ip(request),
    )
    await store.mark_login(user["id"])
    _set_refresh_cookie(response, pair.refresh_token, settings)
    return _login_payload(user, pair.access_token, settings.access_token_minutes * 60)


@router.post("/token", summary="API login (access + refresh in JSON)")
async def token_login(payload: LoginRequest, request: Request):
    settings = _settings(request)
    store = _store(request)
    user = await store.verify_password(payload.identifier, payload.password)
    if user is None or not user["active"]:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    pair = await issue_pair(
        settings=settings,
        store=store,
        user=user,
        user_agent=_user_agent(request),
        ip=_client_ip(request),
    )
    await store.mark_login(user["id"])
    return _login_payload(
        user,
        pair.access_token,
        settings.access_token_minutes * 60,
        refresh_token=pair.refresh_token,
    )


@router.post("/refresh", summary="Rotate refresh token and issue a new access token")
async def refresh(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = Body(default=None),
):
    settings = _settings(request)
    store = _store(request)
    token = payload.refresh_token if payload and payload.refresh_token else request.cookies.get(
        settings.auth_cookie_name
    )
    if not token:
        raise HTTPException(status_code=401, detail="Missing refresh token")
    try:
        pair, user = await rotate_refresh(
            token=token,
            settings=settings,
            store=store,
            user_agent=_user_agent(request),
            ip=_client_ip(request),
        )
    except TokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    _set_refresh_cookie(response, pair.refresh_token, settings)
    return _login_payload(user, pair.access_token, settings.access_token_minutes * 60)


@router.post("/logout", status_code=204, summary="Revoke current access and refresh session")
async def logout(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = Body(default=None),
):
    settings = _settings(request)
    store = _store(request)
    authorization = request.headers.get("authorization")
    token = extract_bearer(authorization)
    if token:
        try:
            _user, claims = await verify_access(token, settings, store)
            jti = str(claims.get("jti"))
            exp = datetime.fromtimestamp(float(claims.get("exp") or 0), tz=timezone.utc)
            await store.blacklist_access(jti, str(claims.get("sub")), exp, "logout")
            await store.revoke_token(jti)
        except TokenError:
            pass

    refresh_token = payload.refresh_token if payload and payload.refresh_token else request.cookies.get(
        settings.auth_cookie_name
    )
    if refresh_token:
        try:
            claim = decode_token(refresh_token, settings, "refresh")
            record = await store.get_token(str(claim.get("jti")))
            if record:
                await store.revoke_family(record["family_id"])
        except TokenError:
            pass

    _clear_refresh_cookie(response, settings)
    response.status_code = 204
    return response


@router.post("/logout-all", status_code=204, summary="Revoke all tokens for the current user")
async def logout_all(
    request: Request,
    response: Response,
    principal: dict = Depends(require_access_user),
):
    store = _store(request)
    user = principal["user"]
    active = await store.list_tokens(user["id"], active_only=True)
    for token in active:
        if token["token_type"] == "access":
            await store.blacklist_access(
                token["jti"], user["id"], _as_datetime(token["expires_at"]), "logout_all"
            )
    await store.revoke_user_tokens(user["id"])
    _clear_refresh_cookie(response, _settings(request))
    response.status_code = 204
    return response


@router.get("/me", summary="Current JWT user")
async def me(principal: dict = Depends(require_access_user)):
    return {
        "user": principal["user"],
        "token": {
            "jti": principal["payload"].get("jti"),
            "expires_at": principal["payload"].get("exp"),
        },
    }


@router.get("/tokens", summary="Current user's access and refresh tokens")
async def my_tokens(
    request: Request,
    principal: dict = Depends(require_access_user),
):
    return {"tokens": await _store(request).list_tokens(principal["user"]["id"])}


@router.post("/tokens/{jti}/revoke", summary="Revoke one of the current user's tokens")
async def revoke_my_token(
    jti: str,
    request: Request,
    principal: dict = Depends(require_access_user),
):
    store = _store(request)
    record = await store.get_token(jti)
    if record is None or record["user_id"] != principal["user"]["id"]:
        raise HTTPException(status_code=404, detail="Token not found")
    if record["token_type"] == "access":
        await store.blacklist_access(
            jti, record["user_id"], _as_datetime(record["expires_at"]), "user_revoke"
        )
    await store.revoke_token(jti)
    return {"revoked": jti}
