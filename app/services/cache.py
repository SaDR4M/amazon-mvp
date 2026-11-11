from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class ProductCache:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                asin TEXT NOT NULL,
                marketplace TEXT NOT NULL,
                data TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                PRIMARY KEY (asin, marketplace)
            )
            """
        )
        self._connection.commit()

    def get(self, asin: str, marketplace: str, ttl_seconds: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT data, fetched_at FROM products WHERE asin = ? AND marketplace = ?",
                (asin, marketplace),
            ).fetchone()
        if row is None:
            return None
        data, fetched_at = row
        if ttl_seconds >= 0 and time.time() - fetched_at > ttl_seconds:
            return None
        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def put(self, asin: str, marketplace: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False, default=str)
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO products (asin, marketplace, data, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(asin, marketplace) DO UPDATE SET
                    data = excluded.data,
                    fetched_at = excluded.fetched_at
                """,
                (asin, marketplace, payload, time.time()),
            )
            self._connection.commit()

    def count(self) -> int:
        with self._lock:
            row = self._connection.execute("SELECT COUNT(*) FROM products").fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()
