from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select, update

from app.config import Settings
from app.db.converters import as_iso, utcnow
from app.db.engine import Database
from app.db.models import LoadProbeAttempt, LoadProbeRun
from app.errors import (
    AllEgressesBlockedError,
    BlockedError,
    EgressBudgetExceededError,
    ProductNotFoundError,
    UpstreamError,
    UpstreamTimeoutError,
)
from app.fetchers.base import Fetcher
from app.parser.amazon import parse_product
from app.parser.url import parse_amazon_url
from app.probe_pools import pool_counts, pool_for

logger = logging.getLogger(__name__)

LOAD_PROBE_KINDS = ("latency", "throughput")
RUNNING_STATUS = "running"
QUEUED_STATUS = "queued"
STOPPED_STATUS = "stopped"
TERMINAL_STATUSES = frozenset({"completed", "stopped", "error", "cancelled"})
API_RUNNER = "api"
DURABLE_RUNNER = "durable"


@dataclass
class ProbeOutcome:
    classification: str
    reason: str | None = None
    retry_after: int | None = None


def empty_marketplace_stats() -> dict[str, int]:
    return {"total": 0, "successes": 0, "blocks": 0, "errors": 0, "not_found": 0}


@dataclass
class RunState:
    run_id: str
    kind: str
    duration_s: int
    started_at: datetime
    started_monotonic: float
    requests_per_minute: int | None
    in_flight: int
    marketplace: str
    urls: list[str]
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    seq: int = 0
    total: int = 0
    successes: int = 0
    blocks: int = 0
    errors: int = 0
    not_found: int = 0
    latencies: list[int] = field(default_factory=list)
    last_error: str | None = None
    by_marketplace: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def deadline(self) -> float:
        return self.started_monotonic + self.duration_s


