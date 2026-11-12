from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import update

from app.db.converters import utcnow
from app.db.engine import Database
from app.db.models import QuotaReservation
from app.services.quota import QuotaService
from tests.db_utils import TEST_DATABASE_URL


@pytest.mark.asyncio
async def test_quota_reservation_lifecycle_is_idempotent() -> None:
    db = Database(TEST_DATABASE_URL)
    quota = QuotaService(db, reservation_ttl_seconds=60)
    try:
        assert await quota.reserve_many("user", "usr_quota", ["job-1", "job-2"], 2)
        status = await quota.status("user", "usr_quota", 2)
        assert status == {"used": 0, "reserved": 2, "limit": 2, "remaining": 0}

        assert not await quota.reserve("user", "usr_quota", "job-3", 2)

        assert await quota.consume("job-1")
        assert await quota.consume("job-1")  # idempotent
        status = await quota.status("user", "usr_quota", 2)
        assert status["used"] == 1
        assert status["reserved"] == 1
        assert status["remaining"] == 0

        assert await quota.release("job-2")
        assert not await quota.release("job-2")  # already released
        status = await quota.status("user", "usr_quota", 2)
        assert status["used"] == 1
        assert status["reserved"] == 0
        assert status["remaining"] == 1
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_expired_reservations_are_released() -> None:
    db = Database(TEST_DATABASE_URL)
    quota = QuotaService(db, reservation_ttl_seconds=60)
    try:
        assert await quota.reserve("user", "usr_expired", "job-expired", 1)
        async with db.session() as session:
            await session.execute(
                update(QuotaReservation)
                .where(QuotaReservation.job_id == "job-expired")
                .values(expires_at=utcnow() - timedelta(seconds=1))
            )
            await session.commit()

        assert await quota.cleanup_expired() == 1
        status = await quota.status("user", "usr_expired", 1)
        assert status["reserved"] == 0
        assert status["remaining"] == 1
    finally:
        await db.dispose()
