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


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        **TEST_POSTGRES,
        "db_auto_create": True,
        "jwt_secret": "test-jwt-secret",
        "job_backend": "inline",
        **TEST_REDIS,
        "redis_key_prefix": "amz:test",
        "idempotency_ttl_seconds": 60,
        "api_require_key": False,
        "egress_config_path": tmp_path / "egresses.yaml",
        "fetch_backend": "mock",
        "admin_token": "secret",
        "admin_test_url": PRODUCT_URL,
        "block_probe_urls": PRODUCT_URL,
        "load_probe_latency_seconds": 1,
        "load_probe_throughput_seconds": 60,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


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
        assert run["runner"] == "api"
        assert run["total_requests"] >= 1
        assert run["successes"] >= 1
        assert run["avg_latency_ms"] is not None
        assert run["p95_latency_ms"] is not None

        detail = client.get(
            f"/admin/api/load-probes/{run_id}", headers=headers
        ).json()
        assert detail["attempts"]
        assert detail["attempts"][0]["classification"] == "success"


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

        again = client.post(f"/admin/api/load-probes/{run_id}/stop", headers=headers)
        assert again.status_code == 409

        missing = client.post("/admin/api/load-probes/lp_missing/stop", headers=headers)
        assert missing.status_code == 404


def test_durable_run_is_queued_and_can_be_stopped(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings, fetcher=MockFetcher(FIXTURE))
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        response = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={
                "kind": "throughput",
                "runner": "durable",
                "requests_per_minute": 5,
                "duration_seconds": 86400,
            },
        )
        assert response.status_code == 200, response.text
        run = response.json()["run"]
        assert run["status"] == "queued"
        assert run["runner"] == "durable"

        duplicate = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={
                "kind": "throughput",
                "runner": "durable",
                "requests_per_minute": 5,
                "duration_seconds": 60,
            },
        )
        assert duplicate.status_code == 409

        stopped = client.post(
            f"/admin/api/load-probes/{run['id']}/stop", headers=headers
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["outcome"] == "stopped"

        listing = client.get("/admin/api/load-probes", headers=headers).json()
        row = next(
            item["run"] for item in listing["runs"] if item["run"]["id"] == run["id"]
        )
        assert row["status"] == "stopped"


def test_probe_pools_marketplace_selection(tmp_path: Path) -> None:
    from app.probe_pools import interleave, pool_counts, pool_for

    settings = _settings(
        tmp_path,
        amazon_marketplaces="ae,com",
        block_probe_urls_ae="https://www.amazon.ae/dp/B0CNT61VMZ",
        block_probe_urls_com=(
            "https://www.amazon.com/dp/B0FQFB8FMG,"
            "https://www.amazon.com/dp/B0BZYCJK89"
        ),
    )
    assert pool_counts(settings) == {"ae": 1, "com": 2}
    assert pool_for(settings, "ae") == ["https://www.amazon.ae/dp/B0CNT61VMZ"]
    assert pool_for(settings, "com") == [
        "https://www.amazon.com/dp/B0FQFB8FMG",
        "https://www.amazon.com/dp/B0BZYCJK89",
    ]
    assert pool_for(settings, "mixed") == [
        "https://www.amazon.ae/dp/B0CNT61VMZ",
        "https://www.amazon.com/dp/B0FQFB8FMG",
        "https://www.amazon.com/dp/B0BZYCJK89",
    ]
    assert interleave(["a1", "a2"], ["c1", "c2", "c3"]) == [
        "a1", "c1", "a2", "c2", "c3"
    ]


def test_com_load_probe_records_marketplace(tmp_path: Path) -> None:
    com_url = "https://www.amazon.com/dp/B0FQFB8FMG"
    settings = _settings(
        tmp_path,
        amazon_marketplaces="ae,com",
        block_probe_urls_ae=PRODUCT_URL,
        block_probe_urls_com=com_url,
    )
    app = create_app(settings=settings, fetcher=MockFetcher(FIXTURE))
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        response = client.post(
            "/admin/api/load-probes",
            headers=headers,
            json={"kind": "latency", "duration_seconds": 1, "marketplace": "com"},
        )
        assert response.status_code == 200, response.text
        run_id = response.json()["run"]["id"]

        item = _wait_for_finish(client, headers, run_id)
        run = item["run"]
        assert run["marketplace"] == "com"
        assert run["product_count"] == 1
        assert run["by_marketplace"]["com"]["total"] >= 1

        detail = client.get(
            f"/admin/api/load-probes/{run_id}", headers=headers
        ).json()
        assert detail["attempts"]
        assert detail["attempts"][0]["marketplace"] == "com"

        listing = client.get("/admin/api/load-probes", headers=headers).json()
        assert listing["product_pools"]["ae"] == 1
        assert listing["product_pools"]["com"] == 1


def test_pool_daily_cap_uses_unique_exit_caps() -> None:
    from app.services.load_probe import LoadProbeManager

    class FakeFetcher:
        def exits_snapshot(self) -> list[dict]:
            return [
                {"key": "ip:1.1.1.1", "daily_cap": 150},
                {"key": "ip:1.1.1.1", "daily_cap": 150},
                {"key": "ip:2.2.2.2", "daily_cap": 200},
            ]

    manager = LoadProbeManager(
        db=None,  # type: ignore[arg-type]
        fetcher=FakeFetcher(),  # type: ignore[arg-type]
        settings=_settings(Path("/tmp")),
    )
    assert manager._pool_daily_cap() == 350


def test_system_metrics_endpoint_shape(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings, fetcher=MockFetcher(FIXTURE))
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        response = client.get("/admin/api/system/metrics", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["host"]
        assert len(body["services"]) == 5
        assert {item["unit"] for item in body["services"]} >= {
            "amazon-ae-api",
            "amazon-ae-worker",
            "amazon-ae-beat",
            "amazon-ae-next",
            "amazon-ae-soak",
        }
