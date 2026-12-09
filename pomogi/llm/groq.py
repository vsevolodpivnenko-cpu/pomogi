"""Адаптер Groq (OpenAI-совместимый /chat/completions).

json_schema (strict) поддерживается ограниченным списком моделей (по console.groq.com/docs/structured-outputs,
копия от 7.12.2026); для прочих и при ответе 400 используется json_object. Живой вызов не выполнялся.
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
URL = "https://api.groq.com/openai/v1/chat/completions"
_SCHEMA_MODEL_PREFIXES = (
    "openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "meta-models/muse-spark-open",
)  # strict json_schema по console.groq.com/docs/structured-outputs (копия от 7.12.2026)


def _msg(res: HttpResult) -> str:
    if isinstance(res.data, dict) and isinstance(res.data.get("error"), dict):
        return str(res.data["error"].get("message", ""))[:300]
    return res.text[:300]


class GroqProvider:
    name = "groq"

    def __init__(self, api_key: str, model: str, http: HttpClient, timeout: float = 45.0) -> None:
        self._key, self._model, self._http, self._timeout = api_key, model, http, timeout
        self._schema_ok = model.startswith(_SCHEMA_MODEL_PREFIXES)

    def _body(self, req: LLMRequest, mode: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.user},
            ],
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
        }
        if mode == "schema" and req.json_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "strict": True, "schema": req.json_schema},
            }
        elif mode == "object":
            body["response_format"] = {"type": "json_object"}
        return body

    async def generate(self, request: LLMRequest) -> str:
        if request.json_schema is None:
            mode = "text"
        else:
            mode = "schema" if self._schema_ok else "object"
        res = await self._call(request, mode)
        if res.status == 400 and mode == "schema":
            log.warning("Groq отклонил json_schema (400); переход на json_object: %s", _msg(res))
            self._schema_ok = False
            res = await self._call(request, "object")
        return self._parse(res)

    async def _call(self, request: LLMRequest, mode: str) -> HttpResult:
        return await self._http.post_json(
            URL,
            {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
            self._body(request, mode),
            self._timeout,
        )

    def _parse(self, res: HttpResult) -> str:
        if res.status == 429:
            msg = _msg(res).lower()
            if "per day" in msg or "tokens per day" in msg or "requests per day" in msg:
                raise QuotaExhausted(msg)
            retry = res.headers.get("retry-after", "")
            raise RateLimited(msg or "429", float(retry) if retry.replace(".", "", 1).isdigit() else None)
        if res.status in (401, 403):
            raise AuthError(f"HTTP {res.status}")
        if res.status >= 500 or res.status == 408:
            raise ProviderUnavailable(f"HTTP {res.status}")
        if res.status != 200 or not isinstance(res.data, dict):
            raise InvalidResponse(f"HTTP {res.status}: {_msg(res)}")
        choices = res.data.get("choices") or []
        if not choices:
            raise InvalidResponse("нет choices")
        choice = choices[0]
        text = (choice.get("message") or {}).get("content") or ""
        if choice.get("finish_reason") == "length":
            raise InvalidResponse("ответ обрезан по max_tokens")
        if not text.strip():
            raise InvalidResponse("пустой ответ")
        return str(text)
