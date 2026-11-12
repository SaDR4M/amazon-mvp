from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import utcnow
from app.db.engine import Database
from app.db.models import ApiUsageDaily, QuotaReservation

logger = logging.getLogger(__name__)


class QuotaService:
    """Daily product-fetch quota with reservations for in-flight jobs."""

    def __init__(self, db: Database, reservation_ttl_seconds: int = 3900) -> None:
        self.db = db
        self.reservation_ttl_seconds = max(60, reservation_ttl_seconds)

    async def _lock_counter(self, session, subject_type: str, subject_id: str, day: date):
        await session.execute(
            pg_insert(ApiUsageDaily)
            .values(
                subject_type=subject_type,
                subject_id=subject_id,
                day=day,
                requests=0,
                successes=0,
                errors=0,
                cache_hits=0,
                quota_used=0,
                quota_reserved=0,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    ApiUsageDaily.subject_type,
                    ApiUsageDaily.subject_id,
                    ApiUsageDaily.day,
                ]
            )
        )
        return await session.scalar(
            select(ApiUsageDaily)
            .where(
                ApiUsageDaily.subject_type == subject_type,
                ApiUsageDaily.subject_id == subject_id,
                ApiUsageDaily.day == day,
            )
            .with_for_update()
        )

    async def reserve_many(
        self,
        subject_type: str,
        subject_id: str,
        job_ids: list[str],
        daily_quota: int,
    ) -> bool:
        if not job_ids:
            return True
        units = len(job_ids)
        now = utcnow()
        day = now.date()
        expires_at = now + timedelta(seconds=self.reservation_ttl_seconds)
        async with self.db.session() as session:
            counter = await self._lock_counter(session, subject_type, subject_id, day)
            if counter is None:
                return False
            if counter.quota_used + counter.quota_reserved + units > max(1, int(daily_quota)):
                await session.rollback()
                return False
            counter.quota_reserved += units
            for job_id in job_ids:
                session.add(
                    QuotaReservation(
                        id="qres_" + uuid.uuid4().hex,
                        subject_type=subject_type,
                        subject_id=subject_id,
                        day=day,
                        job_id=job_id,
                        units=1,
                        status="reserved",
                        created_at=now,
                        expires_at=expires_at,
                    )
                )
            await session.commit()
            return True

    async def reserve(
        self,
        subject_type: str,
        subject_id: str,
        job_id: str,
        daily_quota: int,
    ) -> bool:
        return await self.reserve_many(subject_type, subject_id, [job_id], daily_quota)

    async def consume(self, job_id: str) -> bool:
        now = utcnow()
        async with self.db.session() as session:
            reservation = await session.scalar(
                select(QuotaReservation)
                .where(
                    QuotaReservation.job_id == job_id,
                    QuotaReservation.status.in_(("reserved", "consumed")),
                )
                .order_by(QuotaReservation.created_at.desc())
                .with_for_update()
            )
            if reservation is None:
                return False
            if reservation.status == "consumed":
                return True
            if reservation.status != "reserved":
                return False
            counter = await self._lock_counter(
                session,
                reservation.subject_type,
                reservation.subject_id,
                reservation.day,
            )
            if counter is None:
                await session.rollback()
                return False
            counter.quota_reserved = max(0, counter.quota_reserved - reservation.units)
            counter.quota_used += reservation.units
            reservation.status = "consumed"
            reservation.consumed_at = now
            await session.commit()
            return True

    async def release(self, job_id: str) -> bool:
        async with self.db.session() as session:
            reservation = await session.scalar(
                select(QuotaReservation)
                .where(
                    QuotaReservation.job_id == job_id,
                    QuotaReservation.status == "reserved",
                )
                .order_by(QuotaReservation.created_at.desc())
                .with_for_update()
            )
            if reservation is None:
                return False
            if reservation.status != "reserved":
                return False
            counter = await self._lock_counter(
                session,
                reservation.subject_type,
                reservation.subject_id,
                reservation.day,
            )
            if counter is not None:
                counter.quota_reserved = max(0, counter.quota_reserved - reservation.units)
            reservation.status = "released"
            await session.commit()
            return True

    async def status(
        self, subject_type: str, subject_id: str, daily_quota: int
    ) -> dict[str, Any]:
        day = utcnow().date()
        async with self.db.session() as session:
            counter = await session.scalar(
                select(ApiUsageDaily).where(
                    ApiUsageDaily.subject_type == subject_type,
                    ApiUsageDaily.subject_id == subject_id,
                    ApiUsageDaily.day == day,
                )
            )
        used = int(counter.quota_used) if counter else 0
        reserved = int(counter.quota_reserved) if counter else 0
        limit = max(1, int(daily_quota))
        return {
            "used": used,
            "reserved": reserved,
            "limit": limit,
            "remaining": max(0, limit - used - reserved),
        }

    async def cleanup_expired(self) -> int:
        now = utcnow()
        async with self.db.session() as session:
            reservations = (
                await session.scalars(
                    select(QuotaReservation)
                    .where(
                        QuotaReservation.status == "reserved",
                        QuotaReservation.expires_at < now,
                    )
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not reservations:
                return 0
            groups: dict[tuple[str, str, date], int] = {}
            for reservation in reservations:
                key = (reservation.subject_type, reservation.subject_id, reservation.day)
                groups[key] = groups.get(key, 0) + reservation.units
                reservation.status = "released"
            for (subject_type, subject_id, day), units in groups.items():
                counter = await self._lock_counter(session, subject_type, subject_id, day)
                if counter is not None:
                    counter.quota_reserved = max(0, counter.quota_reserved - units)
            await session.commit()
            logger.info("released %s expired quota reservations", len(reservations))
            return len(reservations)
