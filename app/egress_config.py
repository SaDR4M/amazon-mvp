from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from ipaddress import ip_address
from urllib.parse import urlparse

from app.errors import ConfigValidationError

PROXY_SCHEMES = {"socks5h", "socks5", "http", "https"}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$")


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


def _is_private_host(host: str) -> bool:
    host = host.strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


@dataclass
class EgressConfig:
    name: str
    proxy: str | None = None
    geo: str = "unknown"
    enabled: bool = True
    min_gap_seconds: float = 120.0
    daily_budget: int = 300

    @classmethod
    def from_dict(
        cls,
        data: dict,
        *,
        allow_remote_proxy: bool = False,
    ) -> "EgressConfig":
        if not isinstance(data, dict):
            raise ConfigValidationError("Each egress must be an object")

        name = str(data.get("name") or "").strip()
        if not name:
            raise ConfigValidationError("Egress name is required")
        if len(name) > 64:
            raise ConfigValidationError("Egress name must be 64 characters or less")
        if any(ord(char) < 32 for char in name):
            raise ConfigValidationError("Egress name must not contain control characters")
        if not NAME_RE.fullmatch(name):
            raise ConfigValidationError(
                "Egress name may contain letters, numbers, spaces, dots, underscores and hyphens"
            )

        raw_proxy = data.get("proxy")
        proxy = None
        if raw_proxy not in (None, ""):
            proxy = str(raw_proxy).strip()
            parsed = urlparse(proxy)
            if parsed.scheme not in PROXY_SCHEMES:
                raise ConfigValidationError(
                    "Proxy must start with socks5h://, socks5://, http://, or https://"
                )
            if not parsed.hostname:
                raise ConfigValidationError("Proxy must include a hostname")
            try:
                port = parsed.port
            except ValueError as exc:
                raise ConfigValidationError("Proxy port is invalid") from exc
            if port is None or not (1 <= port <= 65535):
                raise ConfigValidationError("Proxy must include a valid port")
            if not allow_remote_proxy and not _is_private_host(parsed.hostname):
                raise ConfigValidationError(
                    "Only loopback/private proxy hosts are allowed. "
                    "Set ALLOW_REMOTE_PROXY=true only if you understand the risk."
                )

        geo = str(data.get("geo") or "unknown").strip() or "unknown"
        if len(geo) > 16:
            raise ConfigValidationError("geo must be 16 characters or less")
        if len(geo) <= 3:
            geo = geo.upper()

        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigValidationError("enabled must be true or false")

        try:
            min_gap_seconds = float(data.get("min_gap_seconds", 120.0))
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError("min_gap_seconds must be a number") from exc
        if min_gap_seconds < 0:
            raise ConfigValidationError("min_gap_seconds must be >= 0")

        try:
            daily_budget = int(data.get("daily_budget", 300))
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError("daily_budget must be an integer") from exc
        if daily_budget < 1:
            raise ConfigValidationError("daily_budget must be >= 1")

        return cls(
            name=name,
            proxy=proxy,
            geo=geo,
            enabled=enabled,
            min_gap_seconds=min_gap_seconds,
            daily_budget=daily_budget,
        )

    def to_dict(self) -> dict:
        return asdict(self)
