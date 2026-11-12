from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import utcnow
from app.db.engine import Database
from app.db.models import Product


class ProductCache:
    """Product payload cache stored in PostgreSQL as JSONB."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self, asin: str, marketplace: str, ttl_seconds: int) -> dict[str, Any] | None:
        async with self.db.session() as session:
            row = await session.get(Product, (marketplace, asin))
        if row is None:
            return None
        fetched_at = row.fetched_at
        if fetched_at.tzinfo is None:
            from datetime import timezone

            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if ttl_seconds >= 0 and utcnow() - fetched_at > timedelta(seconds=ttl_seconds):
            return None
        data = row.data
        return data if isinstance(data, dict) else None

    async def put(self, asin: str, marketplace: str, data: dict[str, Any]) -> None:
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

    async def count(self) -> int:
        async with self.db.session() as session:
            return int(await session.scalar(select(func.count()).select_from(Product)) or 0)

    async def close(self) -> None:
        return None
