from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.admin.config_store import ConfigStore
from app.config import Settings
from app.db.engine import Database
from app.egress_config import EgressConfig, masked_proxy
from app.errors import ConfigConflictError, ConfigValidationError
from app.fetchers.curl import CurlFetcher
from app.main import create_app
from app.services.usage import UsageStore
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL


def test_config_store_crud_and_backup(tmp_path: Path) -> None:
    path = tmp_path / "egresses.yaml"
    store = ConfigStore(path)
    config = EgressConfig(
        name="uae-1",
        proxy="socks5h://127.0.0.1:10001",
        geo="AE",
        min_gap_seconds=10,
        daily_budget=100,
    )
    store.add(config)

    loaded = store.load()
    assert [item.name for item in loaded] == ["uae-1"]
    assert loaded[0].proxy == "socks5h://127.0.0.1:10001"
    assert (path.stat().st_mode & 0o777) == 0o600

    updated = store.update("uae-1", {"enabled": False, "daily_budget": 50})
    assert updated.enabled is False
    assert updated.daily_budget == 50
    assert (path.with_suffix(".yaml.bak")).exists()

    store.remove("uae-1")
    assert store.load() == []


def test_config_store_rejects_duplicate_and_remote_proxy(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "egresses.yaml")
    store.add(EgressConfig(name="a", proxy="socks5h://127.0.0.1:10001"))
    with pytest.raises(ConfigConflictError):
        store.add(EgressConfig(name="a", proxy="socks5h://127.0.0.1:10002"))
    with pytest.raises(ConfigValidationError):
        store.add(EgressConfig(name="b", proxy="socks5h://8.8.8.8:1080"))


def test_masked_proxy_hides_credentials() -> None:
    assert masked_proxy(None) is None
    assert masked_proxy("socks5h://127.0.0.1:10001") == "socks5h://127.0.0.1:10001"
    assert masked_proxy("http://user:pass@127.0.0.1:8080") == "http://***@127.0.0.1:8080"


@pytest.mark.asyncio
async def test_usage_store_records_today_and_history() -> None:
    db = Database(TEST_DATABASE_URL)
    store = UsageStore(db)
    await store.record("uae-1", "success", 5700)
    await store.record("uae-1", "success", 6100)
    await store.record("uae-1", "blocked", 900)
    today = await store.today("uae-1")
    assert today["requests"] == 3
    assert today["successes"] == 2
    assert today["blocks"] == 1
    assert today["errors"] == 0
    assert today["last_latency_ms"] == 900
    summary = await store.summary(7)
    assert summary["requests"] == 3
    assert summary["successes"] == 2
    assert summary["blocks"] == 1
    assert len(await store.history(7)) >= 1
    await db.dispose()


def test_admin_api_crud(tmp_path: Path) -> None:
    settings = Settings(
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
        fetch_backend="curl",
        admin_token="secret",
        admin_test_url="https://www.amazon.ae/dp/B0CNT61VMZ",
    )
    app = create_app(settings=settings)
    headers = {"X-Admin-Token": "secret"}

    with TestClient(app) as client:
        assert client.get("/admin/api/overview").status_code == 401
        assert client.get("/admin/api/overview", headers={"X-Admin-Token": "wrong"}).status_code == 401

        overview = client.get("/admin/api/overview", headers=headers)
        assert overview.status_code == 200
        assert "egresses" in overview.json()

        created = client.post(
            "/admin/api/egresses",
            headers=headers,
            json={
                "name": "test-ae",
                "proxy": "socks5h://127.0.0.1:10001",
                "geo": "AE",
                "enabled": True,
                "min_gap_seconds": 10,
                "daily_budget": 50,
                "test_first": False,
            },
        )
        assert created.status_code == 200
        assert created.json()["egress"]["name"] == "test-ae"
        assert client.get("/admin/api/egresses", headers=headers).json()["egresses"]

        patched = client.patch(
            "/admin/api/egresses/test-ae",
            headers=headers,
            json={"enabled": False, "daily_budget": 25},
        )
        assert patched.status_code == 200
        assert patched.json()["egress"]["enabled"] is False
        assert patched.json()["egress"]["daily_budget"] == 25

        usage = client.get("/admin/api/usage?days=7", headers=headers)
        assert usage.status_code == 200
        assert usage.json()["days"] == 7

        probes = client.get("/admin/api/block-probes", headers=headers)
        assert probes.status_code == 200
        assert probes.json()["runs"] == []

        deleted = client.delete("/admin/api/egresses/test-ae", headers=headers)
        assert deleted.status_code == 200
        remaining = client.get("/admin/api/egresses", headers=headers).json()["egresses"]
        assert all(item["name"] != "test-ae" for item in remaining)


@pytest.mark.asyncio
async def test_curl_fetcher_dynamic_egress_reload(tmp_path: Path) -> None:
    config_path = tmp_path / "egresses.yaml"
    store = ConfigStore(config_path)
    db = Database(TEST_DATABASE_URL)
    usage = UsageStore(db)
    settings = Settings(
        _env_file=None,
        egress_config_path=config_path,
        **TEST_POSTGRES,
        min_request_gap_seconds=0,
    )
    fetcher = CurlFetcher(settings, config_store=store, usage=usage)
    assert fetcher.get_egress("direct") is not None

    await fetcher.add_egress(
        EgressConfig(
            name="uae-1",
            proxy="socks5h://127.0.0.1:10001",
            geo="AE",
            min_gap_seconds=0,
            daily_budget=10,
        )
    )
    assert fetcher.get_egress("uae-1") is not None
    assert any(item["name"] == "uae-1" for item in fetcher.snapshot())

    await fetcher.update_egress("uae-1", {"daily_budget": 5})
    assert fetcher.get_egress("uae-1").config.daily_budget == 5

    await fetcher.remove_egress("uae-1")
    assert fetcher.get_egress("uae-1") is None

    await fetcher.close()
    await db.dispose()
