"""Один набор проверок для обоих хранилищ.

* InMemoryRepository — выполняется всегда.
* SqlRepository (SQLite через aiosqlite) — выполняется только если установлены sqlalchemy и aiosqlite.
  В среде разработки их не было, поэтому SQL-вариант БЫЛ ПРОПУЩЕН и не проверен (см. TEST_REPORT.md).
  SQLite — не Postgres: проверяет логику, но не асинхронный драйвер asyncpg и не Neon.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone

import pytest

from pomogi.collector.rss import RawArticle
from pomogi.domain import EventType, Metric, ValidatedFact
from pomogi.events.facts import FactChange
from pomogi.storage.base import EventRecord
from pomogi.storage.memory import InMemoryRepository
from tests.conftest import NOW, run

HAVE_SQL = all(importlib.util.find_spec(m) for m in ("sqlalchemy", "aiosqlite"))


async def _make_sql():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from pomogi.storage.sql_models import Base
    from pomogi.storage.sql_repo import SqlRepository

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return SqlRepository(async_sessionmaker(engine, expire_on_commit=False))


@pytest.fixture(params=["memory", pytest.param("sql", marks=pytest.mark.skipif(not HAVE_SQL, reason="нет sqlalchemy/aiosqlite"))])
def make_repo(request):
    async def factory():
        return InMemoryRepository() if request.param == "memory" else await _make_sql()

    return factory


def raw(url="https://x/1", guid="g1", key="bbc.co.uk"):
    return RawArticle(key, "BBC", url, "Title", "Text", NOW, guid)


def event():
    return EventRecord(0, EventType.NATURAL, "Quake", "Turkey", None, None, "s", NOW, NOW, primary_source_name="BBC", primary_source_url="https://x/1")


def test_article_uniqueness(make_repo):
    async def go():
        r = await make_repo()
        a = await r.add_article(raw(), "fp")
        dup_url = await r.add_article(raw(guid="other"), "fp2")
        dup_guid = await r.add_article(raw(url="https://x/2"), "fp3")
        return a, dup_url, dup_guid, await r.pending_articles(10)

    a, dup_url, dup_guid, pending = run(go())
    assert a and dup_url is None and dup_guid is None and len(pending) == 1


def test_event_facts_and_card(make_repo):
    async def go():
        r = await make_repo()
        art = await r.add_article(raw(), "fp")
        eid = await r.create_event(event())
        f = ValidatedFact(Metric.DEAD, 12, "At least 12 killed", "https://x/1", "bbc.co.uk", NOW)
        first = await r.add_fact(eid, art.id, f)
        second = await r.add_fact(eid, art.id, f)  # то же (event, article, metric)
        await r.add_event_source(eid, art.id, "bbc.co.uk", "https://x/1")
        await r.add_event_source(eid, art.id, "bbc.co.uk", "https://x/1")
        await r.add_fact_history(eid, FactChange(Metric.DEAD, None, 12, "bbc.co.uk", NOW, "https://x/1"))
        return first, second, await r.get_card(eid), await r.get_card(999)

    first, second, card, missing = run(go())
    assert first and not second and card.state(Metric.DEAD).value == 12 and missing is None


def test_user_history_and_prayer_idempotency(make_repo):
    async def go():
        r = await make_repo()
        eid = await r.create_event(event())
        await r.upsert_user(5)
        await r.upsert_user(5)
        c1 = await r.next_event_for_user(5, NOW)
        await r.mark_event_seen(5, eid)
        await r.mark_event_seen(5, eid)
        c2 = await r.next_event_for_user(5, NOW)
        p1 = await r.save_prayer(5, eid, "text one", "gemini")
        p2 = await r.save_prayer(5, eid, "text two", "groq")
        return c1, c2, p1, p2, await r.get_prayer(5, eid), await r.stats()

    c1, c2, p1, p2, stored, stats = run(go())
    assert c1 is not None and c2 is None
    assert p1.text == p2.text == stored.text == "text one"
    assert stats["users"] == 1 and stats["prayers"] == 1


def test_job_lock_semantics(make_repo):
    async def go():
        r = await make_repo()
        a = await r.acquire_job("k", 600, NOW)
        b = await r.acquire_job("k", 600, NOW)  # занято
        await r.finish_job("k", "ok", "done", NOW)
        c = await r.acquire_job("k", 600, NOW)  # освобождено
        d = await r.acquire_job("k", 600, NOW + timedelta(seconds=601))  # срок блокировки истёк
        return a, b, c, d

    assert run(go()) == (True, False, True, True)


def test_usage_and_source_health(make_repo):
    async def go():
        r = await make_repo()
        await r.add_usage("gemini", True, "2026-12-08")
        await r.add_usage("gemini", False, "2026-12-08")
        await r.add_usage("gemini", True, "2026-12-07")
        for _ in range(3):
            h = await r.record_source_result("u", False, "boom", 3)
        ok = await r.record_source_result("v", True, None, 3)
        return await r.usage_today("2026-12-08"), h, ok

    usage, h, ok = run(go())
    assert usage == {"gemini": 2} and h.disabled and h.consecutive_failures == 3 and not ok.disabled


def test_purge_keeps_articles_linked_to_events(make_repo):
    async def go():
        r = await make_repo()
        old = datetime(2026, 1, 1, tzinfo=timezone.utc)
        a = RawArticle("k", "K", "https://x/old", "T", "t", old, "old")
        b = RawArticle("k", "K", "https://x/linked", "T", "t", old, "linked")
        ra, rb = await r.add_article(a, "1"), await r.add_article(b, "2")
        eid = await r.create_event(event())
        await r.mark_article(rb.id, "processed", event_id=eid)
        return await r.purge_before(NOW), await r.stats()

    removed, stats = run(go())
    assert removed == 1 and stats["articles"] == 1


def test_pregenerated_prayer_get_save(make_repo):
    async def go():
        r = await make_repo()
        eid = await r.create_event(event())
        assert await r.get_pregenerated_prayer(eid) is None
        await r.save_pregenerated_prayer(eid, "text one", "gemini")
        await r.save_pregenerated_prayer(eid, "text two", "groq")  # идемпотентно: не перезаписывает
        return await r.get_pregenerated_prayer(eid), await r.get_pregenerated_prayer(999)

    stored, missing = run(go())
    assert stored == ("text one", "gemini") and missing is None
