from __future__ import annotations

from datetime import timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import defer
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import as_iso, utcnow
from app.db.engine import Database
from app.db.models import Product
from app.services.redis_cache import RedisCache


class ProductCache:
    """PostgreSQL product catalog with an optional Redis read-through layer."""

    def __init__(self, db: Database, redis: RedisCache | None = None) -> None:
        self.db = db
        self.redis = redis

    async def get(self, asin: str, marketplace: str, ttl_seconds: int) -> dict[str, Any] | None:
        if self.redis is not None:
            cached = await self.redis.get_json(self.redis.product_key(marketplace, asin))
            if cached is not None:
                return cached

        row = await self._get_row(asin, marketplace)
        if row is None:
            return None
        fetched_at = row.fetched_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age = (utcnow() - fetched_at).total_seconds()
        if ttl_seconds >= 0 and age > ttl_seconds:
            return None
        data = row.data if isinstance(row.data, dict) else None
        if data is None:
            return None
        if self.redis is not None:
            remaining = int(ttl_seconds - age) if ttl_seconds >= 0 else 86400
            if remaining > 0:
                await self.redis.set_json(
                    self.redis.product_key(marketplace, asin), data, remaining
                )
        return data

    async def put(
        self,
        asin: str,
        marketplace: str,
        data: dict[str, Any],
        ttl_seconds: int = 600,
        *,
        parent_asin: str | None = None,
        title: str | None = None,
        canonical_url: str | None = None,
    ) -> None:
        now = utcnow()
        selected = data.get("selected") if isinstance(data.get("selected"), dict) else {}
        title = title or selected.get("title")
        parent_asin = parent_asin or data.get("parent_asin")
        canonical_url = canonical_url or data.get("url")
        async with self.db.session() as session:
            statement = pg_insert(Product).values(
                marketplace=marketplace,
                asin=asin,
                parent_asin=parent_asin,
                title=title,
                canonical_url=canonical_url,
                data=data,
                fetched_at=now,
                last_attempt_at=now,
                last_error=None,
                fetch_count=1,
                created_at=now,
                updated_at=now,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[Product.marketplace, Product.asin],
                set_={
                    "parent_asin": statement.excluded.parent_asin,
                    "title": statement.excluded.title,
                    "canonical_url": statement.excluded.canonical_url,
                    "data": statement.excluded.data,
                    "fetched_at": statement.excluded.fetched_at,
                    "last_attempt_at": statement.excluded.last_attempt_at,
                    "last_error": None,
                    "fetch_count": Product.fetch_count + 1,
                    "updated_at": statement.excluded.updated_at,
                },
            )
            await session.execute(statement)
            await session.commit()
        if self.redis is not None:
            ttl = ttl_seconds if ttl_seconds >= 0 else 86400
            await self.redis.set_json(
                self.redis.product_key(marketplace, asin), data, max(1, ttl)
            )

    async def mark_attempt(self, asin: str, marketplace: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(Product)
                .where(Product.marketplace == marketplace, Product.asin == asin)
                .values(last_attempt_at=utcnow(), updated_at=utcnow())
            )
            await session.commit()

    async def mark_failure(self, asin: str, marketplace: str, message: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(Product)
                .where(Product.marketplace == marketplace, Product.asin == asin)
                .values(
                    last_attempt_at=utcnow(),
                    last_error=message[:1000],
                    updated_at=utcnow(),
                )
            )
            await session.commit()

    async def get_record(
        self, asin: str, marketplace: str, ttl_seconds: int
    ) -> dict[str, Any] | None:
        row = await self._get_row(asin, marketplace)
        if row is None:
            return None
        return self._record_view(row, ttl_seconds, include_data=True)

    async def list_products(
        self,
        *,
        query: str | None = None,
        stale_only: bool = False,
        marketplace: str | None = None,
        ttl_seconds: int = 600,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        filters = []
        if query:
            term = f"%{query.strip()}%"
            filters.append(
                or_(
                    Product.asin.ilike(term),
                    Product.parent_asin.ilike(term),
                    Product.title.ilike(term),
                )
            )
        if marketplace:
            filters.append(Product.marketplace == marketplace)
        if stale_only:
            filters.append(Product.fetched_at < utcnow() - timedelta(seconds=ttl_seconds))

        async with self.db.session() as session:
            count_query = select(func.count()).select_from(Product)
            list_query = (
                select(Product)
                .options(defer(Product.data))
                .order_by(Product.fetched_at.desc())
            )
            if filters:
                count_query = count_query.where(*filters)
                list_query = list_query.where(*filters)
            total = int(await session.scalar(count_query) or 0)
            stale_total = int(
                await session.scalar(
                    select(func.count())
                    .select_from(Product)
                    .where(Product.fetched_at < utcnow() - timedelta(seconds=ttl_seconds))
                )
                or 0
            )
            rows = (
                await session.scalars(list_query.offset(offset).limit(limit))
            ).all()
            return {
                "products": [
                    self._record_view(row, ttl_seconds, include_data=False) for row in rows
                ],
                "total": total,
                "stale_total": stale_total,
                "limit": limit,
                "offset": offset,
            }

    async def invalidate(self, asin: str, marketplace: str) -> None:
        if self.redis is not None:
            await self.redis.delete(self.redis.product_key(marketplace, asin))

    async def count(self) -> int:
        async with self.db.session() as session:
            return int(await session.scalar(select(func.count()).select_from(Product)) or 0)

    async def close(self) -> None:
        if self.redis is not None:
            await self.redis.close()

    async def _get_row(self, asin: str, marketplace: str) -> Product | None:
        async with self.db.session() as session:
            return await session.get(Product, (marketplace, asin))

    def _record_view(
        self, row: Product, ttl_seconds: int, *, include_data: bool
    ) -> dict[str, Any]:
        fetched_at = row.fetched_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age = max(0.0, (utcnow() - fetched_at).total_seconds())
        stale = ttl_seconds >= 0 and age > ttl_seconds
        view: dict[str, Any] = {
            "marketplace": row.marketplace,
            "asin": row.asin,
            "parent_asin": row.parent_asin,
            "title": row.title,
            "canonical_url": row.canonical_url,
            "fetched_at": as_iso(row.fetched_at),
            "age_seconds": int(age),
            "stale": stale,
            "last_attempt_at": as_iso(row.last_attempt_at),
            "last_error": row.last_error,
            "fetch_count": int(row.fetch_count or 0),
            "created_at": as_iso(row.created_at),
            "updated_at": as_iso(row.updated_at),
        }
        if include_data:
            view["data"] = row.data
        return view
