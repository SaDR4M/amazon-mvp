from __future__ import annotations

import statistics
import time
from collections import deque
from typing import Any


class Stats:
    def __init__(self) -> None:
        self.started_at = time.time()
        self.requests_total = 0
        self.cache_hits = 0
        self.cache_misses = 0
        self.fetch_success = 0
        self.fetch_blocked = 0
        self.fetch_errors = 0
        self.jobs_created = 0
        self.jobs_succeeded = 0
        self.jobs_failed = 0
        self._latencies: deque[float] = deque(maxlen=500)

    def observe_latency(self, duration_ms: float) -> None:
        self._latencies.append(duration_ms)

    def snapshot(self) -> dict[str, Any]:
        latencies = list(self._latencies)
        avg = round(statistics.fmean(latencies), 1) if latencies else None
        p95 = None
        if latencies:
            ordered = sorted(latencies)
            index = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
            p95 = round(ordered[index], 1)
        return {
            "uptime_seconds": int(time.time() - self.started_at),
            "requests_total": self.requests_total,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "fetch_success": self.fetch_success,
            "fetch_blocked": self.fetch_blocked,
            "fetch_errors": self.fetch_errors,
            "jobs_created": self.jobs_created,
            "jobs_succeeded": self.jobs_succeeded,
            "jobs_failed": self.jobs_failed,
            "avg_latency_ms": avg,
            "p95_latency_ms": p95,
        }
