from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from app.egress_config import EgressConfig
from app.errors import ConfigValidationError, NotImplementedFeatureError
from app.models import EgressCreate, EgressTestResult, EgressUpdate

router = APIRouter(prefix="/admin", tags=["admin"])

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


async def require_admin(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    settings = request.app.state.settings
    expected = settings.admin_token
    if expected:
        if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Token")
        return
    client = request.client.host if request.client else ""
    if client not in LOOPBACK_HOSTS:
        raise HTTPException(
            status_code=403,
            detail="Admin API is local-only. Set ADMIN_TOKEN to enable remote admin.",
        )


def _fetcher(request: Request):
    return request.app.state.fetcher


def _usage(request: Request):
    return request.app.state.usage


@router.get("/api/overview", dependencies=[Depends(require_admin)])
async def overview(request: Request):
    fetcher = _fetcher(request)
    usage = _usage(request)
    return {
        "egresses": fetcher.snapshot(),
        "exits": fetcher.exits_snapshot(),
        "stats": request.app.state.stats.snapshot(),
        "cache_entries": request.app.state.cache.count(),
        "usage_today": usage.summary(1),
        "usage_7d": usage.summary(7),
        "test_url": request.app.state.settings.admin_test_url,
    }


@router.get("/api/egresses", dependencies=[Depends(require_admin)])
async def list_egresses(request: Request):
    return {"egresses": _fetcher(request).snapshot()}


@router.post("/api/egresses", dependencies=[Depends(require_admin)])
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


@router.patch("/api/egresses/{name}", dependencies=[Depends(require_admin)])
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


@router.delete("/api/egresses/{name}", dependencies=[Depends(require_admin)])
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


@router.get("/api/usage", dependencies=[Depends(require_admin)])
async def usage_history(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
):
    usage = _usage(request)
    return {
        "days": days,
        "summary": usage.summary(days),
        "rows": usage.history(days),
    }


@router.get("/api/exits", dependencies=[Depends(require_admin)])
async def list_exits(request: Request):
    return {"exits": _fetcher(request).exits_snapshot()}


@router.post("/api/exits/{key}/reset", dependencies=[Depends(require_admin)])
async def reset_exit(key: str, request: Request):
    await _fetcher(request).reset_exit(key)
    return {"reset": key}


@router.post("/api/discover", dependencies=[Depends(require_admin)])
async def discover_exits(request: Request):
    return await _fetcher(request).discover_exit_ips(force=True)


@router.get("/api/block-probes", dependencies=[Depends(require_admin)])
async def block_probes(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
):
    store = request.app.state.block_probes
    return {
        "runs": store.snapshot(limit=limit),
        "db": str(request.app.state.settings.block_probe_db_path),
    }
