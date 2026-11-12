from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_hasher = PasswordHasher()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class AuthStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                active INTEGER NOT NULL DEFAULT 1,
                daily_quota INTEGER NOT NULL DEFAULT 1000,
                created_at REAL NOT NULL,
                last_login_at REAL
            );
            CREATE TABLE IF NOT EXISTS auth_tokens (
                jti TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                token_type TEXT NOT NULL,
                issued_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                revoked_at REAL,
                replaced_by TEXT,
                family_id TEXT NOT NULL,
                user_agent TEXT,
                ip TEXT,
                last_used_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_tokens_user ON auth_tokens(user_id, token_type);
            CREATE INDEX IF NOT EXISTS idx_auth_tokens_family ON auth_tokens(family_id);
            CREATE TABLE IF NOT EXISTS revoked_access_tokens (
                jti TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                revoked_at REAL NOT NULL,
                reason TEXT
            );
            """
        )
        self._connection.commit()

    # ---------- users ----------

    def create_user(
        self,
        *,
        email: str,
        name: str,
        password: str,
        role: str = "user",
        daily_quota: int = 1000,
        active: bool = True,
    ) -> dict[str, Any]:
        user_id = "usr_" + uuid.uuid4().hex
        email = email.strip().lower()
        role = "admin" if role == "admin" else "user"
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO users (id, email, name, password_hash, role, active, daily_quota, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    email,
                    name.strip(),
                    _hasher.hash(password),
                    role,
                    1 if active else 0,
                    max(1, int(daily_quota)),
                    time.time(),
                ),
            )
            self._connection.commit()
        return self.get_user(user_id) or {}

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT id, email, name, role, active, daily_quota, created_at, last_login_at
                FROM users WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
        return self._user_view(row) if row else None

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT id, email, name, role, active, daily_quota, created_at, last_login_at
                FROM users WHERE email = ?
                """,
                (email.strip().lower(),),
            ).fetchone()
        return self._user_view(row) if row else None

    def get_user_with_hash(self, email: str) -> tuple[dict[str, Any], str] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT id, email, name, role, active, daily_quota, created_at, last_login_at, password_hash
                FROM users WHERE email = ?
                """,
                (email.strip().lower(),),
            ).fetchone()
        if row is None:
            return None
        return self._user_view(row[:8]), row[8]

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT id, email, name, role, active, daily_quota, created_at, last_login_at
                FROM users ORDER BY created_at DESC
                """
            ).fetchall()
        return [self._user_view(row) for row in rows]

    def update_user(self, user_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"name", "email", "role", "active", "daily_quota"}
        fields = {key: value for key, value in patch.items() if key in allowed}
        if not fields:
            return self.get_user(user_id)
        if "role" in fields:
            fields["role"] = "admin" if fields["role"] == "admin" else "user"
        if "active" in fields:
            fields["active"] = 1 if fields["active"] else 0
        if "daily_quota" in fields:
            fields["daily_quota"] = max(1, int(fields["daily_quota"]))
        if "email" in fields:
            fields["email"] = str(fields["email"]).strip().lower()
        if "name" in fields:
            fields["name"] = str(fields["name"]).strip()
        columns = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            self._connection.execute(
                f"UPDATE users SET {columns} WHERE id = ?",
                (*fields.values(), user_id),
            )
            self._connection.commit()
        return self.get_user(user_id)

    def set_password(self, user_id: str, password: str) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (_hasher.hash(password), user_id),
            )
            self._connection.commit()

    def verify_password(self, email: str, password: str) -> dict[str, Any] | None:
        found = self.get_user_with_hash(email)
        if found is None:
            return None
        user, password_hash = found
        try:
            _hasher.verify(password_hash, password)
        except VerifyMismatchError:
            return None
        except Exception:
            return None
        return user

    def mark_login(self, user_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ?", (time.time(), user_id)
            )
            self._connection.commit()

    def _user_view(self, row: tuple) -> dict[str, Any]:
        return {
            "id": row[0],
            "email": row[1],
            "name": row[2],
            "role": row[3],
            "active": bool(row[4]),
            "daily_quota": int(row[5]),
            "created_at": _iso(row[6]),
            "last_login_at": _iso(row[7]),
        }

    # ---------- tokens ----------

    def create_token(
        self,
        *,
        jti: str,
        user_id: str,
        token_type: str,
        issued_at: float,
        expires_at: float,
        family_id: str,
        user_agent: str | None,
        ip: str | None,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO auth_tokens
                    (jti, user_id, token_type, issued_at, expires_at, family_id,
                     user_agent, ip)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (jti, user_id, token_type, issued_at, expires_at, family_id, user_agent, ip),
            )
            self._connection.commit()

    def get_token(self, jti: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT t.jti, t.user_id, t.token_type, t.issued_at, t.expires_at,
                       t.revoked_at, t.replaced_by, t.family_id, t.user_agent,
                       t.ip, t.last_used_at, u.email, u.name, u.role
                FROM auth_tokens t JOIN users u ON u.id = t.user_id
                WHERE t.jti = ?
                """,
                (jti,),
            ).fetchone()
        return self._token_view(row) if row else None

    def revoke_token(self, jti: str, *, replaced_by: str | None = None) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE auth_tokens SET revoked_at = COALESCE(revoked_at, ?), replaced_by = COALESCE(replaced_by, ?) WHERE jti = ?",
                (time.time(), replaced_by, jti),
            )
            self._connection.commit()
            return cursor.rowcount > 0

    def revoke_family(self, family_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE auth_tokens SET revoked_at = COALESCE(revoked_at, ?) WHERE family_id = ?",
                (time.time(), family_id),
            )
            self._connection.commit()

    def revoke_user_tokens(self, user_id: str, token_type: str | None = None) -> int:
        with self._lock:
            if token_type:
                cursor = self._connection.execute(
                    "UPDATE auth_tokens SET revoked_at = ? WHERE user_id = ? AND token_type = ? AND revoked_at IS NULL",
                    (time.time(), user_id, token_type),
                )
            else:
                cursor = self._connection.execute(
                    "UPDATE auth_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (time.time(), user_id),
                )
            self._connection.commit()
            return cursor.rowcount

    def blacklist_access(self, jti: str, user_id: str, expires_at: float, reason: str) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO revoked_access_tokens (jti, user_id, expires_at, revoked_at, reason)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(jti) DO UPDATE SET revoked_at = excluded.revoked_at, reason = excluded.reason
                """,
                (jti, user_id, expires_at, time.time(), reason),
            )
            self._connection.commit()

    def is_access_blacklisted(self, jti: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM revoked_access_tokens WHERE jti = ?", (jti,)
            ).fetchone()
        return row is not None

    def mark_token_used(self, jti: str) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE auth_tokens SET last_used_at = ? WHERE jti = ?", (time.time(), jti)
            )
            self._connection.commit()

    def list_tokens(self, user_id: str | None = None, active_only: bool = False) -> list[dict[str, Any]]:
        query = """
            SELECT t.jti, t.user_id, t.token_type, t.issued_at, t.expires_at,
                   t.revoked_at, t.replaced_by, t.family_id, t.user_agent,
                   t.ip, t.last_used_at, u.email, u.name, u.role
            FROM auth_tokens t JOIN users u ON u.id = t.user_id
        """
        params: tuple[Any, ...] = ()
        clauses = []
        if user_id:
            clauses.append("t.user_id = ?")
            params += (user_id,)
        if active_only:
            clauses.append("t.revoked_at IS NULL AND t.expires_at > ?")
            params += (time.time(),)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY t.issued_at DESC"
        with self._lock:
            rows = self._connection.execute(query, params).fetchall()
        return [self._token_view(row) for row in rows]

    def _token_view(self, row: tuple) -> dict[str, Any]:
        return {
            "jti": row[0],
            "user_id": row[1],
            "token_type": row[2],
            "issued_at": _iso(row[3]),
            "expires_at": _iso(row[4]),
            "revoked_at": _iso(row[5]),
            "replaced_by": row[6],
            "family_id": row[7],
            "user_agent": row[8],
            "ip": row[9],
            "last_used_at": _iso(row[10]),
            "email": row[11],
            "name": row[12],
            "role": row[13],
            "active": row[5] is None and row[4] > time.time(),
        }

    def cleanup_expired(self) -> None:
        now = time.time()
        with self._lock:
            self._connection.execute(
                "DELETE FROM revoked_access_tokens WHERE expires_at < ?", (now,)
            )
            self._connection.execute(
                "DELETE FROM auth_tokens WHERE expires_at < ? AND revoked_at IS NOT NULL", (now,)
            )
            self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()
