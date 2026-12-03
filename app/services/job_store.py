from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from app.db.converters import as_iso, utcnow
from app.db.engine import Database
from app.db.models import JobAttempt, JobRecord

FINAL_STATUSES = {"succeeded", "failed", "dead", "cancelled"}


@dataclass
class JobSpec:
    job_id: str
    url: str
    marketplace: str
    asin: str
    refresh: bool
    enrich_variants: bool = False
    owner_user_id: str | None = None
    owner_client_id: str | None = None
    quota_reserved: bool = False
    max_attempts: int = 3


class JobStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_jobs(self, specs: list[JobSpec]) -> None:
        if not specs:
            return
        now = utcnow()
        async with self.db.session() as session:
            for spec in specs:
                session.add(
                    JobRecord(
                        id=spec.job_id,
                        url=spec.url,
                        marketplace=spec.marketplace,
                        asin=spec.asin,
                        refresh=spec.refresh,
                        enrich_variants=spec.enrich_variants,
                        status="queued",
                        attempts=0,
                        max_attempts=max(1, spec.max_attempts),
                        owner_user_id=spec.owner_user_id,
                        owner_client_id=spec.owner_client_id,
                        quota_reserved=spec.quota_reserved,
                        created_at=now,
                        updated_at=now,
                    )
                )
            await session.commit()

    async def get(self, job_id: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            record = await session.get(JobRecord, job_id)
            return self._view(record) if record else None

    async def get_with_attempts(self, job_id: str) -> dict[str, Any] | None:
        async with self.db.session() as session:
            record = await session.get(JobRecord, job_id)
            if record is None:
                return None
            attempts = (
                await session.scalars(
                    select(JobAttempt)
                    .where(JobAttempt.job_id == job_id)
                    .order_by(JobAttempt.attempt.asc())
                )
            ).all()
            view = self._view(record)
            view["attempts_history"] = [self._attempt_view(item) for item in attempts]
            return view

    async def list_jobs(
        self,
        *,
        status: str | None = None,
        owner_user_id: str | None = None,
        owner_client_id: str | None = None,
        marketplace: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        filters = []
        if status:
            filters.append(JobRecord.status == status)
        if owner_user_id:
            filters.append(JobRecord.owner_user_id == owner_user_id)
        if owner_client_id:
            filters.append(JobRecord.owner_client_id == owner_client_id)
        if marketplace:
            filters.append(JobRecord.marketplace == marketplace)
        async with self.db.session() as session:
            query = select(JobRecord).order_by(JobRecord.created_at.desc())
            count_query = select(func.count()).select_from(JobRecord)
            if filters:
                query = query.where(*filters)
                count_query = count_query.where(*filters)
            total = int(await session.scalar(count_query) or 0)
            records = (
                await session.scalars(query.offset(offset).limit(limit))
            ).all()
            return {
                "jobs": [self._view(record, include_result=False) for record in records],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    async def list_attempts(self, job_id: str) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            attempts = (
                await session.scalars(
                    select(JobAttempt)
                    .where(JobAttempt.job_id == job_id)
                    .order_by(JobAttempt.attempt.asc())
                )
            ).all()
            return [self._attempt_view(item) for item in attempts]

    async def claim(
        self, job_id: str, worker_id: str, lease_seconds: int
    ) -> dict[str, Any] | None:
        now = utcnow()
        async with self.db.session() as session:
            record = await session.scalar(
                select(JobRecord).where(JobRecord.id == job_id).with_for_update()
            )
            if record is None or record.status in FINAL_STATUSES:
                return None
            if record.status == "running" and record.locked_until and record.locked_until > now:
                return None
            record.status = "running"
            record.attempts += 1
            record.started_at = record.started_at or now
            record.locked_until = now + timedelta(seconds=max(30, lease_seconds))
            record.locked_by = worker_id
            record.next_attempt_at = None
            record.updated_at = now
            session.add(
                JobAttempt(
                    job_id=job_id,
                    attempt=record.attempts,
                    status="running",
                    worker_id=worker_id,
                    started_at=now,
                )
            )
            await session.commit()
            return self._view(record)

    async def mark_enqueued(self, job_id: str, task_id: str | None) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == job_id)
                .values(
                    celery_task_id=task_id,
                    enqueued_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            await session.commit()

    async def mark_succeeded(
        self, job_id: str, result: dict[str, Any], attempt: int
    ) -> None:
        now = utcnow()
        async with self.db.session() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == job_id)
                .values(
                    status="succeeded",
                    result=result,
                    error=None,
                    finished_at=now,
                    locked_until=None,
                    locked_by=None,
                    next_attempt_at=None,
                    updated_at=now,
                )
            )
            await self._finish_attempt(session, job_id, attempt, "succeeded", None)
            await session.commit()

    async def mark_retrying(
        self,
        job_id: str,
        error: dict[str, Any],
        attempt: int,
        next_attempt_at: datetime,
    ) -> None:
        now = utcnow()
        async with self.db.session() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == job_id)
                .values(
                    status="retrying",
                    error=error,
                    next_attempt_at=next_attempt_at,
                    enqueued_at=now,
                    locked_until=None,
                    locked_by=None,
                    updated_at=now,
                )
            )
            await self._finish_attempt(session, job_id, attempt, "retrying", error)
            await session.commit()

    async def mark_failed(
        self,
        job_id: str,
        error: dict[str, Any],
        attempt: int,
        *,
        dead: bool,
    ) -> None:
        now = utcnow()
        async with self.db.session() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == job_id)
                .values(
                    status="dead" if dead else "failed",
                    error=error,
                    finished_at=now,
                    locked_until=None,
                    locked_by=None,
                    next_attempt_at=None,
                    updated_at=now,
                )
            )
            await self._finish_attempt(
                session, job_id, attempt, "dead" if dead else "failed", error
            )
            await session.commit()

    async def requeue(self, job_id: str, *, reset_attempts: bool = False) -> bool:
        values = {
            "status": "queued",
            "error": None,
            "result": None,
            "enqueued_at": None,
            "celery_task_id": None,
            "locked_until": None,
            "locked_by": None,
            "next_attempt_at": None,
            "finished_at": None,
            "updated_at": utcnow(),
        }
        if reset_attempts:
            values["attempts"] = 0
            values["started_at"] = None
        async with self.db.session() as session:
            result = await session.execute(
                update(JobRecord)
                .where(
                    JobRecord.id == job_id,
                    JobRecord.status.not_in(("succeeded", "running")),
                )
                .values(**values)
            )
            await session.commit()
            return result.rowcount > 0

    async def set_quota_reserved(self, job_id: str, reserved: bool) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == job_id)
                .values(quota_reserved=reserved, updated_at=utcnow())
            )
            await session.commit()

    async def cancel(self, job_id: str) -> bool:
        async with self.db.session() as session:
            result = await session.execute(
                update(JobRecord)
                .where(
                    JobRecord.id == job_id,
                    JobRecord.status.in_(("queued", "retrying")),
                )
                .values(
                    status="cancelled",
                    finished_at=utcnow(),
                    updated_at=utcnow(),
                    locked_until=None,
                    locked_by=None,
                )
            )
            await session.commit()
            return result.rowcount > 0

    async def expired_running(self, now: datetime | None = None) -> list[dict[str, Any]]:
        now = now or utcnow()
        async with self.db.session() as session:
            records = (
                await session.scalars(
                    select(JobRecord).where(
                        JobRecord.status == "running",
                        JobRecord.locked_until.is_not(None),
                        JobRecord.locked_until < now,
                    )
                )
            ).all()
            return [self._view(record, include_result=False) for record in records]

    async def queued_for_dispatch(
        self, stale_before: datetime, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        now = now or utcnow()
        async with self.db.session() as session:
            records = (
                await session.scalars(
                    select(JobRecord)
                    .where(
                        JobRecord.status.in_(("queued", "retrying")),
                        (JobRecord.next_attempt_at.is_(None))
                        | (JobRecord.next_attempt_at <= now),
                        (JobRecord.enqueued_at.is_(None))
                        | (JobRecord.enqueued_at < stale_before),
                    )
                    .order_by(JobRecord.created_at.asc())
                    .limit(200)
                )
            ).all()
            return [self._view(record, include_result=False) for record in records]

    async def stats(self, owner_user_id: str | None = None) -> dict[str, int]:
        async with self.db.session() as session:
            query = select(JobRecord.status, func.count()).group_by(JobRecord.status)
            if owner_user_id:
                query = query.where(JobRecord.owner_user_id == owner_user_id)
            rows = (await session.execute(query)).all()
        return {status: int(count) for status, count in rows}

    async def _finish_attempt(
        self,
        session,
        job_id: str,
        attempt: int,
        status: str,
        error: dict[str, Any] | None,
    ) -> None:
        await session.execute(
            update(JobAttempt)
            .where(JobAttempt.job_id == job_id, JobAttempt.attempt == attempt)
            .values(
                status=status,
                finished_at=utcnow(),
                error_code=(error or {}).get("code"),
                error_message=(error or {}).get("message"),
            )
        )

    def _view(self, record: JobRecord, *, include_result: bool = True) -> dict[str, Any]:
        return {
            "job_id": record.id,
            "status": record.status,
            "url": record.url,
            "marketplace": record.marketplace,
            "asin": record.asin,
            "refresh": bool(record.refresh),
            "enrich_variants": bool(record.enrich_variants),
            "attempts": int(record.attempts),
            "max_attempts": int(record.max_attempts),
            "owner_user_id": record.owner_user_id,
            "owner_client_id": record.owner_client_id,
            "quota_reserved": bool(record.quota_reserved),
            "created_at": as_iso(record.created_at),
            "updated_at": as_iso(record.updated_at),
            "started_at": as_iso(record.started_at),
            "finished_at": as_iso(record.finished_at),
            "next_attempt_at": as_iso(record.next_attempt_at),
            "result": record.result if include_result else None,
            "error": record.error,
            "celery_task_id": record.celery_task_id,
        }

    def _attempt_view(self, attempt: JobAttempt) -> dict[str, Any]:
        return {
            "attempt": attempt.attempt,
            "status": attempt.status,
            "worker_id": attempt.worker_id,
            "started_at": as_iso(attempt.started_at),
            "finished_at": as_iso(attempt.finished_at),
            "error_code": attempt.error_code,
            "error_message": attempt.error_message,
        }


def job_owned_by(job: dict[str, Any], client: dict) -> bool:
    if client.get("role") == "admin":
        return True
    if job.get("owner_user_id"):
        return job["owner_user_id"] == client.get("user_id")
    if job.get("owner_client_id"):
        return job["owner_client_id"] == client.get("client_id")
    return True
