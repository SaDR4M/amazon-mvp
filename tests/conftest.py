from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES, reset_schema, truncate_all
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL, flush_test_redis

FIXTURES = Path(__file__).parent / "fixtures"
PRODUCT_FIXTURE = FIXTURES / "amazon_ae_product.html.gz"


@pytest.fixture(scope="session", autouse=True)
def _database_schema():
    reset_schema()
    yield


@pytest.fixture(autouse=True)
def _clean_database(_database_schema):
    truncate_all()
    flush_test_redis()
    yield


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        jwt_secret="test-jwt-secret",
        job_backend="inline",
        **TEST_REDIS,
        redis_key_prefix="amz:test",
        idempotency_ttl_seconds=60,
        api_require_key=False,
        egress_config_path=tmp_path / "egresses.yaml",
        fetch_backend="mock",
        save_raw_html=False,
        cache_ttl_seconds=600,
        wait_ms_default=2000,
        wait_ms_max=5000,
    )


@pytest.fixture()
def client(settings: Settings):
    fetcher = MockFetcher(PRODUCT_FIXTURE)
    app = create_app(settings=settings, fetcher=fetcher)
    with TestClient(app) as test_client:
        yield test_client
