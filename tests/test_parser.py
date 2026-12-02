from __future__ import annotations

import gzip
import re
from pathlib import Path

import pytest

from app.errors import ParseError
from app.parser.amazon import parse_product
from app.parser.url import parse_amazon_url

FIXTURES = Path(__file__).parent / "fixtures"
PRODUCT_FIXTURE = FIXTURES / "amazon_ae_product.html.gz"
BLOCKED_FIXTURE = FIXTURES / "amazon_ae_blocked.html"

EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"


def load_product_html() -> str:
    with gzip.open(PRODUCT_FIXTURE, "rt", encoding="utf-8", errors="ignore") as handle:
        return handle.read()


def test_parses_selected_variant_and_price() -> None:
    parsed = parse_amazon_url(EXAMPLE)
    product = parse_product(load_product_html(), parsed)

    assert product.requested_asin == "B0CNT61VMZ"
    assert product.parent_asin == "B0CR5WGJVY"
    assert product.selected.asin == "B0CNT61VMZ"
    assert "EPOMAKER" in (product.selected.title or "")
    assert product.selected.price is not None
    assert product.selected.price.amount == "197.98"
    assert product.selected.price.list_amount == "293.99"
    assert product.selected.price.currency == "AED"
    assert product.selected.price.discount_amount == "96.01"
    assert product.selected.price.discount_percent == 33.0
    assert product.selected.shipping is not None
    assert product.selected.shipping.free is True
    assert product.selected.shipping.cost is not None
    assert product.selected.shipping.cost.amount == "0.00"
    assert product.selected.shipping.cost.currency == "AED"
    assert product.selected.shipping.delivery_time == "Friday, 13 November"
    assert product.selected.shipping.delivery_location == "Dubai"
    assert product.selected.shipping.method == "standard"
    assert product.selected.shipping.prime_eligible is False
    assert product.selected.shipping.prime_delivery_time is None
    assert len(product.selected.shipping.options) == 2
    assert product.selected.shipping.options[1].method == "express"
    assert product.selected.shipping.options[1].price_text == "Rush"
    assert product.selected.availability == "in_stock"
    assert product.selected.rating.value == 4.5
    assert product.selected.rating.count == 4143
    assert product.selected.attributes == {
        "Color": "Light Blue",
        "Size": "LEOBOG Reaper Switch",
    }
    assert product.selected.seller == "EPOMAKER AE"
    assert product.selected.fulfilled_by == "Amazon"
    assert product.selected.images
    assert "m.media-amazon.com" in product.selected.images[0]


def test_images_are_distinct_and_full_resolution() -> None:
    parsed = parse_amazon_url(EXAMPLE)
    product = parse_product(load_product_html(), parsed)

    images = product.selected.images
    assert len(images) == 7

    # Each entry must be a distinct base image (no repeated base photo at
    # multiple pixel sizes) and a full-resolution URL (no resize suffix).
    base_ids = {re.search(r"/images/I/([A-Za-z0-9+_-]+)", url).group(1) for url in images}
    assert len(base_ids) == len(images)
    assert all("_AC_SL1500_" in url or url.endswith(".jpg") for url in images)
    assert all("_AC_SX" not in url and "_AC_SY" not in url for url in images)


def test_extracts_variant_options_without_extra_requests() -> None:
    parsed = parse_amazon_url(EXAMPLE)
    product = parse_product(load_product_html(), parsed)

    assert product.variant_options_complete is True
    assert len(product.variant_options) == 9
    selected = [option for option in product.variant_options if option.selected]
    assert len(selected) == 1
    assert selected[0].asin == "B0CNT61VMZ"
    assert selected[0].price is not None
    assert selected[0].swatch_image_url
    assert {dimension.label for dimension in product.variant_dimensions} == {"Color", "Size"}
    color = next(dimension for dimension in product.variant_dimensions if dimension.label == "Color")
    assert len(color.values) == 7
    assert any(value.selected and value.value == "Light Blue" for value in color.values)


def test_detects_automated_access_page() -> None:
    html = BLOCKED_FIXTURE.read_text(encoding="utf-8", errors="ignore")
    with pytest.raises(ParseError):
        parse_product(html, parse_amazon_url(EXAMPLE))


def test_money_parsing() -> None:
    from app.parser.amazon import _parse_money, _shipping_method

    assert _parse_money("AED 1,234.50") == ("1234.50", "AED")
    assert _parse_money("د.إ 99") == ("99.00", "AED")
    assert _parse_money(None) == (None, None)
    assert _shipping_method("SUB_SAME_DAY_TODAY_WITH_TOMORROW", "fastest") == "same_day"


def test_paid_shipping_and_prime_eligible() -> None:
    parsed = parse_amazon_url(EXAMPLE)
    html = load_product_html().replace(
        'data-csa-c-delivery-price="FREE"', 'data-csa-c-delivery-price="AED 15.00"'
    )
    paid = parse_product(html, parsed)
    assert paid.selected.shipping is not None
    assert paid.selected.shipping.free is False
    assert paid.selected.shipping.cost is not None
    assert paid.selected.shipping.cost.amount == "15.00"

    prime_html = load_product_html().replace("&isPrime=0&", "&isPrime=1&")
    prime = parse_product(prime_html, parsed)
    assert prime.selected.shipping is not None
    assert prime.selected.shipping.prime_eligible is True
    assert prime.selected.shipping.prime_delivery_time == "Friday, 13 November"
