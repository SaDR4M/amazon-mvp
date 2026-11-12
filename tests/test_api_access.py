from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"
PRODUCT_FIXTURE = FIXTURES / "amazon_ae_product.html.gz"
EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"


def _app(tmp_path: Path, *, daily_quota: int = 10):
    settings = Settings(
        _env_file=None,
        database_path=tmp_path / "cache.sqlite3",
        usage_database_path=tmp_path / "usage.sqlite3",
        api_database_path=tmp_path / "api.sqlite3",
        block_probe_db_path=tmp_path / "block_probe.sqlite3",
        egress_config_path=tmp_path / "egresses.yaml",
        fetch_backend="mock",
        api_require_key=True,
        admin_token="admin-secret",
        cache_ttl_seconds=600,
        wait_ms_default=2000,
        wait_ms_max=5000,
    )
    fetcher = MockFetcher(PRODUCT_FIXTURE)
    return create_app(settings=settings, fetcher=fetcher), daily_quota


def _create_key(client: TestClient, quota: int = 10) -> tuple[str, str]:
    headers = {"X-Admin-Token": "admin-secret"}
    created = client.post(
        "/admin/api/clients",
        headers=headers,
        json={"name": "Test client", "email": "test@example.com", "daily_quota": quota},
    )
    assert created.status_code == 200
    client_id = created.json()["id"]
    key_response = client.post(
        f"/admin/api/clients/{client_id}/keys",
        headers=headers,
        json={"label": "test"},
    )
    assert key_response.status_code == 200
    return client_id, key_response.json()["key"]


def test_public_api_requires_key(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/v1/me")
        assert response.status_code == 401
        assert "Missing access token" in response.json()["detail"]


def test_cors_preflight_allows_authorization(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.options(
            "/v1/products/resolve",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "*"
        assert "authorization" in response.headers["access-control-allow-headers"].lower()


def test_key_auth_usage_and_admin_activity(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        admin = {"X-Admin-Token": "admin-secret"}
        client_id, key = _create_key(client)
        api = {"X-API-Key": key}

        me = client.get("/v1/me", headers=api)
        assert me.status_code == 200
        assert me.json()["client_id"] == client_id
        assert me.json()["used_today"] == 0

        resolved = client.post("/v1/products/resolve", headers=api, json={"url": EXAMPLE})
        assert resolved.status_code == 200
        assert resolved.json()["selected"]["price"]["amount"] == "197.98"

        usage = client.get("/v1/usage?days=7", headers=api)
        assert usage.status_code == 200
        assert usage.json()["summary"]["requests"] == 1
        assert usage.json()["recent"][0]["path"] == "/v1/products/resolve"

        activity = client.get("/admin/api/activity", headers=admin)
        assert activity.status_code == 200
        assert activity.json()["events"][0]["client_id"] == client_id

        clients = client.get("/admin/api/clients", headers=admin)
        assert clients.status_code == 200
        assert clients.json()["clients"][0]["usage_today"]["requests"] == 1


def test_revoked_key_is_rejected(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        admin = {"X-Admin-Token": "admin-secret"}
        client_id, key = _create_key(client)
        keys = client.get(f"/admin/api/clients/{client_id}/keys", headers=admin).json()["keys"]
        key_id = keys[0]["id"]
        revoked = client.post(f"/admin/api/keys/{key_id}/revoke", headers=admin)
        assert revoked.status_code == 200
        response = client.get("/v1/me", headers={"X-API-Key": key})
        assert response.status_code == 401


def test_daily_quota_is_enforced(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        _, key = _create_key(client, quota=1)
        api = {"X-API-Key": key}
        first = client.post("/v1/products/resolve", headers=api, json={"url": EXAMPLE})
        assert first.status_code == 200
        second = client.post("/v1/products/resolve", headers=api, json={"url": EXAMPLE})
        assert second.status_code == 429
        assert "quota" in second.json()["detail"].lower()


def test_api_store_migrates_legacy_event_table(tmp_path: Path) -> None:
    import sqlite3

    from app.services.api_store import ApiStore
    from app.services.auth_store import AuthStore

    path = tmp_path / "api.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE api_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id TEXT NOT NULL,
            key_id TEXT,
            ts REAL NOT NULL,
            method TEXT NOT NULL,
            path TEXT NOT NULL,
            status INTEGER NOT NULL,
            latency_ms INTEGER NOT NULL,
            asin TEXT,
            cache_hit INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO api_events
            (client_id, key_id, ts, method, path, status, latency_ms, asin, cache_hit)
        VALUES ('legacy', NULL, 1, 'GET', '/v1/me', 200, 10, NULL, 0);
        """
    )
    connection.commit()
    connection.close()

    # The app opens both stores on the same database; users is created by AuthStore.
    AuthStore(path).close()

    store = ApiStore(path)
    try:
        store.record_event(
            user_id="usr_migrated",
            client_id=None,
            key_id=None,
            method="GET",
            path="/v1/egresses",
            status=200,
            latency_ms=5,
            asin=None,
            cache_hit=False,
        )
        events = store.recent_events_user("usr_migrated", 10)
        assert len(events) == 1
        assert events[0]["path"] == "/v1/egresses"
    finally:
        store.close()
