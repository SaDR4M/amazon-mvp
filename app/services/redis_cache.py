from __future__ import annotations

import json
import logging
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class RedisCache:
    """Thin async Redis wrapper with graceful degradation."""

    def __init__(
        self,
        url: str,
        *,
        prefix: str = "amz:dev",
        enabled: bool = True,
        socket_timeout: float = 1.0,
    ) -> None:
        self.prefix = prefix.strip(":")
        self.enabled = enabled
        self._warned = False
        self._client: Redis | None = None
        if enabled:
            self._client = Redis.from_url(
                url,
                decode_responses=True,
                socket_timeout=socket_timeout,
                socket_connect_timeout=socket_timeout,
                health_check_interval=30,
            )

    def product_key(self, marketplace: str, asin: str) -> str:
        return f"{self.prefix}:product:v1:{marketplace}:{asin}"

    def idempotency_key(self, scope: str, key_hash: str) -> str:
        return f"{self.prefix}:idem:{scope}:v1:{key_hash}"

    def _warn(self, exc: Exception) -> None:
        if not self._warned:
            logger.warning("redis unavailable; falling back to PostgreSQL: %s", exc)
            self._warned = True

    async def ping(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(await self._client.ping())
        except RedisError as exc:
            self._warn(exc)
            return False

    async def get_json(self, key: str) -> dict[str, Any] | None:
        if self._client is None:
            return None
        try:
            raw = await self._client.get(key)
        except RedisError as exc:
            self._warn(exc)
            return None
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    async def set_json(self, key: str, value: dict[str, Any], ttl_seconds: int) -> bool:
        if self._client is None:
            return False
        payload = json.dumps(value, ensure_ascii=False, default=str)
        try:
            await self._client.set(key, payload, ex=max(1, int(ttl_seconds)))
            return True
        except RedisError as exc:
            self._warn(exc)
            return False

    async def set_json_nx(
        self, key: str, value: dict[str, Any], ttl_seconds: int
    ) -> bool:
        if self._client is None:
            return False
        payload = json.dumps(value, ensure_ascii=False, default=str)
        try:
            result = await self._client.set(
                key, payload, ex=max(1, int(ttl_seconds)), nx=True
            )
            return bool(result)
        except RedisError as exc:
            self._warn(exc)
            return False

    async def delete(self, key: str) -> None:
        if self._client is None:
            return
        try:
            await self._client.delete(key)
        except RedisError as exc:
            self._warn(exc)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
