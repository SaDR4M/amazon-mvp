from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings


@dataclass(frozen=True)
class Marketplace:
    code: str
    currency: str
    domain: str
    hosts: frozenset[str]
    homepage: str
    prefer_geo: str
    accept_language: str

    def product_url(self, asin: str) -> str:
        return f"https://{self.domain}/dp/{asin}"


def build_marketplaces(settings: Settings | None = None) -> dict[str, Marketplace]:
    settings = settings or Settings()
    codes = [code.strip().lower() for code in settings.amazon_marketplaces.split(",") if code.strip()]
    result: dict[str, Marketplace] = {}
    for code in codes:
        hosts_value = getattr(settings, f"amazon_{code}_hosts", "")
        hosts = frozenset(host.strip().lower() for host in hosts_value.split(",") if host.strip())
        if not hosts:
            continue
        result[code] = Marketplace(
            code=code,
            currency=getattr(settings, f"amazon_{code}_currency", ""),
            domain=getattr(settings, f"amazon_{code}_domain", ""),
            hosts=hosts,
            homepage=getattr(settings, f"amazon_{code}_homepage", ""),
            prefer_geo=getattr(settings, f"amazon_{code}_prefer_geo", ""),
            accept_language=getattr(settings, f"amazon_{code}_accept_language", ""),
        )
    return result


MARKETPLACES = build_marketplaces()


def marketplace_for_host(host: str) -> Marketplace | None:
    for marketplace in MARKETPLACES.values():
        if host in marketplace.hosts:
            return marketplace
    return None


def supported_marketplaces() -> str:
    return ", ".join(sorted(MARKETPLACES))
