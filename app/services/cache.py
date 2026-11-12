from __future__ import annotations

from datetime import timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import utcnow
from app.db.engine import Database
from app.db.models import Product
from app.services.redis_cache import RedisCache


class ProductCache:
    """PostgreSQL product cache with an optional Redis read-through layer."""

    def __init__(self, db: Database, redis: RedisCache | None = None) -> None:
        self.db = db
        self.redis = redis

    async def get(self, asin: str, marketplace: str, ttl_seconds: int) -> dict[str, Any] | None:
        if self.redis is not None:
            cached = await self.redis.get_json(self.redis.product_key(marketplace, asin))
            if cached is not None:
                return cached

        async with self.db.session() as session:
            row = await session.get(Product, (marketplace, asin))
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
    ) -> None:
        now = utcnow()
        async with self.db.session() as session:
            statement = pg_insert(Product).values(
                marketplace=marketplace,
                asin=asin,
                data=data,
                fetched_at=now,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[Product.marketplace, Product.asin],
                set_={"data": statement.excluded.data, "fetched_at": statement.excluded.fetched_at},
            )
            await session.execute(statement)
            await session.commit()
        if self.redis is not None:
            ttl = ttl_seconds if ttl_seconds >= 0 else 86400
            await self.redis.set_json(
                self.redis.product_key(marketplace, asin), data, max(1, ttl)
            )

    async def count(self) -> int:
        async with self.db.session() as session:
            return int(await session.scalar(select(func.count()).select_from(Product)) or 0)

    async def close(self) -> None:
        if self.redis is not None:
            await self.redis.close()
