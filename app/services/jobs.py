from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.errors import AppError
from app.models import ProductResponse
from app.services.product import ProductService
from app.services.quota import QuotaService
from app.services.stats import Stats

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    id: str
    url: str
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    result: ProductResponse | None = None
    error: dict[str, Any] | None = None
    exception: Exception | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    owner_user_id: str | None = None
    owner_client_id: str | None = None
    quota_reserved: bool = False

    def view(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "status": self.status,
            "url": self.url,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
        }


class JobManager:
    def __init__(
        self,
        service: ProductService,
        stats: Stats,
        settings: Settings,
        quota: QuotaService,
    ) -> None:
        self.service = service
        self.stats = stats
        self.settings = settings
        self.quota = quota
        self._jobs: dict[str, Job] = {}
        self._tasks: set[asyncio.Task] = set()

    def submit(
        self,
        url: str,
        refresh: bool = False,
        *,
        job_id: str | None = None,
        owner_user_id: str | None = None,
        owner_client_id: str | None = None,
        quota_reserved: bool = False,
    ) -> Job:
        job = Job(
            id=job_id or uuid.uuid4().hex,
            url=url,
            owner_user_id=owner_user_id,
            owner_client_id=owner_client_id,
            quota_reserved=quota_reserved,
        )
        self._jobs[job.id] = job
        self.stats.jobs_created += 1
        task = asyncio.create_task(self._run(job, refresh=refresh))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def _consume_quota(self, job: Job) -> None:
        if not job.quota_reserved:
            return
        try:
            await self.quota.consume(job.id)
        except Exception:  # noqa: BLE001 - a fetched product is still successful
            logger.exception("failed to consume quota reservation for job=%s", job.id)

    async def _release_quota(self, job: Job) -> None:
        if not job.quota_reserved:
            return
        try:
            await self.quota.release(job.id)
        except Exception:  # noqa: BLE001 - preserve the original job failure
            logger.exception("failed to release quota reservation for job=%s", job.id)

    async def _run(self, job: Job, refresh: bool) -> None:
        job.status = "running"
        job.started_at = _now()
        try:
            job.result = await self.service.resolve(job.url, refresh=refresh)
            await self._consume_quota(job)
            job.status = "succeeded"
            self.stats.jobs_succeeded += 1
        except asyncio.CancelledError:
            await self._release_quota(job)
            raise
        except AppError as exc:
            await self._release_quota(job)
            job.status = "failed"
            job.exception = exc
            job.error = {
                "code": exc.code,
                "message": exc.message,
                "retry_after": exc.retry_after,
            }
            self.stats.jobs_failed += 1
        except Exception as exc:  # noqa: BLE001 - keep the job API stable
            await self._release_quota(job)
            job.status = "failed"
            job.exception = exc
            job.error = {
                "code": "INTERNAL_ERROR",
                "message": str(exc)[:500],
                "retry_after": None,
            }
            self.stats.jobs_failed += 1
        finally:
            job.finished_at = _now()
            job.done.set()
            self._purge_old()

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    @staticmethod
    def owned_by(job: Job, client: dict) -> bool:
        if client.get("role") == "admin":
            return True
        if job.owner_user_id:
            return job.owner_user_id == client.get("user_id")
        if job.owner_client_id:
            return job.owner_client_id == client.get("client_id")
        return True

    def _purge_old(self) -> None:
        cutoff = time.time() - self.settings.job_retention_seconds
        for job_id, job in list(self._jobs.items()):
            if job.status in {"succeeded", "failed"}:
                try:
                    created = datetime.fromisoformat(job.created_at).timestamp()
                except ValueError:
                    created = time.time()
                if created < cutoff:
                    self._jobs.pop(job_id, None)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
