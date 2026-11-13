#!/usr/bin/env python3
"""Turn a VLESS URL into a local Xray SOCKS egress.

The scraper only needs a local SOCKS/HTTP port. This helper is optional: if you
already run v2rayN/sing-box/mihomo, just add that local port to
config/egresses.yaml.

Examples:
  python scripts/vless_egress.py --url "vless://..." --port 10001 --name usa-3
  python scripts/vless_egress.py --url "vless://..." --port 10001 --run

The URL is never printed back. The generated config is written under
config/xray/ and is gitignored.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from app.config import Settings


def _query(url: str) -> tuple[str, dict[str, str], int, str]:
    parsed = urlparse(url)
    if parsed.scheme != "vless":
        raise ValueError("Only vless:// URLs are supported by this helper")
    if not parsed.username:
        raise ValueError("VLESS URL is missing the UUID")
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    host = parsed.hostname
    if not host:
        raise ValueError("VLESS URL is missing the server host")
    port = parsed.port or 443
    return parsed.username, query, port, host


def build_xray_config(url: str, listen_port: int, listen_host: str) -> dict:
    uuid, query, server_port, server = _query(url)

    network = query.get("type", "tcp")
    security = query.get("security", "none")
    stream: dict = {"network": network, "security": security}

    if security == "reality":
        stream["realitySettings"] = {
            "serverName": query.get("sni", ""),
            "fingerprint": query.get("fp", "chrome"),
            "publicKey": query.get("pbk", ""),
            "shortId": query.get("sid", ""),
            "spiderX": unquote(query.get("spx", "/")),
        }
    elif security == "tls":
        stream["tlsSettings"] = {
            "serverName": query.get("sni", server),
            "fingerprint": query.get("fp", "chrome"),
        }

    if network == "ws":
        stream["wsSettings"] = {
            "path": unquote(query.get("path", "/")),
            "headers": {"Host": query.get("host", query.get("sni", server))},
        }
    elif network == "grpc":
        stream["grpcSettings"] = {"serviceName": query.get("serviceName", "")}
    elif network not in {"tcp", "raw"}:
        raise ValueError(f"Unsupported VLESS transport type: {network}")

    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "listen": listen_host,
                "port": listen_port,
                "protocol": "socks",
                "settings": {"udp": False},
            }
        ],
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": server,
                            "port": server_port,
                            "users": [
                                {
                                    "id": uuid,
                                    "encryption": query.get("encryption", "none"),
                                    "flow": query.get("flow", ""),
                                }
                            ],
                        }
                    ]
                },
                "streamSettings": stream,
            }
        ],
    }


def find_xray() -> str | None:
    candidates = [
        shutil.which("xray"),
        str(Path.home() / ".local/share/v2rayN/bin/xray/xray"),
        "/usr/local/bin/xray",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a local Xray egress from a VLESS URL.")
    parser.add_argument("--url", required=True, help="vless://... URL (never printed)")
    parser.add_argument("--port", type=int, required=True, help="Local SOCKS port, e.g. 10001")
    parser.add_argument("--name", default="", help="Egress name; defaults to vless-<port>")
    parser.add_argument("--geo", default="unknown", help="Country label for egresses.yaml")
    parser.add_argument("--output", default="", help="Output config path")
    parser.add_argument("--run", action="store_true", help="Replace this process with xray run")
    args = parser.parse_args()
    settings = Settings()

    name = args.name.strip() or f"vless-{args.port}"
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
    output = (
        Path(args.output)
        if args.output
        else settings.vless_output_dir / f"{safe_name}.json"
    )

    try:
        config = build_xray_config(args.url, args.port, settings.local_proxy_host)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(config, indent=2), encoding="utf-8")
    print(f"wrote {output}")
    print("\nAdd this to config/egresses.yaml:\n")
    print("egresses:")
    print(f"  - name: {name}")
    print(f"    proxy: socks5h://{settings.local_proxy_host}:{args.port}")
    print(f"    geo: {args.geo}")
    print("    enabled: true")
    print("    min_gap_seconds: 60")
    print("    daily_budget: 300")

    if args.run:
        binary = find_xray()
        if not binary:
            print("\nerror: xray binary not found; install xray or use --output and run it yourself", file=sys.stderr)
            return 2
        print(f"\nstarting {binary} (Ctrl-C to stop)")
        os.execv(binary, [binary, "run", "-c", str(output)])
    else:
        binary = find_xray() or "xray"
        print(f"\nRun it with:\n  {binary} run -c {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
