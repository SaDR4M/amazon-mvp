#!/usr/bin/env python3
"""Import Snell/AnyTLS outbounds from a sing-box profile as local proxies.

Generates a clean sing-box config with one mixed inbound per selected outbound,
then merges the matching local SOCKS proxies into config/egresses.yaml.

The generated sing-box config contains credentials and is written to
config/singbox/ (gitignored, mode 0600). The egress YAML contains only local
127.0.0.1 ports.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings

SUPPORTED_TYPES = {"snell", "anytls"}


def flag_to_code(tag: str) -> str | None:
    letters = [char for char in tag if 0x1F1E6 <= ord(char) <= 0x1F1FF]
    if len(letters) < 2:
        return None
    return "".join(chr(ord(char) - 0x1F1E6 + ord("A")) for char in letters[:2])


def slugify(value: str) -> str:
    value = re.sub(r"[\U0001F1E6-\U0001F1FF]", "", value)
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return re.sub(r"-+", "-", value) or "proxy"


def select_outbounds(profile: dict) -> list[tuple[dict, str, str, str | None]]:
    selected: list[tuple[dict, str, str, str | None]] = []
    used_names: set[str] = set()
    for outbound in profile.get("outbounds", []):
        if not isinstance(outbound, dict) or outbound.get("type") not in SUPPORTED_TYPES:
            continue
        tag = str(outbound.get("tag") or "")
        geo = flag_to_code(tag)
        if not geo:
            # Skip informational/account rows and selectors without a country flag.
            continue
        base = f"{geo.lower()}-{slugify(tag)}"
        name = base
        suffix = 2
        while name in used_names:
            name = f"{base}-{suffix}"
            suffix += 1
        used_names.add(name)
        selected.append((outbound, geo, name, tag))
    return selected


def build_config(
    profile: dict,
    selected: list[tuple[dict, str, str, str | None]],
    start_port: int,
    listen_host: str,
) -> tuple[dict, list[dict]]:
    inbounds = []
    outbounds = []
    rules = []
    egresses = []
    for index, (outbound, geo, name, _tag) in enumerate(selected):
        port = start_port + index
        inbound_tag = f"in-{port}"
        inbounds.append(
            {
                "type": "mixed",
                "tag": inbound_tag,
                "listen": listen_host,
                "listen_port": port,
            }
        )
        outbounds.append(outbound)
        rules.append({"inbound": [inbound_tag], "outbound": outbound["tag"]})
        egresses.append(
            {
                "name": name,
                "proxy": f"socks5h://{listen_host}:{port}",
                "geo": geo,
                "enabled": True,
                "min_gap_seconds": 120,
                "daily_budget": 300,
            }
        )
    outbounds.append({"type": "direct", "tag": "direct"})
    config = {
        "log": {"level": "warn"},
        "dns": {
            "servers": [{"tag": "dns-local", "type": "local"}],
            "final": "dns-local",
        },
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {"rules": rules, "final": "direct"},
    }
    return config, egresses


def write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def merge_egresses(path: Path, local_name: str, local_proxy: str, generated: list[dict]) -> list[dict]:
    existing: list[dict] = []
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            existing = data.get("egresses") or []
        except Exception:
            existing = []
    generated_names = {item["name"] for item in generated}
    kept = [
        item
        for item in existing
        if isinstance(item, dict)
        and item.get("name") not in generated_names
    ]
    # Keep one local proxy entry for the existing v2rayN port, renamed to "proxy".
    if not any(item.get("name") == local_name for item in kept):
        kept = [item for item in kept if item.get("name") != "local-xray"]
        kept.insert(
            0,
            {
                "name": local_name,
                "proxy": local_proxy,
                "geo": "US",
                "enabled": True,
                "min_gap_seconds": 120,
                "daily_budget": 300,
            },
        )
    merged = kept + generated
    header = (
        "# Managed by scripts/import_singbox.py.\n"
        "# Local SOCKS ports only; VPN credentials stay in config/singbox/.\n"
    )
    write_private(path, header + yaml.safe_dump({"egresses": merged}, sort_keys=False, allow_unicode=True))
    return merged


def main() -> int:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Import Snell/AnyTLS outbounds as local proxies.")
    parser.add_argument(
        "--profile",
        default=str(settings.singbox_profile_path) if settings.singbox_profile_path else None,
    )
    parser.add_argument("--output", default=str(settings.singbox_config_path))
    parser.add_argument("--egresses", default=str(settings.egress_config_path))
    parser.add_argument("--start-port", type=int, default=settings.singbox_start_port)
    parser.add_argument("--local-name", default="proxy")
    parser.add_argument("--local-proxy", default=settings.singbox_local_proxy)
    parser.add_argument("--no-merge", action="store_true", help="Only generate the sing-box config")
    parser.add_argument("--run", action="store_true", help="Start sing-box after validation")
    args = parser.parse_args()

    if not args.profile:
        print("Set SINGBOX_PROFILE in .env or pass --profile", file=sys.stderr)
        return 2
    profile_path = Path(args.profile)
    if not profile_path.exists():
        print(f"Profile not found: {profile_path}", file=sys.stderr)
        return 2
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    selected = select_outbounds(profile)
    if not selected:
        print("No Snell/AnyTLS outbounds with a country flag found.", file=sys.stderr)
        return 2

    config, generated = build_config(
        profile, selected, args.start_port, settings.local_proxy_host
    )
    output = Path(args.output)
    write_private(output, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {output} ({len(selected)} proxies, ports {args.start_port}-{args.start_port + len(selected) - 1})")

    if not args.no_merge:
        merged = merge_egresses(Path(args.egresses), args.local_name, args.local_proxy, generated)
        print(f"wrote {args.egresses} ({len(merged)} proxy entries)")

    binary = Path(settings.singbox_bin)
    check = subprocess.run(
        [str(binary), "check", "-c", str(output)],
        capture_output=True,
        text=True,
    )
    if check.returncode != 0:
        print(f"sing-box check failed:\n{check.stderr}", file=sys.stderr)
        return 3
    print("sing-box check: OK")

    if args.run:
        log = settings.singbox_log_path
        log.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            [str(binary), "run", "-c", str(output)],
            stdout=log.open("ab"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        print(f"started sing-box pid={process.pid} log={log}")
    else:
        print(f"run: {binary} run -c {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
