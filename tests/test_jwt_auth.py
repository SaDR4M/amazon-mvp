from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.fetchers.mock import MockFetcher
from app.main import create_app
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES
from tests.redis_utils import TEST_REDIS, TEST_REDIS_URL

FIXTURES = Path(__file__).parent / "fixtures"
PRODUCT_FIXTURE = FIXTURES / "amazon_ae_product.html.gz"
EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"
PASSWORD = "Password123!"
BOOTSTRAP_EMAIL = "root@test"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        **TEST_POSTGRES,
        db_auto_create=True,
        job_backend="inline",
        **TEST_REDIS,
        redis_key_prefix="amz:test",
        idempotency_ttl_seconds=60,
        egress_config_path=tmp_path / "egresses.yaml",
        fetch_backend="mock",
        api_require_key=True,
        admin_token="test-admin",
        jwt_secret="test-jwt-secret",
        bootstrap_admin_email=BOOTSTRAP_EMAIL,
        bootstrap_admin_password=PASSWORD,
        wait_ms_default=2000,
        wait_ms_max=5000,
    )


def _app(tmp_path: Path):
    return create_app(settings=_settings(tmp_path), fetcher=MockFetcher(PRODUCT_FIXTURE))


def _login(client: TestClient, email: str) -> str:
    response = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _wait_for_job(client: TestClient, job_id: str, headers: dict[str, str]) -> dict:
    import time

    for _ in range(200):
        response = client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in {"succeeded", "failed"}:
            return body
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def _create_user(
    client: TestClient,
    *,
    email: str,
    name: str,
    role: str = "user",
    daily_quota: int = 1000,
) -> dict:
    response = client.post(
        "/admin/api/users",
        headers={"X-Admin-Token": "test-admin"},
        json={
            "email": email,
            "name": name,
            "password": PASSWORD,
            "role": role,
            "daily_quota": daily_quota,
            "active": True,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_login_refresh_me_and_logout_blacklist(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="user@test", name="User")
        access = _login(client, "user@test")
        me = client.get("/auth/me", headers=_auth(access))
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "user@test"

        refreshed = client.post("/auth/refresh")
        assert refreshed.status_code == 200
        new_access = refreshed.json()["access_token"]
        assert new_access != access

        logged_out = client.post("/auth/logout", headers=_auth(new_access))
        assert logged_out.status_code == 204
        assert client.get("/auth/me", headers=_auth(new_access)).status_code == 401
        assert client.post("/auth/refresh").status_code == 401


def test_refresh_reuse_revokes_family(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="reuse@test", name="Reuse")
        _login(client, "reuse@test")
        old_refresh = client.cookies.get("amazon_ae_refresh")
        assert old_refresh

        first = client.post("/auth/refresh", json={"refresh_token": old_refresh})
        assert first.status_code == 200
        new_access = first.json()["access_token"]

        reused = client.post("/auth/refresh", json={"refresh_token": old_refresh})
        assert reused.status_code == 401
        assert client.get("/auth/me", headers=_auth(new_access)).status_code == 401


def test_jwt_api_usage_abac_and_admin_analytics(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="admin@test", name="Admin", role="admin")
        _create_user(client, email="api@test", name="API User", daily_quota=10)
        user_access = _login(client, "api@test")
        user_headers = _auth(user_access)

        # RBAC: user cannot access admin APIs.
        assert client.get("/admin/api/users", headers=user_headers).status_code == 403

        resolved = client.post(
            "/v1/products/resolve",
            headers=user_headers,
            json={"url": EXAMPLE, "refresh": True},
        )
        assert resolved.status_code == 200

        me = client.get("/v1/me", headers=user_headers)
        assert me.status_code == 200
        assert me.json()["role"] == "user"
        assert me.json()["used_today"] == 1

        usage = client.get("/v1/usage", headers=user_headers)
        assert usage.status_code == 200
        assert usage.json()["summary"]["requests"] == 1
        assert usage.json()["recent"][0]["path"] == "/v1/products/resolve"

        history = client.get("/v1/history", headers=user_headers)
        assert history.status_code == 200
        assert len(history.json()["events"]) == 1

        series = client.get("/v1/usage/series?bucket=hour", headers=user_headers)
        assert series.status_code == 200
        assert len(series.json()["points"]) == 24

        admin_access = _login(client, "admin@test")
        admin_headers = _auth(admin_access)

        # Admin can use analytics but only sees their own data.
        assert client.get("/admin/api/users", headers=admin_headers).status_code == 403
        admin_summary = client.get("/admin/api/analytics/summary", headers=admin_headers)
        assert admin_summary.status_code == 200
        assert admin_summary.json()["users"] == 1

        owner_headers = _auth(_login(client, BOOTSTRAP_EMAIL))
        users = client.get("/admin/api/users", headers=owner_headers)
        assert users.status_code == 200
        assert any(user["email"] == "api@test" for user in users.json()["users"])

        tokens = client.get("/admin/api/tokens?active_only=true", headers=owner_headers)
        assert tokens.status_code == 200
        assert len(tokens.json()["tokens"]) >= 2

        analytics = client.get(
            "/admin/api/analytics/usage?bucket=day", headers=owner_headers
        )
        assert analytics.status_code == 200
        assert len(analytics.json()["points"]) == 30

        summary = client.get("/admin/api/analytics/summary", headers=owner_headers)
        assert summary.status_code == 200
        assert summary.json()["users"] == 3


def test_username_login_and_owner_only_user_management(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        created = _create_user(client, email="ada@test", name="Ada")
        assert created["username"] == "ada"

        # Login by username, not email.
        access = _login(client, "ada")
        me = client.get("/auth/me", headers=_auth(access))
        assert me.status_code == 200
        assert me.json()["user"]["username"] == "ada"

        # Admins can use testing endpoints but cannot manage users.
        _create_user(client, email="ops@test", name="Ops", role="admin")
        admin_headers = _auth(_login(client, "ops"))
        assert client.get("/admin/api/users", headers=admin_headers).status_code == 403

        owner_headers = _auth(_login(client, BOOTSTRAP_EMAIL))
        assert client.get("/admin/api/users", headers=owner_headers).status_code == 200
        owner = next(
            user
            for user in client.get(
                "/admin/api/users", headers=owner_headers
            ).json()["users"]
            if user["email"] == BOOTSTRAP_EMAIL
        )
        assert owner["role"] == "owner"
        disabled = client.patch(
            f"/admin/api/users/{owner['id']}",
            headers=owner_headers,
            json={"active": False},
        )
        assert disabled.status_code == 403


def test_admin_can_revoke_user_access_token(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="admin2@test", name="Admin", role="admin")
        user = _create_user(client, email="revoke@test", name="Revoke")
        user_access = _login(client, "revoke@test")
        owner_access = _login(client, BOOTSTRAP_EMAIL)

        tokens = client.get(
            f"/admin/api/users/{user['id']}/tokens", headers=_auth(owner_access)
        ).json()["tokens"]
        access_token = next(token for token in tokens if token["token_type"] == "access")
        revoked = client.post(
            f"/admin/api/tokens/{access_token['jti']}/revoke",
            headers=_auth(owner_access),
        )
        assert revoked.status_code == 200
        assert client.get("/auth/me", headers=_auth(user_access)).status_code == 401


def test_quota_blocks_fetches_but_not_polling_or_account_pages(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="quota@test", name="Quota", daily_quota=1)
        access = _login(client, "quota@test")
        headers = _auth(access)

        queued = client.post(
            "/v1/products/resolve",
            headers=headers,
            json={"url": EXAMPLE, "wait_ms": 0, "refresh": True},
        )
        assert queued.status_code == 202
        job_id = queued.json()["job_id"]

        me = client.get("/v1/me", headers=headers)
        assert me.json()["fetches_used_today"] + me.json()["fetches_reserved"] == 1

        job = _wait_for_job(client, job_id, headers)
        assert job["status"] == "succeeded"

        me = client.get("/v1/me", headers=headers)
        assert me.json()["fetches_used_today"] == 1
        assert me.json()["fetches_reserved"] == 0
        assert me.json()["fetches_remaining"] == 0

        blocked = client.post(
            "/v1/products/resolve",
            headers=headers,
            json={"url": EXAMPLE, "refresh": True},
        )
        assert blocked.status_code == 429
        assert "product fetch quota" in blocked.json()["detail"].lower()

        # Polling the existing job and account/egress endpoints stay free.
        assert client.get(f"/v1/jobs/{job_id}", headers=headers).status_code == 200
        assert client.get("/v1/egresses", headers=headers).status_code == 200
        assert client.get("/v1/me", headers=headers).status_code == 200
        assert client.get("/v1/usage", headers=headers).status_code == 200
        assert client.get("/v1/history", headers=headers).status_code == 200


def test_cache_hit_is_free(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="cache@test", name="Cache", daily_quota=1)
        headers = _auth(_login(client, "cache@test"))

        first = client.post("/v1/products/resolve", headers=headers, json={"url": EXAMPLE})
        assert first.status_code == 200
        second = client.post("/v1/products/resolve", headers=headers, json={"url": EXAMPLE})
        assert second.status_code == 200
        assert second.headers["X-Cache"] == "HIT"

        me = client.get("/v1/me", headers=headers).json()
        assert me["fetches_used_today"] == 1
        assert me["fetches_remaining"] == 0


def test_import_reserves_all_or_nothing(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="import@test", name="Import", daily_quota=1)
        headers = _auth(_login(client, "import@test"))
        urls = [EXAMPLE, "https://www.amazon.ae/dp/B0CNT2JSDH"]

        rejected = client.post(
            "/v1/products/import", headers=headers, json={"urls": urls, "refresh": True}
        )
        assert rejected.status_code == 429
        assert "product fetch quota" in rejected.json()["detail"].lower()

        me = client.get("/v1/me", headers=headers).json()
        assert me["fetches_reserved"] == 0
        assert me["fetches_used_today"] == 0


def test_admin_api_has_no_anonymous_loopback_bypass(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/admin/api/users").status_code == 401


def test_admin_user_list_is_not_n_plus_one(tmp_path: Path) -> None:
    from sqlalchemy import event

    app = _app(tmp_path)
    with TestClient(app) as client:
        for index in range(8):
            _create_user(client, email=f"list{index}@test", name=f"List {index}")
        _create_user(client, email="list-admin@test", name="List Admin", role="admin")
        token = _login(client, BOOTSTRAP_EMAIL)

        statements: list[str] = []

        def before_cursor_execute(_conn, _cursor, statement, _params, _context, _many):
            statements.append(statement)

        engine = app.state.db.engine.sync_engine
        event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            response = client.get("/admin/api/users", headers=_auth(token))
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)

        assert response.status_code == 200
        assert len(response.json()["users"]) == 10
        selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
        assert len(selects) <= 12


def test_jobs_are_scoped_to_their_owner(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="owner@test", name="Owner")
        _create_user(client, email="other@test", name="Other")
        _create_user(client, email="job-admin@test", name="Job Admin", role="admin")

        owner_headers = _auth(_login(client, "owner@test"))
        other_headers = _auth(_login(client, "other@test"))
        admin_headers = _auth(_login(client, "job-admin@test"))

        queued = client.post(
            "/v1/products/resolve",
            headers=owner_headers,
            json={"url": EXAMPLE, "wait_ms": 0},
        )
        assert queued.status_code == 202
        job_id = queued.json()["job_id"]

        assert client.get(f"/v1/jobs/{job_id}", headers=other_headers).status_code == 404
        assert client.get(f"/v1/jobs/{job_id}", headers=admin_headers).status_code == 200
        assert client.get(f"/v1/jobs/{job_id}", headers=owner_headers).status_code == 200


def test_idempotency_does_not_double_reserve_quota(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        _create_user(client, email="idem@test", name="Idem", daily_quota=1)
        headers = {**_auth(_login(client, "idem@test")), "Idempotency-Key": "same-fetch"}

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

        me = client.get("/v1/me", headers=headers).json()
        assert me["fetches_used_today"] + me["fetches_reserved"] == 1
