from __future__ import annotations

import gzip
from pathlib import Path

from app.fetchers.base import FetchResult


class MockFetcher:
    """Fixture-backed fetcher for tests and offline development."""

    def __init__(self, fixture_path: str | Path) -> None:
        self.fixture_path = Path(fixture_path)
        if not self.fixture_path.exists():
            raise FileNotFoundError(f"Fixture not found: {self.fixture_path}")

    def _load(self) -> str:
        if self.fixture_path.suffix == ".gz":
            with gzip.open(self.fixture_path, "rt", encoding="utf-8", errors="ignore") as handle:
                return handle.read()
        return self.fixture_path.read_text(encoding="utf-8", errors="ignore")

    async def fetch(self, url: str, *, marketplace: str = "ae") -> FetchResult:
        return FetchResult(html=self._load(), egress="mock", elapsed_ms=0)

    async def close(self) -> None:
        return None

    def snapshot(self) -> list[dict]:
        return [
            {
                "name": "mock",
                "geo": "test",
                "enabled": True,
                "available": True,
                "proxy_configured": False,
                "requests_today": 0,
                "successes": 0,
                "blocks": 0,
            }
        ]
