from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from jwt import ExpiredSignatureError, InvalidTokenError

from app.config import Settings
from app.services.auth_store import AuthStore


class TokenError(Exception):
    pass


class TokenExpired(TokenError):
    pass


@dataclass
class TokenPair:
    access_token: str
    refresh_token: str
    access_jti: str
    refresh_jti: str
    access_expires_at: int
    refresh_expires_at: int
    family_id: str


def _payload(
    settings: Settings,
    *,
    user_id: str,
    role: str,
    jti: str,
    token_type: str,
    issued_at: float,
    expires_at: float,
) -> dict:
    return {
        "sub": user_id,
        "role": role,
        "jti": jti,
        "type": token_type,
        "iat": int(issued_at),
        "exp": int(expires_at),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }


async def issue_pair(
    *,
    settings: Settings,
    store: AuthStore,
    user: dict,
    family_id: str | None = None,
    user_agent: str | None = None,
    ip: str | None = None,
) -> TokenPair:
    now = datetime.now(timezone.utc)
    now_ts = now.timestamp()
    family = family_id or uuid.uuid4().hex
    access_jti = uuid.uuid4().hex
    refresh_jti = uuid.uuid4().hex
    access_expires_at = now + timedelta(minutes=settings.access_token_minutes)
    refresh_expires_at = now + timedelta(days=settings.refresh_token_days)
    access_exp = int(access_expires_at.timestamp())
    refresh_exp = int(refresh_expires_at.timestamp())

    access = jwt.encode(
        _payload(
            settings,
            user_id=user["id"],
            role=user["role"],
            jti=access_jti,
            token_type="access",
            issued_at=now_ts,
            expires_at=access_exp,
        ),
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    refresh = jwt.encode(
        _payload(
            settings,
            user_id=user["id"],
            role=user["role"],
            jti=refresh_jti,
            token_type="refresh",
            issued_at=now_ts,
            expires_at=refresh_exp,
        ),
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )

    await store.create_token(
        jti=access_jti,
        user_id=user["id"],
        token_type="access",
        issued_at=now,
        expires_at=access_expires_at,
        family_id=family,
        user_agent=user_agent,
        ip=ip,
    )
    await store.create_token(
        jti=refresh_jti,
        user_id=user["id"],
        token_type="refresh",
        issued_at=now,
        expires_at=refresh_expires_at,
        family_id=family,
        user_agent=user_agent,
        ip=ip,
    )
    return TokenPair(
        access_token=access,
        refresh_token=refresh,
        access_jti=access_jti,
        refresh_jti=refresh_jti,
        access_expires_at=access_exp,
        refresh_expires_at=refresh_exp,
        family_id=family,
    )


def decode_token(token: str, settings: Settings, expected_type: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "type"]},
        )
    except ExpiredSignatureError as exc:
        raise TokenExpired("Token expired") from exc
    except InvalidTokenError as exc:
        raise TokenError("Invalid token") from exc
    if payload.get("type") != expected_type:
        raise TokenError(f"Expected {expected_type} token")
    return payload


async def verify_access(token: str, settings: Settings, store: AuthStore) -> tuple[dict, dict]:
    payload = decode_token(token, settings, "access")
    jti = str(payload.get("jti"))
    if await store.is_access_blacklisted(jti):
        raise TokenError("Access token has been revoked")
    record = await store.get_token(jti)
    if record is None or record.get("revoked_at"):
        raise TokenError("Access token is not active")
    user = await store.get_user(str(payload.get("sub")))
    if user is None or not user.get("active"):
        raise TokenError("User is inactive or missing")
    await store.mark_token_used(jti)
    return user, payload


async def rotate_refresh(
    *,
    token: str,
    settings: Settings,
    store: AuthStore,
    user_agent: str | None = None,
    ip: str | None = None,
) -> tuple[TokenPair, dict]:
    payload = decode_token(token, settings, "refresh")
    jti = str(payload.get("jti"))
    record = await store.get_token(jti)
    if record is None:
        raise TokenError("Refresh token is unknown")
    if record.get("revoked_at"):
        await store.revoke_family(record["family_id"])
        raise TokenError("Refresh token reuse detected; family revoked")
    user = await store.get_user(record["user_id"])
    if user is None or not user.get("active"):
        raise TokenError("User is inactive or missing")
    pair = await issue_pair(
        settings=settings,
        store=store,
        user=user,
        family_id=record["family_id"],
        user_agent=user_agent,
        ip=ip,
    )
    if not await store.revoke_token(jti, replaced_by=pair.refresh_jti):
        # Another request consumed this refresh token first; fail closed.
        await store.revoke_family(record["family_id"])
        raise TokenError("Refresh token reuse detected; family revoked")
    return pair, user
