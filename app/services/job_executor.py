from __future__ import annotations

import asyncio
import logging
import random
from datetime import timedelta
from typing import Any

from app.config import Settings
from app.db.converters import utcnow
from app.errors import (
    AllEgressesBlockedError,
    AppError,
    BlockedError,
    EgressBudgetExceededError,
    UpstreamError,
    UpstreamTimeoutError,
)
from app.services.job_store import JobStore
from app.services.product import ProductService
from app.services.quota import QuotaService

logger = logging.getLogger(__name__)

RETRYABLE_ERRORS = (
    UpstreamError,
    UpstreamTimeoutError,
    BlockedError,
    AllEgressesBlockedError,
    EgressBudgetExceededError,
)


class JobRetry(Exception):
    def __init__(self, message: str, countdown: int) -> None:
        super().__init__(message)
        self.countdown = countdown


class JobExecutor:
    """Executes one persisted job with retry and quota handling."""

    def __init__(
        self,
        service: ProductService,
        job_store: JobStore,
        quota: QuotaService,
        settings: Settings,
    ) -> None:
        self.service = service
        self.job_store = job_store
        self.quota = quota
        self.settings = settings

    async def execute(self, job_id: str, worker_id: str) -> dict[str, Any]:
        job = await self.job_store.claim(
            job_id, worker_id, self.settings.job_lease_seconds
        )
        if job is None:
            return {"job_id": job_id, "status": "skipped"}
        attempt = int(job["attempts"])
        if attempt > int(job["max_attempts"]):
            await self._release(job)
            error = {
                "code": "MAX_ATTEMPTS",
                "message": "Maximum attempts exceeded",
                "status_code": 500,
                "retry_after": None,
            }
            await self.job_store.mark_failed(job_id, error, attempt, dead=True)
            return {"job_id": job_id, "status": "dead"}

        try:
            product = await self.service.resolve(
                job["url"],
                refresh=bool(job["refresh"]),
                enrich_variants=bool(job.get("enrich_variants")),
            )
            if job["quota_reserved"]:
                try:
                    await self.quota.consume(job_id)
                except Exception:  # noqa: BLE001 - product was fetched successfully
                    logger.exception("quota consume failed for job=%s", job_id)
            await self.job_store.mark_succeeded(
                job_id, product.model_dump(mode="json"), attempt
            )
            return {"job_id": job_id, "status": "succeeded"}
        except asyncio.CancelledError:
            await self.job_store.mark_retrying(
                job_id,
                {
                    "code": "CANCELLED",
                    "message": "Worker stopped before completion",
                    "status_code": 503,
                    "retry_after": None,
                },
                attempt,
                utcnow() + timedelta(seconds=30),
            )
            raise
        except AppError as exc:
            return await self._handle_failure(job, attempt, exc)
        except Exception as exc:  # noqa: BLE001 - persisted job must not vanish
            logger.exception("unexpected job failure job=%s", job_id)
            return await self._handle_failure(
                job,
                attempt,
                AppError(str(exc)[:500]),
            )

    async def _handle_failure(
        self, job: dict[str, Any], attempt: int, exc: AppError
    ) -> dict[str, Any]:
        error = {
            "code": exc.code,
            "message": exc.message,
            "status_code": exc.status_code,
            "retry_after": exc.retry_after,
        }
        retryable = isinstance(exc, RETRYABLE_ERRORS)
        job_id = job["job_id"]
        if retryable and attempt < int(job["max_attempts"]):
            if exc.retry_after:
                # Never retry before the shared pacing/cooldown gate opens.
                countdown = min(900, int(exc.retry_after) + random.randint(1, 5))
            else:
                base = min(60, 5 * (2 ** max(0, attempt - 1)))
                countdown = int(base * random.uniform(0.9, 1.1))
            await self.job_store.mark_retrying(
                job_id, error, attempt, utcnow() + timedelta(seconds=countdown)
            )
            raise JobRetry(exc.message, max(1, countdown)) from exc

        await self._release(job)
        await self.job_store.mark_failed(job_id, error, attempt, dead=retryable)
        return {"job_id": job_id, "status": "dead" if retryable else "failed"}

    async def _release(self, job: dict[str, Any]) -> None:
        if not job.get("quota_reserved"):
            return
        try:
            await self.quota.release(job["job_id"])
        except Exception:  # noqa: BLE001 - preserve the job failure
            logger.exception("quota release failed for job=%s", job["job_id"])
