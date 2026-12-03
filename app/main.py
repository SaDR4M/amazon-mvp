from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.admin.config_store import ConfigStore
from app.admin.routes import router as admin_router
from app.api_auth import require_api_client
from app.auth_routes import router as auth_router
from app.config import Settings
from app.db.engine import Database
from app.marketplaces import MARKETPLACES
from app.errors import AppError
from app.fetchers.base import Fetcher
from app.fetchers.curl import CurlFetcher
from app.fetchers.mock import MockFetcher
from app.models import (
    EgressListResponse,
    HealthResponse,
    ImportRequest,
    ImportResponse,
    JobView,
    ProductResponse,
    ResolveRequest,
)
from app.parser.url import parse_amazon_url
from app.services.api_store import ApiStore
from app.services.auth_store import AuthStore
from app.services.cache import ProductCache
from app.services.block_probe import BlockProbeStore
from app.services.idempotency import IdempotencyStore
from app.services.job_dispatch import CeleryDispatcher, InlineDispatcher
from app.services.job_executor import JobExecutor
from app.services.job_store import JobSpec, JobStore, job_owned_by
from app.services.load_probe import LoadProbeManager
from app.services.product import ProductService
from app.services.quota import QuotaService
from app.services.redis_cache import RedisCache
from app.services.stats import Stats
from app.services.system_metrics import SystemMetricsCollector
from app.services.usage import UsageStore

logger = logging.getLogger(__name__)


def _build_fetcher(
    settings: Settings,
    config_store: ConfigStore | None = None,
    usage: UsageStore | None = None,
) -> Fetcher:
    if settings.fetch_backend == "mock":
        return MockFetcher(settings.mock_fixture_path)
    return CurlFetcher(settings, config_store=config_store, usage=usage)


def _product_json(product: ProductResponse) -> dict[str, Any]:
    return product.model_dump(mode="json")


