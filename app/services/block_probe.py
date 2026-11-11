from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class BlockProbeStore:
    """Read-only view of the block probe SQLite results."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection | None:
        if not self.path.exists():
            return None
        try:
            return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
        except sqlite3.Error:
            return None

    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        connection = self._connect()
        if connection is None:
            return []
        try:
            cursor = connection.execute(
                """
                SELECT id, egress, proxy_display, started_at, finished_at, interval_s,
                       max_requests, urls_json, phase, status, attempts_before_block,
                       successes_before_block, first_block_at, released_at,
                       block_duration_s, block_reason, last_error, exit_ip_start, exit_ip_end
                FROM block_probe_runs
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 100)),),
            )
            columns = [description[0] for description in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except sqlite3.Error:
            return []
        finally:
            connection.close()

    def attempts(self, run_id: str) -> list[dict[str, Any]]:
        connection = self._connect()
        if connection is None:
            return []
        try:
            cursor = connection.execute(
                """
                SELECT seq, phase, started_at, asin, url, http_status, latency_ms,
                       transfer_bytes, body_bytes, classification, reason
                FROM block_probe_attempts
                WHERE run_id = ?
                ORDER BY seq ASC
                """,
                (run_id,),
            )
            columns = [description[0] for description in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        except sqlite3.Error:
            return []
        finally:
            connection.close()

    def snapshot(self, limit: int = 20, attempts_limit: int = 100) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for run in self.runs(limit):
            attempts = self.attempts(run["id"])
            result.append({"run": run, "attempts": attempts[-attempts_limit:]})
        return result
