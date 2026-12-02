from __future__ import annotations

EXAMPLE = "https://www.amazon.ae/dp/B0CNT61VMZ"


def test_resolve_returns_product(client) -> None:
    response = client.post("/v1/products/resolve", json={"url": EXAMPLE})
    assert response.status_code == 200
    assert response.headers["x-cache"] == "MISS"
    body = response.json()
    assert body["requested_asin"] == "B0CNT61VMZ"
    assert body["parent_asin"] == "B0CR5WGJVY"
    assert body["selected"]["asin"] == "B0CNT61VMZ"
    assert body["selected"]["price"]["amount"] == "197.98"
    assert body["selected"]["price"]["currency"] == "AED"
    assert body["selected"]["price"]["discount_amount"] == "96.01"
    assert body["selected"]["price"]["discount_percent"] == 33.0
    assert body["selected"]["shipping"]["free"] is True
    assert body["selected"]["shipping"]["delivery_location"] == "Dubai"
    assert body["selected"]["shipping"]["prime_eligible"] is False
    assert body["selected"]["rating"]["value"] == 4.5
    assert len(body["variant_options"]) == 9
    assert body["variant_options_complete"] is True
    assert body["cache_hit"] is False


def test_second_request_is_cache_hit(client) -> None:
    first = client.post("/v1/products/resolve", json={"url": EXAMPLE})
    assert first.status_code == 200
    second = client.post("/v1/products/resolve", json={"url": EXAMPLE})
    assert second.status_code == 200
    assert second.headers["x-cache"] == "HIT"
    assert second.json()["cache_hit"] is True
    assert second.json()["selected"]["price"]["amount"] == "197.98"


def test_get_cached_product(client) -> None:
    client.post("/v1/products/resolve", json={"url": EXAMPLE})
    response = client.get("/v1/products/B0CNT61VMZ")
    assert response.status_code == 200
    assert response.json()["requested_asin"] == "B0CNT61VMZ"


def test_unknown_product_is_404(client) -> None:
    response = client.get("/v1/products/B0AAAAAAAA")
    assert response.status_code == 404


def test_invalid_url_is_422(client) -> None:
    response = client.post(
        "/v1/products/resolve", json={"url": "https://www.amazon.com/dp/B0CNT61VMZ"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNSUPPORTED_MARKETPLACE"


def test_enrich_variants_fills_variant_prices(client) -> None:
    response = client.post(
        "/v1/products/resolve",
        json={"url": EXAMPLE, "enrich_variants": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["enrichment"] == "variants"
    assert len(body["variant_options"]) == 9
    for option in body["variant_options"]:
        assert option["price"] is not None
        assert option["price"]["amount"] == "197.98"
        assert option["image"]


def test_enrich_cached_product_uses_parent_cache(client) -> None:
    first = client.post("/v1/products/resolve", json={"url": EXAMPLE})
    assert first.status_code == 200
    assert first.json()["enrichment"] == "none"

    enriched = client.post(
        "/v1/products/resolve",
        json={"url": EXAMPLE, "enrich_variants": True},
    )
    assert enriched.status_code == 200
    body = enriched.json()
    assert body["enrichment"] == "variants"
    assert all(option["price"] for option in body["variant_options"])


def test_wait_zero_returns_job_and_job_completes(client) -> None:
    response = client.post(
        "/v1/products/resolve", json={"url": EXAMPLE, "wait_ms": 0}
    )
    assert response.status_code == 202
    job = response.json()
    assert job["job_id"]
    poll = client.get(f"/v1/jobs/{job['job_id']}")
    assert poll.status_code == 200
    assert poll.json()["status"] in {"queued", "running", "succeeded"}


def test_import_creates_jobs(client) -> None:
    response = client.post(
        "/v1/products/import",
        json={"urls": [EXAMPLE, "https://www.amazon.ae/dp/B0CNT2JSDH"]},
    )
    assert response.status_code == 202
    body = response.json()
    assert len(body["jobs"]) == 2
    assert body["jobs"][0]["asin"] == "B0CNT61VMZ"
    assert body["jobs"][1]["asin"] == "B0CNT2JSDH"


def test_healthz(client) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["backend"] == "mock"
    assert body["cache_entries"] == 0


def test_architecture_page(client) -> None:
    response = client.get("/architecture")
    assert response.status_code == 200
    assert "System architecture" in response.text
    assert "Exit IPs and blocking" in response.text
