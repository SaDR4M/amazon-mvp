from __future__ import annotations

from app.config import Settings
from app.parser.url import parse_amazon_url

PROBE_MARKETPLACES = ("ae", "com")


def _split(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _canonical(urls: list[str], marketplace: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        try:
            parsed = parse_amazon_url(url)
        except Exception as exc:  # noqa: BLE001 - surface a clear config error
            raise ValueError(f"Invalid {marketplace} probe URL {url!r}: {exc}") from exc
        if parsed.marketplace != marketplace:
            raise ValueError(
                f"Probe URL {url!r} belongs to {parsed.marketplace}, expected {marketplace}"
            )
        if parsed.fetch_url in seen:
            continue
        seen.add(parsed.fetch_url)
        result.append(parsed.fetch_url)
    return result


def ae_pool(settings: Settings) -> list[str]:
    raw = settings.block_probe_urls_ae.strip() or settings.block_probe_urls
    return _canonical(_split(raw), "ae")


def com_pool(settings: Settings) -> list[str]:
    return _canonical(_split(settings.block_probe_urls_com), "com")


def interleave(ae: list[str], com: list[str]) -> list[str]:
    """Alternate AE and COM, continuing with whichever pool has items left."""
    result: list[str] = []
    index = 0
    while index < len(ae) or index < len(com):
        if index < len(ae):
            result.append(ae[index])
        if index < len(com):
            result.append(com[index])
        index += 1
    return result


def pool_for(settings: Settings, marketplace: str) -> list[str]:
    marketplace = marketplace.lower()
    if marketplace == "ae":
        urls = ae_pool(settings)
    elif marketplace == "com":
        urls = com_pool(settings)
    elif marketplace == "mixed":
        urls = interleave(ae_pool(settings), com_pool(settings))
    else:
        raise ValueError(f"Unsupported marketplace {marketplace!r}; use ae, com, or mixed")
    if not urls:
        raise ValueError(
            f"No probe URLs configured for marketplace {marketplace!r}. "
            "Set BLOCK_PROBE_URLS_AE / BLOCK_PROBE_URLS_COM."
        )
    return urls


def pool_counts(settings: Settings) -> dict[str, int]:
    """Best-effort counts for the admin UI; never fail the whole endpoint."""
    counts: dict[str, int] = {}
    for marketplace, loader in (("ae", ae_pool), ("com", com_pool)):
        try:
            counts[marketplace] = len(loader(settings))
        except Exception:  # noqa: BLE001 - a broken pool should show as 0
            counts[marketplace] = 0
    return counts
