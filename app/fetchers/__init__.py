from app.fetchers.base import FetchResult, Fetcher
from app.fetchers.curl import CurlFetcher
from app.fetchers.mock import MockFetcher

__all__ = ["FetchResult", "Fetcher", "CurlFetcher", "MockFetcher"]
