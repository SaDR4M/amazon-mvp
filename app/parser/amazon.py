from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from app.errors import ParseError
from app.models import (
    Money,
    ProductResponse,
    Rating,
    SelectedVariant,
    ShippingCost,
    ShippingInfo,
    ShippingOption,
    VariantDimension,
    VariantDimensionValue,
    VariantOption,
)
from app.parser.url import ParsedUrl

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_MONEY_RE = re.compile(r"(?:AED|د\.إ|USD|SAR|EUR|GBP)?\s*([0-9][0-9,]*\.?[0-9]*)", re.IGNORECASE)
_CURRENCY_RE = re.compile(r"\b(AED|USD|SAR|EUR|GBP)\b|د\.إ", re.IGNORECASE)
_BLOCK_MARKERS = (
    "api-services-support",
    "To discuss automated access to Amazon data",
    "awsWafCookieDomainList",
    "challenge-container",
    "Enter the characters you see below",
)


def _clean(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _text(node) -> str | None:
    if node is None:
        return None
    value = _clean(node.get_text(" ", strip=True))
    return value or None


def _attr(node, name: str) -> str | None:
    if node is None:
        return None
    value = node.get(name)
    if isinstance(value, list):
        value = " ".join(value)
    value = _clean(value)
    return value or None


def _first_text(soup: BeautifulSoup, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        node = soup.select_one(selector)
        value = _text(node)
        if value:
            return value
    return None


def _normalize_digits(value: str) -> str:
    return value.translate(_ARABIC_DIGITS)


def _parse_money(value: str | None) -> tuple[str | None, str | None]:
    """Return (amount, currency) from strings such as 'AED 1,234.50'."""
    if not value:
        return None, None
    normalized = _normalize_digits(_clean(value))
    currency_match = _CURRENCY_RE.search(normalized)
    currency = None
    if currency_match:
        currency = currency_match.group(1) or "AED"
        currency = currency.upper()

    match = _MONEY_RE.search(normalized)
    if not match:
        return None, currency
    raw_amount = match.group(1).replace(",", "")
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation:
        return None, currency
    return f"{amount:.2f}", currency


def _json_after_key(text: str, key: str):
    """Extract a JSON object/array that follows '"key":' in a JS blob.

    Amazon embeds a JS object where some values are concatenated strings, so
    the whole object is not valid JSON. The interesting variant maps are valid
    JSON on their own, so we extract just those sub-values.
    """
    match = re.search(r'"%s"\s*:\s*' % re.escape(key), text)
    if not match:
        return None
    index = match.end()
    while index < len(text) and text[index] not in "[{":
        index += 1
    if index >= len(text):
        return None

    start = index
    depth = 0
    in_string = False
    escaped = False
    for pos in range(start, len(text)):
        char = text[pos]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        else:
            if char == '"':
                in_string = True
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : pos + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        return None
    return None


def _pretty_dimension(key: str) -> str:
    key = key.removesuffix("_name")
    return key.replace("_", " ").title()


_IMAGE_ID_RE = re.compile(r"/images/I/([A-Za-z0-9+_-]+)")


def _image_id(url: str) -> str:
    """Return the base image id (before Amazon's resize suffix), or the URL."""
    match = _IMAGE_ID_RE.search(url)
    return match.group(1) if match else url


def _largest_variant(url: str) -> str:
    """Strip Amazon's resize suffix so we keep the original, full-size image.

    '.../I/abc._AC_SX679_.jpg' -> '.../I/abc.jpg'
    """
    match = re.match(r"^(.*?/images/I/[A-Za-z0-9+_-]+)(?:\..*)?(\.\w+)$", url)
    if match:
        return match.group(1) + match.group(2)
    return url


def _dedupe_images(urls: list[str]) -> list[str]:
    """Keep the first URL per base image id, preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        url = (url or "").strip()
        if not url:
            continue
        key = _image_id(url)
        if key in seen:
            continue
        seen.add(key)
        result.append(url)
    return result


def _extract_color_images(soup: BeautifulSoup) -> list[str]:
    """Pull full-resolution images from the colorImages gallery blob.

    The main ``#landingImage`` ``data-a-dynamic-image`` only carries the
    currently selected photo at many pixel sizes, so the distinct gallery
    lives in the ``colorImages`` JS data (each entry has a ``hiRes`` URL).
    """
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        if "colorImages" not in text:
            continue
        match = re.search(r"parseJSON\('(\[.*?\])'\)", text, re.DOTALL)
        if not match:
            continue
        try:
            data = json.loads(html.unescape(match.group(1)))
        except json.JSONDecodeError:
            continue
        if not isinstance(data, list):
            continue
        urls = [
            entry["hiRes"]
            for entry in data
            if isinstance(entry, dict) and isinstance(entry.get("hiRes"), str)
        ]
        if urls:
            return urls
    return []


def _extract_images(soup: BeautifulSoup) -> list[str]:
    # 1. Distinct full-resolution gallery from the colorImages blob.
    urls = _extract_color_images(soup)
    if urls:
        return _dedupe_images(urls)[:10]

    # 2. Full-resolution images from data-old-hires attributes.
    urls = [
        value
        for node in soup.select("[data-old-hires]")
        if isinstance((value := node.get("data-old-hires")), str)
    ]
    if urls:
        return _dedupe_images(urls)[:10]

    # 3. Alt-image thumbnails, reconstructed to their largest variant.
    alt_images = soup.select_one("#altImages")
    if alt_images is not None:
        urls = [_largest_variant(img.get("src") or "") for img in alt_images.select("img")]
        urls = [url for url in urls if url]
        if urls:
            return _dedupe_images(urls)[:10]

    # 4. Landing image: dedupe the dynamic-image map by base id, keep the
    #    highest-resolution variant of each.
    image = soup.select_one("#landingImage")
    if image is None:
        return []
    raw = image.get("data-a-dynamic-image")
    if raw:
        try:
            mapping = json.loads(raw)
        except json.JSONDecodeError:
            mapping = {}
        if isinstance(mapping, dict):
            best: dict[str, tuple[int, str]] = {}
            for url, dims in mapping.items():
                area = (
                    dims[0] * dims[1]
                    if isinstance(dims, list) and len(dims) >= 2
                    else 0
                )
                key = _image_id(url)
                if key not in best or area > best[key][0]:
                    best[key] = (area, url)
            ordered = [
                url for _, url in sorted(best.values(), key=lambda item: item[0], reverse=True)
            ]
            if ordered:
                return ordered[:10]

    for attribute in ("data-old-hires", "src"):
        value = image.get(attribute)
        if value:
            return [value]
    return []


def _extract_rating(soup: BeautifulSoup) -> Rating:
    value: float | None = None
    popover = soup.select_one("#acrPopover")
    title = _attr(popover, "title")
    if title:
        match = re.search(r"([\d.]+)\s+out of\s+5", title)
        if match:
            value = float(match.group(1))
    if value is None:
        alt = soup.select_one("span.a-icon-alt")
        alt_text = _text(alt)
        if alt_text:
            match = re.search(r"([\d.]+)\s+out of\s+5", alt_text)
            if match:
                value = float(match.group(1))

    count: int | None = None
    count_text = _text(soup.select_one("#acrCustomerReviewText"))
    if count_text:
        digits = re.sub(r"[^\d]", "", _normalize_digits(count_text))
        if digits:
            count = int(digits)
    return Rating(value=value, count=count)


def _extract_availability(soup: BeautifulSoup) -> str:
    text = _first_text(soup, ("#availability", "#outOfStock", "#availability_feature_div"))
    if not text:
        return "unknown"
    lowered = text.lower()
    if "currently unavailable" in lowered or "out of stock" in lowered or "unavailable" in lowered:
        return "out_of_stock"
    if "left in stock" in lowered or "only" in lowered:
        return "limited"
    if "in stock" in lowered or "available" in lowered:
        return "in_stock"
    return "unknown"


def _extract_seller(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    seller = _first_text(soup, ("#sellerProfileTriggerId", "#merchant-info"))
    if not seller:
        merchant = _first_text(soup, ("#merchantInfoFeature_feature_div",))
        if merchant:
            seller = re.sub(r"^Sold by\s+", "", merchant, flags=re.IGNORECASE).strip()
            seller = re.sub(r"\s+Sold by.*$", "", seller, flags=re.IGNORECASE).strip() or None

    fulfilled_by = None
    fulfiller = _first_text(soup, ("#fulfillerInfoFeature_feature_div",))
    if fulfiller:
        fulfilled_by = re.sub(
            r"^(Fulfilled by|Ships from)\s+", "", fulfiller, flags=re.IGNORECASE
        ).strip()
        fulfilled_by = re.sub(
            r"\s+(Fulfilled by|Ships from|Sold by).*$",
            "",
            fulfilled_by,
            flags=re.IGNORECASE,
        ).strip() or None
        if fulfilled_by:
            words = fulfilled_by.split()
            deduped: list[str] = []
            for word in words:
                if not deduped or deduped[-1].lower() != word.lower():
                    deduped.append(word)
            fulfilled_by = " ".join(deduped)

    return seller, fulfilled_by


def _parse_discount(
    soup: BeautifulSoup,
    amount: str | None,
    list_amount: str | None,
) -> tuple[str | None, float | None]:
    displayed: float | None = None
    savings_text = _first_text(
        soup,
        (
            ".savingPriceOverride",
            ".savingsPercentage",
            "#apex-pricetopay-accessibility-label",
        ),
    )
    if savings_text:
        match = re.search(r"(-?\d+(?:\.\d+)?)\s*%", savings_text)
        if not match:
            match = re.search(r"(\d+(?:\.\d+)?)\s*percent", savings_text, re.IGNORECASE)
        if match:
            displayed = round(abs(float(match.group(1))), 2)

    discount_amount: str | None = None
    computed: float | None = None
    if amount and list_amount:
        try:
            current = Decimal(amount)
            original = Decimal(list_amount)
        except InvalidOperation:
            current = original = Decimal(0)
        if original > current:
            delta = original - current
            discount_amount = f"{delta:.2f}"
            computed = float(delta / original * 100)

    if discount_amount is None and displayed is None:
        return None, None
    percent = displayed if displayed is not None else round(computed, 2) if computed is not None else None
    return discount_amount, percent


def _shipping_method(program: str | None, text: str | None) -> str | None:
    if program == "cfs":
        return "standard"
    if program == "express":
        return "express"
    if program == "prime":
        return "prime"
    program_lower = (program or "").lower()
    if "same_day" in program_lower or "same-day" in program_lower:
        return "same_day"
    lowered = (text or "").lower()
    if "same day" in lowered or "same-day" in lowered or "fastest" in lowered:
        return "same_day"
    if "rush" in lowered or "express" in lowered:
        return "express"
    if "delivery" in lowered:
        return "standard"
    return program


def _extract_shipping(
    soup: BeautifulSoup,
    html: str,
    currency: str,
) -> ShippingInfo | None:
    block = soup.select_one("#deliveryBlockMessage") or soup.select_one(
        "#mir-layout-DELIVERY_BLOCK"
    )
    if block is None:
        return None

    options: list[ShippingOption] = []
    for span in block.select("[data-csa-c-delivery-price]"):
        price_text = _attr(span, "data-csa-c-delivery-price")
        delivery_time = _attr(span, "data-csa-c-delivery-time")
        program = _attr(span, "data-csa-c-delivery-benefit-program-id")
        text = _text(span)
        method = _shipping_method(program, text)

        parsed_amount, parsed_currency = _parse_money(price_text)
        if price_text and price_text.strip().upper() == "FREE":
            cost = ShippingCost(amount="0.00", currency=currency)
            free = True
        elif parsed_amount is not None:
            cost = ShippingCost(
                amount=parsed_amount, currency=(parsed_currency or currency).upper()
            )
            free = Decimal(parsed_amount) == 0
        else:
            cost = None
            free = None

        options.append(
            ShippingOption(
                method=method,
                price_text=price_text,
                free=free,
                cost=cost,
                delivery_time=delivery_time,
                program=program,
            )
        )

    if not options:
        text = _text(block)
        if text:
            options.append(
                ShippingOption(
                    method="standard",
                    price_text=None,
                    free="free" in text.lower(),
                    cost=None,
                    delivery_time=None,
                    program=None,
                )
            )

    location_text = _first_text(soup, ("#contextualIngressPtLabel_deliveryShortLine",))
    delivery_location = None
    if location_text:
        delivery_location = re.sub(
            r"^(Delivering to|Deliver to)\s+", "", location_text, flags=re.IGNORECASE
        )
        delivery_location = re.sub(
            r"\s*-\s*Update location.*$", "", delivery_location, flags=re.IGNORECASE
        ).strip() or None

    prime_eligible: bool | None = None
    prime_match = re.search(r"[?&]isPrime=([01])", html)
    if prime_match:
        prime_eligible = prime_match.group(1) == "1"
    elif any(option.program == "prime" for option in options):
        prime_eligible = True
    else:
        scoped = soup.select_one(
            "#prime-badge, #buybox .a-icon-prime, #buybox img[alt*='Prime'], "
            "#deliveryBlockMessage [data-csa-c-delivery-benefit-program-id='prime']"
        )
        if scoped is not None:
            prime_eligible = True

    primary = options[0] if options else None
    return ShippingInfo(
        delivery_location=delivery_location,
        free=primary.free if primary else None,
        cost=primary.cost if primary else None,
        delivery_time=primary.delivery_time if primary else None,
        method=primary.method if primary else None,
        prime_eligible=prime_eligible,
        prime_delivery_time=primary.delivery_time if primary and prime_eligible else None,
        options=options,
    )


def _extract_swatches(soup: BeautifulSoup) -> tuple[dict[str, dict[str, dict[str, str | None]]], dict[tuple[str, str], str]]:
    swatches: dict[str, dict[str, dict[str, str | None]]] = {}
    value_images: dict[tuple[str, str], str] = {}

    for row in soup.select('div[id^="inline-twister-row-"]'):
        row_id = row.get("id") or ""
        dimension = row_id.replace("inline-twister-row-", "")
        if not dimension:
            continue
        for item in row.select("li[data-asin], li[data-defaultasin]"):
            asin = item.get("data-asin") or item.get("data-defaultasin")
            if not asin or not re.fullmatch(r"[A-Z0-9]{10}", asin):
                continue
            image = item.select_one("img")
            label = _attr(image, "alt") or _text(item)
            image_url = _attr(image, "src")
            if not image_url:
                style = item.get("style") or ""
                match = re.search(r"url\(([^)]+)\)", style)
                if match:
                    image_url = match.group(1).strip("'\" ")
            swatches.setdefault(asin, {})[dimension] = {
                "label": label,
                "image": image_url,
            }
            if label and image_url:
                value_images[(dimension, label)] = image_url

    return swatches, value_images


def _extract_sorted_dimensions(soup: BeautifulSoup) -> dict[str, list[dict]]:
    for script in soup.select("script[data-a-state]"):
        raw_state = script.get("data-a-state")
        if not raw_state:
            continue
        try:
            state = json.loads(raw_state)
        except json.JSONDecodeError:
            continue
        if state.get("key") != "desktop-twister-sort-filter-data":
            continue
        raw_data = script.string or script.get_text()
        try:
            data = json.loads(raw_data)
        except (json.JSONDecodeError, TypeError):
            continue
        sorted_dims = data.get("sortedDimValuesForAllDims")
        if isinstance(sorted_dims, dict):
            return sorted_dims
    return {}


def _selected_attributes_from_dom(soup: BeautifulSoup) -> dict[str, str]:
    attributes: dict[str, str] = {}
    for row in soup.select('div[id^="inline-twister-row-"]'):
        row_id = row.get("id") or ""
        dimension = row_id.replace("inline-twister-row-", "")
        if not dimension:
            continue
        selected = row.select_one("li.a-selected, li[class*='selected']")
        if selected is None:
            continue
        image = selected.select_one("img")
        value = _attr(image, "alt") or _text(selected)
        if value:
            title = _text(row.select_one(".inline-twister-dim-title-value")) or _pretty_dimension(dimension)
            attributes[title] = value
    return attributes


def _build_variant_options(
    dimension_values: dict,
    dimensions: list[str],
    labels: dict[str, str],
    swatches: dict[str, dict[str, dict[str, str | None]]],
    value_images: dict[tuple[str, str], str],
    current_asin: str,
    selected_price: Money | None,
    selected_image: str | None,
    selected_availability: str | None = None,
) -> tuple[list[VariantOption], dict[str, str]]:
    options: list[VariantOption] = []
    selected_attributes: dict[str, str] = {}

    for asin, values in dimension_values.items():
        if not isinstance(values, list):
            continue
        attributes: dict[str, str] = {}
        for index, value in enumerate(values):
            dimension = dimensions[index] if index < len(dimensions) else f"dimension_{index}"
            label = labels.get(dimension) or _pretty_dimension(dimension)
            attributes[label] = str(value)
        if asin == current_asin:
            selected_attributes = attributes

        swatch_image = None
        for dimension, info in swatches.get(asin, {}).items():
            if info.get("image"):
                swatch_image = info["image"]
                break
        if not swatch_image:
            for (dimension, value), image in value_images.items():
                if value in attributes.values():
                    swatch_image = image
                    break

        is_selected = asin == current_asin
        options.append(
            VariantOption(
                asin=asin,
                attributes=attributes,
                swatch_image_url=swatch_image,
                price=selected_price if is_selected else None,
                image=selected_image if is_selected else None,
                availability=selected_availability if is_selected else None,
                selected=is_selected,
            )
        )

    options.sort(key=lambda option: (not option.selected, option.asin))
    return options, selected_attributes


def _build_variant_dimensions(
    sorted_dims: dict[str, list[dict]],
    dimension_values: dict,
    dimensions: list[str],
    labels: dict[str, str],
    selected_attributes: dict[str, str],
) -> list[VariantDimension]:
    result: list[VariantDimension] = []
    keys = dimensions or list(sorted_dims.keys())

    for key in keys:
        label = labels.get(key) or _pretty_dimension(key)
        values: list[VariantDimensionValue] = []
        seen: set[str] = set()

        for item in sorted_dims.get(key, []) or []:
            if not isinstance(item, dict):
                continue
            value = item.get("dimensionValueDisplayText") or item.get("value")
            if not value:
                continue
            value = str(value)
            if value in seen:
                continue
            seen.add(value)
            values.append(
                VariantDimensionValue(
                    value=value,
                    asin=item.get("defaultAsin"),
                    selected=item.get("dimensionValueState") == "SELECTED"
                    or selected_attributes.get(label) == value,
                )
            )

        if not values and dimension_values:
            index = keys.index(key) if key in keys else -1
            if index >= 0:
                for vals in dimension_values.values():
                    if isinstance(vals, list) and index < len(vals):
                        value = str(vals[index])
                        if value not in seen:
                            seen.add(value)
                            values.append(
                                VariantDimensionValue(
                                    value=value,
                                    selected=selected_attributes.get(label) == value,
                                )
                            )

        if values:
            result.append(VariantDimension(key=key, label=label, values=values))
    return result


def _has_block_markers(html: str) -> bool:
    return any(marker in html for marker in _BLOCK_MARKERS)


def parse_product(html: str, parsed: ParsedUrl) -> ProductResponse:
    if not html or len(html) < 500:
        raise ParseError("Amazon returned an empty or truncated page")

    soup = BeautifulSoup(html, "html.parser")
    title = _first_text(soup, ("#productTitle", "meta[name='title']"))
    if not title:
        if _has_block_markers(html):
            raise ParseError("Amazon returned a bot/automated-access page instead of a product page")
        raise ParseError("Product title was not found in the page")

    current_asin = (
        _attr(soup.select_one("input#ASIN"), "value")
        or _attr(soup.select_one('input[name="ASIN"]'), "value")
        or _attr(soup.select_one("#ASIN"), "value")
    )
    twister_pos = html.find("twister-js-init-dpx-data")
    twister_segment = (
        html[twister_pos : twister_pos + 50000] if twister_pos >= 0 else html
    )
    if not current_asin or not re.fullmatch(r"[A-Z0-9]{10}", current_asin):
        match = re.search(r"landingAsin=([A-Z0-9]{10})", twister_segment) or re.search(
            r"landingAsin=([A-Z0-9]{10})", html
        )
        current_asin = match.group(1) if match else parsed.asin

    parent_match = re.search(r"parentAsin=([A-Z0-9]{10})", twister_segment) or re.search(
        r"parentAsin=([A-Z0-9]{10})", html
    )
    parent_asin = parent_match.group(1) if parent_match else None
    if not parent_asin:
        parent_asin = _attr(soup.select_one("input#parentAsin"), "value") or current_asin

    dimension_values = _json_after_key(html, "dimensionValuesDisplayData") or {}
    dimensions = _json_after_key(html, "dimensions") or []
    labels = _json_after_key(html, "variationDisplayLabels") or {}
    if not isinstance(dimension_values, dict):
        dimension_values = {}
    if not isinstance(dimensions, list):
        dimensions = []
    if not isinstance(labels, dict):
        labels = {}

    sorted_dims = _extract_sorted_dimensions(soup)
    swatches, value_images = _extract_swatches(soup)

    # Price: the buy-box hidden inputs are the most reliable for the selected ASIN.
    amount = _attr(
        soup.select_one('input[name="items[0.base][customerVisiblePrice][amount]"]'),
        "value",
    )
    currency = _attr(
        soup.select_one('input[name="items[0.base][customerVisiblePrice][currencyCode]"]'),
        "value",
    )
    if not amount:
        raw_price = _first_text(
            soup,
            (
                "#corePrice_feature_div .a-offscreen",
                "#corePrice_feature_div .priceToPay .a-offscreen",
                "#priceblock_ourprice",
                "#priceblock_dealprice",
                "#tp_price_block_total_price_ww .a-offscreen",
            ),
        )
        parsed_amount, parsed_currency = _parse_money(raw_price)
        amount = parsed_amount
        currency = currency or parsed_currency

    list_amount = None
    raw_list = _first_text(
        soup,
        (
            "#corePriceDisplay_desktop_feature_div .a-text-price .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
            "#listPrice",
            ".basisPrice .a-offscreen",
        ),
    )
    parsed_list, list_currency = _parse_money(raw_list)
    list_amount = parsed_list
    currency = currency or list_currency

    if amount:
        try:
            amount = f"{Decimal(amount):.2f}"
        except InvalidOperation:
            amount = None
    if list_amount:
        try:
            list_amount = f"{Decimal(list_amount):.2f}"
        except InvalidOperation:
            list_amount = None

    discount_amount, discount_percent = _parse_discount(soup, amount, list_amount)
    currency_code = (currency or parsed.currency or "AED").upper()
    price = None
    if amount or list_amount:
        price = Money(
            amount=amount,
            currency=currency_code,
            list_amount=list_amount,
            discount_amount=discount_amount,
            discount_percent=discount_percent,
        )

    shipping = _extract_shipping(soup, html, currency_code)
    images = _extract_images(soup)
    rating = _extract_rating(soup)
    availability = _extract_availability(soup)
    seller, fulfilled_by = _extract_seller(soup)

    options, selected_attributes = _build_variant_options(
        dimension_values=dimension_values,
        dimensions=dimensions,
        labels=labels,
        swatches=swatches,
        value_images=value_images,
        current_asin=current_asin,
        selected_price=price,
        selected_image=images[0] if images else None,
        selected_availability=availability,
    )
    if not selected_attributes:
        selected_attributes = _selected_attributes_from_dom(soup)

    variant_dimensions = _build_variant_dimensions(
        sorted_dims=sorted_dims,
        dimension_values=dimension_values,
        dimensions=dimensions,
        labels=labels,
        selected_attributes=selected_attributes,
    )

    complete = bool(dimension_values)
    if not options and sorted_dims:
        # Fallback: one representative ASIN per dimension value. This is not a
        # full combination matrix, but it still gives the UI something to show.
        for key, items in sorted_dims.items():
            label = labels.get(key) or _pretty_dimension(key)
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                value = item.get("dimensionValueDisplayText")
                asin = item.get("defaultAsin")
                if not value or not asin:
                    continue
                info = swatches.get(asin, {}).get(key, {})
                options.append(
                    VariantOption(
                        asin=asin,
                        attributes={label: str(value)},
                        swatch_image_url=info.get("image"),
                    )
                )
        complete = False

    product_base = parsed.fetch_url.rsplit("/dp/", 1)[0]
    variant_url = f"{product_base}/dp/{current_asin}"
    return ProductResponse(
        requested_asin=parsed.asin,
        parent_asin=parent_asin,
        marketplace=parsed.marketplace,
        url=variant_url,
        selected=SelectedVariant(
            asin=current_asin,
            title=title,
            url=variant_url,
            price=price,
            shipping=shipping,
            availability=availability,
            rating=rating,
            images=images,
            seller=seller,
            fulfilled_by=fulfilled_by,
            attributes=selected_attributes,
        ),
        variant_dimensions=variant_dimensions,
        variant_options=options,
        variant_options_complete=complete,
        enrichment="none",
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
