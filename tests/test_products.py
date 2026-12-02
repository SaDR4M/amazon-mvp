from __future__ import annotations

import time
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL

EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"
PRODUCT_FIXTURE = Path(__file__).parent / "fixtures" / "amazon_ae_product.html.gz"


def _app(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        jwt_secret="test-jwt-secret",
        **TEST_REDIS,
        redis_key_prefix="amz:test",
        job_backend="inline",
        api_require_key=False,
        admin_token="product-admin",
        egress_config_path=tmp_path / "egresses.yaml",
        fetch_backend="mock",
        cache_ttl_seconds=600,
        wait_ms_default=2000,
        wait_ms_max=5000,
    )
    return create_app(settings=settings, fetcher=MockFetcher(PRODUCT_FIXTURE))


def _headers() -> dict[str, str]:
    return {"X-Admin-Token": "product-admin"}


def _mark_stale(asin: str) -> None:
    url = TEST_DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(url) as connection:
        connection.execute(
            "UPDATE products SET fetched_at = now() - interval '1 hour' WHERE asin = %s",
            (asin,),
        )
        connection.commit()


def test_catalog_metadata_and_duplicate_prevention(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        first = client.post("/v1/products/resolve", json={"url": EXAMPLE})
        assert first.status_code == 200
        second = client.post(
            "/v1/products/resolve", json={"url": EXAMPLE, "refresh": True}
        )
        assert second.status_code == 200

        listing = client.get("/admin/api/products", headers=_headers())
        assert listing.status_code == 200
        body = listing.json()
        assert body["total"] == 1
        product = body["products"][0]
        assert product["asin"] == "B0CNT61VMZ"
        assert product["parent_asin"] == "B0CR5WGJVY"
        assert product["title"]
        assert product["fetch_count"] == 2
        assert product["stale"] is False

        detail = client.get(
            "/admin/api/products/amazon.ae/B0CNT61VMZ", headers=_headers()
        )
        assert detail.status_code == 200
        assert detail.json()["data"]["requested_asin"] == "B0CNT61VMZ"


def test_stale_products_are_listed_and_refresh_queues_job(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/v1/products/resolve", json={"url": EXAMPLE}).status_code == 200
        _mark_stale("B0CNT61VMZ")

        all_products = client.get("/admin/api/products", headers=_headers()).json()
        assert all_products["total"] == 1
        assert all_products["products"][0]["stale"] is True

        stale = client.get("/admin/api/products?stale=true", headers=_headers()).json()
        assert stale["total"] == 1
        assert stale["products"][0]["stale"] is True

        refreshed = client.post(
            "/admin/api/products/amazon.ae/B0CNT61VMZ/refresh", headers=_headers()
        )
        assert refreshed.status_code == 200
        job_id = refreshed.json()["job_id"]

        for _ in range(100):
            job = client.get(f"/admin/api/jobs/{job_id}", headers=_headers())
            assert job.status_code == 200
            if job.json()["status"] == "succeeded":
                break
            time.sleep(0.01)
        assert job.json()["status"] == "succeeded"

        detail = client.get(
            "/admin/api/products/amazon.ae/B0CNT61VMZ", headers=_headers()
        ).json()
        assert detail["stale"] is False
        assert detail["fetch_count"] == 2


def test_product_search_by_asin_and_title(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/v1/products/resolve", json={"url": EXAMPLE}).status_code == 200

        by_asin = client.get("/admin/api/products?q=B0CNT61", headers=_headers()).json()
        assert by_asin["total"] == 1

        title = by_asin["products"][0]["title"]
        by_title = client.get(
            "/admin/api/products", headers=_headers(), params={"q": title[:12]}
        ).json()
        assert by_title["total"] == 1
