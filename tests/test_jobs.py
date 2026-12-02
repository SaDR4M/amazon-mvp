from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.celery_app import celery_app
from app.config import Settings
from app.db.engine import Database
from app.errors import UpstreamError
from app.fetchers.mock import MockFetcher
from app.main import create_app
from app.services.job_executor import JobExecutor, JobRetry
from app.services.job_store import JobSpec, JobStore
from app.services.quota import QuotaService
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL

EXAMPLE_URL = "https://www.amazon.ae/dp/B0CNT61VMZ"
PRODUCT_FIXTURE = Path(__file__).parent / "fixtures" / "amazon_ae_product.html.gz"


class FailingService:
    async def resolve(self, url: str, refresh: bool = False, enrich_variants: bool = False):
        raise UpstreamError("simulated upstream failure")


class FakeProduct:
    def model_dump(self, mode: str = "json") -> dict:
        return {"requested_asin": "B0CNT61VMZ", "marketplace": "amazon.ae"}


class SuccessfulService:
    async def resolve(self, url: str, refresh: bool = False, enrich_variants: bool = False):
        return FakeProduct()


def _settings(**overrides) -> Settings:
    return Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        jwt_secret="test-jwt-secret",
        **TEST_REDIS,
        redis_key_prefix="amz:test",
        job_backend="inline",
        **overrides,
    )


@pytest.mark.asyncio
async def test_job_executor_retries_then_marks_dead() -> None:
    db = Database(TEST_DATABASE_URL)
    store = JobStore(db)
    quota = QuotaService(db)
    settings = _settings()
    try:
        await store.create_jobs(
            [
                JobSpec(
                    job_id="job-retry",
                    url=EXAMPLE_URL,
                    marketplace="amazon.ae",
                    asin="B0CNT61VMZ",
                    refresh=True,
                    max_attempts=3,
                )
            ]
        )
        executor = JobExecutor(FailingService(), store, quota, settings)
        for expected_attempt in (1, 2):
            with pytest.raises(JobRetry):
                await executor.execute("job-retry", "test-worker")
            job = await store.get("job-retry")
            assert job is not None
            assert job["status"] == "retrying"
            assert job["attempts"] == expected_attempt

        result = await executor.execute("job-retry", "test-worker")
        assert result["status"] == "dead"
        job = await store.get("job-retry")
        assert job is not None
        assert job["status"] == "dead"
        assert job["attempts"] == 3
        assert job["error"]["code"] == "UPSTREAM_ERROR"
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_job_executor_consumes_quota_on_success() -> None:
    db = Database(TEST_DATABASE_URL)
    store = JobStore(db)
    quota = QuotaService(db)
    settings = _settings()
    try:
        assert await quota.reserve("user", "usr_job", "job-ok", 1)
        await store.create_jobs(
            [
                JobSpec(
                    job_id="job-ok",
                    url=EXAMPLE_URL,
                    marketplace="amazon.ae",
                    asin="B0CNT61VMZ",
                    refresh=True,
                    quota_reserved=True,
                )
            ]
        )
        executor = JobExecutor(SuccessfulService(), store, quota, settings)
        result = await executor.execute("job-ok", "test-worker")
        assert result["status"] == "succeeded"
        job = await store.get("job-ok")
        assert job is not None
        assert job["status"] == "succeeded"
        assert job["result"]["requested_asin"] == "B0CNT61VMZ"
        status = await quota.status("user", "usr_job", 1)
        assert status == {"used": 1, "reserved": 0, "limit": 1, "remaining": 0}
    finally:
        await db.dispose()


def test_celery_task_configuration() -> None:
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_routes["app.tasks.resolve_product"]["queue"] == "resolve"
    assert "sweep-stale-jobs" in celery_app.conf.beat_schedule


def test_admin_can_inspect_jobs(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        jwt_secret="test-jwt-secret",
        **TEST_REDIS,
        redis_key_prefix="amz:test",
        job_backend="inline",
        api_require_key=False,
        admin_token="job-admin",
        egress_config_path=tmp_path / "egresses.yaml",
        fetch_backend="mock",
        wait_ms_default=2000,
        wait_ms_max=5000,
    )
    app = create_app(settings=settings, fetcher=MockFetcher(PRODUCT_FIXTURE))
    headers = {"X-Admin-Token": "job-admin"}
    with TestClient(app) as client:
        created = client.post(
            "/v1/products/resolve",
            json={"url": EXAMPLE_URL, "wait_ms": 0},
        )
        assert created.status_code == 202
        job_id = created.json()["job_id"]

        for _ in range(100):
            detail = client.get(f"/admin/api/jobs/{job_id}", headers=headers)
            assert detail.status_code == 200
            if detail.json()["status"] == "succeeded":
                break
            time.sleep(0.01)
        assert detail.json()["status"] == "succeeded"
        assert detail.json()["attempts_history"]

        listing = client.get("/admin/api/jobs", headers=headers)
        assert listing.status_code == 200
        assert listing.json()["total"] >= 1

        stats = client.get("/admin/api/jobs/stats", headers=headers)
        assert stats.status_code == 200
        assert stats.json()["stats"]["succeeded"] >= 1


@pytest.mark.asyncio
async def test_retry_waits_for_egress_pacing_gate() -> None:
    from app.errors import AllEgressesBlockedError

    class PacingService:
        async def resolve(self, url: str, refresh: bool = False, enrich_variants: bool = False):
            raise AllEgressesBlockedError("pacing", retry_after=120)

    db = Database(TEST_DATABASE_URL)
    store = JobStore(db)
    quota = QuotaService(db)
    settings = _settings()
    try:
        await store.create_jobs(
            [
                JobSpec(
                    job_id="job-pacing",
                    url=EXAMPLE_URL,
                    marketplace="amazon.ae",
                    asin="B0CNT61VMZ",
                    refresh=True,
                    max_attempts=3,
                )
            ]
        )
        executor = JobExecutor(PacingService(), store, quota, settings)
        with pytest.raises(JobRetry) as caught:
            await executor.execute("job-pacing", "test-worker")
        assert caught.value.countdown >= 120
    finally:
        await db.dispose()
