"""Загрузка лент: тайм-ауты, повторы с экспоненциальной задержкой, ограничение частоты по хосту."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Protocol
from urllib.parse import urlsplit

log = logging.getLogger(__name__)
USER_AGENT = "PomogiBot/0.1 (+RSS reader; respects publishers' terms; contact via repository)"


class FetchError(Exception):
    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class FeedFetcher(Protocol):
    async def fetch(self, url: str) -> bytes: ...


class HttpxFeedFetcher:
    """Реальный загрузчик. Не обходит paywall/CAPTCHA/авторизацию: 401/403/451 — это отказ, а не повод для обхода."""

    def __init__(self, timeout: float = 20.0, min_host_interval: float = 1.0) -> None:
        import httpx  # noqa: PLC0415

        self._httpx = httpx
        self._client = httpx.AsyncClient(
            timeout=timeout, follow_redirects=True, max_redirects=3, headers={"User-Agent": USER_AGENT}
        )
        self._min_interval = min_host_interval
        self._last: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def _throttle(self, host: str) -> None:
        async with self._lock:
            wait = self._last.get(host, 0.0) + self._min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last[host] = time.monotonic()

    async def fetch(self, url: str) -> bytes:
        await self._throttle(urlsplit(url).netloc)
        try:
            resp = await self._client.get(url)
        except (self._httpx.TimeoutException, self._httpx.TransportError) as exc:
            raise FetchError(type(exc).__name__) from exc
        if resp.status_code in (401, 402, 403, 451):
            raise FetchError(f"HTTP {resp.status_code} (доступ закрыт; не обходим)", retryable=False)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise FetchError(f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise FetchError(f"HTTP {resp.status_code}", retryable=False)
        return resp.content

    async def aclose(self) -> None:
        await self._client.aclose()


async def fetch_with_retries(
    fetcher: FeedFetcher,
    url: str,
    *,
    attempts: int = 3,
    base_delay: float = 1.5,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bytes:
    last: FetchError | None = None
    for i in range(attempts):
        try:
            return await fetcher.fetch(url)
        except FetchError as exc:
            last = exc
            if not exc.retryable or i == attempts - 1:
                break
            await sleep(base_delay * 2**i)
    assert last is not None
    raise last
