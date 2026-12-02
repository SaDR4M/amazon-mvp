from __future__ import annotations

from celery import Celery

from app.config import Settings

settings = Settings()

celery_app = Celery(
    "amazon_ae",
    broker=settings.celery_broker_url,
    include=["app.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_backend=None,
    task_ignore_result=True,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_max_tasks_per_child=200,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": settings.celery_visibility_timeout},
    task_default_queue="resolve",
    task_routes={
        "app.tasks.resolve_product": {"queue": "resolve"},
        "app.tasks.sweep_jobs": {"queue": "maintenance"},
    },
    task_annotations={
        "app.tasks.resolve_product": {
            "time_limit": settings.job_task_time_limit,
            "soft_time_limit": settings.job_task_soft_time_limit,
            "max_retries": settings.celery_task_max_retries,
        }
    },
    beat_schedule={
        "sweep-stale-jobs": {
            "task": "app.tasks.sweep_jobs",
            "schedule": float(settings.job_sweep_interval_seconds),
        }
    },
)
