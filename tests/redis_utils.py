from __future__ import annotations

import os

TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
TEST_REDIS = {
    "redis_host": os.environ.get("TEST_REDIS_HOST", "127.0.0.1"),
    "redis_port": int(os.environ.get("TEST_REDIS_PORT", "6379")),
    "redis_db": int(os.environ.get("TEST_REDIS_DB", "15")),
    "redis_password": os.environ.get("TEST_REDIS_PASSWORD", ""),
}


def flush_test_redis() -> None:
    import redis

    client = redis.Redis.from_url(TEST_REDIS_URL, socket_connect_timeout=1)
    try:
        client.flushdb()
    finally:
        client.close()
