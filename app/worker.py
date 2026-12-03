from __future__ import annotations

import asyncio
import logging
import os
import threading
from datetime import timedelta
from typing import Any

from app.admin.config_store import ConfigStore
from app.celery_app import celery_app
from app.config import Settings
from app.db.converters import utcnow
from app.db.engine import Database
from app.fetchers.curl import CurlFetcher
from app.services.cache import ProductCache
from app.services.job_executor import JobExecutor
from app.services.job_store import JobStore
from app.services.product import ProductService
from app.services.quota import QuotaService
from app.services.redis_cache import RedisCache
from app.services.stats import Stats
from app.services.usage import UsageStore

logger = logging.getLogger(__name__)


class WorkerRuntime:
    """One async runtime per Celery worker process."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self.db: Database | None = None
        self.redis: RedisCache | None = None
        self.cache: ProductCache | None = None
        self.usage: UsageStore | None = None
        self.fetcher: CurlFetcher | None = None
        self.service: ProductService | None = None
        self.job_store: JobStore | None = None
        self.quota: QuotaService | None = None
        self.executor: JobExecutor | None = None

    def start(self) -> None:
        if self._started:
            return
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, name="worker-runtime", daemon=True
        )
        self._thread.start()
        self._call(self._initialize())
        self._started = True
        logger.info("worker runtime started")

    def _run_loop(self) -> None:
        assert self.loop is not None
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def _initialize(self) -> None:
        settings = self.settings
        self.db = Database(
            settings.sqlalchemy_url,
            echo=settings.db_echo,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        self.redis = RedisCache(
            settings.redis_url,
            prefix=settings.redis_key_prefix,
            enabled=settings.redis_enabled,
            socket_timeout=settings.redis_socket_timeout,
        )
        self.cache = ProductCache(self.db, self.redis)
        self.usage = UsageStore(self.db)
        self.job_store = JobStore(self.db)
        self.quota = QuotaService(
            self.db, reservation_ttl_seconds=settings.job_retention_seconds + 300
        )
        config_store = ConfigStore(
            settings.egress_config_path,
            allow_remote_proxy=settings.allow_remote_proxy,
        )
        self.fetcher = CurlFetcher(settings, config_store=config_store, usage=self.usage)
        await self.fetcher.initialize()
        # This runs lazily on the first task, after the Celery fork has already
        # signalled readiness, so discovery can take its time without the parent
        # killing the child.
        try:
            await asyncio.wait_for(self.fetcher.discover_exit_ips(), timeout=120)
        except Exception:  # noqa: BLE001 - keep the worker alive with port-based exits
            logger.exception("worker exit discovery failed")
        self.service = ProductService(
            self.fetcher, self.cache, Stats(), settings
        )
        self.executor = JobExecutor(
            self.service, self.job_store, self.quota, settings
        )

    def _call(self, coro, timeout: float | None = None):
        if self.loop is None:
            raise RuntimeError("worker runtime is not started")
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout=timeout)

    def execute(self, job_id: str, worker_id: str) -> dict[str, Any]:
        self.start()
        return self._call(
            self._execute(job_id, worker_id),
            timeout=self.settings.job_task_time_limit + 60,
        )

    async def _execute(self, job_id: str, worker_id: str) -> dict[str, Any]:
        assert self.executor is not None
        return await self.executor.execute(job_id, worker_id)

    def sweep(self) -> dict[str, Any]:
        self.start()
        return self._call(self._sweep(), timeout=120)

    async def _sweep(self) -> dict[str, Any]:
        assert self.job_store is not None
        assert self.quota is not None
        now = utcnow()
        requeued: list[str] = []
        killed: list[str] = []
        for job in await self.job_store.expired_running(now):
            if int(job["attempts"]) >= int(job["max_attempts"]):
                await self.quota.release(job["job_id"])
                await self.job_store.mark_failed(
                    job["job_id"],
                    {
                        "code": "LEASE_EXPIRED",
                        "message": "Worker lease expired after maximum attempts",
                        "status_code": 503,
                        "retry_after": None,
                    },
                    int(job["attempts"]),
                    dead=True,
                )
                killed.append(job["job_id"])
            elif await self.job_store.requeue(job["job_id"]):
                await self._enqueue(job["job_id"])
                requeued.append(job["job_id"])

        for job in await self.job_store.queued_for_dispatch(now - timedelta(seconds=30), now):
            await self._enqueue(job["job_id"])
            requeued.append(job["job_id"])

        await self.quota.cleanup_expired()
        return {"requeued": requeued, "dead": killed}

    async def _enqueue(self, job_id: str) -> None:
        assert self.job_store is not None
        try:
            result = await asyncio.to_thread(
                celery_app.send_task,
                "app.tasks.resolve_product",
                args=[job_id],
                task_id=job_id,
                queue="resolve",
            )
            await self.job_store.mark_enqueued(job_id, result.id)
        except Exception:  # noqa: BLE001 - sweeper retries again later
            logger.exception("failed to enqueue job=%s", job_id)

    async def _shutdown(self) -> None:
        if self.fetcher is not None:
            await self.fetcher.close()
        if self.cache is not None:
            await self.cache.close()
        if self.db is not None:
            await self.db.dispose()

    def stop(self) -> None:
        if not self._started:
            return
        try:
            self._call(self._shutdown(), timeout=30)
        finally:
            if self.loop is not None:
                self.loop.call_soon_threadsafe(self.loop.stop)
            if self._thread is not None:
                self._thread.join(timeout=10)
            self._started = False
            logger.info("worker runtime stopped")


_settings = Settings()
runtime = WorkerRuntime(_settings)
