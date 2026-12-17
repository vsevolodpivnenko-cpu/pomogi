"""Фикстуры для интеграционных и e2e-тестов: фальшивые сеть и LLM, тексты статей, образцовая молитва."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any

from pomogi.collector.fetcher import FetchError
from pomogi.collector.sources import Source
from pomogi.config import Settings
from pomogi.domain import EventType, Metric, ValidatedFact
from pomogi.llm.base import LLMRequest
from pomogi.llm.router import LLMRouter
from pomogi.pipeline import Pipeline
from pomogi.storage.base import EventRecord
from pomogi.storage.memory import InMemoryRepository
from tests.conftest import NOW, FakeProvider, extraction_json, rss_feed, rss_item

GOOD_PRAYER = (
    "Господи Боже наш, Милосердный и Всеблагий, Ты видишь скорбь, постигшую землю Турции: землетрясение разрушило "
    "дома и унесло человеческие жизни. Упокой, Господи, души усопших рабов Твоих, погибших в этот день, и прости им "
    "все согрешения вольные и невольные; даруй им Царство Небесное. Исцели, Милосердный, пострадавших, облегчи их "
    "боль и верни им здравие душевное и телесное. Утешь скорбящих, потерявших своих родных и близких; пошли им "
    "терпение и надежду на Твою милость. Укрепи спасателей, что трудятся над завалами, сохрани их от опасности и дай "
    "им силы и мудрость. Не оставь и меня, грешного, Господи: научи сострадать ближним, молиться о них и помогать "
    "им делом. Ибо Ты — Бог милующий и спасающий, и Тебе славу воссылаем, Отцу и Сыну и Святому Духу, ныне и присно "
    "и во веки веков. Аминь."
)

REVIEW_OK = json.dumps(
    {
        "matches_facts": True, "no_invented_details": True, "living_and_dead_separated": True,
        "theologically_acceptable": True, "natural_and_coherent": True, "style_matches_sample": True, "notes": None,
    }
)  # fmt: skip

BBC_TEXT = (
    "A powerful earthquake struck eastern Turkey on Monday. At least 12 people were killed and 45 injured, "
    "officials said. Rescue teams search the rubble for survivors."
)
GU_TEXT = "The death toll from the earthquake in eastern Turkey has risen to 15 people killed, officials said on Tuesday."
WAR_TEXT = "An airstrike killed 10 people in the city, local officials said."

BBC = Source("bbc.co.uk", "BBC", "https://f.example/bbc")
GUARDIAN = Source("theguardian.com", "Guardian", "https://f.example/gu")


def bbc_feed() -> bytes:
    return rss_feed(
        rss_item("Powerful earthquake strikes eastern Turkey", "https://bbc.example/a1", BBC_TEXT),
        rss_item("Airstrike hits city", "https://bbc.example/a2", WAR_TEXT),
    )


def guardian_feed(with_reprint: bool = True) -> bytes:
    items = [
        rss_item(
            "Turkey earthquake: toll rises", "https://gu.example/b1", GU_TEXT, pub="Tue, 08 Dec 2026 08:00:00 GMT"
        )
    ]
    if with_reprint:  # дословная перепечатка статьи BBC
        items.append(rss_item("Powerful earthquake strikes eastern Turkey", "https://gu.example/b2", BBC_TEXT))
    return rss_feed(*items)


def llm_responder(request: LLMRequest) -> str:
    """Имитирует модель: отвечает по содержимому статьи/молитвы."""
    if "строгий редактор" in request.system:
        return REVIEW_OK
    if "аналитик новостей" in request.system:
        u = request.user
        if "Airstrike" in u:
            return extraction_json(title="Airstrike kills 10 in city", country=None)
        q = "At least 12 people were killed and 45 injured"
        if "has risen to 15" in u:
            return extraction_json(
                title="Earthquake in eastern Turkey",
                dead={"value": 15, "evidence_quote": "has risen to 15 people killed"},
            )
        return extraction_json(
            title="Earthquake in eastern Turkey",
            dead={"value": 12, "evidence_quote": q},
            injured={"value": 45, "evidence_quote": q},
            rescue_operation={"value": True, "evidence_quote": "Rescue teams search the rubble for survivors"},
        )
    return GOOD_PRAYER


class FakeFetcher:
    def __init__(self, feeds: dict[str, bytes | Exception]) -> None:
        self.feeds, self.calls = feeds, []

    async def fetch(self, url: str) -> bytes:
        self.calls.append(url)
        item = self.feeds[url]
        if isinstance(item, Exception):
            raise item
        return item


async def nosleep(_: float) -> None:
    return None


def make_router(script: Any = llm_responder, name: str = "gemini", **kw: Any) -> tuple[LLMRouter, FakeProvider]:
    prov = FakeProvider(name, script)
    return LLMRouter([prov], now=lambda: NOW, sleep=nosleep, **kw), prov


def make_pipeline(
    repo: InMemoryRepository,
    router: LLMRouter,
    fetcher: FakeFetcher,
    sources: tuple[Source, ...] = (BBC, GUARDIAN),
) -> Pipeline:
    return Pipeline(repo, router, fetcher, Settings(), sources=sources, now=lambda: NOW, sleep=nosleep)  # type: ignore[arg-type]


def default_feeds() -> dict[str, bytes | Exception]:
    return {BBC.url: bbc_feed(), GUARDIAN.url: guardian_feed()}


async def seed_event(
    repo: InMemoryRepository, *, dead: int | None = 12, injured: int | None = 45, missing: int | None = None,
    rescue: bool = True, title: str = "Earthquake in eastern Turkey", published: datetime = NOW,
) -> int:  # fmt: skip
    eid = await repo.create_event(
        EventRecord(
            id=0, event_type=EventType.NATURAL, title=title, country="Turkey", city=None,
            event_date=date(2026, 12, 7), summary="s", published_at=published, created_at=NOW,
            rescue_confirmed=rescue, primary_source_name="BBC", primary_source_url="https://bbc.example/a1",
        )  # fmt: skip
    )
    for metric, value in ((Metric.DEAD, dead), (Metric.INJURED, injured), (Metric.MISSING, missing)):
        if value is not None:
            await repo.add_fact(
                eid, 1, ValidatedFact(metric, value, "quote", "https://bbc.example/a1", "bbc.co.uk", published)
            )
    return eid


__all__ = [
    "BBC", "GUARDIAN", "FakeFetcher", "FetchError", "GOOD_PRAYER", "REVIEW_OK", "default_feeds",
    "llm_responder", "make_pipeline", "make_router", "seed_event", "bbc_feed", "guardian_feed",
]  # fmt: skip
