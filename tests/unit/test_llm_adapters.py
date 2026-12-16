"""Адаптеры Gemini/DeepSeek проверяются на фальшивом HTTP-клиенте: это проверка нашего разбора ответов,
а НЕ доказательство совместимости с реальными API (см. tests/live)."""

from __future__ import annotations

from typing import Any

import pytest

from pomogi.llm.base import (
    AuthError,
    HttpResult,
    InvalidResponse,
    LLMRequest,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)
from pomogi.llm.deepseek import DeepSeekProvider
from pomogi.llm.gemini import GeminiProvider
from tests.conftest import run

REQ = LLMRequest("sys", "user", {"type": "object"}, 0.0, 100)


class FakeHttp:
    def __init__(self, *results: HttpResult | Exception) -> None:
        self.results, self.sent = list(results), []

    async def post_json(self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> HttpResult:
        self.sent.append((url, headers, body))
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def res(status: int, data: Any = None, headers: dict[str, str] | None = None) -> HttpResult:
    return HttpResult(status, data, headers or {}, str(data)[:200])


def gem_ok(text: str, finish: str = "STOP") -> HttpResult:
    return res(200, {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": text}]}}]})


def deepseek_ok(text: str, finish: str = "stop") -> HttpResult:
    return res(200, {"choices": [{"finish_reason": finish, "message": {"content": text}}]})


# ---------- Gemini ----------
def test_gemini_success_and_request_shape():
    http = FakeHttp(gem_ok('{"a":1}'))
    assert run(GeminiProvider("KEY", "m1", http).generate(REQ)) == '{"a":1}'
    url, headers, body = http.sent[0]
    assert url.endswith("/models/m1:generateContent") and headers["x-goog-api-key"] == "KEY"
    assert "KEY" not in url  # ключ не попадает в URL (и в логи httpx)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"


@pytest.mark.parametrize(
    "result,exc",
    [
        (res(429, {"error": {"message": "Quota exceeded: requests per day"}}), QuotaExhausted),
        (res(429, {"error": {"message": "Resource exhausted"}}, {"retry-after": "7"}), RateLimited),
        (res(401), AuthError),
        (res(403), AuthError),
        (res(503), ProviderUnavailable),
        (res(200, {"candidates": []}), InvalidResponse),
        (gem_ok("x", "SAFETY"), InvalidResponse),
        (gem_ok("partial", "MAX_TOKENS"), InvalidResponse),
        (res(200, {"candidates": [{"content": {"parts": [{"text": "  "}]}}]}), InvalidResponse),
    ],
)
def test_gemini_error_mapping(result, exc):
    with pytest.raises(exc):
        run(GeminiProvider("K", "m", FakeHttp(result)).generate(REQ))


def test_gemini_retry_after_propagates():
    with pytest.raises(RateLimited) as ei:
        run(GeminiProvider("K", "m", FakeHttp(res(429, {"error": {"message": "slow"}}, {"retry-after": "7"}))).generate(REQ))
    assert ei.value.retry_after == 7.0


def test_gemini_schema_rejected_falls_back_without_schema_once():
    http = FakeHttp(res(400, {"error": {"message": "bad schema"}}), gem_ok("{}"), gem_ok("{}"))
    p = GeminiProvider("K", "m", http)
    assert run(p.generate(REQ)) == "{}"
    assert "responseFormat" in http.sent[0][2]["generationConfig"]
    assert "responseFormat" not in http.sent[1][2]["generationConfig"]
    run(p.generate(REQ))  # дальше схема не отправляется
    assert "responseFormat" not in http.sent[2][2]["generationConfig"]


def test_gemini_network_error_passthrough():
    with pytest.raises(ProviderUnavailable):
        run(GeminiProvider("K", "m", FakeHttp(ProviderUnavailable("Timeout"))).generate(REQ))


def test_gemini_thought_parts_ignored():
    r = res(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "think", "thought": True}, {"text": "answer"}]}}]})
    assert run(GeminiProvider("K", "m", FakeHttp(r)).generate(REQ)) == "answer"


# ---------- DeepSeek ----------
def test_deepseek_success_and_request_shape():
    http = FakeHttp(deepseek_ok("hi"))
    assert run(DeepSeekProvider("SECRET", "deepseek-chat", http).generate(LLMRequest("s", "u"))) == "hi"
    url, headers, body = http.sent[0]
    assert url == "https://api.deepseek.com/v1/chat/completions" and headers["Authorization"] == "Bearer SECRET"
    assert "SECRET" not in url  # ключ не попадает в URL (и в логи httpx)
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][0]["content"] == "s"
    assert body["messages"][1]["role"] == "user"
    assert body["messages"][1]["content"] == "u"


def test_deepseek_json_object_when_schema_requested():
    http = FakeHttp(deepseek_ok("{}"))
    run(DeepSeekProvider("K", "deepseek-chat", http).generate(REQ))
    assert body_response_format(http.sent[0][2]) == {"type": "json_object"}


@pytest.mark.parametrize(
    "result,exc",
    [
        (res(429, {"error": {"message": "Rate limit reached ... tokens per day (TPD)"}}), QuotaExhausted),
        (res(429, {"error": {"message": "Rate limit reached ... per minute"}}), RateLimited),
        (res(401), AuthError),
        (res(500), ProviderUnavailable),
        (res(200, {"choices": []}), InvalidResponse),
        (deepseek_ok("cut", "length"), InvalidResponse),
        (deepseek_ok("   "), InvalidResponse),
    ],
)
def test_deepseek_error_mapping(result, exc):
    with pytest.raises(exc):
        run(DeepSeekProvider("K", "m", FakeHttp(result)).generate(LLMRequest("s", "u")))


def body_response_format(body: dict[str, Any]) -> Any:
    return body.get("response_format")


def test_deepseek_retry_after_propagates():
    with pytest.raises(RateLimited) as ei:
        run(DeepSeekProvider("K", "m", FakeHttp(res(429, {"error": {"message": "slow"}}, {"retry-after": "7"}))).generate(LLMRequest("s", "u")))
    assert ei.value.retry_after == 7.0


def test_deepseek_network_error_passthrough():
    with pytest.raises(ProviderUnavailable):
        run(DeepSeekProvider("K", "m", FakeHttp(ProviderUnavailable("Timeout"))).generate(LLMRequest("s", "u")))
