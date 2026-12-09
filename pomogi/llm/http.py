"""HTTP-клиент на httpx (импортируется лениво: в окружении без httpx остальной код остаётся пригодным для тестов)."""

from __future__ import annotations

from typing import Any

from pomogi.llm.base import HttpResult, ProviderUnavailable


class HttpxClient:
    def __init__(self) -> None:
        import httpx  # noqa: PLC0415

        self._httpx = httpx
        self._client = httpx.AsyncClient(follow_redirects=False)

    async def post_json(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> HttpResult:
        try:
            resp = await self._client.post(url, headers=headers, json=body, timeout=timeout)
        except (self._httpx.TimeoutException, self._httpx.TransportError) as exc:
            raise ProviderUnavailable(type(exc).__name__) from exc
        try:
            data = resp.json()
        except ValueError:
            data = None
        return HttpResult(
            status=resp.status_code,
            data=data,
            headers={k.lower(): v for k, v in resp.headers.items()},
            text=resp.text[:2000],
        )

    async def aclose(self) -> None:
        await self._client.aclose()
