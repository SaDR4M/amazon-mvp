from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.db.converters import as_iso

CGROUP_ROOT = Path("/sys/fs/cgroup/system.slice")

DEFAULT_SERVICES: dict[str, str] = {
    "amazon-ae-api": "API",
    "amazon-ae-worker": "Worker",
    "amazon-ae-beat": "Beat",
    "amazon-ae-next": "Admin UI",
    "amazon-ae-soak": "Load runner",
}


@dataclass
class _CpuSample:
    usage_usec: int
    at: float


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text.split()[0])
    except (ValueError, IndexError):
        return None


def _parse_cpu_stat(text: str | None) -> int | None:
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("usage_usec "):
            try:
                return int(line.split()[1])
            except (ValueError, IndexError):
                return None
    return None


def _parse_meminfo(text: str | None) -> dict[str, int]:
    values: dict[str, int] = {}
    if not text:
        return values
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if not rest:
            continue
        parts = rest.split()
        if not parts:
            continue
        try:
            values[key.strip()] = int(parts[0]) * 1024
        except ValueError:
            continue
    return values


def _parse_proc_stat(text: str | None) -> tuple[int, int] | None:
    if not text:
        return None
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        parts = line.split()
        try:
            values = [int(value) for value in parts[1:]]
        except ValueError:
            return None
        if len(values) < 4:
            return None
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle
    return None


def _systemctl_show(unit: str) -> dict[str, str]:
    name = unit if unit.endswith(".service") else f"{unit}.service"
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "show",
                name,
                "--property=ActiveState,MainPID,MemoryCurrent,CPUUsageNSec",
                "--no-pager",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    result: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition("=")
        if key:
            result[key.strip()] = value.strip()
    return result


class SystemMetricsCollector:
    """Collect CPU and memory for the app's systemd services.

    Uses cgroup v2 (which includes child processes, e.g. Celery forks) and falls
    back to ``systemctl show`` when cgroups are not available.
    """

    def __init__(self, services: dict[str, str] | None = None, cache_seconds: float = 1.5):
        self.services = dict(services or DEFAULT_SERVICES)
        self.cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cpu: dict[str, _CpuSample] = {}
        self._host_cpu: _CpuSample | None = None
        self._host_cpu_totals: tuple[int, int] | None = None
        self._cached_at = 0.0
        self._cached: dict[str, Any] | None = None

    async def collect(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._collect_sync)

    def _collect_sync(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if self._cached is not None and now - self._cached_at < self.cache_seconds:
                return self._cached
            payload = {
                "collected_at": as_iso(datetime.now(timezone.utc)),
                "host": self._host_metrics(),
                "services": [
                    self._service_metrics(unit, label)
                    for unit, label in self.services.items()
                ],
            }
            self._cached = payload
            self._cached_at = now
            return payload

    def _service_metrics(self, unit: str, label: str) -> dict[str, Any]:
        cgroup = CGROUP_ROOT / f"{unit}.service"
        cgroup_exists = cgroup.is_dir()
        memory_bytes: int | None = None
        usage_usec: int | None = None
        pid: int | None = None
        active = "unknown"

        if cgroup_exists:
            active = "active"
            memory_bytes = _read_int(cgroup / "memory.current")
            usage_usec = _parse_cpu_stat(_read_text(cgroup / "cpu.stat"))
            pid = _read_int(cgroup / "cgroup.procs")

        if not cgroup_exists or memory_bytes is None:
            info = _systemctl_show(unit)
            if info:
                active = info.get("ActiveState") or active
                try:
                    pid = int(info.get("MainPID") or 0) or None
                except ValueError:
                    pid = None
                raw_memory = info.get("MemoryCurrent", "")
                if raw_memory.isdigit():
                    memory_bytes = int(raw_memory)
                raw_cpu = info.get("CPUUsageNSec", "")
                if raw_cpu.isdigit():
                    usage_usec = int(raw_cpu) // 1000

        cpu_percent = self._cpu_percent(unit, usage_usec)
        return {
            "unit": unit,
            "label": label,
            "active": active,
            "pid": pid,
            "cpu_percent": cpu_percent,
            "memory_bytes": memory_bytes,
            "available": usage_usec is not None or memory_bytes is not None,
        }

    def _cpu_percent(self, unit: str, usage_usec: int | None) -> float | None:
        if usage_usec is None:
            return None
        now = time.monotonic()
        previous = self._cpu.get(unit)
        self._cpu[unit] = _CpuSample(usage_usec=usage_usec, at=now)
        if previous is None or now <= previous.at:
            return None
        delta = usage_usec - previous.usage_usec
        if delta < 0:
            return None
        return round(delta / ((now - previous.at) * 1_000_000) * 100, 2)

    def _host_metrics(self) -> dict[str, Any]:
        host: dict[str, Any] = {
            "cpu_percent": None,
            "mem_total": None,
            "mem_used": None,
            "load1": None,
        }
        try:
            host["load1"] = round(os.getloadavg()[0], 2)
        except (OSError, AttributeError):
            pass

        meminfo = _parse_meminfo(_read_text(Path("/proc/meminfo")))
        total = meminfo.get("MemTotal")
        available = meminfo.get("MemAvailable")
        if total:
            host["mem_total"] = total
            if available is not None:
                host["mem_used"] = max(0, total - available)

        totals = _parse_proc_stat(_read_text(Path("/proc/stat")))
        now = time.monotonic()
        if totals is not None:
            if self._host_cpu_totals is not None and self._host_cpu is not None:
                total_delta = totals[0] - self._host_cpu_totals[0]
                idle_delta = totals[1] - self._host_cpu_totals[1]
                elapsed = now - self._host_cpu.at
                if total_delta > 0 and elapsed > 0:
                    busy = max(0, total_delta - idle_delta)
                    host["cpu_percent"] = round(busy / total_delta * 100, 2)
            self._host_cpu_totals = totals
            self._host_cpu = _CpuSample(usage_usec=0, at=now)
        return host
