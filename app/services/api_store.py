from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import as_date, as_iso, utcnow
from app.db.engine import Database
from app.db.models import ApiClient, ApiEvent, ApiKey, ApiUsageDaily, User

HOUR_FORMAT = "%Y-%m-%dT%H:00:00Z"


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _start_of_today() -> date:
    return utcnow().date()


def _start_of_window(days: int) -> date:
    return _start_of_today() - timedelta(days=max(0, days - 1))


def _month_start() -> datetime:
    now = utcnow()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _shift_month(value: datetime, months: int) -> datetime:
    year = value.year + (value.month - 1 + months) // 12
    month = (value.month - 1 + months) % 12 + 1
    return value.replace(year=year, month=month)


class ApiStore:
    """Clients, API keys, request events and daily usage rollups."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------- clients ----------

    async def create_client(
        self,
        name: str,
        email: str | None = None,
        notes: str | None = None,
        daily_quota: int = 1000,
    ) -> dict[str, Any]:
        client_id = "cli_" + uuid.uuid4().hex
        async with self.db.session() as session:
            session.add(
                ApiClient(
                    id=client_id,
                    name=name.strip(),
                    email=(email or "").strip() or None,
                    notes=(notes or "").strip() or None,
                    active=True,
                    daily_quota=daily_quota,
                    created_at=utcnow(),
                )
            )
            await session.commit()
        return await self.get_client(client_id) or {}

    async def ensure_client(
        self, client_id: str, name: str, daily_quota: int = 1000
    ) -> None:
        async with self.db.session() as session:
            statement = pg_insert(ApiClient).values(
                id=client_id,
                name=name,
                active=True,
                daily_quota=daily_quota,
                created_at=utcnow(),
            )
            await session.execute(statement.on_conflict_do_nothing(index_elements=[ApiClient.id]))
            await session.commit()

    async def get_client(self, client_id: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            client = await session.get(ApiClient, client_id)
            if client is None:
                return None
            keys = await self._list_keys(session, client_id)
            usage = await self._usage_summaries_bulk(
                session, "client", [client_id], 7, today_days=1
            )
            return self._client_view(client, keys, usage.get(client_id, {}))

    async def list_clients(self) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            clients = (
                await session.scalars(select(ApiClient).order_by(ApiClient.created_at.desc()))
            ).all()
            if not clients:
                return []
            client_ids = [client.id for client in clients]
            keys_by_client = await self._list_keys_bulk(session, client_ids)
            usage = await self._usage_summaries_bulk(
                session, "client", client_ids, 7, today_days=1
            )
            return [
                self._client_view(
                    client,
                    keys_by_client.get(client.id, []),
                    usage.get(client.id, {}),
                )
                for client in clients
            ]

    async def update_client(self, client_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"name", "email", "notes", "active", "daily_quota"}
        values = {key: value for key, value in patch.items() if key in allowed}
        if not values:
            return await self.get_client(client_id)
        if "name" in values:
            values["name"] = str(values["name"]).strip()
        if "email" in values:
            values["email"] = (str(values["email"]).strip() or None) if values["email"] else None
        if "notes" in values:
            values["notes"] = (str(values["notes"]).strip() or None) if values["notes"] else None
        if "daily_quota" in values:
            values["daily_quota"] = max(1, int(values["daily_quota"]))
        async with self.db.session() as session:
            result = await session.execute(
                update(ApiClient).where(ApiClient.id == client_id).values(**values)
            )
            if result.rowcount == 0:
                await session.rollback()
                return None
            await session.commit()
        return await self.get_client(client_id)

    def _client_view(
        self,
        client: ApiClient,
        keys: list[dict[str, Any]],
        usage: dict[str, Any],
    ) -> dict[str, Any]:
        today = usage.get("today", self._empty_summary(1))
        seven = usage.get("seven", self._empty_summary(7))
        last_used = max((key["last_used_at"] or "" for key in keys), default="") or None
        return {
            "id": client.id,
            "name": client.name,
            "email": client.email,
            "notes": client.notes,
            "active": bool(client.active),
            "daily_quota": int(client.daily_quota),
            "created_at": as_iso(client.created_at),
            "keys": keys,
            "key_count": len(keys),
            "active_keys": sum(1 for key in keys if key["active"]),
            "usage_today": today,
            "usage_7d": seven,
            "last_used_at": last_used,
        }

    # ---------- keys ----------

    async def create_key(self, client_id: str, label: str | None = None) -> dict[str, Any]:
        raw = "amz_" + secrets.token_urlsafe(32)
        key_id = "key_" + uuid.uuid4().hex
        prefix = raw[:12]
        created = utcnow()
        async with self.db.session() as session:
            client = await session.get(ApiClient, client_id)
            if client is None:
                raise KeyError(client_id)
            session.add(
                ApiKey(
                    id=key_id,
                    client_id=client_id,
                    key_hash=_key_hash(raw),
                    key_prefix=prefix,
                    label=(label or "").strip() or None,
                    created_at=created,
                )
            )
            await session.commit()
        return {
            "id": key_id,
            "client_id": client_id,
            "prefix": prefix,
            "label": label,
            "created_at": as_iso(created),
            "last_used_at": None,
            "revoked_at": None,
            "active": True,
            "key": raw,
        }

    async def list_keys(self, client_id: str) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            return await self._list_keys(session, client_id)

    async def _list_keys(self, session, client_id: str) -> list[dict[str, Any]]:
        keys = (
            await session.scalars(
                select(ApiKey)
                .where(ApiKey.client_id == client_id)
                .order_by(ApiKey.created_at.desc())
            )
        ).all()
        return [self._key_view(key) for key in keys]

    async def _list_keys_bulk(self, session, client_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        keys = (
            await session.scalars(
                select(ApiKey)
                .where(ApiKey.client_id.in_(client_ids))
                .order_by(ApiKey.created_at.desc())
            )
        ).all()
        grouped: dict[str, list[dict[str, Any]]] = {client_id: [] for client_id in client_ids}
        for key in keys:
            grouped.setdefault(key.client_id, []).append(self._key_view(key))
        return grouped

    def _key_view(self, key: ApiKey) -> dict[str, Any]:
        return {
            "id": key.id,
            "prefix": key.key_prefix,
            "label": key.label,
            "created_at": as_iso(key.created_at),
            "last_used_at": as_iso(key.last_used_at),
            "revoked_at": as_iso(key.revoked_at),
            "active": key.revoked_at is None,
        }

    async def revoke_key(self, key_id: str) -> bool:
        async with self.db.session() as session:
            result = await session.execute(
                update(ApiKey)
                .where(ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=utcnow())
            )
            await session.commit()
            return result.rowcount > 0

    async def authenticate(self, key: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            row = await session.execute(
                select(ApiKey, ApiClient)
                .join(ApiClient, ApiClient.id == ApiKey.client_id)
                .where(
                    ApiKey.key_hash == _key_hash(key),
                    ApiKey.revoked_at.is_(None),
                    ApiClient.active.is_(True),
                )
            )
            found = row.first()
            if found is None:
                return None
            api_key, client = found
            await session.execute(
                update(ApiKey).where(ApiKey.id == api_key.id).values(last_used_at=utcnow())
            )
            await session.commit()
            return {
                "client_id": client.id,
                "key_id": api_key.id,
                "key_prefix": api_key.key_prefix,
                "key_label": api_key.label,
                "name": client.name,
                "daily_quota": int(client.daily_quota),
            }

    # ---------- usage ----------

    async def record_event(
        self,
        *,
        client_id: str | None = None,
        user_id: str | None = None,
        key_id: str | None,
        method: str,
        path: str,
        status: int,
        latency_ms: int,
        asin: str | None,
        cache_hit: bool,
        marketplace: str | None = None,
    ) -> None:
        ts = utcnow()
        day = as_date(ts)
        success = status < 400
        async with self.db.session() as session:
            session.add(
                ApiEvent(
                    marketplace=marketplace,
                    client_id=client_id,
                    user_id=user_id,
                    key_id=key_id,
                    ts=ts,
                    method=method,
                    path=path,
                    status=status,
                    latency_ms=latency_ms,
                    asin=asin,
                    cache_hit=cache_hit,
                )
            )
            for subject_type, subject_id in (("user", user_id), ("client", client_id)):
                if not subject_id:
                    continue
                statement = pg_insert(ApiUsageDaily).values(
                    subject_type=subject_type,
                    subject_id=subject_id,
                    day=day,
                    requests=1,
                    successes=1 if success else 0,
                    errors=0 if success else 1,
                    cache_hits=1 if cache_hit else 0,
                    last_request_at=ts,
                )
                statement = statement.on_conflict_do_update(
                    index_elements=[
                        ApiUsageDaily.subject_type,
                        ApiUsageDaily.subject_id,
                        ApiUsageDaily.day,
                    ],
                    set_={
                        "requests": ApiUsageDaily.requests + 1,
                        "successes": ApiUsageDaily.successes + (1 if success else 0),
                        "errors": ApiUsageDaily.errors + (0 if success else 1),
                        "cache_hits": ApiUsageDaily.cache_hits + (1 if cache_hit else 0),
                        "last_request_at": ts,
                    },
                )
                await session.execute(statement)
            await session.commit()

    async def count_events_today(self, client_id: str) -> int:
        return await self._count_today("client", client_id)

    async def count_events_today_user(self, user_id: str) -> int:
        return await self._count_today("user", user_id)

    async def _count_today(self, subject_type: str, subject_id: str) -> int:
        async with self.db.session() as session:
            value = await session.scalar(
                select(ApiUsageDaily.requests).where(
                    ApiUsageDaily.subject_type == subject_type,
                    ApiUsageDaily.subject_id == subject_id,
                    ApiUsageDaily.day == _start_of_today(),
                )
            )
            return int(value or 0)

    async def usage_summary(self, client_id: str, days: int = 7) -> dict[str, Any]:
        return await self._usage_summary("client", client_id, days)

    async def usage_summary_user(self, user_id: str, days: int = 7) -> dict[str, Any]:
        return await self._usage_summary("user", user_id, days)

    async def _usage_summary(self, subject_type: str, subject_id: str, days: int) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        async with self.db.session() as session:
            row = await session.execute(
                select(
                    func.coalesce(func.sum(ApiUsageDaily.requests), 0),
                    func.coalesce(func.sum(ApiUsageDaily.successes), 0),
                    func.coalesce(func.sum(ApiUsageDaily.errors), 0),
                    func.coalesce(func.sum(ApiUsageDaily.cache_hits), 0),
                    func.max(ApiUsageDaily.last_request_at),
                    func.coalesce(func.sum(ApiUsageDaily.quota_used), 0),
                    func.coalesce(func.sum(ApiUsageDaily.quota_reserved), 0),
                ).where(
                    ApiUsageDaily.subject_type == subject_type,
                    ApiUsageDaily.subject_id == subject_id,
                    ApiUsageDaily.day >= _start_of_window(days),
                )
            )
            requests, successes, errors, cache_hits, last_at, fetches_used, fetches_reserved = row.one()
        requests = int(requests or 0)
        successes = int(successes or 0)
        return {
            "days": days,
            "requests": requests,
            "successes": successes,
            "errors": int(errors or 0),
            "cache_hits": int(cache_hits or 0),
            "fetches_used": int(fetches_used or 0),
            "fetches_reserved": int(fetches_reserved or 0),
            "success_rate": round(successes / requests, 4) if requests else None,
            "last_request_at": as_iso(last_at),
        }

    async def usage_summaries_users(
        self, user_ids: list[str], days: int
    ) -> dict[str, dict[str, Any]]:
        async with self.db.session() as session:
            result = await self._usage_summaries_bulk(session, "user", user_ids, days)
        return {
            user_id: result.get(user_id, {}).get("summary", self._empty_summary(days))
            for user_id in user_ids
        }

    async def _usage_summaries_bulk(
        self,
        session,
        subject_type: str,
        subject_ids: list[str],
        days: int,
        *,
        today_days: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        if not subject_ids:
            return {}
        days = max(1, min(int(days), 90))
        start = _start_of_window(days)
        rows = (
            await session.execute(
                select(
                    ApiUsageDaily.subject_id,
                    ApiUsageDaily.day,
                    ApiUsageDaily.requests,
                    ApiUsageDaily.successes,
                    ApiUsageDaily.errors,
                    ApiUsageDaily.cache_hits,
                    ApiUsageDaily.quota_used,
                    ApiUsageDaily.quota_reserved,
                    ApiUsageDaily.last_request_at,
                ).where(
                    ApiUsageDaily.subject_type == subject_type,
                    ApiUsageDaily.subject_id.in_(subject_ids),
                    ApiUsageDaily.day >= start,
                )
            )
        ).all()
        grouped: dict[str, dict[str, Any]] = {}
        for subject_id, day, requests, successes, errors, cache_hits, quota_used, quota_reserved, last_at in rows:
            entry = grouped.setdefault(
                subject_id,
                {
                    "requests": 0,
                    "successes": 0,
                    "errors": 0,
                    "cache_hits": 0,
                    "quota_used": 0,
                    "quota_reserved": 0,
                    "last_request_at": None,
                    "today": {
                        "requests": 0,
                        "successes": 0,
                        "errors": 0,
                        "cache_hits": 0,
                        "quota_used": 0,
                        "quota_reserved": 0,
                        "last_request_at": None,
                    },
                },
            )
            entry["requests"] += int(requests or 0)
            entry["successes"] += int(successes or 0)
            entry["errors"] += int(errors or 0)
            entry["cache_hits"] += int(cache_hits or 0)
            entry["quota_used"] += int(quota_used or 0)
            entry["quota_reserved"] += int(quota_reserved or 0)
            if last_at and (entry["last_request_at"] is None or last_at > entry["last_request_at"]):
                entry["last_request_at"] = last_at
            if today_days and day >= _start_of_today():
                entry["today"]["requests"] += int(requests or 0)
                entry["today"]["successes"] += int(successes or 0)
                entry["today"]["errors"] += int(errors or 0)
                entry["today"]["cache_hits"] += int(cache_hits or 0)
                entry["today"]["quota_used"] += int(quota_used or 0)
                entry["today"]["quota_reserved"] += int(quota_reserved or 0)
                if last_at and (
                    entry["today"]["last_request_at"] is None
                    or last_at > entry["today"]["last_request_at"]
                ):
                    entry["today"]["last_request_at"] = last_at

        result: dict[str, dict[str, Any]] = {}
        for subject_id, entry in grouped.items():
            requests = entry["requests"]
            result[subject_id] = {
                "today": {
                    "days": 1,
                    "requests": entry["today"]["requests"],
                    "successes": entry["today"]["successes"],
                    "errors": entry["today"]["errors"],
                    "cache_hits": entry["today"]["cache_hits"],
                    "fetches_used": entry["today"]["quota_used"],
                    "fetches_reserved": entry["today"]["quota_reserved"],
                    "success_rate": (
                        round(entry["today"]["successes"] / entry["today"]["requests"], 4)
                        if entry["today"]["requests"]
                        else None
                    ),
                    "last_request_at": as_iso(entry["today"]["last_request_at"]),
                },
                "seven": {
                    "days": days,
                    "requests": requests,
                    "successes": entry["successes"],
                    "errors": entry["errors"],
                    "cache_hits": entry["cache_hits"],
                    "fetches_used": entry["quota_used"],
                    "fetches_reserved": entry["quota_reserved"],
                    "success_rate": (
                        round(entry["successes"] / requests, 4) if requests else None
                    ),
                    "last_request_at": as_iso(entry["last_request_at"]),
                },
                "summary": {
                    "days": days,
                    "requests": requests,
                    "successes": entry["successes"],
                    "errors": entry["errors"],
                    "cache_hits": entry["cache_hits"],
                    "fetches_used": entry["quota_used"],
                    "fetches_reserved": entry["quota_reserved"],
                    "success_rate": (
                        round(entry["successes"] / requests, 4) if requests else None
                    ),
                    "last_request_at": as_iso(entry["last_request_at"]),
                },
            }
        return result

    def _empty_summary(self, days: int) -> dict[str, Any]:
        return {
            "days": days,
            "requests": 0,
            "successes": 0,
            "errors": 0,
            "cache_hits": 0,
            "fetches_used": 0,
            "fetches_reserved": 0,
            "success_rate": None,
            "last_request_at": None,
        }

    async def recent_events(
        self, client_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        query = (
            select(
                ApiEvent.ts,
                ApiEvent.client_id,
                ApiEvent.user_id,
                func.coalesce(User.name, ApiClient.name, ApiEvent.client_id, ApiEvent.user_id),
                ApiEvent.method,
                ApiEvent.path,
                ApiEvent.status,
                ApiEvent.latency_ms,
                ApiEvent.asin,
                ApiEvent.cache_hit,
                ApiEvent.key_id,
            )
            .outerjoin(User, User.id == ApiEvent.user_id)
            .outerjoin(ApiClient, ApiClient.id == ApiEvent.client_id)
            .order_by(ApiEvent.ts.desc())
            .limit(limit)
        )
        if client_id:
            query = query.where(
                or_(ApiEvent.client_id == client_id, ApiEvent.user_id == client_id)
            )
        async with self.db.session() as session:
            rows = (await session.execute(query)).all()
        return [
            {
                "at": as_iso(row[0]),
                "client_id": row[1],
                "user_id": row[2],
                "client_name": row[3] or row[1] or row[2],
                "method": row[4],
                "path": row[5],
                "status": row[6],
                "latency_ms": row[7],
                "asin": row[8],
                "cache_hit": bool(row[9]),
                "key_id": row[10],
            }
            for row in rows
        ]

    async def recent_events_user(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        async with self.db.session() as session:
            rows = (
                await session.execute(
                    select(
                        ApiEvent.ts,
                        ApiEvent.user_id,
                        func.coalesce(User.name, ApiEvent.user_id),
                        ApiEvent.method,
                        ApiEvent.path,
                        ApiEvent.status,
                        ApiEvent.latency_ms,
                        ApiEvent.asin,
                        ApiEvent.cache_hit,
                    )
                    .outerjoin(User, User.id == ApiEvent.user_id)
                    .where(ApiEvent.user_id == user_id)
                    .order_by(ApiEvent.ts.desc())
                    .limit(limit)
                )
            ).all()
        return [
            {
                "at": as_iso(row[0]),
                "user_id": row[1],
                "client_name": row[2],
                "method": row[3],
                "path": row[4],
                "status": row[5],
                "latency_ms": row[6],
                "asin": row[7],
                "cache_hit": bool(row[8]),
            }
            for row in rows
        ]

    async def usage_series(
        self, bucket: str = "hour", user_id: str | None = None
    ) -> dict[str, Any]:
        now = utcnow()
        if bucket == "hour":
            start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
            labels = [
                (start + timedelta(hours=index)).strftime(HOUR_FORMAT) for index in range(24)
            ]
            trunc = func.date_trunc("hour", ApiEvent.ts)
        elif bucket == "month":
            start = _shift_month(_month_start(), -11)
            labels = []
            cursor = start
            for _ in range(12):
                labels.append(cursor.strftime("%Y-%m"))
                cursor = _shift_month(cursor, 1)
            trunc = func.date_trunc("month", ApiEvent.ts)
        else:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=29)
            labels = [
                (start + timedelta(days=index)).strftime("%Y-%m-%d") for index in range(30)
            ]
            trunc = func.date_trunc("day", ApiEvent.ts)

        query = (
            select(
                trunc.label("bucket"),
                func.count(),
                func.coalesce(
                    func.sum(case((ApiEvent.status < 400, 1), else_=0)), 0
                ),
                func.coalesce(
                    func.sum(case((ApiEvent.status >= 400, 1), else_=0)), 0
                ),
                func.coalesce(func.sum(case((ApiEvent.cache_hit.is_(True), 1), else_=0)), 0),
            )
            .where(ApiEvent.ts >= start)
            .group_by(trunc)
            .order_by(trunc)
        )
        if user_id:
            query = query.where(ApiEvent.user_id == user_id)
        async with self.db.session() as session:
            rows = (await session.execute(query)).all()

        def label_for(value: datetime) -> str:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            value = value.astimezone(timezone.utc)
            if bucket == "hour":
                return value.strftime(HOUR_FORMAT)
            if bucket == "month":
                return value.strftime("%Y-%m")
            return value.strftime("%Y-%m-%d")

        by_label = {
            label_for(row[0]): {
                "label": label_for(row[0]),
                "requests": int(row[1] or 0),
                "successes": int(row[2] or 0),
                "errors": int(row[3] or 0),
                "cache_hits": int(row[4] or 0),
            }
            for row in rows
        }
        points = [
            by_label.get(
                label,
                {"label": label, "requests": 0, "successes": 0, "errors": 0, "cache_hits": 0},
            )
            for label in labels
        ]
        return {"bucket": bucket, "points": points}

    async def admin_summary(self, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        start = _start_of_window(days)
        async with self.db.session() as session:
            row = (
                await session.execute(
                    select(
                        select(func.count()).select_from(ApiClient).scalar_subquery(),
                        select(func.count())
                        .select_from(ApiClient)
                        .where(ApiClient.active.is_(True))
                        .scalar_subquery(),
                        select(func.count())
                        .select_from(ApiKey)
                        .join(ApiClient, ApiClient.id == ApiKey.client_id)
                        .where(ApiKey.revoked_at.is_(None), ApiClient.active.is_(True))
                        .scalar_subquery(),
                        select(func.coalesce(func.sum(ApiUsageDaily.requests), 0)).where(
                            ApiUsageDaily.day >= start
                        ).scalar_subquery(),
                        select(func.coalesce(func.sum(ApiUsageDaily.errors), 0)).where(
                            ApiUsageDaily.day >= start
                        ).scalar_subquery(),
                        select(func.coalesce(func.sum(ApiUsageDaily.cache_hits), 0)).where(
                            ApiUsageDaily.day >= start
                        ).scalar_subquery(),
                        select(func.coalesce(func.sum(ApiUsageDaily.quota_used), 0)).where(
                            ApiUsageDaily.day >= start
                        ).scalar_subquery(),
                    )
                )
            ).one()
        return {
            "days": days,
            "clients": int(row[0] or 0),
            "active_clients": int(row[1] or 0),
            "active_keys": int(row[2] or 0),
            "requests": int(row[3] or 0),
            "errors": int(row[4] or 0),
            "cache_hits": int(row[5] or 0),
            "fetches": int(row[6] or 0),
        }

    async def close(self) -> None:
        return None
