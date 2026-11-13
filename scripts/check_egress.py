#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from app.config import Settings

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BLOCK_MARKERS = (
    "api-services-support",
    "To discuss automated access to Amazon data",
    "awsWafCookieDomainList",
    "challenge-container",
    "Enter the characters you see below",
)


def run_curl(proxy: str | None, url: str, timeout: int) -> tuple[int, float, int, str, str]:
    with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as handle:
        body_path = Path(handle.name)

    args = [
        "curl",
        "-sS",
        "-L",
        "--compressed",
        "--max-redirs",
        "5",
        "--connect-timeout",
        "15",
        "--max-time",
        str(timeout),
        "-A",
        UA,
        "-H",
        "Accept-Language: en-AE,en;q=0.9,ar;q=0.8",
        "-H",
        "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-o",
        str(body_path),
        "-w",
        "%{http_code} %{time_total} %{size_download}",
    ]
    if proxy:
        args.extend(["--proxy", proxy])
    args.append(url)

    try:
        completed = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 10)
        body = body_path.read_text(encoding="utf-8", errors="ignore")
        parts = completed.stdout.strip().split()
        status = int(parts[0]) if parts and parts[0].isdigit() else 0
        elapsed = float(parts[1]) if len(parts) > 1 else 0.0
        size = int(float(parts[2])) if len(parts) > 2 else len(body)
        return status, elapsed, size, body, completed.stderr.strip()
    except subprocess.TimeoutExpired:
        return 0, 0.0, 0, "", "timeout"
    finally:
        body_path.unlink(missing_ok=True)


def main() -> int:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Validate local proxy egresses.")
    parser.add_argument("--config", default=str(settings.egress_config_path))
    parser.add_argument("--url", default=settings.admin_test_url)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--name", default="", help="Check only this proxy name")
    parser.add_argument("--all", action="store_true", help="Check all proxies (sends one Amazon request each)")
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"Config not found: {config_path}", file=sys.stderr)
        return 2

    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    items = data.get("egresses") or []
    if not items:
        print("No egresses configured.", file=sys.stderr)
        return 2

    if args.name:
        items = [item for item in items if isinstance(item, dict) and item.get("name") == args.name]
        if not items:
            print(f"Proxy not found: {args.name}", file=sys.stderr)
            return 2
    elif len(items) > 5 and not args.all:
        print(
            f"Refusing to check {len(items)} proxies without --name or --all "
            "(each check sends a real Amazon request).",
            file=sys.stderr,
        )
        return 2

    healthy = 0
    for item in items:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        name = item.get("name", "unnamed")
        geo = item.get("geo", "unknown")
        proxy = item.get("proxy")
        status, elapsed, size, body, stderr = run_curl(proxy, args.url, args.timeout)
        title = "productTitle" in body
        blocked = any(marker in body for marker in BLOCK_MARKERS)
        ok = status == 200 and title and not blocked
        if ok:
            healthy += 1
        print(
            f"{name:20} geo={str(geo):8} status={status:3} "
            f"time={elapsed:6.2f}s size={size:8d} "
            f"title={'yes' if title else 'no ':3} blocked={'yes' if blocked else 'no'}"
        )
        if stderr:
            print(f"  curl: {stderr[:200]}")

    print(f"\nHealthy egresses: {healthy}/{len(items)}")
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
