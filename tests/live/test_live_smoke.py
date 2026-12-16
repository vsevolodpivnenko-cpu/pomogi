"""LIVE smoke-тесты с реальными сервисами. По умолчанию ОТКЛЮЧЕНЫ (addopts: -m 'not live').

Запуск вручную, когда заданы ключи и есть сеть:
    pip install -e ".[dev]"
    GEMINI_API_KEY=... GROQ_API_KEY=... DATABASE_URL=... pytest -m live -v

В среде разработки эти тесты НЕ запускались (нет сети для shell и нет ключей), поэтому
совместимость с реальными API не подтверждена. Каждый тест тратит 1–2 запроса бесплатной квоты.
"""

from __future__ import annotations

import os

import pytest

from pomogi.collector.fetcher import HttpxFeedFetcher, fetch_with_retries
from pomogi.collector.rss import parse_feed
from pomogi.collector.sources import SOURCES
from pomogi.llm.base import LLMRequest
from pomogi.llm.deepseek import DeepSeekProvider
from pomogi.llm.gemini import GeminiProvider
from pomogi.llm.http import HttpxClient
from tests.conftest import run

pytestmark = pytest.mark.live
JSON_REQ = LLMRequest("Return only JSON.", 'Return {"ok": true}', None, 0.0, 50)


def _need(*names: str) -> None:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        pytest.skip("нет переменных: " + ", ".join(missing))


@pytest.mark.parametrize("src", [s for s in SOURCES if s.enabled], ids=lambda s: s.name)
def test_real_feed_is_reachable_and_parses(src):
    async def go():
        f = HttpxFeedFetcher()
        try:
            return parse_feed(await fetch_with_retries(f, src.url), src)
        finally:
            await f.aclose()

    articles = run(go())
    assert articles and all(a.url.startswith("http") for a in articles)


def test_gemini_real_call():
    _need("GEMINI_API_KEY")

    async def go():
        http = HttpxClient()
        try:
            return await GeminiProvider(os.environ["GEMINI_API_KEY"], os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"), http).generate(JSON_REQ)
        finally:
            await http.aclose()

    assert "ok" in run(go()).lower()


def test_deepseek_real_call():
    _need("DEEPSEEK_API_KEY")

    async def go():
        http = HttpxClient()
        try:
            return await DeepSeekProvider(os.environ["DEEPSEEK_API_KEY"], os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"), http).generate(JSON_REQ)
        finally:
            await http.aclose()

    assert "ok" in run(go()).lower()


def test_database_connection_and_schema():
    _need("DATABASE_URL")
    from sqlalchemy import text

    from pomogi.storage.sql_repo import make_session_factory

    async def go():
        sf, dispose = make_session_factory(os.environ["DATABASE_URL"])
        try:
            async with sf() as s:
                assert (await s.execute(text("select 1"))).scalar() == 1
                await s.execute(text("select count(*) from disaster_events"))  # миграции применены
        finally:
            await dispose()

    run(go())
