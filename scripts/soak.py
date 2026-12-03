#!/usr/bin/env python3
"""Durable 24-48h soak test for the Amazon product resolver.

This runs *outside* the API process so a restart (or OOM) does not lose the
run. Every attempt is persisted to the same ``load_probe_runs`` /
``load_probe_attempts`` tables the admin **Block lab** page reads, so the UI
shows the soak automatically. A JSONL log and a state file under
``data/soak`` allow crash-resume and provide CLI status.

Examples (run from /opt/amazon-ae):

    # start a 48h run at 2 requests/minute
    .venv/bin/python scripts/soak.py --hours 48 --rpm 2

    # current progress, any time
    .venv/bin/python scripts/soak.py --status

    # single-attempt smoke test
    .venv/bin/python scripts/soak.py --once
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select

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
from app.fetchers.curl import CurlFetcher
from app.parser.amazon import parse_product
from app.parser.url import parse_amazon_url
from app.probe_pools import pool_for
from app.services.load_probe import LoadProbeStore, empty_marketplace_stats
from app.services.usage import UsageStore

logger = logging.getLogger("soak")
KIND = "soak"


def _state_dir(settings: Settings) -> Path:
    path = Path(settings.data_dir) / "soak"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _latency_stats(values: list[int]) -> dict[str, int | None]:
    if not values:
        return {
            "avg_latency_ms": None,
            "p50_latency_ms": None,
            "p95_latency_ms": None,
            "min_latency_ms": None,
            "max_latency_ms": None,
        }
    ordered = sorted(values)
    return {
        "avg_latency_ms": int(sum(ordered) / len(ordered)),
        "p50_latency_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.50))],
        "p95_latency_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
        "min_latency_ms": ordered[0],
        "max_latency_ms": ordered[-1],
    }


class SoakRunner:
    def __init__(self, settings: Settings, db: Database, fetcher: CurlFetcher) -> None:
        self.settings = settings
        self.db = db
        self.fetcher = fetcher
        self.store = LoadProbeStore(db)
        self.urls: list[str] = []
        self.marketplace = "ae"
        self.by_marketplace: dict[str, dict[str, int]] = {}
        self.state_dir = _state_dir(settings)
        self.state_file = self.state_dir / "state.json"
        self.latest_file = self.state_dir / "latest.json"
        self.jsonl_file: Path | None = None
        self.seq = 0
        self.counts = {"success": 0, "blocked": 0, "errors": 0, "not_found": 0}
        self.latencies: list[int] = []
        self.last_error: str | None = None
        self.started_epoch = time.time()
        self.deadline_epoch = self.started_epoch
        self.run_id = ""
        self.stop = asyncio.Event()
        self.shutdown = asyncio.Event()

    # ----- lifecycle -----
    def _fresh_run(self, hours: float, rpm: int, concurrency: int) -> None:
        self.run_id = f"soak_{uuid.uuid4().hex[:16]}"
        self.seq = 0
        self.counts = {"success": 0, "blocked": 0, "errors": 0, "not_found": 0}
        self.by_marketplace = {}
        self.latencies = []
        self.last_error = None
        self.started_epoch = time.time()
        self.deadline_epoch = self.started_epoch + max(1.0, hours * 3600)
        self._started = False  # create row lazily in run()

    def _load_state(self) -> bool:
        if not self.state_file.exists():
            return False
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if state.get("status") != "running":
            return False
        if float(state.get("deadline_epoch", 0)) <= time.time():
            return False
        self.run_id = state["run_id"]
        self.seq = int(state.get("seq", 0))
        self.counts = {"success": 0, "blocked": 0, "errors": 0, "not_found": 0, **state.get("counts", {})}
        self.marketplace = state.get("marketplace") or "ae"
        self.by_marketplace = state.get("by_marketplace") or {}
        self.latencies = [int(v) for v in state.get("latencies", [])][-20000:]
        self.last_error = state.get("last_error")
        self.started_epoch = float(state.get("started_epoch", time.time()))
        self.deadline_epoch = float(state["deadline_epoch"])
        return True

    def _save_state(self, status: str) -> None:
        _write_json(
            self.state_file,
            {
                "status": status,
                "run_id": self.run_id,
                "seq": self.seq,
                "counts": self.counts,
                "marketplace": self.marketplace,
                "by_marketplace": self.by_marketplace,
                "latencies": self.latencies[-20000:],
                "last_error": self.last_error,
                "started_epoch": self.started_epoch,
                "deadline_epoch": self.deadline_epoch,
                "updated_at": as_iso(utcnow()),
            },
        )
        total = sum(self.counts.values())
        rate = (self.counts["success"] / total * 100) if total else 0.0
        _write_json(
            self.latest_file,
            {
                "run_id": self.run_id,
                "status": status,
                "seq": self.seq,
                "total": total,
                **self.counts,
                "marketplace": self.marketplace,
                "by_marketplace": self.by_marketplace,
                "success_rate": round(rate, 2),
                "last_error": self.last_error,
                "started_epoch": self.started_epoch,
                "deadline_epoch": self.deadline_epoch,
                "seconds_remaining": max(0, int(self.deadline_epoch - time.time())),
                "updated_at": as_iso(utcnow()),
            },
        )

    # ----- attempts -----
    async def _attempt(self, sem: asyncio.Semaphore) -> None:
        async with sem:
            url = self.urls[self.seq % len(self.urls)]
            self.seq += 1
            seq = self.seq
            started_at = utcnow()
            started = time.perf_counter()
            classification = "errors"
            reason: str | None = None
            parsed = None
            try:
                parsed = parse_amazon_url(url)
                fetch_result = await self.fetcher.fetch(
                    parsed.fetch_url, marketplace=parsed.marketplace
                )
                await asyncio.to_thread(parse_product, fetch_result.html, parsed)
                classification = "success"
            except ProductNotFoundError:
                classification, reason = "not_found", "not_found"
            except BlockedError as exc:
                classification, reason = "blocked", exc.reason or exc.message
            except AllEgressesBlockedError as exc:
                classification, reason = "blocked", "all_egresses_blocked"
            except EgressBudgetExceededError:
                classification, reason = "blocked", "budget_exceeded"
            except (UpstreamError, UpstreamTimeoutError) as exc:
                classification, reason = "errors", exc.message[:300]
            except Exception as exc:  # noqa: BLE001 - record and continue
                classification, reason = "errors", f"{type(exc).__name__}: {exc}"[:300]
            latency_ms = int((time.perf_counter() - started) * 1000)

            self.counts[classification] = self.counts.get(classification, 0) + 1
            marketplace = parsed.marketplace if parsed is not None else "unknown"
            bucket = self.by_marketplace.setdefault(
                marketplace, empty_marketplace_stats()
            )
            bucket["total"] += 1
            if classification == "success":
                self.latencies.append(latency_ms)
                bucket["successes"] += 1
            elif reason:
                self.last_error = reason
                key = "not_found" if classification == "not_found" else classification
                if classification == "errors":
                    key = "errors"
                bucket[key] += 1

            await self.store.record_attempt(
                run_id=self.run_id,
                seq=seq,
                started_at=started_at,
                asin=parsed.asin if parsed is not None else None,
                url=url,
                latency_ms=latency_ms,
                classification=classification,
                reason=reason,
                marketplace=marketplace,
            )
            if self.jsonl_file is not None:
                line = {
                    "time": as_iso(started_at),
                    "seq": seq,
                    "asin": parsed.asin if parsed is not None else None,
                    "classification": classification,
                    "latency_ms": latency_ms,
                    "reason": reason,
                }
                with self.jsonl_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line, ensure_ascii=False) + "\n")
            await self._persist_progress()
            self._save_state("running")
            logger.info(
                "seq=%s %s %sms %s", seq, classification, latency_ms, reason or ""
            )

    async def _persist_progress(self) -> None:
        stats = _latency_stats(self.latencies)
        await self.store.update_progress(
            self.run_id,
            total=sum(self.counts.values()),
            successes=self.counts.get("success", 0),
            blocks=self.counts.get("blocked", 0),
            errors=self.counts.get("errors", 0),
            not_found=self.counts.get("not_found", 0),
            last_error=self.last_error,
            by_marketplace=self.by_marketplace,
            **stats,
        )

    async def _wait(self, seconds: float) -> None:
        if seconds <= 0:
            return
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ----- durable control mode -----
    async def _watch_stop_requested(self) -> None:
        """Poll the DB for an admin stop request and trigger the local stop event."""
        while True:
            await asyncio.sleep(1.5)
            item = await self.store.get_run(self.run_id, attempts_limit=0)
            if item is not None and item["run"].get("stop_requested"):
                logger.info("stop requested for run %s", self.run_id)
                self.stop.set()
                return

    async def _load_run_state(self, view: dict[str, Any]) -> None:
        run = view["run"]
        self.run_id = run["id"]
        stored_marketplace, stored_urls = await self.store.get_run_pool(self.run_id)
        self.marketplace = stored_marketplace or run.get("marketplace") or "ae"
        self.urls = stored_urls or pool_for(self.settings, self.marketplace)
        self.by_marketplace = dict(run.get("by_marketplace") or {})
        self.counts = {
            "success": int(run.get("successes") or 0),
            "blocked": int(run.get("blocks") or 0),
            "errors": int(run.get("errors") or 0),
            "not_found": int(run.get("not_found") or 0),
        }
        self.last_error = run.get("last_error")
        started = run.get("started_at")
        self.started_epoch = (
            datetime.fromisoformat(started).timestamp() if started else time.time()
        )
        self.deadline_epoch = self.started_epoch + int(run.get("duration_s") or 3600)
        self.seq = 0
        self.latencies = []
        async with self.db.session() as session:
            self.seq = int(
                await session.scalar(
                    select(func.coalesce(func.max(LoadProbeAttempt.seq), 0)).where(
                        LoadProbeAttempt.run_id == self.run_id
                    )
                )
                or 0
            )
            self.latencies = [
                int(value)
                for value in (
                    await session.scalars(
                        select(LoadProbeAttempt.latency_ms)
                        .where(LoadProbeAttempt.run_id == self.run_id)
                        .where(LoadProbeAttempt.classification == "success")
                        .where(LoadProbeAttempt.latency_ms.is_not(None))
                        .order_by(LoadProbeAttempt.seq.desc())
                        .limit(20000)
                    )
                ).all()
                if value is not None
            ]
        self.jsonl_file = self.state_dir / f"run_{self.run_id}.jsonl"
        self._save_state("running")
        logger.info(
            "resumed run %s at seq=%s status=%s (%.0fs remaining)",
            self.run_id,
            self.seq,
            run.get("status"),
            max(0, self.deadline_epoch - time.time()),
        )

    async def _run_active(self, view: dict[str, Any]) -> None:
        run = view["run"]
        self.stop.clear()
        await self._load_run_state(view)
        if self.shutdown.is_set():
            return
        rpm = max(1, int(run.get("requests_per_minute") or 2))
        concurrency = max(1, int(run.get("in_flight") or 1))

        watcher = asyncio.create_task(self._watch_stop_requested())
        interval = 60.0 / rpm
        next_tick = time.monotonic()
        sem = asyncio.Semaphore(concurrency)
        tasks: set[asyncio.Task[None]] = set()
        try:
            while time.time() < self.deadline_epoch and not self.stop.is_set():
                task = asyncio.create_task(self._attempt(sem))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                next_tick += interval
                delay = next_tick - time.monotonic()
                if delay > 0:
                    await self._wait(delay)
                else:
                    await asyncio.sleep(0)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass

        latest = await self.store.get_run(self.run_id, attempts_limit=0)
        stop_requested = bool(
            latest is not None and latest["run"].get("stop_requested")
        )
        await self._persist_progress()
        if stop_requested:
            stats = _latency_stats(self.latencies)
            await self.store.finish_run(
                self.run_id,
                status="stopped",
                total=sum(self.counts.values()),
                successes=self.counts.get("success", 0),
                blocks=self.counts.get("blocked", 0),
                errors=self.counts.get("errors", 0),
                not_found=self.counts.get("not_found", 0),
                projected_daily=None,
                pool_daily_cap=None,
                last_error="stopped by admin",
                by_marketplace=self.by_marketplace,
                **stats,
            )
            self._save_state("stopped")
            logger.info("run %s stopped by admin at seq=%s", self.run_id, self.seq)
            if not self.shutdown.is_set():
                self.stop.clear()
            return
        if self.stop.is_set() and time.time() < self.deadline_epoch:
            # Service shutdown: keep the row running so the next process resumes it.
            self._save_state("running")
            logger.info("run %s paused at seq=%s; restart to resume", self.run_id, self.seq)
            return
        stats = _latency_stats(self.latencies)
        await self.store.finish_run(
            self.run_id,
            status="completed",
            total=sum(self.counts.values()),
            successes=self.counts.get("success", 0),
            blocks=self.counts.get("blocked", 0),
            errors=self.counts.get("errors", 0),
            not_found=self.counts.get("not_found", 0),
            projected_daily=None,
            pool_daily_cap=None,
            last_error=self.last_error,
            by_marketplace=self.by_marketplace,
            **stats,
        )
        self._save_state("completed")
        logger.info("run %s completed at seq=%s", self.run_id, self.seq)

    async def run_control(self) -> int:
        """Run queued durable load tests until the service is stopped."""
        await self.fetcher.initialize()
        logger.info("discovering exits before durable runner...")
        discovery = await self.fetcher.discover_exit_ips(force=True)
        logger.info(
            "exit discovery: %s",
            {k: discovery.get(k) for k in ("checked", "found", "exit_ips")},
        )

        loop = asyncio.get_running_loop()

        def _on_signal() -> None:
            self.shutdown.set()
            self.stop.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, _on_signal)
            except NotImplementedError:
                pass

        logger.info("durable runner ready; waiting for queued load tests")
        while not self.shutdown.is_set():
            view = await self.store.get_running_durable()
            if view is None:
                view = await self.store.claim_next_queued()
            if view is None:
                await self._wait(2.0)
                continue
            logger.info("claimed durable run %s", view["run"]["id"])
            await self._run_active(view)
        logger.info("durable runner shutting down")
        return 0

    # ----- entrypoints -----
    async def run(
        self,
        *,
        hours: float,
        rpm: int,
        concurrency: int,
        once: bool,
        marketplace: str = "ae",
    ) -> int:
        self.marketplace = marketplace
        self.urls = pool_for(self.settings, marketplace)
        await self.fetcher.initialize()
        logger.info("discovering exits before soak...")
        discovery = await self.fetcher.discover_exit_ips(force=True)
        logger.info("exit discovery: %s", {k: discovery.get(k) for k in ("checked", "found", "exit_ips")})

        if once:
            self._fresh_run(hours, rpm, concurrency)
            await self.store.create_run(
                run_id=self.run_id,
                kind=KIND,
                duration_s=int(hours * 3600),
                requests_per_minute=rpm,
                in_flight=concurrency,
                runner="durable",
                marketplace=self.marketplace,
                urls=self.urls,
                by_marketplace={},
            )
            self.jsonl_file = self.state_dir / f"run_{self.run_id}.jsonl"
            await self._attempt(asyncio.Semaphore(1))
            stats = _latency_stats(self.latencies)
            await self.store.finish_run(
                self.run_id,
                status="completed",
                total=sum(self.counts.values()),
                successes=self.counts.get("success", 0),
                blocks=self.counts.get("blocked", 0),
                errors=self.counts.get("errors", 0),
                not_found=self.counts.get("not_found", 0),
                projected_daily=None,
                pool_daily_cap=None,
                last_error=self.last_error,
                by_marketplace=self.by_marketplace,
                **stats,
            )
            self._save_state("completed")
            print(json.dumps(json.loads(self.latest_file.read_text()), indent=2))
            return 0

        if self._load_state():
            logger.info(
                "resuming run %s at seq=%s (%.0fs remaining)",
                self.run_id,
                self.seq,
                max(0, self.deadline_epoch - time.time()),
            )
            await self.store.reactivate_run(self.run_id)
        else:
            self._fresh_run(hours, rpm, concurrency)
            await self.store.create_run(
                run_id=self.run_id,
                kind=KIND,
                duration_s=int(hours * 3600),
                requests_per_minute=rpm,
                in_flight=concurrency,
                runner="durable",
                marketplace=self.marketplace,
                urls=self.urls,
                by_marketplace={},
            )
            logger.info(
                "started run %s marketplace=%s duration=%.0fh rpm=%s concurrency=%s",
                self.run_id,
                self.marketplace,
                hours,
                rpm,
                concurrency,
            )
        self.urls = pool_for(self.settings, self.marketplace)
        self.jsonl_file = self.state_dir / f"run_{self.run_id}.jsonl"
        self._save_state("running")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.stop.set)
            except NotImplementedError:
                pass

        interval = 60.0 / max(1, rpm)
        next_tick = time.monotonic()
        sem = asyncio.Semaphore(max(1, concurrency))
        tasks: set[asyncio.Task[None]] = set()

        while time.time() < self.deadline_epoch and not self.stop.is_set():
            task = asyncio.create_task(self._attempt(sem))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            next_tick += interval
            delay = next_tick - time.monotonic()
            if delay > 0:
                await self._wait(delay)
            else:
                await asyncio.sleep(0)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if self.stop.is_set() and time.time() < self.deadline_epoch:
            # Interrupted (service stop/restart): keep the run open for resume.
            await self._persist_progress()
            self._save_state("running")
            logger.info("soak paused at seq=%s; restart the service to resume", self.seq)
            return 0

        stats = _latency_stats(self.latencies)
        await self.store.finish_run(
            self.run_id,
            status="completed",
            total=sum(self.counts.values()),
            successes=self.counts.get("success", 0),
            blocks=self.counts.get("blocked", 0),
            errors=self.counts.get("errors", 0),
            not_found=self.counts.get("not_found", 0),
            projected_daily=None,
            pool_daily_cap=None,
            last_error=self.last_error,
            by_marketplace=self.by_marketplace,
            **stats,
        )
        self._save_state("completed")
        logger.info("soak completed run=%s", self.run_id)
        return 0


async def print_status(db: Database) -> int:
    async with db.session() as session:
        run = await session.scalar(
            select(LoadProbeRun)
            .where(
                or_(
                    LoadProbeRun.kind == KIND,
                    LoadProbeRun.runner == "durable",
                )
            )
            .order_by(LoadProbeRun.started_at.desc())
            .limit(1)
        )
    if run is None:
        print("No soak runs found yet.")
        return 0
    total = run.total_requests or 0
    success = run.successes or 0
    rate = (success / total * 100) if total else 0.0
    finished = as_iso(run.finished_at) or "-"
    print(f"run_id        : {run.id}")
    print(f"status        : {run.status}")
    print(f"marketplace   : {run.marketplace or '-'}")
    print(f"started_at    : {as_iso(run.started_at)}")
    print(f"finished_at   : {finished}")
    print(f"duration_s    : {run.duration_s}  ({'%.1f' % ((run.duration_s or 0) / 3600)}h)")
    print(f"total         : {total}")
    print(f"success       : {success}")
    print(f"blocked       : {run.blocks}")
    print(f"errors        : {run.errors}")
    print(f"not_found     : {run.not_found}")
    print(f"success_rate  : {rate:.2f}%")
    print(f"latency (ms)  : avg={run.avg_latency_ms} p50={run.p50_latency_ms} p95={run.p95_latency_ms}")
    print(f"last_error    : {run.last_error}")
    async with db.session() as session:
        attempts = (
            await session.scalars(
                select(LoadProbeAttempt)
                .where(LoadProbeAttempt.run_id == run.id)
                .order_by(LoadProbeAttempt.seq.desc())
                .limit(8)
            )
        ).all()
    if attempts:
        print("last attempts :")
        for attempt in reversed(attempts):
            print(
                f"  #{attempt.seq:<6} {attempt.classification:<9} "
                f"{attempt.latency_ms or 0:>6}ms  {attempt.reason or ''}"
            )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, default=48.0)
    parser.add_argument("--rpm", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--marketplace", choices=("ae", "com", "mixed"), default="ae")
    parser.add_argument("--status", action="store_true", help="print the latest soak run and exit")
    parser.add_argument("--once", action="store_true", help="run one attempt then exit")
    parser.add_argument(
        "--control",
        action="store_true",
        help="run queued durable load tests started from the admin UI",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = Settings()
    db = Database(
        settings.sqlalchemy_url,
        echo=settings.db_echo,
        pool_size=2,
        max_overflow=2,
    )

    async def _run() -> int:
        try:
            if args.status:
                return await print_status(db)
            fetcher = CurlFetcher(
                settings,
                usage=UsageStore(db),
            )
            runner = SoakRunner(settings, db, fetcher)
            try:
                if args.control:
                    return await runner.run_control()
                return await runner.run(
                    hours=args.hours,
                    rpm=args.rpm,
                    concurrency=args.concurrency,
                    once=args.once,
                    marketplace=args.marketplace,
                )
            finally:
                await fetcher.close()
        finally:
            await db.dispose()

    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
