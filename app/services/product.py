from __future__ import annotations

import asyncio
import gzip
import logging
import time
from pathlib import Path

from app.config import Settings
from app.errors import BlockedError, EgressBudgetExceededError, UpstreamError, UpstreamTimeoutError
from app.fetchers.base import Fetcher
from app.models import ProductResponse, VariantOption
from app.parser.amazon import parse_product
from app.parser.url import ParsedUrl, parse_amazon_url
from app.services.cache import ProductCache
from app.services.stats import Stats

logger = logging.getLogger(__name__)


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

    async def resolve(
        self, url: str, refresh: bool = False, enrich_variants: bool = False
    ) -> ProductResponse:
        parsed = parse_amazon_url(url)
        self.stats.requests_total += 1
        started = time.perf_counter()

        if not refresh:
            cached = await self.get_cached(parsed)
            if cached is not None:
                self.stats.cache_hits += 1
                if enrich_variants and cached.enrichment == "none":
                    product = await self.enrich_product(cached, parsed, refresh=False)
                    return product.model_copy(
                        update={
                            "cache_hit": True,
                            "latency_ms": int((time.perf_counter() - started) * 1000),
                        }
                    )
                return cached

        self.stats.cache_misses += 1
        key = f"{parsed.marketplace}:{parsed.asin}:{'enrich' if enrich_variants else 'plain'}"
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        task = asyncio.create_task(
            self._fetch_and_parse(parsed, enrich_variants=enrich_variants, refresh=refresh)
        )
        self._inflight[key] = task
        try:
            return await asyncio.shield(task)
        finally:
            self._inflight.pop(key, None)

    async def _fetch_and_parse(
        self, parsed: ParsedUrl, *, enrich_variants: bool = False, refresh: bool = False
    ) -> ProductResponse:
        started = time.perf_counter()
        await self.cache.mark_attempt(parsed.asin, parsed.marketplace)
        try:
            product = await self._fetch_product(parsed, started)
            if enrich_variants:
                product = await self.enrich_product(product, parsed, refresh=refresh)
                product = product.model_copy(
                    update={"latency_ms": int((time.perf_counter() - started) * 1000)}
                )
            return product
        except Exception as exc:  # noqa: BLE001 - persist the failure reason
            await self.cache.mark_failure(
                parsed.asin, parsed.marketplace, str(exc)[:1000]
            )
            raise

    async def _fetch_product(self, parsed: ParsedUrl, started: float) -> ProductResponse:
        try:
            fetch_result = await self.fetcher.fetch(parsed.fetch_url, marketplace=parsed.marketplace)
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

    async def enrich_product(
        self, product: ProductResponse, parsed: ParsedUrl, *, refresh: bool = False
    ) -> ProductResponse:
        """Fill per-variant prices/images with one fetch per non-selected variant."""
        selected = next((option for option in product.variant_options if option.selected), None)
        if selected is not None:
            if selected.price is None:
                selected.price = product.selected.price
            if selected.image is None and product.selected.images:
                selected.image = product.selected.images[0]
            if selected.availability is None:
                selected.availability = product.selected.availability

        if product.enrichment in {"variants", "partial"}:
            return product

        candidates = [option for option in product.variant_options if not option.selected]
        if not candidates:
            return product

        limit = max(0, int(self.settings.variant_enrichment_max))
        targets = candidates[:limit]
        if not targets:
            product = product.model_copy(update={"enrichment": "partial"})
            await self._cache_product(product, parsed)
            return product

        semaphore = asyncio.Semaphore(max(1, int(self.settings.variant_enrichment_concurrency)))
        results = await asyncio.gather(
            *(
                self._enrich_variant_option(product, option, semaphore, refresh=refresh)
                for option in targets
            ),
            return_exceptions=True,
        )
        failed = [result for result in results if isinstance(result, Exception)]
        for error in failed:
            logger.warning("variant enrichment failed for %s: %s", parsed.asin, error)

        truncated = len(candidates) > len(targets)
        product = product.model_copy(
            update={"enrichment": "partial" if failed or truncated else "variants"}
        )
        await self._cache_product(product, parsed)
        return product

    async def _enrich_variant_option(
        self,
        product: ProductResponse,
        option: VariantOption,
        semaphore: asyncio.Semaphore,
        *,
        refresh: bool,
    ) -> None:
        async with semaphore:
            logger.debug("enriching variant asin=%s", option.asin)
            base = product.url.split("/dp/", 1)[0]
            child_url = f"{base}/dp/{option.asin}"
            parsed = parse_amazon_url(child_url)
            child: ProductResponse | None = None
            if not refresh:
                child = await self.get_cached(parsed)
            if child is None:
                fetch_result = await self.fetcher.fetch(parsed.fetch_url, marketplace=parsed.marketplace)
                child = parse_product(fetch_result.html, parsed).model_copy(
                    update={"cache_hit": False}
                )
                await self.cache.put(
                    parsed.asin,
                    parsed.marketplace,
                    child.model_dump(),
                    self.settings.cache_ttl_seconds,
                    parent_asin=child.parent_asin,
                    title=child.selected.title,
                    canonical_url=child.url,
                )
            option.price = child.selected.price
            option.image = child.selected.images[0] if child.selected.images else None
            option.availability = child.selected.availability
            logger.debug("enriched variant asin=%s price=%s", option.asin, option.price.amount if option.price else None)

    async def _cache_product(self, product: ProductResponse, parsed: ParsedUrl) -> None:
        await self.cache.put(
            parsed.asin,
            parsed.marketplace,
            product.model_copy(update={"cache_hit": False}).model_dump(),
            self.settings.cache_ttl_seconds,
            parent_asin=product.parent_asin,
            title=product.selected.title,
            canonical_url=product.url,
        )

    def _save_raw(self, asin: str, html: str) -> None:
        directory = Path(self.settings.raw_html_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{asin}.html.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(html)
