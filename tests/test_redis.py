from __future__ import annotations

from pathlib import Path

import redis
from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app
from app.services.idempotency import IdempotencyStore
from app.services.redis_cache import RedisCache
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL

EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"
PRODUCT_FIXTURE = Path(__file__).parent / "fixtures" / "amazon_ae_product.html.gz"


def _redis_client() -> redis.Redis:
    return redis.Redis.from_url(TEST_REDIS_URL, decode_responses=True)


def test_product_cache_writes_standard_key(client, settings) -> None:
    response = client.post("/v1/products/resolve", json={"url": EXAMPLE})
    assert response.status_code == 200
    client_db = _redis_client()
    try:
        value = client_db.get(
            f"{settings.redis_key_prefix}:product:v1:amazon.ae:B0CNT61VMZ"
        )
        assert value is not None
        assert "B0CNT61VMZ" in value
    finally:
        client_db.close()


def test_redis_miss_falls_back_to_postgres_and_repopulates(client, settings) -> None:
    assert client.post("/v1/products/resolve", json={"url": EXAMPLE}).status_code == 200
    key = f"{settings.redis_key_prefix}:product:v1:amazon.ae:B0CNT61VMZ"
    client_db = _redis_client()
    try:
        client_db.delete(key)
        assert client_db.get(key) is None
        response = client.get("/v1/products/B0CNT61VMZ")
        assert response.status_code == 200
        assert client_db.get(key) is not None
    finally:
        client_db.close()


def test_idempotency_key_returns_same_job(client) -> None:
    headers = {"Idempotency-Key": "resolve-once"}
    first = client.post(
        "/v1/products/resolve",
        headers=headers,
        json={"url": EXAMPLE, "wait_ms": 0},
    )
    second = client.post(
        "/v1/products/resolve",
        headers=headers,
        json={"url": EXAMPLE, "wait_ms": 0},
    )
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]


def test_idempotency_store_lifecycle() -> None:
    import asyncio

    async def run() -> None:
        cache = RedisCache(TEST_REDIS_URL, prefix="amz:test", enabled=True)
        store = IdempotencyStore(cache, ttl_seconds=60)
        try:
            first = await store.begin("resolve:usr_test", "key-1")
            assert first.state == "acquired"
            second = await store.begin("resolve:usr_test", "key-1")
            assert second.state == "in_progress"

            await store.save("resolve:usr_test", "key-1", 202, {"job_id": "job-1"})
            completed = await store.begin("resolve:usr_test", "key-1")
            assert completed.state == "completed"
            assert completed.status_code == 202
            assert completed.body == {"job_id": "job-1"}
        finally:
            await cache.close()

    asyncio.run(run())


def test_redis_unavailable_falls_back_to_postgres(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        jwt_secret="test-jwt-secret",
        job_backend="inline",
        redis_host="127.0.0.1",
        redis_port=6399,
        redis_db=0,
        redis_key_prefix="amz:test",
        redis_socket_timeout=0.05,
        fetch_backend="mock",
        api_require_key=False,
        egress_config_path=tmp_path / "egresses.yaml",
        cache_ttl_seconds=600,
        wait_ms_default=2000,
        wait_ms_max=5000,
    )
    app = create_app(settings=settings, fetcher=MockFetcher(PRODUCT_FIXTURE))
    with TestClient(app) as client:
        response = client.post("/v1/products/resolve", json={"url": EXAMPLE})
        assert response.status_code == 200
        assert response.json()["requested_asin"] == "B0CNT61VMZ"
