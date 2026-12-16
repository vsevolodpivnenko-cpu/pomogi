"""Интерфейс хранилища и общие записи. Реализации: InMemoryRepository (тесты) и SqlRepository (Postgres)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from pomogi.collector.rss import RawArticle
from pomogi.domain import EventCard, EventType, Metric, ValidatedFact
from pomogi.events.dedup import EventSignature
from pomogi.events.facts import FactChange, independent_sources, resolve


@dataclass
class ArticleRecord:
    id: int
    source_key: str
    source_name: str
    url: str
    title: str
    text: str
    published_at: datetime
    guid: str
    fingerprint: str
    status: str = "new"  # new | processed | irrelevant | failed | reprint
    event_id: int | None = None
    note: str | None = None
    attempts: int = 0


@dataclass
class EventRecord:
    id: int
    event_type: EventType
    title: str
    country: str | None
    city: str | None
    event_date: date | None
    summary: str | None
    published_at: datetime  # самая свежая публикация по событию
    created_at: datetime
    rescue_confirmed: bool = False
    rescue_quote: str | None = None
    primary_source_name: str = ""
    primary_source_url: str = ""

    def signature(self) -> EventSignature:
        return EventSignature(self.event_type, self.title, self.country, self.city, self.event_date)


@dataclass
class StoredFact:
    event_id: int
    article_id: int
    fact: ValidatedFact


@dataclass
class SourceHealth:
    url: str
    consecutive_failures: int = 0
    disabled: bool = False
    last_error: str | None = None


@dataclass
class UserRecord:
    id: int
    telegram_id: int
    created_at: datetime
    last_seen: datetime
    blocked: bool = False


@dataclass
class StoredPrayer:
    user_id: int
    event_id: int
    text: str
    provider: str
    created_at: datetime
    extra: dict[str, str] = field(default_factory=dict)


def build_card(event: EventRecord, facts: list[ValidatedFact]) -> EventCard:
    """Карточка собирается ТОЛЬКО из записей БД (этап 3 из трёх)."""
    states = {}
    for metric in Metric:
        st = resolve(metric, facts)
        if st is not None:
            states[metric] = st
    return EventCard(
        event_id=event.id,
        title=event.title,
        event_type=event.event_type,
        country=event.country,
        city=event.city,
        event_date=event.event_date,
        published_at=event.published_at,
        summary=event.summary,
        facts=states,
        rescue_confirmed=event.rescue_confirmed,
        source_name=event.primary_source_name,
        source_url=event.primary_source_url,
        corroborating_sources=max(1, independent_sources(facts)) if facts else 1,
    )


class Repository(Protocol):
    # статьи
    async def add_article(self, raw: RawArticle, fingerprint: str) -> ArticleRecord | None: ...
    async def find_article_by_fingerprint(self, fingerprint: str) -> ArticleRecord | None: ...
    async def pending_articles(self, limit: int) -> list[ArticleRecord]: ...
    async def mark_article(
        self, article_id: int, status: str, *, event_id: int | None = None, note: str | None = None
    ) -> None: ...
    # события
    async def recent_events(self, since: datetime) -> list[EventRecord]: ...
    async def create_event(self, record: EventRecord) -> int: ...
    async def update_event(self, event_id: int, **fields: object) -> None: ...
    async def add_event_source(self, event_id: int, article_id: int, source_key: str, url: str) -> None: ...
    async def add_fact(self, event_id: int, article_id: int, fact: ValidatedFact) -> bool: ...
    async def list_facts(self, event_id: int) -> list[ValidatedFact]: ...
    async def add_fact_history(self, event_id: int, change: FactChange) -> None: ...
    async def get_card(self, event_id: int) -> EventCard | None: ...
    # пользователи
    async def upsert_user(self, telegram_id: int) -> UserRecord: ...
    async def next_event_for_user(self, telegram_id: int, now: datetime) -> EventCard | None: ...
    async def mark_event_seen(self, telegram_id: int, event_id: int) -> None: ...
    async def get_prayer(self, telegram_id: int, event_id: int) -> StoredPrayer | None: ...
    async def save_prayer(self, telegram_id: int, event_id: int, text: str, provider: str) -> StoredPrayer: ...
    # предварительно сгенерированные молитвы (одна на событие, без user_id)
    async def get_pregenerated_prayer(self, event_id: int) -> tuple[str, str] | None: ...
    async def save_pregenerated_prayer(self, event_id: int, text: str, provider: str) -> None: ...
    # фоновые задачи и мониторинг
    async def acquire_job(self, key: str, ttl_seconds: int, now: datetime) -> bool: ...
    async def finish_job(self, key: str, status: str, detail: str, now: datetime) -> None: ...
    async def usage_today(self, day: str) -> dict[str, int]: ...
    async def add_usage(self, provider: str, ok: bool, day: str) -> None: ...
    async def source_health(self, url: str) -> SourceHealth: ...
    async def record_source_result(self, url: str, ok: bool, error: str | None, max_failures: int) -> SourceHealth: ...
    async def stats(self) -> dict[str, int]: ...
    async def purge_before(self, cutoff: datetime) -> int: ...
