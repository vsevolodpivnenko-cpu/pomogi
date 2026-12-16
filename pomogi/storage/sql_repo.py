"""SqlRepository (SQLAlchemy 2 async, Postgres/Neon). НЕ ПРОВЕРЕНО В ЭТОЙ СРЕДЕ: SQLAlchemy недоступен.

Поведение должно совпадать с InMemoryRepository; для сверки есть tests/integration/test_sql_repo.py
(пропускается, если SQLAlchemy/aiosqlite не установлены).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from pomogi.collector.rss import RawArticle, canonical_url
from pomogi.domain import EventCard, EventType, Metric, ValidatedFact
from pomogi.events.facts import FactChange
from pomogi.storage import sql_models as m
from pomogi.storage.dburl import normalize_db_url
from pomogi.storage.base import (
    ArticleRecord,
    EventRecord,
    SourceHealth,
    StoredPrayer,
    UserRecord,
    build_card,
)


def _event_record(r: m.DisasterEvent) -> EventRecord:
    return EventRecord(
        id=r.id, event_type=EventType(r.event_type), title=r.title, country=r.country, city=r.city,
        event_date=r.event_date, summary=r.summary, published_at=r.published_at, created_at=r.created_at,
        rescue_confirmed=r.rescue_confirmed, rescue_quote=r.rescue_quote,
        primary_source_name=r.primary_source_name, primary_source_url=r.primary_source_url,
    )  # fmt: skip


def _fact(r: m.EventFact) -> ValidatedFact:
    return ValidatedFact(Metric(r.metric), r.value, r.quote, r.source_url, r.source_key, r.published_at)


class SqlRepository:
    def __init__(self, session_factory: Any) -> None:
        self._sf = session_factory  # async_sessionmaker[AsyncSession]

    # ----- статьи -----
    async def add_article(self, raw: RawArticle, fingerprint: str) -> ArticleRecord | None:
        from sqlalchemy import select

        url = canonical_url(raw.url)
        async with self._sf() as s, s.begin():
            dup = await s.scalar(
                select(m.NewsArticle.id).where(
                    (m.NewsArticle.url == url)
                    | ((m.NewsArticle.source_key == raw.source_key) & (m.NewsArticle.guid == raw.guid))
                )
            )
            if dup is not None:
                return None
            row = m.NewsArticle(
                source_key=raw.source_key, source_name=raw.source_name, url=url, guid=raw.guid[:1000],
                title=raw.title, text=raw.text, published_at=raw.published_at, fingerprint=fingerprint,
            )  # fmt: skip
            s.add(row)
            await s.flush()
            return self._article(row)

    @staticmethod
    def _article(r: m.NewsArticle) -> ArticleRecord:
        return ArticleRecord(
            r.id, r.source_key, r.source_name, r.url, r.title, r.text, r.published_at, r.guid,
            r.fingerprint, r.status, r.event_id, r.note, r.attempts,
        )  # fmt: skip

    async def find_article_by_fingerprint(self, fingerprint: str) -> ArticleRecord | None:
        from sqlalchemy import select

        async with self._sf() as s:
            r = await s.scalar(
                select(m.NewsArticle)
                .where(m.NewsArticle.fingerprint == fingerprint, m.NewsArticle.status != "reprint")
                .order_by(m.NewsArticle.id)
                .limit(1)
            )
            return self._article(r) if r else None

    async def pending_articles(self, limit: int) -> list[ArticleRecord]:
        from sqlalchemy import select

        async with self._sf() as s:
            rows = await s.scalars(
                select(m.NewsArticle)
                .where(m.NewsArticle.status == "new")
                .order_by(m.NewsArticle.published_at.desc())
                .limit(limit)
            )
            return [self._article(r) for r in rows]

    async def mark_article(
        self, article_id: int, status: str, *, event_id: int | None = None, note: str | None = None
    ) -> None:
        async with self._sf() as s, s.begin():
            r = await s.get(m.NewsArticle, article_id)
            if r is None:
                return
            r.status, r.note, r.attempts = status, note, r.attempts + 1
            if event_id is not None:
                r.event_id = event_id

    # ----- события -----
    async def recent_events(self, since: datetime) -> list[EventRecord]:
        from sqlalchemy import select

        async with self._sf() as s:
            rows = await s.scalars(select(m.DisasterEvent).where(m.DisasterEvent.published_at >= since))
            return [_event_record(r) for r in rows]

    async def create_event(self, record: EventRecord) -> int:
        async with self._sf() as s, s.begin():
            row = m.DisasterEvent(
                event_type=record.event_type.value, title=record.title, country=record.country, city=record.city,
                event_date=record.event_date, summary=record.summary, published_at=record.published_at,
                created_at=record.created_at, rescue_confirmed=record.rescue_confirmed,
                rescue_quote=record.rescue_quote, primary_source_name=record.primary_source_name,
                primary_source_url=record.primary_source_url,
            )  # fmt: skip
            s.add(row)
            await s.flush()
            return row.id

    async def update_event(self, event_id: int, **fields: object) -> None:
        async with self._sf() as s, s.begin():
            r = await s.get(m.DisasterEvent, event_id)
            if r is None:
                return
            for k, v in fields.items():
                if not hasattr(r, k):
                    raise AttributeError(k)
                setattr(r, k, v)

    async def add_event_source(self, event_id: int, article_id: int, source_key: str, url: str) -> None:
        from sqlalchemy import select

        async with self._sf() as s, s.begin():
            exists = await s.scalar(
                select(m.EventSource.id).where(m.EventSource.event_id == event_id, m.EventSource.article_id == article_id)
            )
            if exists is None:
                s.add(m.EventSource(event_id=event_id, article_id=article_id, source_key=source_key, url=url))

    async def add_fact(self, event_id: int, article_id: int, fact: ValidatedFact) -> bool:
        from sqlalchemy import select

        async with self._sf() as s, s.begin():
            exists = await s.scalar(
                select(m.EventFact.id).where(
                    m.EventFact.event_id == event_id,
                    m.EventFact.article_id == article_id,
                    m.EventFact.metric == fact.metric.value,
                )
            )
            if exists is not None:
                return False
            s.add(
                m.EventFact(
                    event_id=event_id, article_id=article_id, metric=fact.metric.value, value=fact.value,
                    quote=fact.quote, source_key=fact.source_key, source_url=fact.source_url,
                    published_at=fact.published_at,
                )
            )
            return True

    async def list_facts(self, event_id: int) -> list[ValidatedFact]:
        from sqlalchemy import select

        async with self._sf() as s:
            rows = await s.scalars(select(m.EventFact).where(m.EventFact.event_id == event_id))
            return [_fact(r) for r in rows]

    async def add_fact_history(self, event_id: int, change: FactChange) -> None:
        async with self._sf() as s, s.begin():
            s.add(
                m.FactHistory(
                    event_id=event_id, metric=change.metric.value, old_value=change.old_value,
                    new_value=change.new_value, source_key=change.source_key, source_url=change.source_url,
                    changed_at=change.changed_at,
                )
            )

    async def get_card(self, event_id: int) -> EventCard | None:
        async with self._sf() as s:
            r = await s.get(m.DisasterEvent, event_id)
            if r is None:
                return None
            ev = _event_record(r)
        return build_card(ev, await self.list_facts(event_id))

    # ----- пользователи -----
    async def upsert_user(self, telegram_id: int) -> UserRecord:
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        now = datetime.now(timezone.utc)
        async with self._sf() as s, s.begin():
            dialect = s.get_bind().dialect.name
            if dialect == "postgresql":
                await s.execute(
                    pg_insert(m.User)
                    .values(telegram_id=telegram_id, created_at=now, last_seen=now)
                    .on_conflict_do_update(index_elements=["telegram_id"], set_={"last_seen": now})
                )
            else:  # sqlite в тестах
                u = await s.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
                if u is None:
                    s.add(m.User(telegram_id=telegram_id, created_at=now, last_seen=now))
                else:
                    u.last_seen = now
            u2 = await s.scalar(select(m.User).where(m.User.telegram_id == telegram_id))
            assert u2 is not None
            return UserRecord(u2.id, u2.telegram_id, u2.created_at, u2.last_seen, u2.blocked)

    async def _user_id(self, s: Any, telegram_id: int) -> int:
        from sqlalchemy import select

        uid = await s.scalar(select(m.User.id).where(m.User.telegram_id == telegram_id))
        if uid is None:
            raise LookupError("пользователь не найден")
        return int(uid)

    async def next_event_for_user(self, telegram_id: int, now: datetime) -> EventCard | None:
        from sqlalchemy import select

        async with self._sf() as s:
            uid = await self._user_id(s, telegram_id)
            seen = select(m.UserEventHistory.event_id).where(m.UserEventHistory.user_id == uid)
            ev = await s.scalar(
                select(m.DisasterEvent)
                .where(m.DisasterEvent.id.not_in(seen), m.DisasterEvent.published_at >= now - timedelta(days=365))
                .order_by(m.DisasterEvent.published_at.desc(), m.DisasterEvent.id.desc())
                .limit(1)
            )
            event_id = ev.id if ev else None
        return await self.get_card(event_id) if event_id is not None else None

    async def mark_event_seen(self, telegram_id: int, event_id: int) -> None:
        from sqlalchemy import select

        async with self._sf() as s, s.begin():
            uid = await self._user_id(s, telegram_id)
            exists = await s.scalar(
                select(m.UserEventHistory.id).where(
                    m.UserEventHistory.user_id == uid, m.UserEventHistory.event_id == event_id
                )
            )
            if exists is None:
                s.add(m.UserEventHistory(user_id=uid, event_id=event_id, shown_at=datetime.now(timezone.utc)))

    async def get_prayer(self, telegram_id: int, event_id: int) -> StoredPrayer | None:
        from sqlalchemy import select

        async with self._sf() as s:
            uid = await self._user_id(s, telegram_id)
            r = await s.scalar(
                select(m.GeneratedPrayer).where(m.GeneratedPrayer.user_id == uid, m.GeneratedPrayer.event_id == event_id)
            )
            return StoredPrayer(telegram_id, event_id, r.text, r.provider, r.created_at) if r else None

    async def save_prayer(self, telegram_id: int, event_id: int, text: str, provider: str) -> StoredPrayer:
        existing = await self.get_prayer(telegram_id, event_id)
        if existing:
            return existing
        async with self._sf() as s, s.begin():
            uid = await self._user_id(s, telegram_id)
            now = datetime.now(timezone.utc)
            s.add(m.GeneratedPrayer(user_id=uid, event_id=event_id, text=text, provider=provider, created_at=now))
        return StoredPrayer(telegram_id, event_id, text, provider, now)

    async def get_pregenerated_prayer(self, event_id: int) -> tuple[str, str] | None:
        from sqlalchemy import select

        async with self._sf() as s:
            r = await s.scalar(
                select(m.PregeneratedPrayer).where(m.PregeneratedPrayer.event_id == event_id)
            )
            return (r.text, r.provider) if r else None

    async def save_pregenerated_prayer(self, event_id: int, text: str, provider: str) -> None:
        from sqlalchemy import select

        async with self._sf() as s, s.begin():
            exists = await s.scalar(
                select(m.PregeneratedPrayer.id).where(m.PregeneratedPrayer.event_id == event_id)
            )
            if exists is not None:
                return
            s.add(
                m.PregeneratedPrayer(
                    event_id=event_id,
                    text=text,
                    provider=provider,
                    created_at=datetime.now(timezone.utc),
                )
            )

    # ----- задачи / мониторинг -----
    async def acquire_job(self, key: str, ttl_seconds: int, now: datetime) -> bool:
        """Атомарный захват: UPDATE ... WHERE (не running или истёк срок) с проверкой числа изменённых строк."""
        from sqlalchemy import or_, update
        from sqlalchemy.exc import IntegrityError

        until = now + timedelta(seconds=ttl_seconds)
        async with self._sf() as s, s.begin():
            res = await s.execute(
                update(m.ProcessingJob)
                .where(m.ProcessingJob.key == key, or_(m.ProcessingJob.status != "running", m.ProcessingJob.locked_until <= now))
                .values(status="running", locked_until=until, updated_at=now)
            )
            if res.rowcount:  # type: ignore[attr-defined]
                return True
        try:
            async with self._sf() as s, s.begin():
                s.add(m.ProcessingJob(key=key, status="running", locked_until=until, updated_at=now))
            return True
        except IntegrityError:
            return False  # другая задача успела вставить запись или удерживает блокировку

    async def finish_job(self, key: str, status: str, detail: str, now: datetime) -> None:
        from sqlalchemy import update

        async with self._sf() as s, s.begin():
            await s.execute(
                update(m.ProcessingJob)
                .where(m.ProcessingJob.key == key)
                .values(status=status, detail=detail[:400], locked_until=now, updated_at=now)
            )

    async def usage_today(self, day: str) -> dict[str, int]:
        from sqlalchemy import select

        async with self._sf() as s:
            rows = await s.execute(select(m.ProviderUsage.provider, m.ProviderUsage.requests).where(m.ProviderUsage.day == day))
            return {p: n for p, n in rows}

    async def add_usage(self, provider: str, ok: bool, day: str) -> None:
        from sqlalchemy import select, update

        async with self._sf() as s, s.begin():
            row = await s.scalar(select(m.ProviderUsage).where(m.ProviderUsage.provider == provider, m.ProviderUsage.day == day))
            if row is None:
                s.add(m.ProviderUsage(provider=provider, day=day, requests=1, failures=0 if ok else 1))
            else:
                await s.execute(
                    update(m.ProviderUsage)
                    .where(m.ProviderUsage.id == row.id)
                    .values(requests=m.ProviderUsage.requests + 1, failures=m.ProviderUsage.failures + (0 if ok else 1))
                )

    async def source_health(self, url: str) -> SourceHealth:
        async with self._sf() as s:
            r = await s.get(m.SourceHealthRow, url)
            return SourceHealth(url, r.consecutive_failures, r.disabled, r.last_error) if r else SourceHealth(url)

    async def record_source_result(self, url: str, ok: bool, error: str | None, max_failures: int) -> SourceHealth:
        async with self._sf() as s, s.begin():
            r = await s.get(m.SourceHealthRow, url)
            if r is None:
                r = m.SourceHealthRow(url=url, consecutive_failures=0, disabled=False)
                s.add(r)
            if ok:
                r.consecutive_failures, r.last_error = 0, None
            else:
                r.consecutive_failures += 1
                r.last_error = (error or "")[:300]
                if r.consecutive_failures >= max_failures:
                    r.disabled = True
            return SourceHealth(url, r.consecutive_failures, r.disabled, r.last_error)

    async def stats(self) -> dict[str, int]:
        from sqlalchemy import func, select

        async with self._sf() as s:
            out: dict[str, int] = {}
            for name, model in (
                ("articles", m.NewsArticle), ("events", m.DisasterEvent), ("facts", m.EventFact),
                ("users", m.User), ("prayers", m.GeneratedPrayer),
            ):  # fmt: skip
                out[name] = int(await s.scalar(select(func.count()).select_from(model)) or 0)
            return out

    async def purge_before(self, cutoff: datetime) -> int:
        from sqlalchemy import delete

        async with self._sf() as s, s.begin():
            res = await s.execute(
                delete(m.NewsArticle).where(m.NewsArticle.published_at < cutoff, m.NewsArticle.event_id.is_(None))
            )
            return int(res.rowcount or 0)  # type: ignore[attr-defined]


def make_session_factory(database_url: str) -> tuple[Any, Callable[[], Any]]:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(
        normalize_db_url(database_url), pool_size=3, max_overflow=2, pool_pre_ping=True, pool_recycle=240
    )
    return async_sessionmaker(engine, expire_on_commit=False), engine.dispose
