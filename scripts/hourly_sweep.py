#!/usr/bin/env python3
"""One-hour proxy sweep: 60 proxies, 60 requests/minute, 1 request/second.

Each proxy is used once per 60 seconds. Results are appended to JSONL so the
run can be interrupted and still summarized. Direct curl, no service cache.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BLOCK = (
    "api-services-support",
    "To discuss automated access to Amazon data",
    "awsWafCookieDomainList",
    "challenge-container",
    "Enter the characters you see below",
)
DEFAULT_URLS = [
    "https://www.amazon.ae/dp/B0CNT61VMZ",
    "https://www.amazon.ae/dp/B0CNT2JSDH",
    "https://www.amazon.ae/dp/B0CW96HFFY",
    "https://www.amazon.ae/dp/B0D3F76LMK",
    "https://www.amazon.ae/dp/B0CNVMG91X",
    "https://www.amazon.ae/dp/B0CW8QXZ19",
    "https://www.amazon.ae/dp/B0D3F69XSP",
    "https://www.amazon.ae/dp/B0D3F7CDZX",
]


def classify(status: int, body: str) -> str:
    if status == 200 and "productTitle" in body and not any(m in body for m in BLOCK):
        return "success"
    if status in (202, 429, 503) or any(m in body for m in BLOCK):
        return "blocked"
    if status == 404:
        return "not_found"
    if status == 0:
        return "net_error"
    return "invalid"


async def fetch(entry: dict, url: str, timeout: int, cookie_dir: Path, lock: asyncio.Lock) -> dict:
    async with lock:
        fd, path = tempfile.mkstemp(prefix="hourly-", suffix=".html")
        os.close(fd)
        tmp = Path(path)
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in entry["name"])
        cookie_jar = cookie_dir / f"{safe}.cookies.txt"
        args = [
            "curl", "-sS", "-L", "--compressed", "--max-redirs", "5",
            "--connect-timeout", "8", "--max-time", str(timeout),
            "--proxy", entry["proxy"],
            "-A", UA,
            "-H", "Accept-Language: en-AE,en;q=0.9,ar;q=0.8",
            "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "--cookie-jar", str(cookie_jar),
            "-o", str(tmp),
            "-w", "%{http_code} %{time_total} %{size_download}",
            url,
        ]
        if cookie_jar.exists():
            args.extend(["--cookie", str(cookie_jar)])
        started = time.perf_counter()
        status = 0
        elapsed = 0.0
        body = ""
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            try:
                stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout=timeout + 10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                stdout = b""
            parts = stdout.decode(errors="ignore").strip().split()
            if parts and parts[0].isdigit():
                status = int(parts[0])
            if len(parts) > 1:
                try:
                    elapsed = float(parts[1])
                except ValueError:
                    pass
            body = tmp.read_text(errors="ignore")
        except Exception:
            status = 0
        finally:
            tmp.unlink(missing_ok=True)
        return {
            "time": datetime.now(timezone.utc).isoformat(),
            "name": entry["name"],
            "geo": entry.get("geo"),
            "port": entry["proxy"].rsplit(":", 1)[-1],
            "url": url,
            "status": status,
            "elapsed_s": round(elapsed or (time.perf_counter() - started), 2),
            "body_bytes": len(body),
            "result": classify(status, body),
        }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/egresses.yaml")
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--out-dir", default="data/hourly_sweep")
    args = parser.parse_args()

    data = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    proxies = [e for e in data.get("egresses", []) if e.get("name") != "proxy"][:60]
    if len(proxies) != 60:
        print(f"Need exactly 60 non-local proxies, found {len(proxies)}")
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cookie_dir = out_dir / "cookies"
    cookie_dir.mkdir(exist_ok=True)
    for stale in cookie_dir.glob("*.cookies.txt"):
        stale.unlink(missing_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    jsonl = out_dir / f"run_{run_id}.jsonl"
    started = time.perf_counter()
    locks = {entry["name"]: asyncio.Lock() for entry in proxies}
    tasks: list[asyncio.Task] = []
    counts = {"success": 0, "blocked": 0, "not_found": 0, "net_error": 0, "invalid": 0}
    total_planned = args.minutes * 60

    print(
        f"run={run_id} proxies={len(proxies)} duration={args.minutes}m "
        f"rate=60/min output={jsonl}",
        flush=True,
    )

    def record(result: dict) -> None:
        with jsonl.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result, ensure_ascii=False) + "\n")
        counts[result["result"]] = counts.get(result["result"], 0) + 1

    async def run_one(index: int, entry: dict) -> None:
        url = DEFAULT_URLS[index % len(DEFAULT_URLS)]
        result = await fetch(entry, url, args.timeout, cookie_dir, locks[entry["name"]])
        record(result)

    for i in range(total_planned):
        if i:
            await asyncio.sleep(1)
        entry = proxies[i % len(proxies)]
        tasks.append(asyncio.create_task(run_one(i, entry)))
        if (i + 1) % 60 == 0:
            minute = (i + 1) // 60
            done = counts["success"] + counts["blocked"] + counts["not_found"] + counts["net_error"] + counts["invalid"]
            print(
                f"minute={minute:02d} completed={done} success={counts['success']} "
                f"blocked={counts['blocked']} net_error={counts['net_error']}",
                flush=True,
            )

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    total = sum(counts.values())
    summary = {
        "run_id": run_id,
        "started_at": run_id,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": round(time.perf_counter() - started, 1),
        "planned": total_planned,
        "total": total,
        "counts": counts,
        "success_rate": round(counts["success"] / total, 4) if total else None,
        "jsonl": str(jsonl),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print("SUMMARY " + json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
