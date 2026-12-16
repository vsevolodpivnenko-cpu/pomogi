"""In-memory реализация Repository. Используется в тестах и как эталон поведения для SqlRepository."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from pomogi.collector.rss import RawArticle, canonical_url
from pomogi.domain import EventCard, ValidatedFact
from pomogi.events.facts import FactChange
from pomogi.storage.base import (
    ArticleRecord,
    EventRecord,
    SourceHealth,
    StoredFact,
    StoredPrayer,
    UserRecord,
    build_card,
)


class InMemoryRepository:
    def __init__(self) -> None:
        self.articles: dict[int, ArticleRecord] = {}
        self.events: dict[int, EventRecord] = {}
        self.event_sources: list[tuple[int, int, str, str]] = []
        self.facts: list[StoredFact] = []
        self.history: list[tuple[int, FactChange]] = []
        self.users: dict[int, UserRecord] = {}
        self.seen: set[tuple[int, int]] = set()
        self.prayers: dict[tuple[int, int], StoredPrayer] = {}
        self.preg_prayers: dict[int, tuple[str, str]] = {}  # event_id -> (text, provider)
        self.jobs: dict[str, tuple[str, datetime]] = {}  # key -> (status, locked_until)
        self.job_log: list[tuple[str, str, str]] = []
        self.usage: dict[tuple[str, str], list[int]] = {}
        self.health: dict[str, SourceHealth] = {}
        self._ids = {"article": 0, "event": 0, "user": 0}

    def _next(self, kind: str) -> int:
        self._ids[kind] += 1
        return self._ids[kind]

    # ----- статьи -----
    async def add_article(self, raw: RawArticle, fingerprint: str) -> ArticleRecord | None:
        url = canonical_url(raw.url)
        for a in self.articles.values():
            if a.url == url or (a.source_key == raw.source_key and a.guid == raw.guid):
                return None  # уникальные ограничения: url, (source, guid)
        rec = ArticleRecord(
            id=self._next("article"), source_key=raw.source_key, source_name=raw.source_name, url=url,
            title=raw.title, text=raw.text, published_at=raw.published_at, guid=raw.guid, fingerprint=fingerprint,
        )  # fmt: skip
        self.articles[rec.id] = rec
        return rec

    async def find_article_by_fingerprint(self, fingerprint: str) -> ArticleRecord | None:
        for a in sorted(self.articles.values(), key=lambda x: x.id):
            if a.fingerprint == fingerprint and a.status != "reprint":
                return a
        return None

    async def pending_articles(self, limit: int) -> list[ArticleRecord]:
        pend = [a for a in self.articles.values() if a.status == "new"]
        pend.sort(key=lambda a: a.published_at, reverse=True)
        return pend[:limit]

    async def mark_article(
        self, article_id: int, status: str, *, event_id: int | None = None, note: str | None = None
    ) -> None:
        a = self.articles[article_id]
        a.status, a.note = status, note
        if event_id is not None:
            a.event_id = event_id
        a.attempts += 1

    # ----- события -----
    async def recent_events(self, since: datetime) -> list[EventRecord]:
        return [e for e in self.events.values() if e.published_at >= since]

    async def create_event(self, record: EventRecord) -> int:
        eid = self._next("event")
        self.events[eid] = replace(record, id=eid)
        return eid

    async def update_event(self, event_id: int, **fields: object) -> None:
        ev = self.events[event_id]
        for k, v in fields.items():
            if not hasattr(ev, k):
                raise AttributeError(k)
            setattr(ev, k, v)

    async def add_event_source(self, event_id: int, article_id: int, source_key: str, url: str) -> None:
        row = (event_id, article_id, source_key, url)
        if row not in self.event_sources:
            self.event_sources.append(row)

    async def add_fact(self, event_id: int, article_id: int, fact: ValidatedFact) -> bool:
        for sf in self.facts:  # уникальность: (event, article, metric)
            if sf.event_id == event_id and sf.article_id == article_id and sf.fact.metric == fact.metric:
                return False
        self.facts.append(StoredFact(event_id, article_id, fact))
        return True

    async def list_facts(self, event_id: int) -> list[ValidatedFact]:
        return [sf.fact for sf in self.facts if sf.event_id == event_id]

    async def add_fact_history(self, event_id: int, change: FactChange) -> None:
        self.history.append((event_id, change))

    async def get_card(self, event_id: int) -> EventCard | None:
        ev = self.events.get(event_id)
        return build_card(ev, await self.list_facts(event_id)) if ev else None

    # ----- пользователи -----
    async def upsert_user(self, telegram_id: int) -> UserRecord:
        now = datetime.now().astimezone()
        u = self.users.get(telegram_id)
        if u is None:
            u = UserRecord(self._next("user"), telegram_id, now, now)
            self.users[telegram_id] = u
        else:
            u.last_seen = now
        return u

    async def next_event_for_user(self, telegram_id: int, now: datetime) -> EventCard | None:
        candidates = [
            e for e in self.events.values()
            if (telegram_id, e.id) not in self.seen and e.published_at >= now - timedelta(days=365)
        ]  # fmt: skip
        if not candidates:
            return None
        ev = max(candidates, key=lambda e: (e.published_at, e.id))
        return await self.get_card(ev.id)

    async def mark_event_seen(self, telegram_id: int, event_id: int) -> None:
        self.seen.add((telegram_id, event_id))

    async def get_prayer(self, telegram_id: int, event_id: int) -> StoredPrayer | None:
        return self.prayers.get((telegram_id, event_id))

    async def save_prayer(self, telegram_id: int, event_id: int, text: str, provider: str) -> StoredPrayer:
        key = (telegram_id, event_id)
        if key in self.prayers:  # идемпотентность: повторное сохранение возвращает уже имеющуюся
            return self.prayers[key]
        p = StoredPrayer(telegram_id, event_id, text, provider, datetime.now().astimezone())
        self.prayers[key] = p
        return p

    async def get_pregenerated_prayer(self, event_id: int) -> tuple[str, str] | None:
        return self.preg_prayers.get(event_id)

    async def save_pregenerated_prayer(self, event_id: int, text: str, provider: str) -> None:
        if event_id not in self.preg_prayers:
            self.preg_prayers[event_id] = (text, provider)

    # ----- задачи / мониторинг -----
    async def acquire_job(self, key: str, ttl_seconds: int, now: datetime) -> bool:
        cur = self.jobs.get(key)
        if cur and cur[0] == "running" and cur[1] > now:
            return False
        self.jobs[key] = ("running", now + timedelta(seconds=ttl_seconds))
        return True

    async def finish_job(self, key: str, status: str, detail: str, now: datetime) -> None:
        self.jobs[key] = (status, now)
        self.job_log.append((key, status, detail))

    async def usage_today(self, day: str) -> dict[str, int]:
        # считаются ВСЕ запросы (и неудачные): они тоже расходуют бесплатную квоту — как в SqlRepository.requests
        return {p: len(v) for (p, d), v in self.usage.items() if d == day}

    async def add_usage(self, provider: str, ok: bool, day: str) -> None:
        self.usage.setdefault((provider, day), []).append(1 if ok else 0)

    async def source_health(self, url: str) -> SourceHealth:
        return self.health.setdefault(url, SourceHealth(url))

    async def record_source_result(self, url: str, ok: bool, error: str | None, max_failures: int) -> SourceHealth:
        h = await self.source_health(url)
        if ok:
            h.consecutive_failures, h.last_error = 0, None
        else:
            h.consecutive_failures += 1
            h.last_error = error
            if h.consecutive_failures >= max_failures:
                h.disabled = True
        return h

    async def stats(self) -> dict[str, int]:
        return {
            "articles": len(self.articles), "events": len(self.events), "facts": len(self.facts),
            "users": len(self.users), "prayers": len(self.prayers),
        }  # fmt: skip

    async def purge_before(self, cutoff: datetime) -> int:
        old = [i for i, a in self.articles.items() if a.published_at < cutoff and a.event_id is None]
        for i in old:
            del self.articles[i]
        return len(old)
