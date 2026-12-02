from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import random
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.admin.config_store import ConfigStore
from app.config import Settings
from app.egress_config import EgressConfig, masked_proxy
from app.errors import (
    AllEgressesBlockedError,
    BlockedError,
    ConfigNotFoundError,
    EgressBudgetExceededError,
    ProductNotFoundError,
    UpstreamError,
    UpstreamTimeoutError,
)
from app.fetchers.base import FetchResult
from app.fetchers.policy import (
    ERROR_COOLDOWN,
    ERROR_COOLDOWN_AFTER,
    classify,
    cooldown_seconds,
    is_block,
)
from app.marketplaces import Marketplace, build_marketplaces
from app.services.usage import UsageStore

logger = logging.getLogger(__name__)

DISCOVERY_TIMEOUT = 15


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _safe(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)


async def discover_exit_ip(proxy: str, url: str, timeout: int = DISCOVERY_TIMEOUT) -> str | None:
    """Return the public IP seen through a proxy. Uses a non-Amazon endpoint."""
    args = ["curl", "-sS", "--max-time", str(timeout), "--connect-timeout", "8", "--proxy", proxy, url]
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except OSError:
        return None
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout + 5)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return None
    if process.returncode != 0:
        return None
    try:
        return str(ipaddress.ip_address(stdout.decode(errors="ignore").strip()))
    except ValueError:
        return None


