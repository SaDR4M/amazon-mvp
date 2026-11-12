from __future__ import annotations

import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.db.engine import Database
from app.errors import AllEgressesBlockedError
from app.fetchers.curl import CurlFetcher
from app.services.usage import UsageStore
from tests.db_utils import TEST_DATABASE_URL

FIXTURES = Path(__file__).parent / "fixtures"


def _read_gzip(path: Path) -> bytes:
    with gzip.open(path, "rb") as handle:
        return handle.read()


class _Handler(BaseHTTPRequestHandler):
    product = b""
    blocked = b""

    def do_GET(self):  # noqa: N802
        body = self.blocked if self.path == "/block" else self.product
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return None


@pytest.fixture()
def local_server():
    _Handler.product = _read_gzip(FIXTURES / "amazon_ae_product.html.gz")
    _Handler.blocked = (FIXTURES / "amazon_ae_blocked.html").read_bytes()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.asyncio
async def test_curl_fetcher_success_and_block(local_server, tmp_path):
    config_path = tmp_path / "egresses.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "egresses": [
                    {
                        "name": "local",
                        "proxy": None,
                        "geo": "test",
                        "enabled": True,
                        "min_gap_seconds": 0,
                        "daily_budget": 10,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        egress_config_path=config_path,
        request_timeout_seconds=10,
        egress_cooldown_seconds=2,
        database_url=TEST_DATABASE_URL,
        min_request_gap_seconds=0,
        max_fetch_attempts=1,
        allow_unverified_exits=True,
    )
    db = Database(TEST_DATABASE_URL)
    usage = UsageStore(db)
    fetcher = CurlFetcher(settings, usage=usage)
    await fetcher.initialize()

    result = await fetcher.fetch(f"{local_server}/product")
    assert "productTitle" in result.html
    assert result.egress == "local"
    assert result.elapsed_ms >= 0
    today = await usage.today("local")
    assert today["requests"] == 1
    assert today["successes"] == 1
    assert fetcher.snapshot()[0]["today_requests"] == 1

    with pytest.raises(AllEgressesBlockedError):
        await fetcher.fetch(f"{local_server}/block")

    today = await usage.today("local")
    assert today["requests"] == 2
    assert today["blocks"] == 1

    with pytest.raises(AllEgressesBlockedError):
        await fetcher.fetch(f"{local_server}/product")

    await fetcher.close()
    await db.dispose()
