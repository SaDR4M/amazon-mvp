from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app
from tests.db_utils import TEST_POSTGRES
from tests.redis_utils import TEST_REDIS

FIXTURE = Path(__file__).parent / "fixtures" / "amazon_ae_product.html.gz"
PRODUCT_URL = "https://www.amazon.ae/dp/B0CNT61VMZ"


def _settings(tmp_path: Path) -> Settings:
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
        admin_token="secret",
        admin_test_url=PRODUCT_URL,
        block_probe_urls=PRODUCT_URL,
        load_probe_latency_seconds=1,
        load_probe_throughput_seconds=60,
    )


def _wait_for_finish(client: TestClient, headers: dict[str, str], run_id: str) -> dict:
    for _ in range(100):
        data = client.get("/admin/api/load-probes", headers=headers).json()
        for item in data["runs"]:
            if item["run"]["id"] == run_id:
                if item["run"]["status"] != "running":
                    return item
        time.sleep(0.1)
    raise AssertionError("load probe did not finish in time")


def test_latency_load_probe_runs_and_records_attempts(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings, fetcher=MockFetcher(FIXTURE))
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        response = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={"kind": "latency", "duration_seconds": 1},
        )
        assert response.status_code == 200, response.text
        run_id = response.json()["run"]["id"]

        item = _wait_for_finish(client, headers, run_id)
        run = item["run"]
        assert run["kind"] == "latency"
        assert run["status"] == "completed"
        assert run["total_requests"] >= 1
        assert run["successes"] >= 1
        assert run["avg_latency_ms"] is not None
        assert run["p95_latency_ms"] is not None
        assert item["attempts"]
        assert item["attempts"][0]["classification"] == "success"


def test_load_probe_stop_and_single_active_run(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings, fetcher=MockFetcher(FIXTURE))
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        response = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={"kind": "throughput", "requests_per_minute": 30, "duration_seconds": 60},
        )
        assert response.status_code == 200, response.text
        run_id = response.json()["run"]["id"]

        duplicate = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={"kind": "latency", "duration_seconds": 1},
        )
        assert duplicate.status_code == 409

        stopped = client.post(f"/admin/api/load-probes/{run_id}/stop", headers=headers)
        assert stopped.status_code == 200

        item = _wait_for_finish(client, headers, run_id)
        assert item["run"]["status"] == "stopped"
