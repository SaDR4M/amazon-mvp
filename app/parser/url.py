from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from app.errors import InvalidUrlError, UnsupportedMarketplaceError

ALLOWED_HOSTS = {"amazon.ae", "www.amazon.ae", "m.amazon.ae"}
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")

PATH_PATTERNS = (
    re.compile(r"/(?:[^/]+/)?dp/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE),
    re.compile(r"/gp/product/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE),
    re.compile(r"/gp/aw/d/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE),
    re.compile(r"/exec/obidos/ASIN/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE),
    re.compile(r"/o/ASIN/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE),
)

MARKETPLACES = {
    "amazon.ae": {"code": "AE", "currency": "AED", "domain": "www.amazon.ae"},
}


@dataclass(frozen=True)
class ParsedUrl:
    original_url: str
    asin: str
    marketplace: str
    currency: str
    canonical_url: str
    fetch_url: str


def _extract_asin(path: str, query: str) -> str | None:
    for pattern in PATH_PATTERNS:
        match = pattern.search(path)
        if match:
            return match.group(1).upper()

    params = parse_qs(query)
    for key in ("asin", "ASIN", "Asin"):
        values = params.get(key)
        if values:
            candidate = values[0].strip().upper()
            if ASIN_RE.match(candidate):
                return candidate
    return None


def parse_amazon_url(raw_url: str) -> ParsedUrl:
    raw_url = raw_url.strip()
    if not raw_url:
        raise InvalidUrlError("URL is empty")
    if len(raw_url) > 2048:
        raise InvalidUrlError("URL is too long")

    if "://" not in raw_url:
        raw_url = "https://" + raw_url

    parsed = urlparse(raw_url)
    if parsed.scheme not in ("http", "https"):
        raise InvalidUrlError("Only http/https URLs are supported")
    if parsed.username or parsed.password:
        raise InvalidUrlError("URLs with embedded credentials are not allowed")

    host = (parsed.hostname or "").lower()
    if host in {"amzn.to", "a.co", "amzn.eu"}:
        raise InvalidUrlError(
            "Short Amazon links are not supported yet. Open the link and paste the full amazon.ae URL."
        )
    if host not in ALLOWED_HOSTS:
        raise UnsupportedMarketplaceError(
            f"Unsupported host '{host}'. This MVP supports amazon.ae only."
        )

    marketplace = "amazon.ae"
    asin = _extract_asin(parsed.path, parsed.query)
    if not asin:
        raise InvalidUrlError(
            "Could not find a 10-character ASIN in the URL. Expected a /dp/ASIN or /gp/product/ASIN URL."
        )

    info = MARKETPLACES[marketplace]
    canonical_url = f"https://{info['domain']}/dp/{asin}"
    return ParsedUrl(
        original_url=raw_url,
        asin=asin,
        marketplace=marketplace,
        currency=info["currency"],
        canonical_url=canonical_url,
        fetch_url=canonical_url,
    )