class LoadProbeStore:
    """Persistence for timed load-probe runs and their attempts."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_run(
        self,
        *,
        run_id: str,
        kind: str,
        duration_s: int,
        requests_per_minute: int | None,
        in_flight: int,
        runner: str = API_RUNNER,
        status: str = RUNNING_STATUS,
        requested_by: str | None = None,
        marketplace: str | None = None,
        urls: list[str] | None = None,
        by_marketplace: dict[str, dict[str, int]] | None = None,
    ) -> None:
        async with self.db.session() as session:
            session.add(
                LoadProbeRun(
                    id=run_id,
                    kind=kind,
                    status=status,
                    started_at=utcnow(),
                    duration_s=duration_s,
                    requests_per_minute=requests_per_minute,
                    in_flight=in_flight,
                    runner=runner,
                    requested_by=requested_by,
                    marketplace=marketplace,
                    urls=urls,
                    by_marketplace=by_marketplace,
                )
            )
            await session.commit()

    async def record_attempt(
        self,
        *,
        run_id: str,
        seq: int,
        started_at: datetime,
        asin: str | None,
        url: str,
        latency_ms: int,
        classification: str,
        reason: str | None,
        marketplace: str | None = None,
    ) -> None:
        async with self.db.session() as session:
            session.add(
                LoadProbeAttempt(
                    run_id=run_id,
                    seq=seq,
                    started_at=started_at,
                    asin=asin,
                    url=url,
                    latency_ms=latency_ms,
                    classification=classification,
                    reason=reason,
                    marketplace=marketplace,
                )
            )
            await session.commit()

    async def update_progress(
        self,
        run_id: str,
        *,
        total: int,
        successes: int,
        blocks: int,
        errors: int,
        not_found: int,
        avg_latency_ms: int | None,
        p50_latency_ms: int | None,
        p95_latency_ms: int | None,
        min_latency_ms: int | None,
        max_latency_ms: int | None,
        last_error: str | None,
        by_marketplace: dict[str, dict[str, int]] | None = None,
    ) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id == run_id)
                .values(
                    total_requests=total,
                    successes=successes,
                    blocks=blocks,
                    errors=errors,
                    not_found=not_found,
                    avg_latency_ms=avg_latency_ms,
                    p50_latency_ms=p50_latency_ms,
                    p95_latency_ms=p95_latency_ms,
                    min_latency_ms=min_latency_ms,
                    max_latency_ms=max_latency_ms,
                    last_error=last_error,
                    by_marketplace=by_marketplace,
                )
            )
            await session.commit()

    async def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        total: int,
        successes: int,
        blocks: int,
        errors: int,
        not_found: int,
        avg_latency_ms: int | None,
        p50_latency_ms: int | None,
        p95_latency_ms: int | None,
        min_latency_ms: int | None,
        max_latency_ms: int | None,
        projected_daily: int | None,
        pool_daily_cap: int | None,
        last_error: str | None,
        by_marketplace: dict[str, dict[str, int]] | None = None,
    ) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id == run_id)
                .values(
                    status=status,
                    finished_at=utcnow(),
                    total_requests=total,
                    successes=successes,
                    blocks=blocks,
                    errors=errors,
                    not_found=not_found,
                    avg_latency_ms=avg_latency_ms,
                    p50_latency_ms=p50_latency_ms,
                    p95_latency_ms=p95_latency_ms,
                    min_latency_ms=min_latency_ms,
                    max_latency_ms=max_latency_ms,
                    projected_daily=projected_daily,
                    pool_daily_cap=pool_daily_cap,
                    last_error=last_error,
                    by_marketplace=by_marketplace,
                )
            )
            await session.commit()

    async def mark_stale_runs_stopped(self) -> int:
        """Mark API-owned runs stopped after a restart.

        Durable runs are owned by the soak runner and must survive API restarts.
        """
        async with self.db.session() as session:
            result = await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.status == RUNNING_STATUS)
                .where(LoadProbeRun.kind.in_(LOAD_PROBE_KINDS))
                .where(
                    or_(
                        LoadProbeRun.runner.is_(None),
                        LoadProbeRun.runner != DURABLE_RUNNER,
                    )
                )
                .values(
                    status="stopped",
                    finished_at=utcnow(),
                    last_error="service restarted while the test was running",
                )
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def reactivate_run(self, run_id: str) -> None:
        """Mark a run as running again so an external soak can resume it."""
        async with self.db.session() as session:
            await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id == run_id)
                .values(status=RUNNING_STATUS, finished_at=None, stop_requested=False)
            )
            await session.commit()

    async def set_stop_requested(self, run_id: str, requested: bool = True) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id == run_id)
                .values(stop_requested=requested)
            )
            await session.commit()

    async def mark_stopped(self, run_id: str, reason: str) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id == run_id)
                .where(LoadProbeRun.status.notin_(TERMINAL_STATUSES))
                .values(
                    status=STOPPED_STATUS,
                    finished_at=utcnow(),
                    stop_requested=True,
                    last_error=reason,
                )
            )
            await session.commit()

    async def claim_next_queued(self, runner: str = DURABLE_RUNNER) -> dict[str, Any] | None:
        """Atomically claim the oldest queued run for a durable runner."""
        async with self.db.session() as session:
            queued = (
                select(LoadProbeRun.id)
                .where(LoadProbeRun.status == QUEUED_STATUS)
                .where(LoadProbeRun.runner == runner)
                .order_by(LoadProbeRun.started_at.asc(), LoadProbeRun.id.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            result = await session.execute(
                update(LoadProbeRun)
                .where(LoadProbeRun.id.in_(queued))
                .values(
                    status=RUNNING_STATUS,
                    started_at=utcnow(),
                    finished_at=None,
                    stop_requested=False,
                )
                .returning(LoadProbeRun.id)
            )
            run_id = result.scalar_one_or_none()
            await session.commit()
        if run_id is None:
            return None
        return await self.get_run(run_id, attempts_limit=0)

    async def get_running_durable(self) -> dict[str, Any] | None:
        async with self.db.session() as session:
            run_id = await session.scalar(
                select(LoadProbeRun.id)
                .where(LoadProbeRun.status == RUNNING_STATUS)
                .where(LoadProbeRun.runner == DURABLE_RUNNER)
                .order_by(LoadProbeRun.started_at.desc())
                .limit(1)
            )
        if run_id is None:
            return None
        return await self.get_run(run_id, attempts_limit=0)

    async def get_run_pool(self, run_id: str) -> tuple[str | None, list[str] | None]:
        async with self.db.session() as session:
            row = (
                await session.execute(
                    select(LoadProbeRun.marketplace, LoadProbeRun.urls).where(
                        LoadProbeRun.id == run_id
                    )
                )
            ).first()
        if row is None:
            return None, None
        return row[0], list(row[1] or []) if row[1] is not None else None

    async def get_pending_durable(self) -> dict[str, Any] | None:
        async with self.db.session() as session:
            run_id = await session.scalar(
                select(LoadProbeRun.id)
                .where(LoadProbeRun.status.in_((QUEUED_STATUS, RUNNING_STATUS)))
                .where(LoadProbeRun.runner == DURABLE_RUNNER)
                .order_by(LoadProbeRun.started_at.asc())
                .limit(1)
            )
        if run_id is None:
            return None
        return await self.get_run(run_id, attempts_limit=0)

    async def get_run(self, run_id: str, attempts_limit: int = 200) -> dict[str, Any] | None:
        async with self.db.session() as session:
            run = await session.scalar(
                select(LoadProbeRun).where(LoadProbeRun.id == run_id)
            )
            if run is None:
                return None
            attempts: list[LoadProbeAttempt] = []
            if attempts_limit > 0:
                attempts = list(
                    (
                        await session.scalars(
                            select(LoadProbeAttempt)
                            .where(LoadProbeAttempt.run_id == run_id)
                            .order_by(LoadProbeAttempt.seq.desc())
                            .limit(attempts_limit)
                        )
                    ).all()
                )
                attempts.reverse()
        return {
            "run": self._run_view(run),
            "attempts": [self._attempt_view(attempt) for attempt in attempts],
        }

    async def snapshot(
        self,
        limit: int = 20,
        attempts_limit: int = 0,
        include_attempts: bool = False,
        requested_by: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        async with self.db.session() as session:
            query = select(LoadProbeRun)
            if requested_by:
                query = query.where(LoadProbeRun.requested_by == requested_by)
            rows = (
                await session.scalars(
                    query.order_by(
                        LoadProbeRun.started_at.desc().nullslast(),
                        LoadProbeRun.id.desc(),
                    ).limit(limit)
                )
            ).all()
            attempts_by_run: dict[str, list[LoadProbeAttempt]] = {}
            if include_attempts and attempts_limit > 0 and rows:
                run_ids = [run.id for run in rows]
                attempts = (
                    await session.scalars(
                        select(LoadProbeAttempt)
                        .where(LoadProbeAttempt.run_id.in_(run_ids))
                        .order_by(
                            LoadProbeAttempt.run_id.asc(),
                            LoadProbeAttempt.seq.desc(),
                        )
                    )
                ).all()
                for attempt in attempts:
                    bucket = attempts_by_run.setdefault(attempt.run_id, [])
                    if len(bucket) < attempts_limit:
                        bucket.append(attempt)
        return [
            {
                "run": self._run_view(run),
                "attempts": [
                    self._attempt_view(attempt)
                    for attempt in reversed(attempts_by_run.get(run.id, []))
                ],
            }
            for run in rows
        ]

    def _run_view(self, run: LoadProbeRun) -> dict[str, Any]:
        return {
            "id": run.id,
            "kind": run.kind,
            "status": run.status,
            "started_at": as_iso(run.started_at),
            "finished_at": as_iso(run.finished_at),
            "duration_s": run.duration_s,
            "requests_per_minute": run.requests_per_minute,
            "in_flight": run.in_flight,
            "total_requests": run.total_requests,
            "successes": run.successes,
            "blocks": run.blocks,
            "errors": run.errors,
            "not_found": run.not_found,
            "avg_latency_ms": run.avg_latency_ms,
            "p50_latency_ms": run.p50_latency_ms,
            "p95_latency_ms": run.p95_latency_ms,
            "min_latency_ms": run.min_latency_ms,
            "max_latency_ms": run.max_latency_ms,
            "projected_daily": run.projected_daily,
            "pool_daily_cap": run.pool_daily_cap,
            "last_error": run.last_error,
            "runner": run.runner,
            "stop_requested": bool(run.stop_requested),
            "requested_by": run.requested_by,
            "marketplace": run.marketplace,
            "product_count": len(run.urls or []),
            "by_marketplace": run.by_marketplace or {},
        }

    def _attempt_view(self, attempt: LoadProbeAttempt) -> dict[str, Any]:
        return {
            "seq": attempt.seq,
            "started_at": as_iso(attempt.started_at),
            "asin": attempt.asin,
            "url": attempt.url,
            "latency_ms": attempt.latency_ms,
            "classification": attempt.classification,
            "reason": attempt.reason,
            "marketplace": attempt.marketplace,
        }


class LoadProbeManager:
    """Runs timed latency/throughput probes inside the API process."""

    def __init__(self, db: Database, fetcher: Fetcher, settings: Settings) -> None:
        self.store = LoadProbeStore(db)
        self.fetcher = fetcher
        self.settings = settings
        self._task: asyncio.Task[None] | None = None
        self._state: RunState | None = None
        self._lock = asyncio.Lock()
        self._persist_lock = asyncio.Lock()

    async def initialize(self) -> None:
        stopped = await self.store.mark_stale_runs_stopped()
        if stopped:
            logger.info("marked %s stale load probe run(s) as stopped", stopped)

    async def start(
        self,
        *,
        kind: str,
        requests_per_minute: int = 20,
        in_flight: int = 8,
        duration_seconds: int | None = None,
        runner: str = API_RUNNER,
        requested_by: str | None = None,
        marketplace: str = "ae",
    ) -> dict[str, Any]:
        if kind not in LOAD_PROBE_KINDS:
            raise ValueError(f"unsupported probe kind: {kind}")
        if runner not in (API_RUNNER, DURABLE_RUNNER):
            raise ValueError(f"unsupported probe runner: {runner}")
        marketplace = marketplace.lower()
        urls = pool_for(self.settings, marketplace)
        async with self._lock:
            duration = duration_seconds or (
                self.settings.load_probe_latency_seconds
                if kind == "latency"
                else self.settings.load_probe_throughput_seconds
            )
            rpm = None if kind == "latency" else max(1, int(requests_per_minute))
            run_id = f"lp_{uuid.uuid4().hex[:16]}"

            if runner == DURABLE_RUNNER:
                pending = await self.store.get_pending_durable()
                if pending is not None:
                    raise RuntimeError(
                        f"A durable load test is already {pending['run']['status']} "
                        f"({pending['run']['id']})"
                    )
                await self.store.create_run(
                    run_id=run_id,
                    kind=kind,
                    duration_s=duration,
                    requests_per_minute=rpm,
                    in_flight=in_flight,
                    runner=DURABLE_RUNNER,
                    status=QUEUED_STATUS,
                    requested_by=requested_by,
                    marketplace=marketplace,
                    urls=urls,
                    by_marketplace={},
                )
                logger.info(
                    "durable load probe queued id=%s kind=%s marketplace=%s duration=%ss rpm=%s products=%s",
                    run_id,
                    kind,
                    marketplace,
                    duration,
                    rpm,
                    len(urls),
                )
                return await self._run_view(run_id)

            if self._task is not None and not self._task.done():
                raise RuntimeError("A load probe is already running")

            await self.store.create_run(
                run_id=run_id,
                kind=kind,
                duration_s=duration,
                requests_per_minute=rpm,
                in_flight=in_flight,
                runner=API_RUNNER,
                requested_by=requested_by,
                marketplace=marketplace,
                urls=urls,
                by_marketplace={},
            )
            state = RunState(
                run_id=run_id,
                kind=kind,
                duration_s=duration,
                started_at=utcnow(),
                started_monotonic=time.monotonic(),
                requests_per_minute=rpm,
                in_flight=in_flight,
                marketplace=marketplace,
                urls=urls,
                by_marketplace={},
            )
            self._state = state
            self._task = asyncio.create_task(self._run(state), name=f"load-probe:{run_id}")
            logger.info(
                "load probe started id=%s kind=%s marketplace=%s duration=%ss rpm=%s in_flight=%s products=%s",
                run_id,
                kind,
                marketplace,
                duration,
                rpm,
                in_flight,
                len(urls),
            )
            return await self._run_view(run_id)

    async def stop(self, run_id: str) -> tuple[str, dict[str, Any] | None]:
        """Request a stop and report what actually happened.

        Returns ``(outcome, view)`` where outcome is one of ``stopped``,
        ``requested``, ``already_finished`` or ``not_found``.
        """
        async with self._lock:
            state = self._state
            if (
                state is not None
                and state.run_id == run_id
                and self._task is not None
                and not self._task.done()
            ):
                state.stop_event.set()
                await self.store.set_stop_requested(run_id, True)
                logger.info("load probe stop requested id=%s", run_id)
                return "stopped", await self.store.get_run(run_id, attempts_limit=0)

        item = await self.store.get_run(run_id, attempts_limit=0)
        if item is None:
            return "not_found", None
        status = str(item["run"]["status"])
        if status in TERMINAL_STATUSES:
            return "already_finished", item
        if status == QUEUED_STATUS:
            await self.store.mark_stopped(
                run_id, "stopped before the durable runner claimed it"
            )
            return "stopped", await self.store.get_run(run_id, attempts_limit=0)
        if item["run"].get("runner") == DURABLE_RUNNER:
            await self.store.set_stop_requested(run_id, True)
            logger.info("durable load probe stop requested id=%s", run_id)
            return "requested", item

        # An API-runner row with no live task (for example after a restart).
        await self.store.mark_stopped(
            run_id, "stopped by admin (runner was not active)"
        )
        return "stopped", await self.store.get_run(run_id, attempts_limit=0)

    async def snapshot(
        self, limit: int = 20, requested_by: str | None = None
    ) -> dict[str, Any]:
        runs = await self.store.snapshot(limit=limit, requested_by=requested_by)
        active = None
        if self._task is not None and not self._task.done() and self._state is not None:
            active = self._state.run_id
        return {
            "runs": runs,
            "active": active,
            "pool_daily_cap": self._pool_daily_cap(),
            "product_pools": pool_counts(self.settings),
        }

    async def close(self) -> None:
        task = self._task
        if task is None or task.done():
            return
        if self._state is not None:
            self._state.stop_event.set()
        try:
            await asyncio.wait_for(task, timeout=10)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self, state: RunState) -> None:
        status = "completed"
        try:
            if state.kind == "latency":
                await self._run_latency(state)
            else:
                await self._run_throughput(state)
            if state.stop_event.is_set():
                status = "stopped"
        except asyncio.CancelledError:
            status = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001 - a probe failure must be persisted
            status = "error"
            state.last_error = f"{type(exc).__name__}: {exc}"[:1000]
            logger.exception("load probe failed id=%s", state.run_id)
        finally:
            try:
                await self._finish(state, status)
            except Exception:  # noqa: BLE001 - shutdown must not mask the probe error
                logger.exception("could not persist load probe result id=%s", state.run_id)

    async def _run_latency(self, state: RunState) -> None:
        while time.monotonic() < state.deadline and not state.stop_event.is_set():
            outcome = await self._attempt(state)
            if state.stop_event.is_set():
                break
            if outcome.classification == "blocked":
                await self._sleep(state, min(max(outcome.retry_after or 5, 5), 30))
            elif outcome.classification != "success":
                await self._sleep(state, 1.0)

    async def _run_throughput(self, state: RunState) -> None:
        interval = 60.0 / max(1, state.requests_per_minute or 1)
        next_tick = time.monotonic()
        tasks: set[asyncio.Task[None]] = set()
        semaphore = asyncio.Semaphore(max(1, state.in_flight))

        async def one() -> None:
            async with semaphore:
                await self._attempt(state)

        while time.monotonic() < state.deadline and not state.stop_event.is_set():
            task = asyncio.create_task(one())
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            next_tick += interval
            delay = next_tick - time.monotonic()
            if delay > 0:
                await self._sleep(state, delay)
            else:
                await asyncio.sleep(0)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _sleep(self, state: RunState, seconds: float) -> None:
        if seconds <= 0:
            return
        try:
            await asyncio.wait_for(state.stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            return

    async def _attempt(self, state: RunState) -> ProbeOutcome:
        state.seq += 1
        seq = state.seq
        url = state.urls[(seq - 1) % len(state.urls)]
        started_at = utcnow()
        started = time.perf_counter()
        outcome = ProbeOutcome(classification="error")
        parsed = None
        try:
            parsed = parse_amazon_url(url)
            fetch_result = await self.fetcher.fetch(
                parsed.fetch_url, marketplace=parsed.marketplace
            )
            await asyncio.to_thread(parse_product, fetch_result.html, parsed)
            outcome = ProbeOutcome(classification="success")
        except ProductNotFoundError:
            outcome = ProbeOutcome(classification="not_found", reason="not_found")
        except BlockedError as exc:
            outcome = ProbeOutcome(
                classification="blocked",
                reason=exc.reason or exc.message,
                retry_after=exc.retry_after,
            )
        except AllEgressesBlockedError as exc:
            outcome = ProbeOutcome(
                classification="blocked",
                reason="all_egresses_blocked",
                retry_after=exc.retry_after,
            )
        except EgressBudgetExceededError as exc:
            outcome = ProbeOutcome(
                classification="blocked",
                reason="budget_exceeded",
                retry_after=exc.retry_after,
            )
        except (UpstreamError, UpstreamTimeoutError) as exc:
            outcome = ProbeOutcome(classification="error", reason=exc.message[:300])
        except Exception as exc:  # noqa: BLE001 - record unexpected fetch failures
            outcome = ProbeOutcome(
                classification="error",
                reason=f"{type(exc).__name__}: {exc}"[:300],
            )
        latency_ms = int((time.perf_counter() - started) * 1000)

        await self.store.record_attempt(
            run_id=state.run_id,
            seq=seq,
            started_at=started_at,
            asin=parsed.asin if parsed is not None else None,
            url=url,
            latency_ms=latency_ms,
            classification=outcome.classification,
            reason=outcome.reason,
            marketplace=parsed.marketplace if parsed is not None else None,
        )
        self._apply_outcome(
            state,
            outcome,
            latency_ms,
            marketplace=parsed.marketplace if parsed is not None else "unknown",
        )
        async with self._persist_lock:
            await self._persist_progress(state)
        return outcome

    def _apply_outcome(
        self,
        state: RunState,
        outcome: ProbeOutcome,
        latency_ms: int,
        *,
        marketplace: str,
    ) -> None:
        state.total += 1
        bucket = state.by_marketplace.setdefault(
            marketplace, empty_marketplace_stats()
        )
        bucket["total"] += 1
        if outcome.classification == "success":
            state.successes += 1
            bucket["successes"] += 1
            state.latencies.append(latency_ms)
        elif outcome.classification == "blocked":
            state.blocks += 1
            bucket["blocks"] += 1
            state.last_error = outcome.reason
        elif outcome.classification == "not_found":
            state.not_found += 1
            bucket["not_found"] += 1
            state.last_error = outcome.reason
        else:
            state.errors += 1
            bucket["errors"] += 1
            state.last_error = outcome.reason

    def _latency_stats(self, state: RunState) -> dict[str, int | None]:
        if not state.latencies:
            return {
                "avg_latency_ms": None,
                "p50_latency_ms": None,
                "p95_latency_ms": None,
                "min_latency_ms": None,
                "max_latency_ms": None,
            }
        values = sorted(state.latencies)
        p50 = values[min(len(values) - 1, int(len(values) * 0.50))]
        p95 = values[min(len(values) - 1, int(len(values) * 0.95))]
        return {
            "avg_latency_ms": int(sum(values) / len(values)),
            "p50_latency_ms": p50,
            "p95_latency_ms": p95,
            "min_latency_ms": values[0],
            "max_latency_ms": values[-1],
        }

    async def _persist_progress(self, state: RunState) -> None:
        stats = self._latency_stats(state)
        await self.store.update_progress(
            state.run_id,
            total=state.total,
            successes=state.successes,
            blocks=state.blocks,
            errors=state.errors,
            not_found=state.not_found,
            last_error=state.last_error,
            by_marketplace=state.by_marketplace,
            **stats,
        )

    async def _finish(self, state: RunState, status: str) -> None:
        stats = self._latency_stats(state)
        elapsed_s = max(0.001, time.monotonic() - state.started_monotonic)
        pool_cap = self._pool_daily_cap()
        projected_daily = None
        if state.kind == "throughput":
            projected = int(round((state.successes / elapsed_s) * 86400))
            projected_daily = min(projected, pool_cap) if pool_cap else projected
        async with self._persist_lock:
            await self.store.finish_run(
                state.run_id,
                status=status,
                total=state.total,
                successes=state.successes,
                blocks=state.blocks,
                errors=state.errors,
                not_found=state.not_found,
                projected_daily=projected_daily,
                pool_daily_cap=pool_cap,
                last_error=state.last_error,
                by_marketplace=state.by_marketplace,
                **stats,
            )
        logger.info(
            "load probe finished id=%s status=%s total=%s success=%s blocks=%s errors=%s",
            state.run_id,
            status,
            state.total,
            state.successes,
            state.blocks,
            state.errors,
        )

    def _pool_daily_cap(self) -> int | None:
        try:
            exits_snapshot = getattr(self.fetcher, "exits_snapshot", None)
            snapshot = (
                exits_snapshot()
                if callable(exits_snapshot)
                else self.fetcher.snapshot()
            )
        except Exception:  # noqa: BLE001 - projection is best-effort
            return None
        seen: dict[str, int] = {}
        for item in snapshot:
            key = item.get("key") or item.get("exit_key") or item.get("name")
            if not key or key in seen:
                continue
            cap = item.get("daily_cap") or item.get("daily_budget") or 0
            seen[str(key)] = int(cap)
        total = sum(seen.values())
        return total or None

    async def _run_view(self, run_id: str) -> dict[str, Any]:
        item = await self.store.get_run(run_id)
        return item or {"run": {"id": run_id}, "attempts": []}
