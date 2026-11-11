from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class UsageStore:
    """Daily egress usage counters persisted in SQLite."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS exit_state (
                key TEXT PRIMARY KEY,
                cooldown_until REAL NOT NULL DEFAULT 0,
                retired INTEGER NOT NULL DEFAULT 0,
                consecutive_blocks INTEGER NOT NULL DEFAULT 0,
                last_kind TEXT,
                last_error TEXT,
                updated_at REAL NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS egress_usage (
                day TEXT NOT NULL,
                egress TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0,
                blocks INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                last_latency_ms INTEGER,
                PRIMARY KEY (day, egress)
            )
            """
        )
        self._connection.commit()

    def record(self, egress: str, outcome: str, latency_ms: int | None = None) -> None:
        success = 1 if outcome == "success" else 0
        block = 1 if outcome == "blocked" else 0
        error = 1 if outcome in {"error", "timeout"} else 0
        day = _today()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO egress_usage
                    (day, egress, requests, successes, blocks, errors, last_latency_ms)
                VALUES (?, ?, 1, ?, ?, ?, ?)
                ON CONFLICT(day, egress) DO UPDATE SET
                    requests = requests + 1,
                    successes = successes + excluded.successes,
                    blocks = blocks + excluded.blocks,
                    errors = errors + excluded.errors,
                    last_latency_ms = COALESCE(excluded.last_latency_ms, last_latency_ms)
                """,
                (day, egress, success, block, error, latency_ms),
            )
            self._connection.commit()

    def today(self, egress: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT requests, successes, blocks, errors, last_latency_ms
                FROM egress_usage WHERE day = ? AND egress = ?
                """,
                (_today(), egress),
            ).fetchone()
        if row is None:
            return {
                "requests": 0,
                "successes": 0,
                "blocks": 0,
                "errors": 0,
                "last_latency_ms": None,
            }
        return {
            "requests": int(row[0]),
            "successes": int(row[1]),
            "blocks": int(row[2]),
            "errors": int(row[3]),
            "last_latency_ms": row[4],
        }

    def load_exit_state(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT cooldown_until, retired, consecutive_blocks, last_kind, last_error
                FROM exit_state WHERE key = ?
                """,
                (key,),
            ).fetchone()
        if row is None:
            return None
        return {
            "cooldown_until": float(row[0] or 0),
            "retired": bool(row[1]),
            "consecutive_blocks": int(row[2] or 0),
            "last_kind": row[3],
            "last_error": row[4],
        }

    def save_exit_state(
        self,
        key: str,
        *,
        cooldown_until: float,
        retired: bool,
        consecutive_blocks: int,
        last_kind: str | None,
        last_error: str | None,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO exit_state
                    (key, cooldown_until, retired, consecutive_blocks, last_kind, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    cooldown_until = excluded.cooldown_until,
                    retired = excluded.retired,
                    consecutive_blocks = excluded.consecutive_blocks,
                    last_kind = excluded.last_kind,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    cooldown_until,
                    int(retired),
                    consecutive_blocks,
                    last_kind,
                    last_error,
                    time.time(),
                ),
            )
            self._connection.commit()

    def history(self, days: int = 7) -> list[dict[str, Any]]:
        days = max(1, min(days, 365))
        start = (datetime.now(timezone.utc).date() - timedelta(days=days - 1)).isoformat()
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT day, egress, requests, successes, blocks, errors, last_latency_ms
                FROM egress_usage
                WHERE day >= ?
                ORDER BY day DESC, egress ASC
                """,
                (start,),
            ).fetchall()
        return [
            {
                "day": row[0],
                "egress": row[1],
                "requests": int(row[2]),
                "successes": int(row[3]),
                "blocks": int(row[4]),
                "errors": int(row[5]),
                "last_latency_ms": row[6],
            }
            for row in rows
        ]

    def summary(self, days: int = 7) -> dict[str, Any]:
        rows = self.history(days)
        requests = sum(row["requests"] for row in rows)
        successes = sum(row["successes"] for row in rows)
        blocks = sum(row["blocks"] for row in rows)
        errors = sum(row["errors"] for row in rows)
        return {
            "days": days,
            "requests": requests,
            "successes": successes,
            "blocks": blocks,
            "errors": errors,
            "success_rate": round(successes / requests, 4) if requests else None,
        }

    def close(self) -> None:
        with self._lock:
            self._connection.close()
