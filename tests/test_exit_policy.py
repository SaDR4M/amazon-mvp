from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.db.engine import Database
from app.errors import AllEgressesBlockedError, BlockedError
from app.fetchers.curl import CurlFetcher
from app.fetchers.policy import classify, cooldown_seconds
from app.services.usage import UsageStore
from tests.db_utils import TEST_DATABASE_URL, TEST_POSTGRES

PRODUCT = "<html><span id='productTitle'>Keyboard</span>" + "x" * 30000 + "</html>"
AUTOMATED = "<html>To discuss automated access to Amazon data please contact api-services-support@amazon.com</html>"


def test_classify_block_types() -> None:
    assert classify(200, PRODUCT) == "ok"
    assert classify(200, AUTOMATED) == "automated_access"
    assert classify(202, "<html>challenge</html>") == "waf_challenge"
    assert classify(200, "<html>Enter the characters you see below</html>") == "captcha"
    assert classify(429, "") == "rate_limited"
    assert classify(503, "") == "rate_limited"
    assert classify(200, "<html>short</html>") == "soft_block"
    assert classify(200, "y" * 30000) == "invalid"
    assert classify(404, "") == "not_found"


def test_cooldown_escalates_and_captcha_has_minimum() -> None:
    assert cooldown_seconds("automated_access", 1) == 900
    assert cooldown_seconds("automated_access", 2) == 3600
    assert cooldown_seconds("automated_access", 3) == 21600
    assert cooldown_seconds("automated_access", 9) == 86400
    assert cooldown_seconds("captcha", 1) == 21600


def _fetcher(tmp_path: Path, ports: list[tuple[str, str]]) -> tuple[CurlFetcher, Database]:
    path = tmp_path / "egresses.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "egresses": [
                    {"name": name, "proxy": proxy, "geo": "AE", "enabled": True,
                     "min_gap_seconds": 120, "daily_budget": 300}
                    for name, proxy in ports
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        egress_config_path=path,
        **TEST_POSTGRES,
        min_request_gap_seconds=0,
        gap_jitter=0,
        block_retire_after=4,
        daily_budget_per_ip=150,
        allow_unverified_exits=True,
    )
    db = Database(TEST_DATABASE_URL)
    usage = UsageStore(db)
    return CurlFetcher(settings, usage=usage), db


@pytest.mark.asyncio
async def test_ports_on_same_ip_share_one_exit(tmp_path: Path) -> None:
    fetcher, db = _fetcher(
        tmp_path,
        [("a", "socks5h://127.0.0.1:20001"), ("b", "socks5h://127.0.0.1:20002"),
         ("c", "socks5h://127.0.0.1:20003")],
    )
    fetcher._discovered = {
        "socks5h://127.0.0.1:20001": "203.0.113.5",
        "socks5h://127.0.0.1:20002": "203.0.113.5",
        "socks5h://127.0.0.1:20003": "203.0.113.9",
    }
    fetcher._load_exits()
    assert len(fetcher.exits) == 2
    shared = fetcher.exit_for_port("b")
    assert shared is fetcher.exit_for_port("a")
    assert [port.name for port in shared.ports] == ["a", "b"]
    assert shared.pick_port().name == "a"
    assert fetcher.exit_for_port("c") is not shared
    await db.dispose()


@pytest.mark.asyncio
async def test_block_clears_cookie_cools_down_and_retires(tmp_path: Path) -> None:
    fetcher, db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    fetcher._discovered = {"socks5h://127.0.0.1:20001": "203.0.113.5"}
    fetcher._load_exits()
    exit_state = fetcher.exit_for_port("a")
    port = fetcher.ports["a"]

    exit_state.cookie_path.parent.mkdir(parents=True, exist_ok=True)
    exit_state.cookie_path.write_text("session", encoding="utf-8")
    await exit_state._on_block("automated_access", port, 200)
    assert not exit_state.cookie_path.exists()
    assert exit_state.cooling
    assert 880 < exit_state.cooldown_until - time.time() <= 900
    assert not exit_state.available()

    for _ in range(3):
        await exit_state._on_block("automated_access", port, 200)
    assert exit_state.retired
    assert exit_state.retry_after() == 86400
    await db.dispose()


@pytest.mark.asyncio
async def test_exit_cooldown_and_retirement_persist_across_restart(tmp_path: Path) -> None:
    fetcher, db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    exit_state = fetcher.exit_for_port("a")
    for _ in range(4):
        await exit_state._on_block("automated_access", fetcher.ports["a"], 200)
    assert exit_state.retired

    restarted = CurlFetcher(fetcher.settings, usage=UsageStore(db))
    await restarted.initialize()
    restored = restarted.exit_for_port("a")
    assert restored is not None
    assert restored.retired
    assert restored.consecutive_blocks == 4
    assert restored.cooldown_until > time.time()
    await db.dispose()


@pytest.mark.asyncio
async def test_reset_restores_retired_exit(tmp_path: Path) -> None:
    fetcher, db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    fetcher._discovered = {"socks5h://127.0.0.1:20001": "203.0.113.5"}
    fetcher._load_exits()
    exit_state = fetcher.exit_for_port("a")
    for _ in range(4):
        await exit_state._on_block("automated_access", fetcher.ports["a"], 200)
    assert exit_state.retired

    await fetcher.reset_exit(exit_state.key)
    assert not exit_state.retired
    assert exit_state.consecutive_blocks == 0
    assert exit_state.available()
    await db.dispose()


@pytest.mark.asyncio
async def test_fetch_on_retired_exit_is_refused_without_network(tmp_path: Path) -> None:
    fetcher, db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    fetcher._discovered = {"socks5h://127.0.0.1:20001": "203.0.113.5"}
    fetcher._load_exits()
    exit_state = fetcher.exit_for_port("a")
    exit_state.retired = True
    with pytest.raises(AllEgressesBlockedError):
        await fetcher.fetch("https://www.amazon.ae/dp/B0CNT61VMZ")
    await db.dispose()


@pytest.mark.asyncio
async def test_database_state_overrides_stale_worker_cooldown(tmp_path: Path) -> None:
    fetcher, db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    usage = UsageStore(db)
    exit_state = fetcher.exit_for_port("a")
    assert exit_state is not None
    exit_state.cooldown_until = time.time() + 3600
    await usage.save_exit_state(
        exit_state.key,
        cooldown_until=0,
        retired=False,
        consecutive_blocks=0,
        last_kind="ok",
        last_error=None,
    )
    await fetcher._sync_exit_state([exit_state])
    assert exit_state.cooldown_until == 0
    assert exit_state.available()
    await db.dispose()


@pytest.mark.asyncio
async def test_shared_exit_slot_is_atomic_across_processes(tmp_path: Path) -> None:
    db = Database(TEST_DATABASE_URL)
    usage = UsageStore(db)
    try:
        assert await usage.acquire_exit_slot("ip:203.0.113.9", 120)
        assert not await usage.acquire_exit_slot("ip:203.0.113.9", 120)
    finally:
        await db.dispose()


def test_retry_after_uses_shared_pacing_slot(tmp_path: Path) -> None:
    fetcher, _db = _fetcher(tmp_path, [("a", "socks5h://127.0.0.1:20001")])
    exit_state = fetcher.exit_for_port("a")
    assert exit_state is not None
    exit_state.next_allowed_at = time.time() + 120
    assert 118 <= exit_state.retry_after() <= 121
