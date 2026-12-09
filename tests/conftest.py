"""Общие тестовые утилиты. Async-тесты запускаются через asyncio.run (pytest-asyncio не требуется)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Any

import pytest

from pomogi.llm.base import LLMRequest

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeProvider:
    """Провайдер, отвечающий по сценарию: элементы — строка (успех) или исключение (ошибка)."""

    def __init__(self, name: str, script: list[Any] | Callable[[LLMRequest], Any]) -> None:
        self.name = name
        self.script = script
        self.calls: list[LLMRequest] = []

    async def generate(self, request: LLMRequest) -> str:
        self.calls.append(request)
        item = self.script(request) if callable(self.script) else self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[no-any-return]


def extraction_json(**over: Any) -> str:
    base: dict[str, Any] = {
        "is_relevant": True,
        "event_type": "natural",
        "title": "Earthquake in Turkey",
        "country": "Turkey",
        "city": None,
        "event_date": "2026-12-07",
        "summary": "A strong earthquake struck eastern Turkey.",
        "dead": {"value": None, "evidence_quote": None},
        "injured": {"value": None, "evidence_quote": None},
        "missing": {"value": None, "evidence_quote": None},
        "rescue_operation": {"value": False, "evidence_quote": None},
    }
    base.update(over)
    return json.dumps(base)


@pytest.fixture
def today() -> date:
    return NOW.date()


RSS_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Test</title>{items}</channel></rss>"""


def rss_item(title: str, link: str, desc: str, pub: str = "Mon, 07 Dec 2026 10:00:00 GMT", guid: str | None = None) -> str:
    return (
        f"<item><title>{title}</title><link>{link}</link><description>{desc}</description>"
        f"<pubDate>{pub}</pubDate><guid>{guid or link}</guid></item>"
    )


def rss_feed(*items: str) -> bytes:
    return RSS_TEMPLATE.format(items="".join(items)).encode()
