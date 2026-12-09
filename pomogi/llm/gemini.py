"""Адаптер Gemini API (REST generateContent).

ВНИМАНИЕ: формат тела запроса (generationConfig.responseFormat.text) взят из документации
ai.google.dev (копия от 2 ноября 2026). Живой вызов в среде разработки не выполнялся (нет ключа).
Если API отвергнет схему (HTTP 400), адаптер один раз повторит запрос без схемы: JSON требуется в промпте,
а структуру всё равно проверяет Pydantic.
"""

from __future__ import annotations

import logging
from typing import Any

from pomogi.llm.base import (
    AuthError,
    HttpClient,
    HttpResult,
    InvalidResponse,
    LLMRequest,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)

log = logging.getLogger(__name__)
BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def _error_message(res: HttpResult) -> str:
    if isinstance(res.data, dict):
        err = res.data.get("error")
        if isinstance(err, dict):
            return str(err.get("message", ""))[:300]
    return res.text[:300]


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, http: HttpClient, timeout: float = 45.0) -> None:
        self._key, self._model, self._http, self._timeout = api_key, model, http, timeout
        self._schema_ok = True

    def _body(self, req: LLMRequest, use_schema: bool) -> dict[str, Any]:
        gen: dict[str, Any] = {"temperature": req.temperature, "maxOutputTokens": req.max_tokens}
        if req.json_schema is not None and use_schema:
            gen["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": req.json_schema}}
        return {
            "systemInstruction": {"parts": [{"text": req.system}]},
            "contents": [{"role": "user", "parts": [{"text": req.user}]}],
            "generationConfig": gen,
        }

    async def generate(self, request: LLMRequest) -> str:
        use_schema = self._schema_ok and request.json_schema is not None
        res = await self._call(request, use_schema)
        if res.status == 400 and use_schema:
            log.warning("Gemini отклонил схему ответа (400); повтор без схемы: %s", _error_message(res))
            self._schema_ok = False
            res = await self._call(request, False)
        return self._parse(res)

    async def _call(self, request: LLMRequest, use_schema: bool) -> HttpResult:
        return await self._http.post_json(
            f"{BASE_URL}/{self._model}:generateContent",
            {"x-goog-api-key": self._key, "Content-Type": "application/json"},
            self._body(request, use_schema),
            self._timeout,
        )

    def _parse(self, res: HttpResult) -> str:
        if res.status == 429:
            msg = _error_message(res).lower()
            if "per day" in msg or "daily" in msg or "quota" in msg and "day" in msg:
                raise QuotaExhausted(msg)
            retry = res.headers.get("retry-after", "")
            raise RateLimited(msg or "429", float(retry) if retry.replace(".", "", 1).isdigit() else None)
        if res.status in (401, 403):
            raise AuthError(f"HTTP {res.status}")
        if res.status >= 500 or res.status == 408:
            raise ProviderUnavailable(f"HTTP {res.status}")
        if res.status != 200 or not isinstance(res.data, dict):
            raise InvalidResponse(f"HTTP {res.status}: {_error_message(res)}")
        candidates = res.data.get("candidates") or []
        if not candidates:
            raise InvalidResponse("нет candidates (возможно, заблокировано фильтром)")
        cand = candidates[0]
        if cand.get("finishReason") not in (None, "STOP", "MAX_TOKENS"):
            raise InvalidResponse(f"finishReason={cand.get('finishReason')}")
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if not text.strip():
            raise InvalidResponse("пустой текст в ответе")
        if cand.get("finishReason") == "MAX_TOKENS":
            raise InvalidResponse("ответ обрезан по max_tokens")
        return text