def create_app(settings: Settings | None = None, fetcher: Fetcher | None = None):
    from fastapi import FastAPI

    settings = settings or Settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app):
        if not settings.jwt_secret:
            raise RuntimeError(
                "JWT_SECRET is not configured. Set a strong JWT_SECRET in .env before starting the API."
            )
        db = Database(
            settings.sqlalchemy_url,
            echo=settings.db_echo,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        if settings.db_auto_create:
            await db.create_all()
        redis = RedisCache(
            settings.redis_url,
            prefix=settings.redis_key_prefix,
            enabled=settings.redis_enabled,
            socket_timeout=settings.redis_socket_timeout,
        )
        cache = ProductCache(db, redis)
        idempotency = IdempotencyStore(redis, settings.idempotency_ttl_seconds)
        usage = UsageStore(db)
        api_store = ApiStore(db)
        auth_store = AuthStore(db)
        block_probes = BlockProbeStore(db)
        quota = QuotaService(
            db, reservation_ttl_seconds=settings.job_retention_seconds + 300
        )
        await quota.cleanup_expired()
        if settings.api_key:
            await api_store.ensure_client("legacy", "Legacy global API key", daily_quota=10**9)
        if settings.bootstrap_admin_email:
            bootstrap_user = await auth_store.get_user_by_email(
                settings.bootstrap_admin_email
            )
            if bootstrap_user is None and settings.bootstrap_admin_password:
                await auth_store.create_user(
                    email=settings.bootstrap_admin_email,
                    name="Owner",
                    password=settings.bootstrap_admin_password,
                    role="owner",
                    allow_owner=True,
                )
                logger.warning(
                    "bootstrap owner created for %s", settings.bootstrap_admin_email
                )
            elif bootstrap_user is not None and bootstrap_user["role"] != "owner":
                # The account named in .env is the owner of this installation.
                await auth_store.promote_owner(settings.bootstrap_admin_email)
                logger.warning(
                    "promoted %s to owner", settings.bootstrap_admin_email
                )
        config_store = ConfigStore(
            settings.egress_config_path,
            allow_remote_proxy=settings.allow_remote_proxy,
        )
        stats = Stats()
        system_metrics = SystemMetricsCollector()
        active_fetcher = fetcher or _build_fetcher(settings, config_store, usage)
        initialize = getattr(active_fetcher, "initialize", None)
        if initialize is not None:
            await initialize()
        service = ProductService(active_fetcher, cache, stats, settings)
        load_probes = LoadProbeManager(db, active_fetcher, settings)
        await load_probes.initialize()
        job_store = JobStore(db)
        job_executor = JobExecutor(service, job_store, quota, settings)
        if settings.job_backend == "inline":
            jobs = InlineDispatcher(job_executor, job_store)
        else:
            jobs = CeleryDispatcher(job_store, settings)
        app.state.settings = settings
        app.state.db = db
        app.state.cache = cache
        app.state.redis = redis
        app.state.idempotency = idempotency
        app.state.usage = usage
        app.state.api_store = api_store
        app.state.auth_store = auth_store
        app.state.block_probes = block_probes
        app.state.load_probes = load_probes
        app.state.quota = quota
        app.state.config_store = config_store
        app.state.stats = stats
        app.state.system_metrics = system_metrics
        app.state.fetcher = active_fetcher
        app.state.service = service
        app.state.jobs = jobs
        app.state.job_store = job_store
        app.state.job_executor = job_executor
        discover = getattr(active_fetcher, "discover_exit_ips", None)
        if discover is not None:
            try:
                summary = await asyncio.wait_for(discover(), timeout=120)
                logger.info("exit discovery %s", summary)
            except Exception:  # noqa: BLE001 - keep serving with port-based exits
                logger.exception("exit discovery failed; using port-based exits")
        logger.info("service started backend=%s database=postgresql", settings.fetch_backend)
        try:
            yield
        finally:
            await jobs.close()
            await load_probes.close()
            await active_fetcher.close()
            await auth_store.close()
            await api_store.close()
            await usage.close()
            await cache.close()
            await db.dispose()
            logger.info("service stopped")

    app = FastAPI(
        title="Amazon.ae Product Resolver",

        version="0.1.0",
        description=(
            "Self-hosted, API-only Amazon.ae resolver.\n\n"
            "`POST /v1/products/resolve` fetches **one** Amazon.ae product page and "
            "returns the selected variant's price/title/rating/images plus the "
            "variant option labels, ASINs and swatch images from that same page. "
            "No child pages are fetched for unselected variants.\n\n"
            "Interactive docs: `/docs` (Swagger UI) and `/redoc` (ReDoc). "
            "Machine-readable schema: `/openapi.json`. "
            "Offline copy: `docs/openapi.json`. Human guide: `docs/API.md`."
        ),
        openapi_tags=[
            {
                "name": "products",
                "description": "Resolve, fetch and cache Amazon.ae products.",
            },
            {"name": "jobs", "description": "Async fetch job status."},
            {"name": "system", "description": "Health, egresses and service info."},
            {"name": "admin", "description": "Egress configuration, testing and usage history."},
        ],
        servers=[
            {"url": settings.public_api_url, "description": settings.app_env},
        ],
        lifespan=lifespan,
    )

    cors_origins = [origin.strip() for origin in settings.api_cors_origins.split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins or ["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError):
        headers = {}
        if exc.retry_after:
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "retry_after": exc.retry_after,
                }
            },
            headers=headers,
        )

    async def _wait_for_job(request: Request, job_id: str, wait_ms: int) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0, wait_ms) / 1000
        job = await request.app.state.job_store.get(job_id)
        while job is not None and job["status"] not in {"succeeded", "failed", "dead", "cancelled"}:
            if wait_ms <= 0 or time.monotonic() >= deadline:
                break
            await asyncio.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            job = await request.app.state.job_store.get(job_id)
        return job

    def _job_payload(job: dict[str, Any]) -> dict[str, Any]:
        fields = (
            "job_id",
            "status",
            "marketplace",
            "url",
            "refresh",
            "enrich_variants",
            "created_at",
            "started_at",
            "finished_at",
            "result",
            "error",
            "attempts",
            "max_attempts",
            "next_attempt_at",
        )
        return {field: job.get(field) for field in fields}

    def _job_error(job: dict[str, Any]) -> HTTPException:
        if job["status"] == "cancelled":
            return HTTPException(status_code=409, detail="Job was cancelled")
        error = job.get("error") or {}
        return HTTPException(
            status_code=int(error.get("status_code") or 500),
            detail=error.get("message") or "Job failed",
            headers=(
                {"Retry-After": str(error["retry_after"])}
                if error.get("retry_after")
                else None
            ),
        )

    def _idem_scope(client: dict, endpoint: str) -> str:
        subject = client.get("quota_subject_id") or client.get("client_id") or "anonymous"
        return f"{endpoint}:{subject}"

    async def _quota_status(request: Request, client: dict) -> dict:
        subject_type = client.get("quota_subject_type")
        if not subject_type:
            return {"used": 0, "reserved": 0, "limit": int(client.get("daily_quota") or 0), "remaining": 0}
        return await request.app.state.quota.status(
            subject_type, client["quota_subject_id"], int(client["daily_quota"])
        )

    async def _reserve_quota(request: Request, job_ids: list[str]) -> bool:
        client = request.state.api_client
        subject_type = client.get("quota_subject_type")
        if not subject_type:
            return False
        return await request.app.state.quota.reserve_many(
            subject_type,
            client["quota_subject_id"],
            job_ids,
            int(client["daily_quota"]),
        )

    async def _quota_exceeded(request: Request) -> HTTPException:
        client = request.state.api_client
        status = await _quota_status(request, client)
        now = datetime.now(timezone.utc)
        tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        retry_after = max(1, int((tomorrow - now).total_seconds()))
        return HTTPException(
            status_code=429,
            detail=(
                f"Daily product fetch quota exceeded "
                f"({status['used']}/{status['limit']})"
            ),
            headers={
                "Retry-After": str(retry_after),
                "X-Quota-Limit": str(status["limit"]),
                "X-Quota-Remaining": "0",
                "X-Quota-Reset": tomorrow.isoformat(),
            },
        )

    @app.middleware("http")
    async def track_v1_usage(request: Request, call_next):
        path = request.url.path
        if (
            not path.startswith("/v1/")
            or path == "/v1/me"
            or path.startswith("/v1/usage")
            or path.startswith("/v1/history")
        ):
            return await call_next(request)
        started = time.perf_counter()
        response = None
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            client = getattr(request.state, "api_client", None)
            if client and client.get("client_id") != "anonymous" and client.get("auth_type") != "anonymous":
                user_id = client.get("user_id")
                client_id = client.get("client_id")
                try:
                    await request.app.state.api_store.record_event(
                        client_id=client_id,
                        user_id=user_id,
                        key_id=client.get("key_id"),
                        method=request.method,
                        path=path,
                        status=status,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        asin=response.headers.get("X-ASIN") if response is not None else None,
                        cache_hit=bool(response is not None and response.headers.get("X-Cache") == "HIT"),
                        marketplace=response.headers.get("X-Marketplace") if response is not None else None,
                    )
                except Exception:  # noqa: BLE001 - tracking must not break API responses
                    logger.exception("failed to record API usage")

    router = APIRouter(prefix="/v1", dependencies=[Depends(require_api_client)])

    @app.get("/", tags=["system"], summary="Service info")
    async def index():
        return {
            "name": "amazon-ae-mvp",
            "version": "0.1.0",
            "docs": "/docs",
            "redoc": "/redoc",
            "openapi": "/openapi.json",
            "architecture": "/architecture",
            "admin_ui": settings.admin_ui_url,
            "admin_api": "/admin/api/overview",
            "public_api_docs": "/public-api-guide",
            "health": "/healthz",
            "description": "One page fetch: selected variant + variant option labels/swatches.",
        }

    @app.get("/architecture", include_in_schema=False)
    async def architecture_page():
        path = Path(__file__).resolve().parents[1] / "docs" / "architecture.html"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Architecture page not found")
        return FileResponse(path, media_type="text/html")

    @app.get("/api-guide", include_in_schema=False)
    async def api_guide():
        path = Path(__file__).resolve().parents[1] / "docs" / "API.md"
        if not path.exists():
            raise HTTPException(status_code=404, detail="API guide not found")
        return FileResponse(path, media_type="text/markdown")

    @app.get("/public-api-guide", include_in_schema=False)
    async def public_api_guide():
        path = Path(__file__).resolve().parents[1] / "docs" / "PUBLIC_API.md"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Public API guide not found")
        return FileResponse(path, media_type="text/markdown")

    @app.get("/healthz", tags=["system"], response_model=HealthResponse, summary="Health and runtime stats")
    async def healthz(request: Request):
        return {
            "status": "ok",
            "backend": request.app.state.settings.fetch_backend,
            "cache_entries": await request.app.state.cache.count(),
            "stats": request.app.state.stats.snapshot(),
            "egresses": request.app.state.fetcher.snapshot(),
        }

    @router.get("/me", tags=["account"], summary="Current user/client and quota")
    async def me(request: Request):
        client = request.state.api_client
        if client.get("auth_type") == "anonymous":
            raise HTTPException(status_code=401, detail="Authentication required")
        store = request.app.state.api_store
        if client.get("user_id"):
            user = await request.app.state.auth_store.get_user(client["user_id"])
            if user is None:
                raise HTTPException(status_code=401, detail="User not found")
            quota = await _quota_status(request, client)
            return {
                "client_id": None,
                "user_id": user["id"],
                "name": user["name"],
                "email": user["email"],
                "role": user["role"],
                "daily_quota": user["daily_quota"],
                "used_today": quota["used"],
                "fetches_used_today": quota["used"],
                "fetches_reserved": quota["reserved"],
                "fetch_limit": quota["limit"],
                "fetches_remaining": quota["remaining"],
                "requests_today": await store.count_events_today_user(user["id"]),
                "usage_today": await store.usage_summary_user(user["id"], 1),
                "usage_7d": await store.usage_summary_user(user["id"], 7),
            }
        quota = await _quota_status(request, client)
        return {
            "client_id": client["client_id"],
            "user_id": None,
            "name": client["name"],
            "key_prefix": client.get("key_prefix"),
            "daily_quota": client["daily_quota"],
            "used_today": quota["used"],
            "fetches_used_today": quota["used"],
            "fetches_reserved": quota["reserved"],
            "fetch_limit": quota["limit"],
            "fetches_remaining": quota["remaining"],
            "requests_today": await store.count_events_today(client["client_id"]),
            "usage_today": await store.usage_summary(client["client_id"], 1),
            "usage_7d": await store.usage_summary(client["client_id"], 7),
        }

    @router.get("/usage", tags=["account"], summary="Current user/client usage and recent requests")
    async def my_usage(
        request: Request,
        days: int = Query(default=7, ge=1, le=90),
    ):
        client = request.state.api_client
        if client.get("auth_type") == "anonymous":
            raise HTTPException(status_code=401, detail="Authentication required")
        store = request.app.state.api_store
        quota = await _quota_status(request, client)
        if client.get("user_id"):
            return {
                "client_id": None,
                "user_id": client["user_id"],
                "name": client["name"],
                "daily_quota": client["daily_quota"],
                "used_today": quota["used"],
                "fetches_used_today": quota["used"],
                "fetches_reserved": quota["reserved"],
                "fetch_limit": quota["limit"],
                "fetches_remaining": quota["remaining"],
                "requests_today": await store.count_events_today_user(client["user_id"]),
                "summary": await store.usage_summary_user(client["user_id"], days),
                "recent": await store.recent_events_user(client["user_id"], 50),
            }
        return {
            "client_id": client["client_id"],
            "user_id": None,
            "name": client["name"],
            "daily_quota": client["daily_quota"],
            "used_today": quota["used"],
            "fetches_used_today": quota["used"],
            "fetches_reserved": quota["reserved"],
            "fetch_limit": quota["limit"],
            "fetches_remaining": quota["remaining"],
            "requests_today": await store.count_events_today(client["client_id"]),
            "summary": await store.usage_summary(client["client_id"], days),
            "recent": await store.recent_events(client["client_id"], 50),
        }

    @router.get("/usage/series", tags=["account"], summary="Usage timeseries for charts")
    async def my_usage_series(
        request: Request,
        bucket: str = Query(default="hour", pattern="^(hour|day|month)$"),
    ):
        client = request.state.api_client
        if not client.get("user_id"):
            raise HTTPException(status_code=401, detail="JWT user required")
        return await request.app.state.api_store.usage_series(bucket=bucket, user_id=client["user_id"])

    @router.get("/history", tags=["account"], summary="Recent API request history")
    async def my_history(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
    ):
        client = request.state.api_client
        if not client.get("user_id"):
            raise HTTPException(status_code=401, detail="JWT user required")
        return {"events": await request.app.state.api_store.recent_events_user(client["user_id"], limit)}

    @router.get(
        "/egresses",
        tags=["system"],
        response_model=EgressListResponse,
        summary="List egress health, cooldown and request counts",
    )
    async def egresses(request: Request):
        return {"egresses": request.app.state.fetcher.snapshot()}

    @router.post(
        "/products/resolve",
        tags=["products"],
        response_model=ProductResponse,
        summary="Resolve an Amazon.ae product/variant URL",
        description=(
            "Validates the URL, extracts the ASIN, and fetches exactly one product page. "
            "Returns 200 when the fetch finishes within `wait_ms`; otherwise returns "
            "202 with a `job_id` that can be polled via `/v1/jobs/{job_id}`.\n\n"
            "Set `wait_ms=0` to always return a job immediately. "
            "`enrich_variants=true` fills per-variant prices with one fetch per variant "
            f"(max {settings.variant_enrichment_max})."
        ),
        responses={
            200: {"description": "Product resolved (cache hit or fresh fetch)."},
            202: {"model": JobView, "description": "Fetch still running; poll the job."},
            422: {"description": "Invalid or unsupported URL."},
            502: {"description": "Amazon returned an unparseable/upstream error."},
            503: {"description": "All egresses are blocked/cooling; see Retry-After."},
            504: {"description": "Upstream fetch timed out."},
        },
    )
    async def resolve_product(
        payload: ResolveRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        client = request.state.api_client
        if idempotency_key and len(idempotency_key) > 200:
            raise HTTPException(status_code=422, detail="Idempotency-Key is too long")
        scope = _idem_scope(client, "resolve")
        idem = await request.app.state.idempotency.begin(scope, idempotency_key)
        if idem.state == "completed":
            return JSONResponse(
                status_code=idem.status_code or 200,
                content=idem.body or {},
            )
        if idem.state == "in_progress":
            raise HTTPException(
                status_code=409,
                detail="Request with this Idempotency-Key is already in progress",
                headers={"Retry-After": "1"},
            )

        async def run() -> tuple[int, dict[str, Any], dict[str, str]]:
            parsed = parse_amazon_url(payload.url)
            service: ProductService = request.app.state.service
            stats: Stats = request.app.state.stats

            if not payload.refresh:
                cached = await service.get_cached(parsed)
                if cached is not None and (
                    not payload.enrich_variants or cached.enrichment != "none"
                ):
                    stats.cache_hits += 1
                    return (
                        200,
                        _product_json(cached),
                        {
                            "X-Cache": "HIT",
                            "X-ASIN": cached.requested_asin,
                            "X-Marketplace": parsed.marketplace,
                        },
                    )

            job_id = uuid.uuid4().hex
            reserved = False
            if client.get("quota_subject_type"):
                reserved = await _reserve_quota(request, [job_id])
                if not reserved:
                    error = await _quota_exceeded(request)
                    raise error
            job_store = request.app.state.job_store
            spec = JobSpec(
                job_id=job_id,
                url=str(payload.url),
                marketplace=parsed.marketplace,
                asin=parsed.asin,
                refresh=payload.refresh,
                enrich_variants=payload.enrich_variants,
                owner_user_id=client.get("user_id"),
                owner_client_id=(
                    client.get("client_id")
                    if client.get("auth_type") != "anonymous"
                    else None
                ),
                quota_reserved=reserved,
                max_attempts=request.app.state.settings.job_max_attempts,
            )
            try:
                await job_store.create_jobs([spec])
                await request.app.state.jobs.enqueue([job_id])
            except Exception:
                if reserved:
                    await request.app.state.quota.release(job_id)
                raise

            wait_ms = payload.wait_ms
            if wait_ms is None:
                wait_ms = request.app.state.settings.wait_ms_default
            wait_ms = min(wait_ms, request.app.state.settings.wait_ms_max)

            job = await _wait_for_job(request, job_id, wait_ms)
            if job is None:
                raise HTTPException(status_code=500, detail="Job disappeared")
            if job["status"] == "succeeded":
                result = job.get("result") or {}
                return (
                    200,
                    result,
                    {
                        "X-Cache": "MISS",
                        "X-ASIN": result.get("requested_asin") or parsed.asin,
                        "X-Marketplace": job.get("marketplace") or parsed.marketplace,
                    },
                )
            if job["status"] in {"failed", "dead", "cancelled"}:
                raise _job_error(job)

            return 202, _job_payload(job), {
                "Location": f"/v1/jobs/{job_id}",
                "X-Marketplace": job.get("marketplace") or parsed.marketplace,
            }

        try:
            status_code, body, headers = await run()
        except Exception:
            await request.app.state.idempotency.release(scope, idempotency_key)
            raise
        await request.app.state.idempotency.save(
            scope, idempotency_key, status_code, body
        )
        return JSONResponse(status_code=status_code, content=body, headers=headers)

    @router.get("/jobs", tags=["jobs"], summary="List the current user's jobs")
    async def list_my_jobs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        client = request.state.api_client
        result = await request.app.state.job_store.list_jobs(
            owner_user_id=client.get("user_id"),
            owner_client_id=client.get("client_id") if not client.get("user_id") else None,
            limit=limit,
            offset=offset,
        )
        return {
            "jobs": [_job_payload(job) for job in result["jobs"]],
            "total": result["total"],
        }

    @router.get(
        "/jobs/{job_id}",
        tags=["jobs"],
        response_model=JobView,
        summary="Get a fetch job",
        responses={404: {"description": "Job not found or purged."}},
    )
    async def get_job(job_id: str, request: Request):
        job = await request.app.state.job_store.get(job_id)
        if job is None or not job_owned_by(job, request.state.api_client):
            raise HTTPException(status_code=404, detail="Job not found")
        return _job_payload(job)

    @router.get(
        "/products/{asin}",
        tags=["products"],
        response_model=ProductResponse,
        summary="Get a cached product by ASIN",
        responses={404: {"description": "Product is not in the cache."}},
    )
    async def get_product(
        asin: str,
        request: Request,
        marketplace: str = Query(default="amazon.ae"),
    ):
        market = MARKETPLACES.get(marketplace)
        if market is None:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported marketplace '{marketplace}'.",
            )
        parsed = parse_amazon_url(market.product_url(asin))
        cached = await request.app.state.service.get_cached(parsed)
        if cached is None:
            raise HTTPException(status_code=404, detail="Product is not in cache")
        request.app.state.stats.cache_hits += 1
        return JSONResponse(
            status_code=200,
            content=_product_json(cached),
            headers={
                "X-Cache": "HIT",
                "X-ASIN": cached.requested_asin,
                "X-Marketplace": parsed.marketplace,
            },
        )

    @router.post(
        "/products/import",
        tags=["products"],
        status_code=202,
        response_model=ImportResponse,
        summary="Queue multiple product URLs",
        description="Validates and queues up to 50 Amazon.ae URLs. Poll each job via `/v1/jobs/{job_id}`.",
        responses={422: {"description": "One or more URLs are invalid/unsupported."}},
    )
    async def import_products(
        payload: ImportRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        client = request.state.api_client
        if idempotency_key and len(idempotency_key) > 200:
            raise HTTPException(status_code=422, detail="Idempotency-Key is too long")
        scope = _idem_scope(client, "import")
        idem = await request.app.state.idempotency.begin(scope, idempotency_key)
        if idem.state == "completed":
            return JSONResponse(
                status_code=idem.status_code or 202,
                content=idem.body or {},
            )
        if idem.state == "in_progress":
            raise HTTPException(
                status_code=409,
                detail="Request with this Idempotency-Key is already in progress",
                headers={"Retry-After": "1"},
            )

        async def run() -> dict[str, Any]:
            parsed_urls = [parse_amazon_url(url) for url in payload.urls]
            job_ids = [uuid.uuid4().hex for _ in parsed_urls]
            reserved = False
            if client.get("quota_subject_type"):
                reserved = await _reserve_quota(request, job_ids)
                if not reserved:
                    error = await _quota_exceeded(request)
                    raise error
            specs = [
                JobSpec(
                    job_id=job_id,
                    url=str(parsed.original_url),
                    marketplace=parsed.marketplace,
                    asin=parsed.asin,
                    refresh=payload.refresh,
                    owner_user_id=client.get("user_id"),
                    owner_client_id=(
                        client.get("client_id")
                        if client.get("auth_type") != "anonymous"
                        else None
                    ),
                    quota_reserved=reserved,
                    max_attempts=request.app.state.settings.job_max_attempts,
                )
                for job_id, parsed in zip(job_ids, parsed_urls)
            ]
            try:
                await request.app.state.job_store.create_jobs(specs)
                await request.app.state.jobs.enqueue(job_ids)
            except Exception:
                if reserved:
                    for job_id in job_ids:
                        await request.app.state.quota.release(job_id)
                raise
            return {
                "jobs": [
                    {
                        "job_id": spec.job_id,
                        "status": "queued",
                        "url": spec.url,
                        "asin": spec.asin,
                    }
                    for spec in specs
                ]
            }

        try:
            body = await run()
        except Exception:
            await request.app.state.idempotency.release(scope, idempotency_key)
            raise
        await request.app.state.idempotency.save(scope, idempotency_key, 202, body)
        return JSONResponse(status_code=202, content=body)

    app.include_router(auth_router)
    app.include_router(router)
    app.include_router(admin_router)
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    _settings = Settings()
    uvicorn.run("app.main:app", host=_settings.host, port=_settings.port, reload=False)
