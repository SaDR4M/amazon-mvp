from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.db.engine import Database
from app.db.models import BlockProbeAttempt, BlockProbeRun
from app.services.block_probe import BlockProbeStore
from tests.db_utils import TEST_DATABASE_URL


@pytest.mark.asyncio
async def test_empty_database_returns_empty() -> None:
    db = Database(TEST_DATABASE_URL)
    store = BlockProbeStore(db)
    assert await store.runs() == []
    assert await store.snapshot() == []
    await db.dispose()


@pytest.mark.asyncio
async def test_reads_runs_and_attempts() -> None:
    db = Database(TEST_DATABASE_URL)
    async with db.session() as session:
        session.add(
            BlockProbeRun(
                id="run-1",
                egress="uae-1",
                proxy_display="socks5h://127.0.0.1:10001",
                started_at=datetime(2026, 11, 11, 10, 0, tzinfo=timezone.utc),
                interval_s=10.0,
                max_requests=20,
                urls_json=[],
                phase="release",
                status="released",
                attempts_before_block=6,
                successes_before_block=5,
                first_block_at=datetime(2026, 11, 11, 10, 1, tzinfo=timezone.utc),
                released_at=datetime(2026, 11, 11, 10, 2, tzinfo=timezone.utc),
                block_duration_s=60.0,
                block_reason="status=200 marker=api-services-support",
            )
        )
        session.add(
            BlockProbeAttempt(
                run_id="run-1",
                seq=1,
                phase="threshold",
                started_at=datetime(2026, 11, 11, 10, 0, 10, tzinfo=timezone.utc),
                asin="B0CNT61VMZ",
                url="https://www.amazon.ae/dp/B0CNT61VMZ",
                http_status=200,
                latency_ms=1000,
                transfer_bytes=4000,
                body_bytes=4102,
                classification="blocked",
                reason="marker",
            )
        )
        await session.commit()

    store = BlockProbeStore(db)
    runs = await store.runs()
    assert len(runs) == 1
    assert runs[0]["status"] == "released"
    assert runs[0]["successes_before_block"] == 5
    attempts = await store.attempts("run-1")
    assert len(attempts) == 1
    assert attempts[0]["classification"] == "blocked"
    snapshot = await store.snapshot()
    assert snapshot[0]["run"]["id"] == "run-1"
    assert snapshot[0]["attempts"][0]["seq"] == 1
    await db.dispose()
