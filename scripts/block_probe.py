#!/usr/bin/env python3
"""Measure Amazon's block threshold and release time for one local proxy.

This is a deliberate, opt-in experiment. It sends product-page requests through
one egress until Amazon blocks it, then probes at a slower interval until the
block clears. Results go to PostgreSQL and JSON under data/block_probe/.

Examples:
  python scripts/block_probe.py --egress local-xray --interval 10 --max-requests 20 --release --yes
  python scripts/block_probe.py --proxy socks5h://127.0.0.1:10001 --interval 15 --max-requests 10 --no-release --yes

The proxy URL is never written to the JSON/database in raw form; credentials are
masked. The probe does not update the service's usage counters or cooldown state.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.base import Base
from app.db.models import BlockProbeAttempt, BlockProbeRun
from app.probe_pools import pool_for

BLOCK_MARKERS = (
    "api-services-support",
    "To discuss automated access to Amazon data",
    "awsWafCookieDomainList",
    "challenge-container",
    "Enter the characters you see below",
    "Sorry, we just need to make sure you're not a robot",
)
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_STOP = False


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_ts() -> float:
    return time.time()


def masked_proxy(proxy: str | None) -> str | None:
    if not proxy:
        return None
    parsed = urlparse(proxy)
    auth = "***@" if parsed.username or parsed.password else ""
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{auth}{host}{port}"


def asin_from_url(url: str) -> str | None:
    match = re.search(r"/dp/([A-Z0-9]{10})", url)
    return match.group(1) if match else None


def read_proxy_mapping(path: Path) -> dict[str, str | None]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = data.get("egresses") if isinstance(data, dict) else []
    result: dict[str, str | None] = {}
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            result[str(item["name"])] = item.get("proxy")
    return result


def get_exit_ip(proxy: str | None, discovery_url: str, timeout: int = 15) -> str | None:
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as handle:
        path = Path(handle.name)
    args = [
        "curl", "-sS", "-L", "--max-time", str(timeout), "--connect-timeout", "10",
        "-o", str(path), "-w", "%{http_code}", discovery_url,
    ]
    if proxy:
        args[1:1] = ["--proxy", proxy]
    try:
        completed = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 5)
        body = path.read_text(encoding="utf-8", errors="ignore").strip()
        return body if completed.returncode == 0 and body else None
    except Exception:
        return None
    finally:
        path.unlink(missing_ok=True)


ACCEPT_LANGUAGE = {
    "ae": "en-AE,en;q=0.9,ar;q=0.8",
    "com": "en-US,en;q=0.9",
}
REFERER = {
    "ae": "https://www.amazon.ae/",
    "com": "https://www.amazon.com/",
}


def marketplace_for_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return "com" if host.endswith("amazon.com") else "ae"


def fetch_once(
    *,
    proxy: str | None,
    url: str,
    timeout: int,
    cookie_jar: Path | None,
    out_dir: Path,
    marketplace: str = "ae",
) -> dict[str, Any]:
    fd, tmp_name = tempfile.mkstemp(prefix="probe-", suffix=".html", dir=str(out_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    args = [
        "curl", "-sS", "-L", "--compressed", "--max-redirs", "5",
        "--connect-timeout", "15", "--max-time", str(timeout),
        "-A", UA,
        "-H", f"Accept-Language: {ACCEPT_LANGUAGE.get(marketplace, ACCEPT_LANGUAGE['ae'])}",
        "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-e", REFERER.get(marketplace, REFERER["ae"]),
        "-o", str(tmp_path),
        "-w", "%{http_code} %{time_total} %{size_download}",
    ]
    if cookie_jar is not None:
        args.extend(["--cookie-jar", str(cookie_jar)])
        if cookie_jar.exists():
            args.extend(["--cookie", str(cookie_jar)])
    if proxy:
        args.extend(["--proxy", proxy])
    args.append(url)

    started = now_iso()
    started_perf = time.perf_counter()
    status = 0
    elapsed = 0.0
    size = 0
    stderr = ""
    body = ""
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout + 15
        )
        stderr = completed.stderr.strip()
        parts = completed.stdout.strip().split()
        if parts and parts[0].isdigit():
            status = int(parts[0])
        if len(parts) > 1:
            try:
                elapsed = float(parts[1])
            except ValueError:
                elapsed = 0.0
        if len(parts) > 2:
            try:
                size = int(float(parts[2]))
            except ValueError:
                size = 0
        body = tmp_path.read_text(encoding="utf-8", errors="ignore")
    except subprocess.TimeoutExpired:
        stderr = "timeout"
    finally:
        tmp_path.unlink(missing_ok=True)

    latency_ms = int((elapsed or (time.perf_counter() - started_perf)) * 1000)
    classification = "error"
    reason = stderr[:200] or None
    if status == 200 and "productTitle" in body:
        classification = "success"
        reason = None
    elif status in (202, 429, 503) or any(marker in body for marker in BLOCK_MARKERS):
        classification = "blocked"
        marker = next((m for m in BLOCK_MARKERS if m in body), None)
        reason = f"status={status}" + (f" marker={marker}" if marker else "")
    elif status == 404:
        classification = "not_found"
        reason = "http 404"
    elif status == 0:
        classification = "error"
        reason = stderr[:200] or "no response"
    elif status >= 500:
        classification = "server_error"
        reason = f"http {status}"
    else:
        classification = "invalid_page"
        reason = f"http {status}, no productTitle"

    return {
        "started_at": started,
        "http_status": status,
        "latency_ms": latency_ms,
        "transfer_bytes": size,
        "body_bytes": len(body),
        "classification": classification,
        "reason": reason,
    }


def parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class ProbeDB:
    def __init__(self, url: str) -> None:
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = create_engine(url, pool_pre_ping=True)
        Base.metadata.create_all(self.engine)

    def create_run(
        self,
        *,
        run_id: str,
        egress: str,
        proxy_display: str | None,
        started_at: str,
        interval_s: float,
        max_requests: int,
        urls: list[str],
        marketplace: str = "ae",
    ) -> None:
        with Session(self.engine) as session:
            session.add(
                BlockProbeRun(
                    id=run_id,
                    egress=egress,
                    proxy_display=proxy_display,
                    started_at=parse_dt(started_at),
                    interval_s=interval_s,
                    max_requests=max_requests,
                    urls_json=urls,
                    phase="threshold",
                    status="running",
                    marketplace=marketplace,
                )
            )
            session.commit()

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        values = {
            key: parse_dt(value) if key in {"started_at", "finished_at", "first_block_at", "released_at"} else value
            for key, value in fields.items()
        }
        with Session(self.engine) as session:
            session.execute(
                update(BlockProbeRun).where(BlockProbeRun.id == run_id).values(**values)
            )
            session.commit()

    def insert_attempt(
        self,
        *,
        run_id: str,
        seq: int,
        phase: str,
        url: str,
        attempt: dict[str, Any],
    ) -> None:
        with Session(self.engine) as session:
            session.add(
                BlockProbeAttempt(
                    run_id=run_id,
                    seq=seq,
                    phase=phase,
                    started_at=parse_dt(attempt["started_at"]),
                    asin=asin_from_url(url),
                    url=url,
                    http_status=attempt["http_status"],
                    latency_ms=attempt["latency_ms"],
                    transfer_bytes=attempt["transfer_bytes"],
                    body_bytes=attempt["body_bytes"],
                    classification=attempt["classification"],
                    reason=attempt["reason"],
                )
            )
            session.commit()

    def run_record(self, run_id: str) -> dict[str, Any]:
        with Session(self.engine) as session:
            run = session.get(BlockProbeRun, run_id)
            if run is None:
                return {"id": run_id}
            return {
                "id": run.id,
                "egress": run.egress,
                "proxy_display": run.proxy_display,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "interval_s": run.interval_s,
                "max_requests": run.max_requests,
                "urls_json": run.urls_json,
                "phase": run.phase,
                "status": run.status,
                "attempts_before_block": run.attempts_before_block,
                "successes_before_block": run.successes_before_block,
                "first_block_at": run.first_block_at.isoformat() if run.first_block_at else None,
                "released_at": run.released_at.isoformat() if run.released_at else None,
                "block_duration_s": run.block_duration_s,
                "block_reason": run.block_reason,
                "last_error": run.last_error,
                "exit_ip_start": run.exit_ip_start,
                "exit_ip_end": run.exit_ip_end,
                "marketplace": run.marketplace,
            }

    def close(self) -> None:
        self.engine.dispose()


def write_report(out_dir: Path, run_id: str, run: dict, attempts: list[dict]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{run_id}.json"
    path.write_text(
        json.dumps({"run": run, "attempts": attempts}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    latest = out_dir / "latest.json"
    latest.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def sleep_interruptible(seconds: float) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while not _STOP:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(1.0, remaining))


def handle_signal(signum, _frame) -> None:
    global _STOP
    print(f"\nreceived signal {signum}; stopping after the current request (Ctrl-C again to force)", flush=True)
    _STOP = True


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure Amazon block threshold and release time for one proxy.")
    settings = Settings()
    parser.add_argument("--config", default=str(settings.egress_config_path))
    parser.add_argument("--egress", default="", help="Egress name from the config")
    parser.add_argument("--proxy", default="", help="Proxy URL (overrides --egress)")
    parser.add_argument("--direct", action="store_true", help="Use a direct connection (no proxy)")
    parser.add_argument("--marketplace", choices=("ae", "com", "mixed"), default="ae")
    parser.add_argument("--urls", default="", help="Comma-separated product URLs")
    parser.add_argument("--url-file", default="", help="File with one product URL per line")
    parser.add_argument("--interval", type=float, default=10.0, help="Seconds between threshold requests")
    parser.add_argument("--start-delay", type=float, default=0.0, help="Seconds to wait before the first request")
    parser.add_argument("--max-requests", type=int, default=20, help="Max threshold requests")
    parser.add_argument("--timeout", type=int, default=45, help="curl max-time per request")
    parser.add_argument("--max-errors", type=int, default=3, help="Stop after this many non-block errors")
    parser.add_argument("--release", dest="release", action="store_true", default=True, help="Probe release after block (default)")
    parser.add_argument("--no-release", dest="release", action="store_false", help="Stop after the first block")
    parser.add_argument("--release-initial-delay", type=float, default=60.0, help="Seconds before first release probe")
    parser.add_argument("--release-interval", type=float, default=300.0, help="Seconds between release probes")
    parser.add_argument("--max-wait", type=float, default=6 * 3600, help="Max seconds to wait for release")
    parser.add_argument("--database-url", default=settings.sqlalchemy_url)
    parser.add_argument("--out-dir", default=str(settings.block_probe_out_dir))
    parser.add_argument("--yes", action="store_true", help="Confirm this deliberately triggers Amazon blocking")
    args = parser.parse_args()

    if not args.yes:
        print(
            "This experiment deliberately triggers Amazon blocking. Re-run with --yes after confirming.",
            file=sys.stderr,
        )
        return 2

    urls: list[str] = []
    if args.url_file:
        urls.extend(
            line.strip()
            for line in Path(args.url_file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )
    if args.urls:
        urls.extend(part.strip() for part in args.urls.split(",") if part.strip())
    if not urls:
        try:
            urls = pool_for(settings, args.marketplace)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    proxy = args.proxy or None
    egress_name = args.egress or "direct"
    if args.direct:
        proxy = None
        egress_name = "direct"
    elif not proxy and args.egress:
        mapping = read_proxy_mapping(Path(args.config))
        if args.egress not in mapping:
            print(f"Egress '{args.egress}' not found in {args.config}", file=sys.stderr)
            return 2
        proxy = mapping[args.egress]
    elif not proxy and not args.egress:
        mapping = read_proxy_mapping(Path(args.config))
        if mapping:
            egress_name = next(iter(mapping))
            proxy = mapping[egress_name]

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    database = ProbeDB(args.database_url)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    proxy_display = masked_proxy(proxy)
    started_at = now_iso()
    database.create_run(
        run_id=run_id,
        egress=egress_name,
        proxy_display=proxy_display,
        started_at=started_at,
        interval_s=args.interval,
        max_requests=args.max_requests,
        urls=urls,
        marketplace=args.marketplace,
    )

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    print(
        f"run={run_id} egress={egress_name} marketplace={args.marketplace} "
        f"proxy={proxy_display or 'direct'}"
    )
    print(f"threshold: interval={args.interval}s max_requests={args.max_requests} urls={len(urls)}")
    if args.start_delay > 0:
        print(f"waiting {args.start_delay:.0f}s before the first request", flush=True)
        sleep_interruptible(args.start_delay)
    exit_ip_start = get_exit_ip(proxy, discovery_url=settings.exit_discovery_url)
    print(f"exit_ip_start={exit_ip_start or 'unknown'}", flush=True)

    attempts: list[dict] = []
    seq = 0
    successes = 0
    errors = 0
    first_block_at: str | None = None
    block_reason: str | None = None
    attempts_before_block = 0
    cookie_jar = out_dir / f"cookies-{run_id}.txt"
    status = "running"

    try:
        for index in range(args.max_requests):
            if _STOP:
                status = "stopped"
                break
            if index > 0:
                sleep_interruptible(args.interval)
                if _STOP:
                    status = "stopped"
                    break

            url = urls[index % len(urls)]
            attempt = fetch_once(
                proxy=proxy,
                url=url,
                timeout=args.timeout,
                cookie_jar=cookie_jar,
                out_dir=out_dir,
                marketplace=marketplace_for_url(url),
            )
            seq += 1
            attempts_before_block = seq
            database.insert_attempt(run_id=run_id, seq=seq, phase="threshold", url=url, attempt=attempt)
            attempts.append({"seq": seq, "phase": "threshold", "url": url, **attempt})
            print(
                f"#{seq:03d} {attempt['classification']:12} http={attempt['http_status']:3} "
                f"{attempt['latency_ms']/1000:5.2f}s body={attempt['body_bytes']:8d} "
                f"asin={asin_from_url(url)} {attempt['reason'] or ''}",
                flush=True,
            )

            if attempt["classification"] == "blocked":
                first_block_at = attempt["started_at"]
                block_reason = attempt["reason"]
                status = "blocked_waiting" if args.release else "blocked"
                break
            if attempt["classification"] == "success":
                successes += 1
            else:
                errors += 1
                if errors > args.max_errors:
                    status = "too_many_errors"
                    break
        else:
            status = "no_block"

        database.update_run(
            run_id,
            phase="threshold",
            status=status,
            attempts_before_block=attempts_before_block if first_block_at else seq,
            successes_before_block=successes,
            first_block_at=first_block_at,
            block_reason=block_reason,
            last_error=None if status in {"no_block", "blocked", "blocked_waiting"} else "threshold ended",
        )

        if first_block_at and args.release and not _STOP:
            database.update_run(run_id, phase="release", status="blocked_waiting")
            print(
                f"\nBLOCKED after {successes} successful requests "
                f"(attempt #{attempts_before_block}). Waiting {args.release_initial_delay:.0f}s before release probes.",
                flush=True,
            )
            cookie_jar.unlink(missing_ok=True)
            sleep_interruptible(args.release_initial_delay)
            release_started = now_ts()
            release_seq = 0
            released_at: str | None = None
            while not _STOP:
                elapsed_wait = now_ts() - release_started
                if elapsed_wait >= args.max_wait:
                    status = "not_released"
                    break
                release_seq += 1
                url = urls[(release_seq - 1) % len(urls)]
                attempt = fetch_once(
                    proxy=proxy,
                    url=url,
                    timeout=args.timeout,
                    cookie_jar=None,
                    out_dir=out_dir,
                    marketplace=marketplace_for_url(url),
                )
                seq += 1
                database.insert_attempt(run_id=run_id, seq=seq, phase="release", url=url, attempt=attempt)
                attempts.append({"seq": seq, "phase": "release", "url": url, **attempt})
                print(
                    f"release #{release_seq:03d} +{elapsed_wait/60:5.1f}m "
                    f"{attempt['classification']:12} http={attempt['http_status']:3} "
                    f"{attempt['latency_ms']/1000:5.2f}s {attempt['reason'] or ''}",
                    flush=True,
                )
                if attempt["classification"] == "success":
                    released_at = attempt["started_at"]
                    status = "released"
                    break
                sleep_interruptible(args.release_interval)

            exit_ip_end = get_exit_ip(proxy, discovery_url=settings.exit_discovery_url)
            block_duration = None
            if released_at and first_block_at:
                try:
                    block_duration = (
                        datetime.fromisoformat(released_at) - datetime.fromisoformat(first_block_at)
                    ).total_seconds()
                except ValueError:
                    block_duration = None
            database.update_run(
                run_id,
                phase="release",
                status=status if status != "running" else "stopped",
                released_at=released_at,
                block_duration_s=block_duration,
                exit_ip_end=exit_ip_end,
            )
            print(
                f"\nRESULT status={status} block_duration_s={block_duration} "
                f"released_at={released_at}",
                flush=True,
            )
        else:
            exit_ip_end = get_exit_ip(proxy, discovery_url=settings.exit_discovery_url)
            database.update_run(run_id, exit_ip_end=exit_ip_end)
    except Exception as exc:  # noqa: BLE001 - preserve partial results
        status = "error"
        database.update_run(run_id, status="error", last_error=str(exc)[:500])
        print(f"error: {exc}", file=sys.stderr, flush=True)
    finally:
        if _STOP and status not in {"released", "not_released", "no_block"}:
            status = "stopped"
        database.update_run(run_id, finished_at=now_iso(), status=status)
        run_record = database.run_record(run_id)
        report_path = write_report(out_dir, run_id, run_record, attempts)
        cookie_jar.unlink(missing_ok=True)
        print(
            f"\nSUMMARY status={run_record.get('status')} "
            f"successes_before_block={run_record.get('successes_before_block')} "
            f"attempts_before_block={run_record.get('attempts_before_block')} "
            f"block_duration_s={run_record.get('block_duration_s')} "
            f"first_block_at={run_record.get('first_block_at')} "
            f"released_at={run_record.get('released_at')}",
            flush=True,
        )
        print(f"\nreport={report_path}")
        print(f"database=postgresql")
        database.close()

    return 0 if status in {"released", "no_block", "blocked", "stopped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
