from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import as_iso
from app.db.engine import Database
from app.db.models import AuthToken, RevokedAccessToken, User

_hasher = PasswordHasher()
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,49}$")


def _normalize_username(value: str) -> str:
    username = value.strip().lower()
    if not USERNAME_RE.match(username):
        raise ValueError(
            "username must be 3-50 chars: lowercase letters, digits, dot, dash, underscore"
        )
    return username


def _default_username(email: str) -> str:
    local = email.split("@", 1)[0].lower()
    cleaned = re.sub(r"[^a-z0-9_.-]", "", local)[:50]
    if len(cleaned) < 3:
        cleaned = f"user_{uuid.uuid4().hex[:8]}"
    return cleaned


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AuthStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------- users ----------

    async def create_user(
        self,
        *,
        username: str | None = None,
        email: str | None = None,
        name: str,
        password: str,
        role: str = "user",
        daily_quota: int = 1000,
        active: bool = True,
        allow_owner: bool = False,
    ) -> dict[str, Any]:
        user_id = "usr_" + uuid.uuid4().hex
        if role not in {"user", "admin", "owner"}:
            raise ValueError(f"invalid role: {role}")
        if role == "owner" and not allow_owner:
            raise ValueError("owner accounts cannot be created from the API")
        if not username:
            if not email:
                raise ValueError("username is required")
            username = _default_username(email)
        username = _normalize_username(username)
        email = (email or f"{username}@local").strip().lower()
        password_hash = await asyncio.to_thread(_hasher.hash, password)
        async with self.db.session() as session:
            session.add(
                User(
                    id=user_id,
                    username=username,
                    email=email,
                    name=name.strip(),
                    password_hash=password_hash,
                    role=role,
                    active=active,
                    daily_quota=max(1, int(daily_quota)),
                    created_at=_now(),
                )
            )
            await session.commit()
        return await self.get_user(user_id) or {}

    async def get_user(self, user_id: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            user = await session.get(User, user_id)
            return self._user_view(user) if user else None

    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            user = await session.scalar(select(User).where(User.email == email.strip().lower()))
            return self._user_view(user) if user else None

    async def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            user = await session.scalar(
                select(User).where(User.username == username.strip().lower())
            )
            return self._user_view(user) if user else None

    async def get_user_with_hash(self, identifier: str) -> tuple[dict[str, Any], str] | None:
        value = identifier.strip().lower()
        async with self.db.session() as session:
            user = await session.scalar(
                select(User).where(or_(User.username == value, User.email == value))
            )
            if user is None:
                return None
            return self._user_view(user), user.password_hash

    async def list_users(self) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            users = (
                await session.scalars(select(User).order_by(User.created_at.desc()))
            ).all()
            return [self._user_view(user) for user in users]

    async def update_user(
        self,
        user_id: str,
        patch: dict[str, Any],
        *,
        allow_owner: bool = False,
    ) -> dict[str, Any] | None:
        allowed = {"name", "username", "email", "role", "active", "daily_quota"}
        values = {key: value for key, value in patch.items() if key in allowed}
        if not values:
            return await self.get_user(user_id)
        if "role" in values:
            if values["role"] not in {"user", "admin", "owner"}:
                raise ValueError(f"invalid role: {values['role']}")
            if values["role"] == "owner" and not allow_owner:
                raise ValueError("owner role cannot be assigned from the API")
        if "daily_quota" in values:
            values["daily_quota"] = max(1, int(values["daily_quota"]))
        if "username" in values:
            values["username"] = _normalize_username(str(values["username"]))
        if "email" in values:
            values["email"] = str(values["email"]).strip().lower()
        if "name" in values:
            values["name"] = str(values["name"]).strip()
        async with self.db.session() as session:
            result = await session.execute(
                update(User).where(User.id == user_id).values(**values)
            )
            if result.rowcount == 0:
                await session.rollback()
                return None
            await session.commit()
        return await self.get_user(user_id)

    async def set_password(self, user_id: str, password: str) -> None:
        password_hash = await asyncio.to_thread(_hasher.hash, password)
        async with self.db.session() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(password_hash=password_hash)
            )
            await session.commit()

    async def verify_password(self, identifier: str, password: str) -> dict[str, Any] | None:
        found = await self.get_user_with_hash(identifier)
        if found is None:
            return None
        user, password_hash = found
        try:
            valid = await asyncio.to_thread(_hasher.verify, password_hash, password)
        except VerifyMismatchError:
            return None
        except Exception:
            return None
        return user if valid else None

    async def mark_login(self, user_id: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(last_login_at=_now())
            )
            await session.commit()

    async def promote_owner(self, email: str) -> dict[str, Any] | None:
        user = await self.get_user_by_email(email)
        if user is None:
            return None
        if user["role"] != "owner":
            await self.update_user(user["id"], {"role": "owner"}, allow_owner=True)
        return await self.get_user(user["id"])

    def _user_view(self, user: User) -> dict[str, Any]:
        return {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "active": bool(user.active),
            "daily_quota": int(user.daily_quota),
            "created_at": as_iso(user.created_at),
            "last_login_at": as_iso(user.last_login_at),
        }

    # ---------- tokens ----------

    async def create_token(
        self,
        *,
        jti: str,
        user_id: str,
        token_type: str,
        issued_at: datetime,
        expires_at: datetime,
        family_id: str,
        user_agent: str | None,
        ip: str | None,
    ) -> None:
        async with self.db.session() as session:
            session.add(
                AuthToken(
                    jti=jti,
                    user_id=user_id,
                    token_type=token_type,
                    issued_at=issued_at,
                    expires_at=expires_at,
                    family_id=family_id,
                    user_agent=user_agent,
                    ip=ip,
                )
            )
            await session.commit()

    async def get_token(self, jti: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            row = await session.execute(
                select(AuthToken, User)
                .join(User, User.id == AuthToken.user_id)
                .where(AuthToken.jti == jti)
            )
            found = row.first()
            return self._token_view(found[0], found[1]) if found else None

    async def list_tokens(
        self, user_id: str | None = None, active_only: bool = False
    ) -> list[dict[str, Any]]:
        query = (
            select(AuthToken, User)
            .join(User, User.id == AuthToken.user_id)
            .order_by(AuthToken.issued_at.desc())
        )
        if user_id:
            query = query.where(AuthToken.user_id == user_id)
        if active_only:
            query = query.where(
                AuthToken.revoked_at.is_(None), AuthToken.expires_at > _now()
            )
        async with self.db.session() as session:
            rows = (await session.execute(query)).all()
            return [self._token_view(token, user) for token, user in rows]

    async def list_tokens_for_users(self, user_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not user_ids:
            return {}
        query = (
            select(AuthToken, User)
            .join(User, User.id == AuthToken.user_id)
            .where(AuthToken.user_id.in_(user_ids))
            .order_by(AuthToken.issued_at.desc())
        )
        async with self.db.session() as session:
            rows = (await session.execute(query)).all()
        grouped: dict[str, list[dict[str, Any]]] = {user_id: [] for user_id in user_ids}
        for token, user in rows:
            grouped.setdefault(token.user_id, []).append(self._token_view(token, user))
        return grouped

    async def revoke_token(self, jti: str, *, replaced_by: str | None = None) -> bool:
        async with self.db.session() as session:
            result = await session.execute(
                update(AuthToken)
                .where(AuthToken.jti == jti, AuthToken.revoked_at.is_(None))
                .values(
                    revoked_at=_now(),
                    replaced_by=func.coalesce(AuthToken.replaced_by, replaced_by),
                )
            )
            await session.commit()
            return result.rowcount > 0

    async def revoke_family(self, family_id: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(AuthToken)
                .where(AuthToken.family_id == family_id, AuthToken.revoked_at.is_(None))
                .values(revoked_at=_now())
            )
            await session.commit()

    async def revoke_user_tokens(self, user_id: str, token_type: str | None = None) -> int:
        conditions = [AuthToken.user_id == user_id, AuthToken.revoked_at.is_(None)]
        if token_type:
            conditions.append(AuthToken.token_type == token_type)
        async with self.db.session() as session:
            result = await session.execute(
                update(AuthToken).where(*conditions).values(revoked_at=_now())
            )
            await session.commit()
            return result.rowcount

    async def blacklist_access(
        self, jti: str, user_id: str, expires_at: datetime, reason: str
    ) -> None:
        async with self.db.session() as session:
            statement = pg_insert(RevokedAccessToken).values(
                jti=jti,
                user_id=user_id,
                expires_at=expires_at,
                revoked_at=_now(),
                reason=reason,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[RevokedAccessToken.jti],
                set_={"revoked_at": statement.excluded.revoked_at, "reason": statement.excluded.reason},
            )
            await session.execute(statement)
            await session.commit()

    async def is_access_blacklisted(self, jti: str) -> bool:
        async with self.db.session() as session:
            return bool(
                await session.scalar(
                    select(exists().where(RevokedAccessToken.jti == jti))
                )
            )

    async def mark_token_used(self, jti: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(AuthToken).where(AuthToken.jti == jti).values(last_used_at=_now())
            )
            await session.commit()

    def _token_view(self, token: AuthToken, user: User) -> dict[str, Any]:
        now = _now()
        expires = token.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return {
            "jti": token.jti,
            "user_id": token.user_id,
            "token_type": token.token_type,
            "issued_at": as_iso(token.issued_at),
            "expires_at": as_iso(token.expires_at),
            "revoked_at": as_iso(token.revoked_at),
            "replaced_by": token.replaced_by,
            "family_id": token.family_id,
            "user_agent": token.user_agent,
            "ip": token.ip,
            "last_used_at": as_iso(token.last_used_at),
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "active": token.revoked_at is None and expires > now,
        }

    async def cleanup_expired(self) -> None:
        now = _now()
        async with self.db.session() as session:
            await session.execute(
                delete(RevokedAccessToken).where(RevokedAccessToken.expires_at < now)
            )
            await session.execute(
                delete(AuthToken).where(
                    AuthToken.expires_at < now, AuthToken.revoked_at.is_not(None)
                )
            )
            await session.commit()

    async def close(self) -> None:
        return None
