from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials
from sqlalchemy.exc import IntegrityError

from app.auth_deps import credentials_token, http_bearer, require_access_user
from app.egress_config import EgressConfig
from app.jwt_service import TokenError, verify_access
from app.errors import ConfigValidationError, NotImplementedFeatureError
from app.marketplaces import MARKETPLACES
from app.services.job_store import JobSpec
from app.models import (
    ApiClientCreate,
    ApiClientUpdate,
    ApiKeyCreate,
    EgressCreate,
    EgressTestResult,
    EgressUpdate,
    LoadProbeStart,
    PasswordUpdate,
    UserCreate,
    UserUpdate,
)

router = APIRouter(prefix="/admin", tags=["admin"])

admin_token_header = APIKeyHeader(
    name="X-Admin-Token",
    auto_error=False,
    scheme_name="AdminToken",
    description="Legacy admin token from `ADMIN_TOKEN`; JWT admin access tokens are preferred.",
)


async def require_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
    x_admin_token: str | None = Security(admin_token_header),
) -> None:
    settings = request.app.state.settings
    token = credentials_token(credentials)
    if token:
        try:
            user, payload = await verify_access(token, settings, request.app.state.auth_store)
        except TokenError as exc:
            raise HTTPException(
                status_code=401,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        if user.get("role") not in {"admin", "owner"}:
            raise HTTPException(status_code=403, detail="Admin role required")
        request.state.admin_user = user
        request.state.admin_payload = payload
        return

    # Legacy admin token for CLI scripts. The Next.js console always uses a JWT.
    expected = settings.admin_token
    if expected and x_admin_token and secrets.compare_digest(x_admin_token, expected):
        return
    raise HTTPException(
        status_code=401,
        detail="Missing or invalid admin credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_owner(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
    x_admin_token: str | None = Security(admin_token_header),
) -> None:
    await require_admin(request, credentials, x_admin_token)
    user = getattr(request.state, "admin_user", None)
    if user is None:
        # Legacy X-Admin-Token is trusted for CLI/owner operations.
        return
    if user.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Owner role required")


async def require_reader(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(http_bearer),
    x_admin_token: str | None = Security(admin_token_header),
) -> None:
    """Any signed-in user, or the legacy CLI admin token."""
    expected = request.app.state.settings.admin_token
    if expected and x_admin_token and secrets.compare_digest(x_admin_token, expected):
        return
    await require_access_user(request, credentials)


def _staff_user(request: Request) -> dict | None:
    return getattr(request.state, "admin_user", None) or getattr(
        request.state, "user", None
    )


def _scoped_user_id(request: Request, requested: str | None) -> str | None:
    """Owner (or legacy admin token) can filter; other staff see themselves."""
    user = _staff_user(request)
    if user is None or user.get("role") == "owner":
        return requested
    return user.get("id")


def _assert_load_probe_access(request: Request, item: dict) -> None:
    user = _staff_user(request)
    if user is None or user.get("role") == "owner":
        return
    if item["run"].get("requested_by") != user.get("id"):
        raise HTTPException(status_code=403, detail="This load test belongs to another user")


def _assert_job_access(request: Request, job: dict) -> None:
    user = _staff_user(request)
    if user is None or user.get("role") == "owner":
        return
    if job.get("owner_user_id") != user.get("id"):
        raise HTTPException(status_code=403, detail="This job belongs to another user")


def _fetcher(request: Request):
    return request.app.state.fetcher


def _usage(request: Request):
    return request.app.state.usage


def _api_store(request: Request):
    return request.app.state.api_store


def _auth_store(request: Request):
    return request.app.state.auth_store


def _token_expiry(token: dict) -> datetime:
    try:
        value = datetime.fromisoformat(token["expires_at"])
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


@router.get(
    "/api/overview", dependencies=[Depends(require_owner)])
async def overview(request: Request):
    fetcher = _fetcher(request)
    usage = _usage(request)
    return {
        "egresses": fetcher.snapshot(),
        "exits": fetcher.exits_snapshot(),
        "stats": request.app.state.stats.snapshot(),
        "cache_entries": await request.app.state.cache.count(),
        "usage_today": await usage.summary(1),
        "usage_7d": await usage.summary(7),
        "api_today": await _api_store(request).admin_summary(1),
        "api_7d": await _api_store(request).admin_summary(7),
        "test_url": request.app.state.settings.admin_test_url,
    }


@router.get(
    "/api/egresses", dependencies=[Depends(require_admin)])
async def list_egresses(request: Request):
    return {"egresses": _fetcher(request).snapshot()}


@router.post(
    "/api/egresses", dependencies=[Depends(require_admin)])
async def create_egress(payload: EgressCreate, request: Request):
    fetcher = _fetcher(request)
    if not hasattr(fetcher, "add_egress"):
        raise NotImplementedFeatureError("This fetcher does not support egress management")

    config = EgressConfig.from_dict(
        payload.model_dump(exclude={"test_first"}),
        allow_remote_proxy=request.app.state.settings.allow_remote_proxy,
    )
    await fetcher.add_egress(config)

    test_result = None
    if payload.test_first:
        test_result = await fetcher.test_egress(
            config.name, request.app.state.settings.admin_test_url
        )

    snapshot = next(
        (item for item in fetcher.snapshot() if item["name"] == config.name), None
    )
    return {"egress": snapshot, "test": test_result}


@router.patch(
    "/api/egresses/{name}", dependencies=[Depends(require_admin)])
async def update_egress(name: str, payload: EgressUpdate, request: Request):
    fetcher = _fetcher(request)
    if not hasattr(fetcher, "update_egress"):
        raise NotImplementedFeatureError("This fetcher does not support egress management")
    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        raise ConfigValidationError("No fields to update")
    await fetcher.update_egress(name, patch)
    snapshot = next(
        (item for item in fetcher.snapshot() if item["name"] == name), None
    )
    return {"egress": snapshot}


@router.delete(
    "/api/egresses/{name}", dependencies=[Depends(require_admin)])
async def delete_egress(name: str, request: Request):
    fetcher = _fetcher(request)
    if not hasattr(fetcher, "remove_egress"):
        raise NotImplementedFeatureError("This fetcher does not support egress management")
    await fetcher.remove_egress(name)
    return {"deleted": name}


@router.post(
    "/api/egresses/{name}/test",
    dependencies=[Depends(require_admin)],
    response_model=EgressTestResult,
)
async def test_egress(name: str, request: Request):
    fetcher = _fetcher(request)
    if not hasattr(fetcher, "test_egress"):
        raise NotImplementedFeatureError("This fetcher does not support egress testing")
    return await fetcher.test_egress(name, request.app.state.settings.admin_test_url)


@router.get(
    "/api/usage", dependencies=[Depends(require_admin)])
async def usage_history(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
):
    usage = _usage(request)
    return {
        "days": days,
        "summary": await usage.summary(days),
        "rows": await usage.history(days),
    }


@router.get(
    "/api/exits", dependencies=[Depends(require_admin)])
async def list_exits(request: Request):
    return {"exits": _fetcher(request).exits_snapshot()}


@router.post(
    "/api/exits/{key}/reset", dependencies=[Depends(require_admin)])
async def reset_exit(key: str, request: Request):
    await _fetcher(request).reset_exit(key)
    return {"reset": key}


@router.post(
    "/api/discover", dependencies=[Depends(require_admin)])
async def discover_exits(request: Request):
    return await _fetcher(request).discover_exit_ips(force=True)


@router.get(
    "/api/block-probes", dependencies=[Depends(require_admin)])
async def block_probes(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
):
    store = request.app.state.block_probes
    return {
        "runs": await store.snapshot(limit=limit),
        "db": "postgresql",
    }


@router.get(
    "/api/load-probes", dependencies=[Depends(require_admin)])
async def load_probes(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    requested_by: str | None = Query(default=None),
):
    return await request.app.state.load_probes.snapshot(
        limit=limit,
        requested_by=_scoped_user_id(request, requested_by),
    )


@router.post(
    "/api/load-probes", dependencies=[Depends(require_admin)])
async def start_load_probe(payload: LoadProbeStart, request: Request):
    settings = request.app.state.settings
    if payload.requests_per_minute > settings.load_probe_max_rpm:
        raise HTTPException(
            status_code=422,
            detail=f"requests_per_minute cannot exceed {settings.load_probe_max_rpm}",
        )
    if payload.in_flight > settings.load_probe_max_in_flight:
        raise HTTPException(
            status_code=422,
            detail=f"in_flight cannot exceed {settings.load_probe_max_in_flight}",
        )
    admin_user = getattr(request.state, "admin_user", None) or {}
    try:
        return await request.app.state.load_probes.start(
            kind=payload.kind,
            requests_per_minute=payload.requests_per_minute,
            in_flight=payload.in_flight,
            duration_seconds=payload.duration_seconds,
            runner=payload.runner,
            requested_by=admin_user.get("id"),
            marketplace=payload.marketplace,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/api/load-probes/{run_id}", dependencies=[Depends(require_admin)])
async def load_probe_detail(
    run_id: str,
    request: Request,
    attempts_limit: int = Query(default=200, ge=0, le=1000),
):
    item = await request.app.state.load_probes.store.get_run(
        run_id, attempts_limit=attempts_limit
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Load probe not found")
    _assert_load_probe_access(request, item)
    return item


@router.post(
    "/api/load-probes/{run_id}/stop", dependencies=[Depends(require_admin)])
async def stop_load_probe(run_id: str, request: Request):
    existing = await request.app.state.load_probes.store.get_run(
        run_id, attempts_limit=0
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Load probe not found")
    _assert_load_probe_access(request, existing)
    outcome, result = await request.app.state.load_probes.stop(run_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="Load probe not found")
    if outcome == "already_finished":
        raise HTTPException(status_code=409, detail="Load probe already finished")
    return {"outcome": outcome, **(result or {})}


@router.get(
    "/api/system/metrics", dependencies=[Depends(require_admin)])
async def system_metrics(request: Request):
    return await request.app.state.system_metrics.collect()


@router.get(
    "/api/clients", dependencies=[Depends(require_owner)])
async def list_clients(request: Request):
    return {"clients": await _api_store(request).list_clients()}


@router.post(
    "/api/clients", dependencies=[Depends(require_owner)])
async def create_client(payload: ApiClientCreate, request: Request):
    return await _api_store(request).create_client(
        name=payload.name,
        email=payload.email,
        notes=payload.notes,
        daily_quota=payload.daily_quota,
    )


@router.patch(
    "/api/clients/{client_id}", dependencies=[Depends(require_owner)])
async def update_client(client_id: str, payload: ApiClientUpdate, request: Request):
    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        raise HTTPException(status_code=422, detail="No fields to update")
    updated = await _api_store(request).update_client(client_id, patch)
    if updated is None:
        raise HTTPException(status_code=404, detail="API client not found")
    return updated


@router.get(
    "/api/clients/{client_id}/keys", dependencies=[Depends(require_owner)])
async def list_client_keys(client_id: str, request: Request):
    store = _api_store(request)
    if await store.get_client(client_id) is None:
        raise HTTPException(status_code=404, detail="API client not found")
    return {"keys": await store.list_keys(client_id)}


@router.post(
    "/api/clients/{client_id}/keys", dependencies=[Depends(require_owner)])
async def create_client_key(client_id: str, payload: ApiKeyCreate, request: Request):
    try:
        return await _api_store(request).create_key(client_id, payload.label)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="API client not found") from exc


@router.post(
    "/api/keys/{key_id}/revoke", dependencies=[Depends(require_owner)])
async def revoke_client_key(key_id: str, request: Request):
    if not await _api_store(request).revoke_key(key_id):
        raise HTTPException(status_code=404, detail="Key not found or already revoked")
    return {"revoked": key_id}


@router.get(
    "/api/clients/{client_id}/usage", dependencies=[Depends(require_owner)])
async def client_usage(
    client_id: str,
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
):
    store = _api_store(request)
    if await store.get_client(client_id) is None:
        raise HTTPException(status_code=404, detail="API client not found")
    return {
        "client_id": client_id,
        "summary": await store.usage_summary(client_id, days),
        "recent": await store.recent_events(client_id, 100),
    }


@router.get(
    "/api/activity", dependencies=[Depends(require_owner)])
async def api_activity(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    user_id: str | None = Query(default=None),
):
    store = _api_store(request)
    return {
        "summary": await store.admin_summary(7),
        "events": (
            await store.recent_events_user(user_id, limit)
            if user_id
            else await store.recent_events(None, limit)
        ),
    }


@router.get(
    "/api/api-overview", dependencies=[Depends(require_owner)])
async def api_overview(request: Request):
    store = _api_store(request)
    return {
        "today": await store.admin_summary(1),
        "seven_days": await store.admin_summary(7),
        "clients": await store.list_clients(),
    }


# ---------- JWT users and tokens ----------


@router.get(
    "/api/users", dependencies=[Depends(require_owner)])
async def list_users(request: Request):
    auth = _auth_store(request)
    api = _api_store(request)
    users = await auth.list_users()
    user_ids = [user["id"] for user in users]
    tokens_by_user = await auth.list_tokens_for_users(user_ids)
    usage_today = await api.usage_summaries_users(user_ids, 1)
    usage_7d = await api.usage_summaries_users(user_ids, 7)
    result = []
    for user in users:
        tokens = tokens_by_user.get(user["id"], [])
        result.append(
            {
                **user,
                "tokens": tokens,
                "token_count": len(tokens),
                "active_tokens": sum(1 for token in tokens if token["active"]),
                "usage_today": usage_today.get(user["id"], {}),
                "usage_7d": usage_7d.get(user["id"], {}),
            }
        )
    return {"users": result}


@router.post(
    "/api/users", dependencies=[Depends(require_owner)])
async def create_user(payload: UserCreate, request: Request):
    if payload.role not in {"user", "admin"}:
        raise HTTPException(status_code=422, detail="role must be user or admin")
    if not payload.username and not payload.email:
        raise HTTPException(status_code=422, detail="username or email is required")
    try:
        user = await _auth_store(request).create_user(
            username=payload.username,
            email=payload.email,
            name=payload.name,
            password=payload.password,
            role=payload.role,
            daily_quota=payload.daily_quota,
            active=payload.active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail="A user with this username or email already exists"
        ) from exc
    return user


@router.patch(
    "/api/users/{user_id}", dependencies=[Depends(require_owner)])
async def update_user(user_id: str, payload: UserUpdate, request: Request):
    auth = _auth_store(request)
    existing = await auth.get_user(user_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="User not found")
    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        raise HTTPException(status_code=422, detail="No fields to update")
    if patch.get("role") == "owner":
        raise HTTPException(status_code=403, detail="Owner role cannot be assigned")
    if existing["role"] == "owner" and (
        patch.get("role", "owner") != "owner" or patch.get("active") is False
    ):
        raise HTTPException(
            status_code=403, detail="The owner account cannot be demoted or disabled"
        )
    try:
        updated = await auth.update_user(user_id, patch)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail="A user with this username or email already exists"
        ) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")
    return updated


@router.post(
    "/api/users/{user_id}/password", dependencies=[Depends(require_owner)])
async def set_user_password(user_id: str, payload: PasswordUpdate, request: Request):
    if await _auth_store(request).get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    await _auth_store(request).set_password(user_id, payload.password)
    await _auth_store(request).revoke_user_tokens(user_id)
    return {"updated": user_id, "sessions_revoked": True}


@router.get(
    "/api/users/{user_id}/tokens", dependencies=[Depends(require_owner)])
async def user_tokens(user_id: str, request: Request):
    auth = _auth_store(request)
    if await auth.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    return {"tokens": await auth.list_tokens(user_id)}


@router.get(
    "/api/tokens", dependencies=[Depends(require_owner)])
async def all_tokens(
    request: Request,
    user_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
):
    return {"tokens": await _auth_store(request).list_tokens(user_id, active_only=active_only)}


@router.post(
    "/api/tokens/{jti}/revoke", dependencies=[Depends(require_owner)])
async def revoke_token(jti: str, request: Request):
    auth = _auth_store(request)
    token = await auth.get_token(jti)
    if token is None:
        raise HTTPException(status_code=404, detail="Token not found")
    if token["token_type"] == "access":
        await auth.blacklist_access(jti, token["user_id"], _token_expiry(token), "admin_revoke")
    await auth.revoke_token(jti)
    return {"revoked": jti}


@router.post(
    "/api/users/{user_id}/tokens/revoke-all", dependencies=[Depends(require_owner)])
async def revoke_user_tokens(user_id: str, request: Request):
    auth = _auth_store(request)
    if await auth.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    for token in await auth.list_tokens(user_id, active_only=True):
        if token["token_type"] == "access":
            await auth.blacklist_access(
                token["jti"], user_id, _token_expiry(token), "admin_revoke_all"
            )
    count = await auth.revoke_user_tokens(user_id)
    return {"revoked": count, "user_id": user_id}


@router.get(
    "/api/analytics/usage", dependencies=[Depends(require_reader)])
async def analytics_usage(
    request: Request,
    bucket: str = Query(default="hour", pattern="^(hour|day|month)$"),
    user_id: str | None = Query(default=None),
):
    return await _api_store(request).usage_series(
        bucket=bucket, user_id=_scoped_user_id(request, user_id)
    )


@router.get(
    "/api/analytics/summary", dependencies=[Depends(require_reader)])
async def analytics_summary(request: Request):
    auth = _auth_store(request)
    api = _api_store(request)
    scoped = _scoped_user_id(request, None)
    if scoped:
        usage_today = await api.usage_summaries_users([scoped], 1)
        usage_7d = await api.usage_summaries_users([scoped], 7)
        return {
            "users": 1,
            "active_users": 1,
            "active_tokens": 0,
            "active_access_tokens": 0,
            "active_refresh_tokens": 0,
            "usage_today": usage_today.get(scoped, {}),
            "usage_7d": usage_7d.get(scoped, {}),
        }
    users = await auth.list_users()
    tokens = await auth.list_tokens(active_only=True)
    return {
        "users": len(users),
        "active_users": sum(1 for user in users if user["active"]),
        "active_tokens": len(tokens),
        "active_access_tokens": sum(1 for token in tokens if token["token_type"] == "access"),
        "active_refresh_tokens": sum(1 for token in tokens if token["token_type"] == "refresh"),
        "usage_today": await api.admin_summary(1),
        "usage_7d": await api.admin_summary(7),
    }


# ---------- persistent jobs ----------


def _job_store(request: Request):
    return request.app.state.job_store


def _quota(request: Request):
    return request.app.state.quota


@router.get(
    "/api/jobs/stats", dependencies=[Depends(require_admin)])
async def job_stats(request: Request):
    return {
        "stats": await _job_store(request).stats(
            owner_user_id=_scoped_user_id(request, None)
        )
    }


@router.get(
    "/api/jobs", dependencies=[Depends(require_admin)])
async def list_jobs(
    request: Request,
    status: str | None = Query(default=None),
    owner_user_id: str | None = Query(default=None),
    owner_client_id: str | None = Query(default=None),
    marketplace: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return await _job_store(request).list_jobs(
        status=status,
        owner_user_id=_scoped_user_id(request, owner_user_id),
        owner_client_id=owner_client_id,
        marketplace=marketplace,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/api/jobs/sweep", dependencies=[Depends(require_admin)])
async def sweep_jobs(request: Request):
    return await request.app.state.jobs.sweep()


@router.get(
    "/api/jobs/{job_id}", dependencies=[Depends(require_admin)])
async def job_detail(job_id: str, request: Request):
    job = await _job_store(request).get_with_attempts(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_access(request, job)
    return job


@router.post(
    "/api/jobs/{job_id}/retry", dependencies=[Depends(require_admin)])
async def retry_job(job_id: str, request: Request):
    store = _job_store(request)
    job = await store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_access(request, job)
    if job["status"] in {"running", "succeeded"}:
        raise HTTPException(status_code=409, detail=f"Job is {job['status']}")

    subject_type: str | None = None
    subject_id: str | None = None
    daily_quota = 0
    if job.get("owner_user_id"):
        user = await _auth_store(request).get_user(job["owner_user_id"])
        if user is not None:
            subject_type = "user"
            subject_id = user["id"]
            daily_quota = int(user["daily_quota"])
    elif job.get("owner_client_id"):
        client = await _api_store(request).get_client(job["owner_client_id"])
        if client is not None:
            subject_type = "client"
            subject_id = client["id"]
            daily_quota = int(client["daily_quota"])

    reserved = False
    if subject_type and subject_id:
        reserved = await _quota(request).reserve(
            subject_type, subject_id, job_id, daily_quota
        )
        if not reserved:
            raise HTTPException(
                status_code=429,
                detail="Daily product fetch quota exceeded",
                headers={"Retry-After": "3600"},
            )

    if not await store.requeue(job_id, reset_attempts=True):
        if reserved:
            await _quota(request).release(job_id)
        raise HTTPException(status_code=409, detail="Job cannot be retried")
    await store.set_quota_reserved(job_id, reserved)
    await request.app.state.jobs.enqueue([job_id])
    return await store.get(job_id)


@router.post(
    "/api/jobs/{job_id}/cancel", dependencies=[Depends(require_admin)])
async def cancel_job(job_id: str, request: Request):
    store = _job_store(request)
    job = await store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_access(request, job)
    if not await store.cancel(job_id):
        raise HTTPException(status_code=409, detail=f"Job is {job['status']}")
    if job.get("quota_reserved"):
        await _quota(request).release(job_id)
    return await store.get(job_id)


# ---------- product catalog ----------


def _cache(request: Request):
    return request.app.state.cache


@router.get(
    "/api/products", dependencies=[Depends(require_reader)])
async def list_products(
    request: Request,
    q: str | None = Query(default=None, max_length=200),
    stale: bool = Query(default=False),
    marketplace: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return await _cache(request).list_products(
        query=q,
        stale_only=stale,
        marketplace=marketplace,
        ttl_seconds=request.app.state.settings.cache_ttl_seconds,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/api/products/{marketplace}/{asin}", dependencies=[Depends(require_reader)])
async def product_detail(marketplace: str, asin: str, request: Request):
    record = await _cache(request).get_record(
        asin, marketplace, request.app.state.settings.cache_ttl_seconds
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Product not found")
    return record


@router.post(
    "/api/products/{marketplace}/{asin}/refresh", dependencies=[Depends(require_admin)]
)
async def refresh_product(marketplace: str, asin: str, request: Request):
    record = await _cache(request).get_record(
        asin, marketplace, request.app.state.settings.cache_ttl_seconds
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Product not found")

    admin_user = getattr(request.state, "admin_user", None)
    subject_type = "user" if admin_user else None
    daily_quota = int(admin_user["daily_quota"]) if admin_user else 0
    job_id = "job_" + uuid.uuid4().hex
    reserved = False
    if subject_type and admin_user:
        reserved = await _quota(request).reserve(
            subject_type, admin_user["id"], job_id, daily_quota
        )
        if not reserved:
            raise HTTPException(
                status_code=429,
                detail="Daily product fetch quota exceeded",
                headers={"Retry-After": "3600"},
            )

    market = MARKETPLACES.get(marketplace)
    url = record.get("canonical_url") or (market.product_url(asin) if market else f"https://www.amazon.ae/dp/{asin}")
    spec = JobSpec(
        job_id=job_id,
        url=url,
        marketplace=marketplace,
        asin=asin,
        refresh=True,
        owner_user_id=admin_user["id"] if admin_user else None,
        quota_reserved=reserved,
        max_attempts=request.app.state.settings.job_max_attempts,
    )
    try:
        await request.app.state.job_store.create_jobs([spec])
        await request.app.state.jobs.enqueue([job_id])
    except Exception:
        if reserved:
            await _quota(request).release(job_id)
        raise
    await _cache(request).invalidate(asin, marketplace)
    return {"job_id": job_id, "status": "queued"}
