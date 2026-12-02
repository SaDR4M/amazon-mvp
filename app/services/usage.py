from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.converters import utcnow
from app.db.engine import Database
from app.db.models import EgressUsage, ExitStateRow


def _today() -> Any:
    return utcnow().date()


class UsageStore:
    """Daily egress usage counters and persisted exit state in PostgreSQL."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(self, egress: str, outcome: str, latency_ms: int | None = None) -> None:
        success = 1 if outcome == "success" else 0
        block = 1 if outcome == "blocked" else 0
        error = 1 if outcome in {"error", "timeout"} else 0
        day = _today()
        async with self.db.session() as session:
            statement = pg_insert(EgressUsage).values(
                day=day,
                egress=egress,
                requests=1,
                successes=success,
                blocks=block,
                errors=error,
                last_latency_ms=latency_ms,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[EgressUsage.day, EgressUsage.egress],
                set_={
                    "requests": EgressUsage.requests + 1,
                    "successes": EgressUsage.successes + success,
                    "blocks": EgressUsage.blocks + block,
                    "errors": EgressUsage.errors + error,
                    "last_latency_ms": func.coalesce(
                        statement.excluded.last_latency_ms, EgressUsage.last_latency_ms
                    ),
                },
            )
            await session.execute(statement)
            await session.commit()

    async def today(self, egress: str) -> dict[str, Any]:
        async with self.db.session() as session:
            row = await session.scalar(
                select(EgressUsage).where(
                    EgressUsage.day == _today(), EgressUsage.egress == egress
                )
            )
        if row is None:
            return {"requests": 0, "successes": 0, "blocks": 0, "errors": 0, "last_latency_ms": None}
        return {
            "requests": int(row.requests),
            "successes": int(row.successes),
            "blocks": int(row.blocks),
            "errors": int(row.errors),
            "last_latency_ms": row.last_latency_ms,
        }

    async def load_exit_state(self, key: str) -> dict[str, Any] | None:
        states = await self.load_exit_states([key])
        return states.get(key)

    async def load_exit_states(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        if not keys:
            return {}
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(ExitStateRow).where(ExitStateRow.key.in_(keys))
                )
            ).all()
        result = {}
        for row in rows:
            cooldown = row.cooldown_until.timestamp() if row.cooldown_until else 0.0
            next_allowed = row.next_allowed_at.timestamp() if row.next_allowed_at else 0.0
            result[row.key] = {
                "cooldown_until": float(cooldown or 0),
                "retired": bool(row.retired),
                "consecutive_blocks": int(row.consecutive_blocks or 0),
                "last_kind": row.last_kind,
                "last_error": row.last_error,
                "next_allowed_at": float(next_allowed or 0),
            }
        return result

    async def acquire_exit_slot(
        self,
        key: str,
        gap_seconds: float,
        *,
        cooldown_until: float = 0.0,
        retired: bool = False,
        last_kind: str | None = None,
        last_error: str | None = None,
    ) -> bool:
        """Atomically reserve the next fetch slot for an exit across processes."""
        now = utcnow()
        cooldown = (
            datetime.fromtimestamp(cooldown_until, tz=timezone.utc)
            if cooldown_until and cooldown_until > 0
            else None
        )
        next_slot = now + timedelta(seconds=max(0.0, gap_seconds))
        async with self.db.session() as session:
            await session.execute(
                pg_insert(ExitStateRow)
                .values(
                    key=key,
                    cooldown_until=cooldown,
                    retired=retired,
                    consecutive_blocks=0,
                    last_kind=last_kind,
                    last_error=last_error,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=[ExitStateRow.key])
            )
            result = await session.execute(
                update(ExitStateRow)
                .where(
                    ExitStateRow.key == key,
                    ExitStateRow.retired.is_(False),
                    or_(
                        ExitStateRow.cooldown_until.is_(None),
                        ExitStateRow.cooldown_until <= now,
                    ),
                    or_(
                        ExitStateRow.next_allowed_at.is_(None),
                        ExitStateRow.next_allowed_at <= now,
                    ),
                )
                .values(next_allowed_at=next_slot, updated_at=now)
            )
            await session.commit()
            return result.rowcount > 0

    async def save_exit_state(
        self,
        key: str,
        *,
        cooldown_until: float,
        retired: bool,
        consecutive_blocks: int,
        last_kind: str | None,
        last_error: str | None,
    ) -> None:
        cooldown = (
            datetime.fromtimestamp(cooldown_until, tz=timezone.utc)
            if cooldown_until and cooldown_until > 0
            else None
        )
        async with self.db.session() as session:
            statement = pg_insert(ExitStateRow).values(
                key=key,
                cooldown_until=cooldown,
                retired=retired,
                consecutive_blocks=consecutive_blocks,
                last_kind=last_kind,
                last_error=last_error,
                updated_at=utcnow(),
            )
            statement = statement.on_conflict_do_update(
                index_elements=[ExitStateRow.key],
                set_={
                    "cooldown_until": statement.excluded.cooldown_until,
                    "retired": statement.excluded.retired,
                    "consecutive_blocks": statement.excluded.consecutive_blocks,
                    "last_kind": statement.excluded.last_kind,
                    "last_error": statement.excluded.last_error,
                    "updated_at": statement.excluded.updated_at,
                },
            )
            await session.execute(statement)
            await session.commit()

    async def history(self, days: int = 7) -> list[dict[str, Any]]:
        days = max(1, min(days, 365))
        start = _today() - timedelta(days=days - 1)
        async with self.db.session() as session:
            rows = (
                await session.scalars(
                    select(EgressUsage)
                    .where(EgressUsage.day >= start)
                    .order_by(EgressUsage.day.desc(), EgressUsage.egress.asc())
                )
            ).all()
        return [
            {
                "day": row.day.isoformat(),
                "egress": row.egress,
                "requests": int(row.requests),
                "successes": int(row.successes),
                "blocks": int(row.blocks),
                "errors": int(row.errors),
                "last_latency_ms": row.last_latency_ms,
            }
            for row in rows
        ]

    async def summary(self, days: int = 7) -> dict[str, Any]:
        days = max(1, min(days, 365))
        start = _today() - timedelta(days=days - 1)
        async with self.db.session() as session:
            row = (
                await session.execute(
                    select(
                        func.coalesce(func.sum(EgressUsage.requests), 0),
                        func.coalesce(func.sum(EgressUsage.successes), 0),
                        func.coalesce(func.sum(EgressUsage.blocks), 0),
                        func.coalesce(func.sum(EgressUsage.errors), 0),
                    ).where(EgressUsage.day >= start)
                )
            ).one()
        requests = int(row[0] or 0)
        successes = int(row[1] or 0)
        return {
            "days": days,
            "requests": requests,
            "successes": successes,
            "blocks": int(row[2] or 0),
            "errors": int(row[3] or 0),
            "success_rate": round(successes / requests, 4) if requests else None,
        }

    async def close(self) -> None:
        return None
