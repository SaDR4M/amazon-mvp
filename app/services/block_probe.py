from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.converters import as_iso
from app.db.engine import Database
from app.db.models import BlockProbeAttempt, BlockProbeRun


class BlockProbeStore:
    """Read-only view of block-probe results stored in PostgreSQL."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(BlockProbeRun)
                    .order_by(BlockProbeRun.started_at.desc())
                    .limit(limit)
                )
            ).all()
            return [self._run_view(row) for row in rows]

    async def attempts(self, run_id: str) -> list[dict[str, Any]]:
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(BlockProbeAttempt)
                    .where(BlockProbeAttempt.run_id == run_id)
                    .order_by(BlockProbeAttempt.seq.asc())
                )
            ).all()
            return [self._attempt_view(row) for row in rows]

    async def snapshot(self, limit: int = 20, attempts_limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(BlockProbeRun)
                    .options(selectinload(BlockProbeRun.attempts))
                    .order_by(BlockProbeRun.started_at.desc())
                    .limit(limit)
                )
            ).all()
        return [
            {
                "run": self._run_view(run),
                "attempts": [
                    self._attempt_view(attempt)
                    for attempt in sorted(run.attempts, key=lambda item: item.seq)[-attempts_limit:]
                ],
            }
            for run in rows
        ]

    def _run_view(self, run: BlockProbeRun) -> dict[str, Any]:
        return {
            "id": run.id,
            "egress": run.egress,
            "proxy_display": run.proxy_display,
            "started_at": as_iso(run.started_at),
            "finished_at": as_iso(run.finished_at),
            "interval_s": run.interval_s,
            "max_requests": run.max_requests,
            "urls_json": run.urls_json,
            "phase": run.phase,
            "status": run.status,
            "attempts_before_block": run.attempts_before_block,
            "successes_before_block": run.successes_before_block,
            "first_block_at": as_iso(run.first_block_at),
            "released_at": as_iso(run.released_at),
            "block_duration_s": run.block_duration_s,
            "block_reason": run.block_reason,
            "last_error": run.last_error,
            "exit_ip_start": run.exit_ip_start,
            "exit_ip_end": run.exit_ip_end,
            "marketplace": run.marketplace,
        }

    def _attempt_view(self, attempt: BlockProbeAttempt) -> dict[str, Any]:
        return {
            "seq": attempt.seq,
            "phase": attempt.phase,
            "started_at": as_iso(attempt.started_at),
            "asin": attempt.asin,
            "url": attempt.url,
            "http_status": attempt.http_status,
            "latency_ms": attempt.latency_ms,
            "transfer_bytes": attempt.transfer_bytes,
            "body_bytes": attempt.body_bytes,
            "classification": attempt.classification,
            "reason": attempt.reason,
        }
