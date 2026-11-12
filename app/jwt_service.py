from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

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


def issue_pair(
    *,
    settings: Settings,
    store: AuthStore,
    user: dict,
    family_id: str | None = None,
    user_agent: str | None = None,
    ip: str | None = None,
) -> TokenPair:
    now = time.time()
    family = family_id or uuid.uuid4().hex
    access_jti = uuid.uuid4().hex
    refresh_jti = uuid.uuid4().hex
    access_exp = int(now + settings.access_token_minutes * 60)
    refresh_exp = int(now + settings.refresh_token_days * 86400)

    access = jwt.encode(
        _payload(
            settings,
            user_id=user["id"],
            role=user["role"],
            jti=access_jti,
            token_type="access",
            issued_at=now,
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
            issued_at=now,
            expires_at=refresh_exp,
        ),
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )

    store.create_token(
        jti=access_jti,
        user_id=user["id"],
        token_type="access",
        issued_at=now,
        expires_at=access_exp,
        family_id=family,
        user_agent=user_agent,
        ip=ip,
    )
    store.create_token(
        jti=refresh_jti,
        user_id=user["id"],
        token_type="refresh",
        issued_at=now,
        expires_at=refresh_exp,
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


def verify_access(token: str, settings: Settings, store: AuthStore) -> tuple[dict, dict]:
    payload = decode_token(token, settings, "access")
    jti = str(payload.get("jti"))
    if store.is_access_blacklisted(jti):
        raise TokenError("Access token has been revoked")
    record = store.get_token(jti)
    if record is None or record.get("revoked_at"):
        raise TokenError("Access token is not active")
    user = store.get_user(str(payload.get("sub")))
    if user is None or not user.get("active"):
        raise TokenError("User is inactive or missing")
    store.mark_token_used(jti)
    return user, payload


def rotate_refresh(
    *,
    token: str,
    settings: Settings,
    store: AuthStore,
    user_agent: str | None = None,
    ip: str | None = None,
) -> tuple[TokenPair, dict]:
    payload = decode_token(token, settings, "refresh")
    jti = str(payload.get("jti"))
    record = store.get_token(jti)
    if record is None:
        raise TokenError("Refresh token is unknown")
    if record.get("revoked_at"):
        store.revoke_family(record["family_id"])
        raise TokenError("Refresh token reuse detected; family revoked")
    user = store.get_user(record["user_id"])
    if user is None or not user.get("active"):
        raise TokenError("User is inactive or missing")
    pair = issue_pair(
        settings=settings,
        store=store,
        user=user,
        family_id=record["family_id"],
        user_agent=user_agent,
        ip=ip,
    )
    if not store.revoke_token(jti, replaced_by=pair.refresh_jti):
        # Another request consumed this refresh token first; fail closed.
        store.revoke_family(record["family_id"])
        raise TokenError("Refresh token reuse detected; family revoked")
    return pair, user
