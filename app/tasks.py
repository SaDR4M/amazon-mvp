from __future__ import annotations

import os

from celery.signals import worker_process_shutdown
from celery.exceptions import MaxRetriesExceededError

from app.celery_app import celery_app, settings
from app.services.job_executor import JobRetry
from app.worker import runtime


# The runtime is initialized lazily on the first task. Doing work in
# worker_process_init blocks Celery's fork "UP" handshake (exit-IP discovery
# can take many seconds), so the parent kills the child with SIGKILL.


@worker_process_shutdown.connect
def shutdown_worker_process(**_kwargs) -> None:
    runtime.stop()


@celery_app.task(
    bind=True,
    name="app.tasks.resolve_product",
    max_retries=settings.celery_task_max_retries,
)
def resolve_product(self, job_id: str) -> dict:
    worker_id = f"{self.request.hostname or 'celery'}:{os.getpid()}"
    try:
        return runtime.execute(job_id, worker_id)
    except JobRetry as exc:
        try:
            raise self.retry(exc=exc, countdown=exc.countdown)
        except MaxRetriesExceededError:
            return {"job_id": job_id, "status": "dead"}


@celery_app.task(name="app.tasks.sweep_jobs")
def sweep_jobs() -> dict:
    return runtime.sweep()
