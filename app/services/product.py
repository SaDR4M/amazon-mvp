from __future__ import annotations

import asyncio
import gzip
import time
from pathlib import Path

from app.config import Settings
from app.errors import BlockedError, EgressBudgetExceededError, UpstreamError, UpstreamTimeoutError
from app.fetchers.base import Fetcher
from app.models import ProductResponse
from app.parser.amazon import parse_product
from app.parser.url import ParsedUrl, parse_amazon_url
from app.services.cache import ProductCache
from app.services.stats import Stats


class ProductService:
    def __init__(
        self,
        fetcher: Fetcher,
        cache: ProductCache,
        stats: Stats,
        settings: Settings,
    ) -> None:
        self.fetcher = fetcher
        self.cache = cache
        self.stats = stats
        self.settings = settings
        self._inflight: dict[str, asyncio.Task[ProductResponse]] = {}

    async def get_cached(self, parsed: ParsedUrl) -> ProductResponse | None:
        data = await self.cache.get(
            parsed.asin, parsed.marketplace, self.settings.cache_ttl_seconds
        )
        if data is None:
            return None
        try:
            product = ProductResponse.model_validate(data)
        except Exception:
            return None
        return product.model_copy(update={"cache_hit": True, "latency_ms": 0})

    async def resolve(self, url: str, refresh: bool = False) -> ProductResponse:
        parsed = parse_amazon_url(url)
        self.stats.requests_total += 1

        if not refresh:
            cached = await self.get_cached(parsed)
            if cached is not None:
                self.stats.cache_hits += 1
                return cached

        self.stats.cache_misses += 1
        key = f"{parsed.marketplace}:{parsed.asin}"
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        task = asyncio.create_task(self._fetch_and_parse(parsed))
        self._inflight[key] = task
        try:
            return await asyncio.shield(task)
        finally:
            self._inflight.pop(key, None)

    async def _fetch_and_parse(self, parsed: ParsedUrl) -> ProductResponse:
        started = time.perf_counter()
        await self.cache.mark_attempt(parsed.asin, parsed.marketplace)
        try:
            return await self._fetch_product(parsed, started)
        except Exception as exc:  # noqa: BLE001 - persist the failure reason
            await self.cache.mark_failure(
                parsed.asin, parsed.marketplace, str(exc)[:1000]
            )
            raise

    async def _fetch_product(self, parsed: ParsedUrl, started: float) -> ProductResponse:
        try:
            fetch_result = await self.fetcher.fetch(parsed.fetch_url)
        except (BlockedError, EgressBudgetExceededError):
            self.stats.fetch_blocked += 1
            raise
        except (UpstreamError, UpstreamTimeoutError):
            self.stats.fetch_errors += 1
            raise
        except Exception:
            self.stats.fetch_errors += 1
            raise

        self.stats.fetch_success += 1
        product = parse_product(fetch_result.html, parsed)
        latency_ms = int((time.perf_counter() - started) * 1000)
        product = product.model_copy(update={"latency_ms": latency_ms, "cache_hit": False})
        self.stats.observe_latency(latency_ms)
        await self.cache.put(
            parsed.asin,
            parsed.marketplace,
            product.model_dump(),
            self.settings.cache_ttl_seconds,
            parent_asin=product.parent_asin,
            title=product.selected.title,
            canonical_url=product.url,
        )

        if self.settings.save_raw_html:
            await asyncio.to_thread(self._save_raw, parsed.asin, fetch_result.html)
        return product

    def _save_raw(self, asin: str, html: str) -> None:
        directory = Path(self.settings.raw_html_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{asin}.html.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(html)
