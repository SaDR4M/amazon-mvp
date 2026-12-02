from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.config import Settings
from app.services.job_executor import JobExecutor, JobRetry
from app.services.job_store import JobStore

logger = logging.getLogger(__name__)


class CeleryDispatcher:
    def __init__(self, job_store: JobStore, settings: Settings) -> None:
        self.job_store = job_store
        self.settings = settings

    async def enqueue(self, job_ids: list[str]) -> None:
        from app.celery_app import celery_app

        for job_id in job_ids:
            try:
                result = await asyncio.to_thread(
                    celery_app.send_task,
                    "app.tasks.resolve_product",
                    args=[job_id],
                    task_id=job_id,
                    queue="resolve",
                )
                await self.job_store.mark_enqueued(job_id, result.id)
            except Exception:  # noqa: BLE001 - sweeper will retry enqueue
                logger.exception("failed to enqueue job=%s", job_id)

    async def sweep(self) -> dict[str, Any]:
        from app.celery_app import celery_app

        result = await asyncio.to_thread(
            celery_app.send_task,
            "app.tasks.sweep_jobs",
            queue="maintenance",
        )
        return {"queued": True, "task_id": result.id}

    async def close(self) -> None:
        return None


class InlineDispatcher:
    """Runs the same persistent job pipeline in-process for development/tests."""

    def __init__(self, executor: JobExecutor, job_store: JobStore) -> None:
        self.executor = executor
        self.job_store = job_store
        self._tasks: set[asyncio.Task[Any]] = set()

    async def enqueue(self, job_ids: list[str]) -> None:
        for job_id in job_ids:
            await self.job_store.mark_enqueued(job_id, "inline")
            task = asyncio.create_task(self._run(job_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _run(self, job_id: str) -> None:
        try:
            await self.executor.execute(job_id, "inline")
        except JobRetry as exc:
            await asyncio.sleep(exc.countdown)
            await self._run(job_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background job must not break API
            logger.exception("inline job failed job=%s", job_id)

    async def sweep(self) -> dict[str, Any]:
        return {"queued": False, "detail": "inline mode has no background sweeper"}

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
