from __future__ import annotations

import pytest

from app.errors import InvalidUrlError, UnsupportedMarketplaceError
from app.parser.url import parse_amazon_url

EXAMPLE = (
    "https://www.amazon.ae/EPOMAKER-F75-Mechanical-Swappable-Five-Layer/"
    "dp/B0CNT61VMZ/ref=sr_1_3?crid=1WM2ZVPZ69G5B&dib=abc&keywords=aula+f75"
    "&qid=1794393617&sr=8-3"
)


@pytest.mark.parametrize(
    ("url", "asin"),
    [
        (EXAMPLE, "B0CNT61VMZ"),
        ("https://www.amazon.ae/dp/B0CNT2JSDH?th=1&psc=1", "B0CNT2JSDH"),
        ("https://amazon.ae/gp/product/B0CNVMG91X", "B0CNVMG91X"),
        ("https://www.amazon.ae/gp/aw/d/B0CW96HFFY", "B0CW96HFFY"),
        ("https://www.amazon.ae/Some-Product-Name/dp/b0cw8qxz19/ref=abc", "B0CW8QXZ19"),
        ("https://www.amazon.ae/dp/B0D3F69XSP?asin=B0D3F69XSP", "B0D3F69XSP"),
        ("www.amazon.ae/dp/B0CNT61VMZ", "B0CNT61VMZ"),
    ],
)
def test_valid_urls(url: str, asin: str) -> None:
    parsed = parse_amazon_url(url)
    assert parsed.asin == asin
    assert parsed.marketplace == "amazon.ae"
    assert parsed.currency == "AED"
    assert parsed.canonical_url == f"https://www.amazon.ae/dp/{asin}"


def test_rejects_other_marketplace() -> None:
    with pytest.raises(UnsupportedMarketplaceError):
        parse_amazon_url("https://www.amazon.com/dp/B0CNT61VMZ")


def test_rejects_short_link() -> None:
    with pytest.raises(InvalidUrlError):
        parse_amazon_url("https://amzn.to/3abcDEF")


def test_rejects_url_without_asin() -> None:
    with pytest.raises(InvalidUrlError):
        parse_amazon_url("https://www.amazon.ae/s?k=keyboard")


def test_rejects_embedded_credentials() -> None:
    with pytest.raises(InvalidUrlError):
        parse_amazon_url("https://user:pass@www.amazon.ae/dp/B0CNT61VMZ")
