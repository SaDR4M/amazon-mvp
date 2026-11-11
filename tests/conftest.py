from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"
PRODUCT_FIXTURE = FIXTURES / "amazon_ae_product.html.gz"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_path=tmp_path / "cache.sqlite3",
        usage_database_path=tmp_path / "usage.sqlite3",
        api_database_path=tmp_path / "api.sqlite3",
        api_require_key=False,
        block_probe_db_path=tmp_path / "block_probe.sqlite3",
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
