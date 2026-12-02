from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class FetchResult:
    html: str
    egress: str
    elapsed_ms: int


class Fetcher(Protocol):
    async def fetch(self, url: str, *, marketplace: str = "ae") -> FetchResult: ...

    async def close(self) -> None: ...

    def snapshot(self) -> list[dict]: ...
