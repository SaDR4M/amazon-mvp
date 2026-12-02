from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from app.services.redis_cache import RedisCache


@dataclass
class IdempotencyResult:
    state: str
    status_code: int | None = None
    body: dict[str, Any] | None = None
    cache_key: str | None = None


class IdempotencyStore:
    """Redis-backed request idempotency with in-progress protection."""

    def __init__(self, redis: RedisCache | None, ttl_seconds: int = 3600) -> None:
        self.redis = redis
        self.ttl_seconds = max(60, int(ttl_seconds))

    def _key(self, scope: str, key: str) -> str:
        assert self.redis is not None
        key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.redis.idempotency_key(scope, key_hash)

    async def begin(self, scope: str, key: str | None) -> IdempotencyResult:
        if not key or self.redis is None or not self.redis.enabled:
            return IdempotencyResult("acquired")
        cache_key = self._key(scope, key)
        claimed = await self.redis.set_json_nx(
            cache_key, {"state": "in_progress"}, min(self.ttl_seconds, 120)
        )
        if claimed:
            return IdempotencyResult("acquired", cache_key=cache_key)
        existing = await self.redis.get_json(cache_key)
        if existing is None:
            # Redis is unavailable or the key expired between calls; do not block.
            return IdempotencyResult("acquired")
        if existing.get("state") == "completed":
            body = existing.get("body")
            return IdempotencyResult(
                "completed",
                status_code=int(existing.get("status") or 200),
                body=body if isinstance(body, dict) else {},
                cache_key=cache_key,
            )
        if existing.get("state") == "in_progress":
            return IdempotencyResult("in_progress", cache_key=cache_key)
        await self.redis.delete(cache_key)
        return IdempotencyResult("acquired")

    async def save(
        self,
        scope: str,
        key: str | None,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        if not key or self.redis is None or not self.redis.enabled:
            return
        await self.redis.set_json(
            self._key(scope, key),
            {"state": "completed", "status": status_code, "body": body},
            self.ttl_seconds,
        )

    async def release(self, scope: str, key: str | None) -> None:
        if not key or self.redis is None or not self.redis.enabled:
            return
        await self.redis.delete(self._key(scope, key))
