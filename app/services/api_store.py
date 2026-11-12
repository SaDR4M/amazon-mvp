from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _iso(timestamp: float | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _start_of_today() -> float:
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp()


def _start_of_window(days: int) -> float:
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=max(0, days - 1))
    return start.timestamp()


class ApiStore:
    """Clients, API keys and per-request usage events."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_clients (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT,
                notes TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                daily_quota INTEGER NOT NULL DEFAULT 1000,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS api_keys (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                key_prefix TEXT NOT NULL,
                label TEXT,
                created_at REAL NOT NULL,
                last_used_at REAL,
                revoked_at REAL
            );
            CREATE TABLE IF NOT EXISTS api_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id TEXT,
                user_id TEXT,
                key_id TEXT,
                ts REAL NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status INTEGER NOT NULL,
                latency_ms INTEGER NOT NULL,
                asin TEXT,
                cache_hit INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_api_events_client_ts
                ON api_events(client_id, ts);
            CREATE INDEX IF NOT EXISTS idx_api_events_ts ON api_events(ts);
            """
        )
        columns = {row[1] for row in self._connection.execute("PRAGMA table_info(api_events)")}
        if "client_id" in columns:
            client_info = next(
                row for row in self._connection.execute("PRAGMA table_info(api_events)")
                if row[1] == "client_id"
            )
            if client_info[3]:  # NOT NULL on legacy databases; JWT events have no client_id.
                self._connection.executescript(
                    """
                    ALTER TABLE api_events RENAME TO api_events_old;
                    CREATE TABLE api_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        client_id TEXT,
                        user_id TEXT,
                        key_id TEXT,
                        ts REAL NOT NULL,
                        method TEXT NOT NULL,
                        path TEXT NOT NULL,
                        status INTEGER NOT NULL,
                        latency_ms INTEGER NOT NULL,
                        asin TEXT,
                        cache_hit INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO api_events
                        (id, client_id, user_id, key_id, ts, method, path, status,
                         latency_ms, asin, cache_hit)
                    SELECT id, client_id, NULL, key_id, ts, method, path, status,
                           latency_ms, asin, cache_hit
                    FROM api_events_old;
                    DROP TABLE api_events_old;
                    """
                )
                columns = {row[1] for row in self._connection.execute("PRAGMA table_info(api_events)")}
        if "user_id" not in columns:
            self._connection.execute("ALTER TABLE api_events ADD COLUMN user_id TEXT")
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_events_client_ts ON api_events(client_id, ts)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_events_user_ts ON api_events(user_id, ts)"
        )
        self._connection.execute("CREATE INDEX IF NOT EXISTS idx_api_events_ts ON api_events(ts)")
        self._connection.commit()

    # ---------- clients ----------

    def create_client(
        self,
        name: str,
        email: str | None = None,
        notes: str | None = None,
        daily_quota: int = 1000,
    ) -> dict[str, Any]:
        client_id = "cli_" + uuid.uuid4().hex
        created = time.time()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO api_clients (id, name, email, notes, active, daily_quota, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (client_id, name.strip(), (email or "").strip() or None, (notes or "").strip() or None, daily_quota, created),
            )
            self._connection.commit()
        return self.get_client(client_id) or {}

    def get_client(self, client_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT id, name, email, notes, active, daily_quota, created_at FROM api_clients WHERE id = ?",
                (client_id,),
            ).fetchone()
        if row is None:
            return None
        return self._client_view(row)

    def list_clients(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT id, name, email, notes, active, daily_quota, created_at FROM api_clients ORDER BY created_at DESC"
            ).fetchall()
        return [self._client_view(row) for row in rows]

    def update_client(self, client_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"name", "email", "notes", "active", "daily_quota"}
        fields = {key: value for key, value in patch.items() if key in allowed}
        if not fields:
            return self.get_client(client_id)
        if "name" in fields:
            fields["name"] = str(fields["name"]).strip()
        if "active" in fields:
            fields["active"] = 1 if fields["active"] else 0
        if "daily_quota" in fields:
            fields["daily_quota"] = max(1, int(fields["daily_quota"]))
        columns = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            self._connection.execute(
                f"UPDATE api_clients SET {columns} WHERE id = ?",
                (*fields.values(), client_id),
            )
            self._connection.commit()
        return self.get_client(client_id)

    def _client_view(self, row: tuple) -> dict[str, Any]:
        client_id, name, email, notes, active, quota, created = row
        keys = self.list_keys(client_id)
        return {
            "id": client_id,
            "name": name,
            "email": email,
            "notes": notes,
            "active": bool(active),
            "daily_quota": int(quota),
            "created_at": _iso(created),
            "keys": keys,
            "key_count": len(keys),
            "active_keys": sum(1 for key in keys if key["active"]),
            "usage_today": self.usage_summary(client_id, 1),
            "usage_7d": self.usage_summary(client_id, 7),
            "last_used_at": max((key["last_used_at"] or "" for key in keys), default="") or None,
        }

    # ---------- keys ----------

    def create_key(self, client_id: str, label: str | None = None) -> dict[str, Any]:
        if self.get_client(client_id) is None:
            raise KeyError(client_id)
        raw = "amz_" + secrets.token_urlsafe(32)
        key_id = "key_" + uuid.uuid4().hex
        prefix = raw[:12]
        created = time.time()
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO api_keys (id, client_id, key_hash, key_prefix, label, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (key_id, client_id, _key_hash(raw), prefix, (label or "").strip() or None, created),
            )
            self._connection.commit()
        return {
            "id": key_id,
            "client_id": client_id,
            "prefix": prefix,
            "label": label,
            "created_at": _iso(created),
            "last_used_at": None,
            "revoked_at": None,
            "active": True,
            "key": raw,
        }

    def list_keys(self, client_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT id, key_prefix, label, created_at, last_used_at, revoked_at
                FROM api_keys WHERE client_id = ? ORDER BY created_at DESC
                """,
                (client_id,),
            ).fetchall()
        return [
            {
                "id": row[0],
                "prefix": row[1],
                "label": row[2],
                "created_at": _iso(row[3]),
                "last_used_at": _iso(row[4]),
                "revoked_at": _iso(row[5]),
                "active": row[5] is None,
            }
            for row in rows
        ]

    def revoke_key(self, key_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (time.time(), key_id),
            )
            self._connection.commit()
            return cursor.rowcount > 0

    def authenticate(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT k.id, k.client_id, k.key_prefix, k.label, c.name, c.daily_quota
                FROM api_keys k
                JOIN api_clients c ON c.id = k.client_id
                WHERE k.key_hash = ? AND k.revoked_at IS NULL AND c.active = 1
                """,
                (_key_hash(key),),
            ).fetchone()
            if row is None:
                return None
            self._connection.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE id = ?",
                (time.time(), row[0]),
            )
            self._connection.commit()
        return {
            "client_id": row[1],
            "key_id": row[0],
            "key_prefix": row[2],
            "key_label": row[3],
            "name": row[4],
            "daily_quota": int(row[5]),
        }

    # ---------- usage ----------

    def count_events_today(self, client_id: str) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) FROM api_events WHERE client_id = ? AND ts >= ?",
                (client_id, _start_of_today()),
            ).fetchone()
        return int(row[0]) if row else 0

    def count_events_today_user(self, user_id: str) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) FROM api_events WHERE user_id = ? AND ts >= ?",
                (user_id, _start_of_today()),
            ).fetchone()
        return int(row[0]) if row else 0

    def record_event(
        self,
        *,
        client_id: str | None = None,
        user_id: str | None = None,
        key_id: str | None,
        method: str,
        path: str,
        status: int,
        latency_ms: int,
        asin: str | None,
        cache_hit: bool,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO api_events
                    (client_id, user_id, key_id, ts, method, path, status, latency_ms, asin, cache_hit)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    client_id,
                    user_id,
                    key_id,
                    time.time(),
                    method,
                    path,
                    status,
                    latency_ms,
                    asin,
                    1 if cache_hit else 0,
                ),
            )
            self._connection.commit()

    def usage_summary(self, client_id: str, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        start = _start_of_window(days)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN status < 400 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END),
                       SUM(cache_hit),
                       MAX(ts)
                FROM api_events WHERE client_id = ? AND ts >= ?
                """,
                (client_id, start),
            ).fetchone()
        requests = int(row[0] or 0)
        successes = int(row[1] or 0)
        errors = int(row[2] or 0)
        return {
            "days": days,
            "requests": requests,
            "successes": successes,
            "errors": errors,
            "cache_hits": int(row[3] or 0),
            "success_rate": round(successes / requests, 4) if requests else None,
            "last_request_at": _iso(row[4]),
        }

    def recent_events(self, client_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if client_id:
                rows = self._connection.execute(
                    """
                    SELECT e.ts, e.client_id, e.user_id, COALESCE(u.name, c.name, e.client_id, e.user_id),
                           e.method, e.path, e.status, e.latency_ms, e.asin, e.cache_hit, e.key_id
                    FROM api_events e
                    LEFT JOIN api_clients c ON c.id = e.client_id
                    LEFT JOIN users u ON u.id = e.user_id
                    WHERE e.client_id = ? OR e.user_id = ?
                    ORDER BY e.ts DESC LIMIT ?
                    """,
                    (client_id, client_id, limit),
                ).fetchall()
            else:
                rows = self._connection.execute(
                    """
                    SELECT e.ts, e.client_id, e.user_id, COALESCE(u.name, c.name, e.client_id, e.user_id),
                           e.method, e.path, e.status, e.latency_ms, e.asin, e.cache_hit, e.key_id
                    FROM api_events e
                    LEFT JOIN api_clients c ON c.id = e.client_id
                    LEFT JOIN users u ON u.id = e.user_id
                    ORDER BY e.ts DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [
            {
                "at": _iso(row[0]),
                "client_id": row[1],
                "user_id": row[2],
                "client_name": row[3] or row[1] or row[2],
                "method": row[4],
                "path": row[5],
                "status": row[6],
                "latency_ms": row[7],
                "asin": row[8],
                "cache_hit": bool(row[9]),
                "key_id": row[10],
            }
            for row in rows
        ]

    def recent_events_user(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT e.ts, e.user_id, COALESCE(u.name, e.user_id), e.method, e.path,
                       e.status, e.latency_ms, e.asin, e.cache_hit
                FROM api_events e LEFT JOIN users u ON u.id = e.user_id
                WHERE e.user_id = ? ORDER BY e.ts DESC LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [
            {
                "at": _iso(row[0]),
                "user_id": row[1],
                "client_name": row[2],
                "method": row[3],
                "path": row[4],
                "status": row[5],
                "latency_ms": row[6],
                "asin": row[7],
                "cache_hit": bool(row[8]),
            }
            for row in rows
        ]

    def usage_summary_user(self, user_id: str, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        start = _start_of_window(days)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN status < 400 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END),
                       SUM(cache_hit), MAX(ts)
                FROM api_events WHERE user_id = ? AND ts >= ?
                """,
                (user_id, start),
            ).fetchone()
        requests = int(row[0] or 0)
        successes = int(row[1] or 0)
        return {
            "days": days,
            "requests": requests,
            "successes": successes,
            "errors": int(row[2] or 0),
            "cache_hits": int(row[3] or 0),
            "success_rate": round(successes / requests, 4) if requests else None,
            "last_request_at": _iso(row[4]),
        }

    def usage_series(self, bucket: str = "hour", user_id: str | None = None) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        if bucket == "hour":
            start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
            fmt = "%Y-%m-%dT%H:00:00Z"
            labels = [
                (start + timedelta(hours=i)).strftime(fmt) for i in range(24)
            ]
        elif bucket == "month":
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            for _ in range(11):
                start = (start - timedelta(days=1)).replace(day=1)
            fmt = "%Y-%m"
            labels = []
            cursor = start
            for _ in range(12):
                labels.append(cursor.strftime(fmt))
                if cursor.month == 12:
                    cursor = cursor.replace(year=cursor.year + 1, month=1)
                else:
                    cursor = cursor.replace(month=cursor.month + 1)
        else:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=29)
            fmt = "%Y-%m-%d"
            labels = [
                (start + timedelta(days=i)).strftime(fmt) for i in range(30)
            ]

        where = "ts >= ?"
        params: list[Any] = [start.timestamp()]
        if user_id:
            where += " AND user_id = ?"
            params.append(user_id)
        with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT strftime('{fmt}', ts, 'unixepoch') AS bucket,
                       COUNT(*),
                       SUM(CASE WHEN status < 400 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END),
                       SUM(cache_hit)
                FROM api_events WHERE {where}
                GROUP BY bucket ORDER BY bucket
                """,
                tuple(params),
            ).fetchall()
        by_label = {
            row[0]: {
                "label": row[0],
                "requests": int(row[1] or 0),
                "successes": int(row[2] or 0),
                "errors": int(row[3] or 0),
                "cache_hits": int(row[4] or 0),
            }
            for row in rows
        }
        points = [
            by_label.get(
                label,
                {"label": label, "requests": 0, "successes": 0, "errors": 0, "cache_hits": 0},
            )
            for label in labels
        ]
        return {"bucket": bucket, "points": points}

    def admin_summary(self, days: int = 7) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        start = _start_of_window(days)
        with self._lock:
            clients = self._connection.execute("SELECT COUNT(*) FROM api_clients").fetchone()[0]
            active_clients = self._connection.execute(
                "SELECT COUNT(*) FROM api_clients WHERE active = 1"
            ).fetchone()[0]
            keys = self._connection.execute(
                """
                SELECT COUNT(*) FROM api_keys k
                JOIN api_clients c ON c.id = k.client_id
                WHERE k.revoked_at IS NULL AND c.active = 1
                """
            ).fetchone()[0]
            events = self._connection.execute(
                """
                SELECT COUNT(*), SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END), SUM(cache_hit)
                FROM api_events WHERE ts >= ?
                """,
                (start,),
            ).fetchone()
        requests = int(events[0] or 0)
        return {
            "days": days,
            "clients": int(clients),
            "active_clients": int(active_clients),
            "active_keys": int(keys),
            "requests": requests,
            "errors": int(events[1] or 0),
            "cache_hits": int(events[2] or 0),
        }

    def close(self) -> None:
        with self._lock:
            self._connection.close()