@dataclass(eq=False)
class ExitState:
    """One real exit IP. All proxy ports that resolve to this IP share this state."""

    key: str
    ip: str | None
    ports: list[EgressConfig]
    geo: str
    gap_seconds: float
    daily_cap: int
    settings: Settings
    tmp_dir: Path
    cookie_dir: Path
    state_store: UsageStore | None = None
    on_event: Callable[[str, str, int | None], Awaitable[None]] | None = None
    marketplaces: dict[str, Marketplace] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    next_allowed_at: float = 0.0
    last_request_at: float = 0.0
    cooldown_until: float = 0.0
    retired: bool = False
    consecutive_blocks: int = 0
    consecutive_errors: int = 0
    day: str = field(default_factory=_today)
    requests_today: int = 0
    successes: int = 0
    blocks: int = 0
    errors: int = 0
    last_status: int | None = None
    last_kind: str | None = None
    last_latency_ms: int | None = None
    last_error: str | None = None

    @property
    def cookie_path(self) -> Path:
        return self.cookie_dir / f"{_safe(self.key)}.cookies.txt"

    @property
    def cooling(self) -> bool:
        return self.cooldown_until > time.time()

    def enabled_ports(self) -> list[EgressConfig]:
        return [port for port in self.ports if port.enabled]

    def pick_port(self, port: EgressConfig | None = None) -> EgressConfig | None:
        if port is not None:
            return port
        enabled = self.enabled_ports()
        return enabled[0] if enabled else None

    def _reset_day(self) -> None:
        today = _today()
        if today != self.day:
            self.day = today
            self.requests_today = 0

    def available(self) -> bool:
        self._reset_day()
        return (
            not self.retired
            and not self.cooling
            and self.pick_port() is not None
            and (self.ip is not None or self.settings.allow_unverified_exits)
            and self.requests_today < self.daily_cap
        )

    def retry_after(self) -> int:
        self._reset_day()
        if self.retired:
            return 86400
        if self.cooling:
            return max(1, int(self.cooldown_until - time.time()))
        if self.requests_today >= self.daily_cap:
            tomorrow = datetime.now(timezone.utc).date().toordinal() + 1
            next_day = datetime.fromordinal(tomorrow).replace(tzinfo=timezone.utc)
            return max(1, int((next_day - datetime.now(timezone.utc)).total_seconds()))
        if self.next_allowed_at > time.time():
            return max(1, int(self.next_allowed_at - time.time()) + 1)
        return 60

    def copy_state(self, other: "ExitState") -> None:
        for attribute in (
            "next_allowed_at",
            "last_request_at",
            "cooldown_until",
            "retired",
            "consecutive_blocks",
            "consecutive_errors",
            "day",
            "requests_today",
            "successes",
            "blocks",
            "errors",
            "last_status",
            "last_kind",
            "last_latency_ms",
            "last_error",
        ):
            setattr(self, attribute, getattr(other, attribute))

    async def hydrate_state(self) -> None:
        if self.state_store is None:
            return
        saved = await self.state_store.load_exit_state(self.key)
        if saved is None:
            return
        self.cooldown_until = saved["cooldown_until"]
        self.retired = saved["retired"]
        self.consecutive_blocks = saved["consecutive_blocks"]
        self.last_kind = saved["last_kind"]
        self.last_error = saved["last_error"]

    async def persist(self) -> None:
        if self.state_store is None:
            return
        await self.state_store.save_exit_state(
            self.key,
            cooldown_until=self.cooldown_until,
            retired=self.retired,
            consecutive_blocks=self.consecutive_blocks,
            last_kind=self.last_kind,
            last_error=self.last_error,
        )

    def _schedule_next(self) -> None:
        jitter = self.settings.gap_jitter
        gap = self.gap_seconds * random.uniform(1 - jitter, 1 + jitter)
        self.next_allowed_at = time.time() + max(0.0, gap)

    async def _wait_turn(self) -> None:
        wait = self.next_allowed_at - time.time()
        if wait > 0:
            await asyncio.sleep(wait)

    def _after_attempt(self, started: float) -> None:
        self.last_request_at = time.time()
        self.requests_today += 1
        self.last_latency_ms = int((time.perf_counter() - started) * 1000)
        self._schedule_next()

    async def _notify(self, port: EgressConfig, outcome: str) -> None:
        if self.on_event is None:
            return
        try:
            await self.on_event(port.name, outcome, self.last_latency_ms)
        except Exception:  # noqa: BLE001 - usage recording must not break fetching
            logger.exception("usage callback failed for exit=%s", self.key)

    async def _record_error(self, outcome: str, port: EgressConfig, message: str) -> None:
        self.errors += 1
        self.consecutive_errors += 1
        self.last_error = message
        await self._notify(port, outcome)
        if self.consecutive_errors >= ERROR_COOLDOWN_AFTER:
            self.cooldown_until = time.time() + ERROR_COOLDOWN
            self.consecutive_errors = 0
            await self.persist()

    async def _on_block(self, kind: str, port: EgressConfig, status: int) -> None:
        self.blocks += 1
        self.consecutive_blocks += 1
        self.consecutive_errors = 0
        self.cookie_path.unlink(missing_ok=True)
        self.cooldown_until = time.time() + cooldown_seconds(kind, self.consecutive_blocks)
        self.last_error = f"blocked: {kind} status={status}"
        if self.consecutive_blocks >= self.settings.block_retire_after:
            self.retired = True
            self.last_error += " (retired)"
        await self.persist()
        await self._notify(port, "blocked")
        logger.warning(
            "exit=%s blocked kind=%s consecutive=%s cooldown_s=%s retired=%s",
            self.key,
            kind,
            self.consecutive_blocks,
            int(self.cooldown_until - time.time()),
            self.retired,
        )

    def _marketplace(self, code: str) -> Marketplace:
        return self.marketplaces.get(code) or self.marketplaces.get("ae") or next(iter(self.marketplaces.values()))

    async def _curl(self, url: str, port: EgressConfig, referer: bool = True, marketplace: str = "ae") -> tuple[int, str]:
        market = self._marketplace(marketplace)
        fd, tmp_name = tempfile.mkstemp(prefix="amazon-ae-", suffix=".html", dir=str(self.tmp_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)
        args = [
            self.settings.curl_binary,
            "-sS",
            "-L",
            "--compressed",
            "--max-redirs",
            "5",
            "--connect-timeout",
            "15",
            "--max-time",
            str(int(self.settings.request_timeout_seconds)),
            "-A",
            self.settings.user_agent,
            "-H",
            f"Accept-Language: {market.accept_language}",
            "-H",
            "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "--cookie-jar",
            str(self.cookie_path),
            "-o",
            str(tmp_path),
            "-w",
            "%{http_code}",
        ]
        if referer:
            args.extend(["-H", f"Referer: {market.homepage}"])
        if self.cookie_path.exists():
            args.extend(["--cookie", str(self.cookie_path)])
        if port.proxy:
            args.extend(["--proxy", port.proxy])
        args.append(url)

        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=self.settings.request_timeout_seconds + 10
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            tmp_path.unlink(missing_ok=True)
            raise UpstreamTimeoutError(f"curl timed out after {self.settings.request_timeout_seconds}s")

        try:
            body = tmp_path.read_text(encoding="utf-8", errors="ignore")
        finally:
            tmp_path.unlink(missing_ok=True)

        stderr_text = stderr.decode("utf-8", errors="ignore").strip()
        if port.proxy:
            stderr_text = stderr_text.replace(port.proxy, "[proxy]")
        lines = stdout.decode("utf-8", errors="ignore").strip().splitlines()
        status = int(lines[-1]) if lines and lines[-1].isdigit() else 0
        if process.returncode != 0:
            raise UpstreamError(f"curl failed through {port.name}: {stderr_text[:300] or process.returncode}")
        if status == 0:
            raise UpstreamError(f"curl returned no HTTP status through {port.name}")
        return status, body

    async def _warmup(self, port: EgressConfig, marketplace: str = "ae") -> None:
        started = time.perf_counter()
        try:
            status, _ = await self._curl(
                self._marketplace(marketplace).homepage, port, referer=False, marketplace=marketplace
            )
            logger.info("exit=%s warmup status=%s", self.key, status)
        except (UpstreamError, UpstreamTimeoutError) as exc:
            logger.info("exit=%s warmup failed: %s", self.key, exc)
        finally:
            self._after_attempt(started)

    async def fetch(
        self, url: str, port: EgressConfig | None = None, *, marketplace: str = "ae"
    ) -> FetchResult:
        self._reset_day()
        port = self.pick_port(port)
        if port is None or not port.enabled:
            raise BlockedError(f"Exit {self.key} has no enabled proxy", reason="disabled")

        async with self.lock:
            self._reset_day()
            if self.retired:
                raise BlockedError(
                    f"Exit {self.key} is retired after repeated blocks",
                    reason="retired",
                    retry_after=self.retry_after(),
                )
            if self.cooling:
                raise BlockedError(
                    f"Exit {self.key} is cooling down",
                    reason="cooldown",
                    retry_after=self.retry_after(),
                )
            if self.requests_today >= self.daily_cap:
                raise EgressBudgetExceededError(
                    f"Exit {self.key} reached its daily cap",
                    retry_after=self.retry_after(),
                )

            await self._wait_turn()
            if self.settings.warmup_enabled and not self.cookie_path.exists():
                await self._warmup(port, marketplace)
                await self._wait_turn()

            started = time.perf_counter()
            try:
                status, body = await self._curl(url, port, marketplace=marketplace)
            except UpstreamTimeoutError:
                self._after_attempt(started)
                await self._record_error("timeout", port, "timeout")
                raise
            except UpstreamError as exc:
                self._after_attempt(started)
                await self._record_error("error", port, str(exc)[:300])
                raise

            self._after_attempt(started)
            kind = classify(status, body)
            self.last_status = status
            self.last_kind = kind

            if kind == "ok":
                self.successes += 1
                self.consecutive_blocks = 0
                self.consecutive_errors = 0
                self.last_error = None
                await self.persist()
                await self._notify(port, "success")
                logger.info(
                    "exit=%s port=%s ok ms=%s url=%s", self.key, port.name, self.last_latency_ms, url
                )
                return FetchResult(html=body, egress=port.name, elapsed_ms=self.last_latency_ms or 0)

            if kind == "not_found":
                await self._record_error("error", port, "not_found")
                raise ProductNotFoundError(f"Amazon returned 404 for {url}")

            if is_block(kind):
                await self._on_block(kind, port, status)
                raise BlockedError(
                    f"Amazon blocked exit {self.key} ({kind}); cooling down",
                    reason=kind,
                    retry_after=max(1, int(self.cooldown_until - time.time())),
                )

            await self._record_error("error", port, f"{kind} status={status}")
            raise UpstreamError(f"Unexpected {kind} (HTTP {status}) through {port.name}")

    def snapshot(self) -> dict[str, Any]:
        self._reset_day()
        now = time.time()
        return {
            "key": self.key,
            "ip": self.ip,
            "verified": self.ip is not None,
            "geo": self.geo,
            "ports": [port.name for port in self.ports],
            "enabled_ports": len(self.enabled_ports()),
            "gap_seconds": self.gap_seconds,
            "daily_cap": self.daily_cap,
            "requests_today": self.requests_today,
            "successes": self.successes,
            "blocks": self.blocks,
            "errors": self.errors,
            "consecutive_blocks": self.consecutive_blocks,
            "retired": self.retired,
            "available": self.available(),
            "cooldown_remaining_seconds": max(0, int(self.cooldown_until - now)),
            "next_request_in_seconds": max(0, int(self.next_allowed_at - now)),
            "last_status": self.last_status,
            "last_kind": self.last_kind,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            "cookie_present": self.cookie_path.exists(),
        }


@dataclass
class PortRef:
    config: EgressConfig
    exit: ExitState


class CurlFetcher:
    """Fetches Amazon pages through local proxies, grouped by real exit IP."""

    def __init__(
        self,
        settings: Settings,
        config_store: ConfigStore | None = None,
        usage: UsageStore | None = None,
    ) -> None:
        self.settings = settings
        self.marketplaces = build_marketplaces(settings)
        self.tmp_dir = Path(settings.tmp_dir)
        self.cookie_dir = Path(settings.cookie_dir)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        self.config_store = config_store or ConfigStore(
            settings.egress_config_path,
            allow_remote_proxy=settings.allow_remote_proxy,
        )
        self.usage = usage
        self._lock = asyncio.Lock()
        self._discovered: dict[str, str] = {}
        self.exits: dict[str, ExitState] = {}
        self.ports: dict[str, EgressConfig] = {}
        self._port_to_exit: dict[str, str] = {}
        self._load_exits()

    def _load_exits(self) -> list[ExitState]:
        configs = self.config_store.load()
        if not configs:
            logger.warning("No proxies configured; using a direct connection (high block risk)")
            configs = [
                EgressConfig(
                    name="direct",
                    proxy=None,
                    geo="unknown",
                    min_gap_seconds=self.settings.min_request_gap_seconds,
                    daily_budget=self.settings.daily_budget_per_egress,
                )
            ]

        groups: dict[str, list[EgressConfig]] = {}
        for config in configs:
            ip = self._discovered.get(config.proxy) if config.proxy else None
            key = f"ip:{ip}" if ip else f"port:{config.name}"
            groups.setdefault(key, []).append(config)

        previous = self.exits
        exits: dict[str, ExitState] = {}
        port_to_exit: dict[str, str] = {}
        new_exits: list[ExitState] = []
        for key, ports in groups.items():
            ip = key[3:] if key.startswith("ip:") else None
            geo = next((port.geo for port in ports if port.geo.upper() == "AE"), ports[0].geo)
            exit_state = ExitState(
                key=key,
                ip=ip,
                ports=ports,
                geo=geo,
                gap_seconds=max(port.min_gap_seconds for port in ports),
                daily_cap=min([self.settings.daily_budget_per_ip] + [port.daily_budget for port in ports]),
                settings=self.settings,
                tmp_dir=self.tmp_dir,
                cookie_dir=self.cookie_dir,
                state_store=self.usage,
                on_event=self._record_usage,
                marketplaces=self.marketplaces,
            )
            if key in previous:
                exit_state.copy_state(previous[key])
            else:
                new_exits.append(exit_state)
            exits[key] = exit_state
            for port in ports:
                port_to_exit[port.name] = key

        self.exits = exits
        self._port_to_exit = port_to_exit
        self.ports = {port.name: port for port in configs}
        return new_exits

    async def _hydrate(self, exits: list[ExitState]) -> None:
        for exit_state in exits:
            await exit_state.hydrate_state()
            if self.usage is not None:
                totals = {
                    "requests": 0,
                    "successes": 0,
                    "blocks": 0,
                    "errors": 0,
                    "last_latency_ms": None,
                }
                for port in exit_state.ports:
                    today = await self.usage.today(port.name)
                    for key in ("requests", "successes", "blocks", "errors"):
                        totals[key] += int(today[key] or 0)
                    if today["last_latency_ms"] is not None:
                        totals["last_latency_ms"] = today["last_latency_ms"]
                exit_state.requests_today = totals["requests"]
                exit_state.successes = totals["successes"]
                exit_state.blocks = totals["blocks"]
                exit_state.errors = totals["errors"]
                exit_state.last_latency_ms = totals["last_latency_ms"]

    async def initialize(self) -> None:
        """Hydrate persisted exit state and today's counters after construction."""
        await self._hydrate(list(self.exits.values()))

    async def _record_usage(self, port_name: str, outcome: str, latency_ms: int | None) -> None:
        if self.usage is not None:
            await self.usage.record(port_name, outcome, latency_ms)

    def exit_for_port(self, name: str) -> ExitState | None:
        key = self._port_to_exit.get(name)
        return self.exits.get(key) if key else None

    def get_egress(self, name: str) -> PortRef | None:
        config = self.ports.get(name)
        exit_state = self.exit_for_port(name)
        if config is None or exit_state is None:
            return None
        return PortRef(config=config, exit=exit_state)

    async def reload(self) -> None:
        async with self._lock:
            await self._hydrate(self._load_exits())

    async def discover_exit_ips(self, force: bool = False, concurrency: int = 10) -> dict[str, Any]:
        proxies = sorted(
            {
                port.proxy
                for port in self.ports.values()
                if port.proxy and port.enabled and (force or port.proxy not in self._discovered)
            }
        )
        semaphore = asyncio.Semaphore(concurrency)

        async def one(proxy: str) -> tuple[str, str | None]:
            async with semaphore:
                ip = await discover_exit_ip(proxy, self.settings.exit_discovery_url)
                if ip:
                    self._discovered[proxy] = ip
                return proxy, ip

        results = await asyncio.gather(*(one(proxy) for proxy in proxies))
        await self._hydrate(self._load_exits())
        return {
            "checked": len(proxies),
            "found": sum(1 for _, ip in results if ip),
            "failed": [masked_proxy(proxy) for proxy, ip in results if not ip],
            "exit_ips": len(self.exits),
        }

    async def add_egress(self, config: EgressConfig) -> None:
        async with self._lock:
            self.config_store.add(config)
            if config.proxy:
                ip = await discover_exit_ip(config.proxy, self.settings.exit_discovery_url)
                if ip:
                    self._discovered[config.proxy] = ip
            await self._hydrate(self._load_exits())

    async def update_egress(self, name: str, patch: dict) -> None:
        async with self._lock:
            updated = self.config_store.update(name, patch)
            if "proxy" in patch and updated.proxy:
                ip = await discover_exit_ip(updated.proxy, self.settings.exit_discovery_url)
                if ip:
                    self._discovered[updated.proxy] = ip
            await self._hydrate(self._load_exits())

    async def remove_egress(self, name: str) -> None:
        async with self._lock:
            self.config_store.remove(name)
            await self._hydrate(self._load_exits())

    async def reset_exit(self, key: str) -> None:
        exit_state = self.exits.get(key)
        if exit_state is None:
            raise ConfigNotFoundError(f"Exit not found: {key}")
        async with exit_state.lock:
            exit_state.retired = False
            exit_state.consecutive_blocks = 0
            exit_state.consecutive_errors = 0
            exit_state.cooldown_until = 0.0
            exit_state.cookie_path.unlink(missing_ok=True)
            await exit_state.persist()

    async def test_egress(self, name: str, url: str) -> dict[str, Any]:
        ref = self.get_egress(name)
        if ref is None:
            raise ConfigNotFoundError(f"Egress not found: {name}")
        exit_state = ref.exit
        if not ref.config.enabled or not exit_state.available():
            return {
                "ok": False,
                "blocked": exit_state.cooling or exit_state.retired,
                "egress": name,
                "url": url,
                "http_status": exit_state.last_status,
                "latency_ms": exit_state.last_latency_ms,
                "error": "proxy disabled, exit cooling/retired, or over its daily cap",
                "retry_after": exit_state.retry_after(),
            }
        try:
            await exit_state.fetch(url, port=ref.config)
            return {
                "ok": True,
                "blocked": False,
                "egress": name,
                "url": url,
                "http_status": exit_state.last_status,
                "latency_ms": exit_state.last_latency_ms,
                "error": None,
            }
        except BlockedError as exc:
            return {
                "ok": False,
                "blocked": True,
                "egress": name,
                "url": url,
                "http_status": exit_state.last_status,
                "latency_ms": exit_state.last_latency_ms,
                "error": exc.message,
                "retry_after": exc.retry_after,
            }
        except ProductNotFoundError as exc:
            return {
                "ok": False,
                "blocked": False,
                "egress": name,
                "url": url,
                "http_status": 404,
                "latency_ms": exit_state.last_latency_ms,
                "error": exc.message,
            }
        except Exception as exc:  # noqa: BLE001 - report test failures to the UI
            return {
                "ok": False,
                "blocked": False,
                "egress": name,
                "url": url,
                "http_status": exit_state.last_status,
                "latency_ms": exit_state.last_latency_ms,
                "error": str(exc)[:500],
            }

    async def _sync_exit_state(self, exits: list[ExitState]) -> None:
        if self.usage is None or not exits:
            return
        saved_states = await self.usage.load_exit_states([exit_state.key for exit_state in exits])
        for exit_state in exits:
            saved = saved_states.get(exit_state.key)
            if saved is None:
                continue
            exit_state.cooldown_until = saved["cooldown_until"]
            exit_state.retired = saved["retired"]
            exit_state.consecutive_blocks = saved["consecutive_blocks"]
            exit_state.last_kind = saved["last_kind"]
            exit_state.last_error = saved["last_error"]
            exit_state.next_allowed_at = saved.get("next_allowed_at", 0.0)

    async def fetch(self, url: str, *, marketplace: str = "ae") -> FetchResult:
        async with self._lock:
            exits = list(self.exits.values())
        await self._sync_exit_state(exits)

        candidates = [exit_state for exit_state in exits if exit_state.available()]
        if not candidates:
            retry_after = min((exit_state.retry_after() for exit_state in exits), default=60)
            raise AllEgressesBlockedError(
                "All exit IPs are cooling down, retired, or over their daily cap",
                retry_after=retry_after,
            )

        now = time.time()
        prefer = (
            self.marketplaces.get(marketplace) or self.marketplaces.get("ae")
        )
        prefer = (prefer.prefer_geo or "").upper() if prefer else ""
        candidates.sort(
            key=lambda exit_state: (
                0 if exit_state.geo.upper() == prefer and exit_state.next_allowed_at <= now else 1,
                exit_state.next_allowed_at,
            )
        )

        last_error: Exception | None = None
        # Each candidate is a distinct exit IP, so a retry never reuses the same IP.
        for exit_state in candidates[: self.settings.max_fetch_attempts]:
            if self.usage is not None:
                acquired = await self.usage.acquire_exit_slot(
                    exit_state.key,
                    exit_state.gap_seconds,
                    cooldown_until=exit_state.cooldown_until,
                    retired=exit_state.retired,
                    last_kind=exit_state.last_kind,
                    last_error=exit_state.last_error,
                )
                if not acquired:
                    await self._sync_exit_state([exit_state])
                    continue
                exit_state.next_allowed_at = 0.0
            try:
                return await exit_state.fetch(url, marketplace=marketplace)
            except ProductNotFoundError:
                raise
            except (BlockedError, EgressBudgetExceededError, UpstreamError, UpstreamTimeoutError) as exc:
                last_error = exc

        if isinstance(last_error, BlockedError):
            raise AllEgressesBlockedError(str(last_error), retry_after=last_error.retry_after or 60)
        if last_error is not None:
            raise last_error
        if candidates:
            retry_after = min(
                (exit_state.retry_after() for exit_state in candidates), default=60
            )
            raise AllEgressesBlockedError(
                "All exit IPs are cooling down, over budget, or waiting for the pacing slot",
                retry_after=max(1, retry_after),
            )
        raise AllEgressesBlockedError("No exit IP could fetch the product", retry_after=60)

    async def close(self) -> None:
        return None

    def snapshot(self) -> list[dict]:
        result: list[dict] = []
        for name, config in self.ports.items():
            exit_state = self.exit_for_port(name)
            if exit_state is None:
                continue
            exit_snap = exit_state.snapshot()
            result.append(
                {
                    "name": name,
                    "geo": config.geo,
                    "enabled": config.enabled,
                    "available": config.enabled and exit_snap["available"],
                    "proxy_configured": bool(config.proxy),
                    "proxy_display": masked_proxy(config.proxy),
                    "exit_key": exit_state.key,
                    "exit_ip": exit_state.ip,
                    "exit_retired": exit_state.retired,
                    "min_gap_seconds": config.min_gap_seconds,
                    "cooldown_remaining_seconds": exit_snap["cooldown_remaining_seconds"],
                    "requests_today": exit_snap["requests_today"],
                    "daily_budget": config.daily_budget,
                    "successes": exit_snap["successes"],
                    "blocks": exit_snap["blocks"],
                    "errors": exit_snap["errors"],
                    "last_latency_ms": exit_state.last_latency_ms,
                    "last_status": exit_state.last_status,
                    "last_error": exit_state.last_error,
                    "today_requests": exit_snap["requests_today"],
                    "today_successes": exit_snap["successes"],
                    "today_blocks": exit_snap["blocks"],
                    "today_errors": exit_snap["errors"],
                }
            )
        return result

    def exits_snapshot(self) -> list[dict]:
        return [exit_state.snapshot() for exit_state in self.exits.values()]
