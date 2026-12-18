"""Фоновый конвейер: сбор → извлечение (LLM) → проверка → дедупликация → факты. Не связан с пользовательскими запросами."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from pomogi.analysis.extraction import extract_from_article
from pomogi.analysis.validator import validate_extraction
from pomogi.collector.fetcher import FeedFetcher, FetchError, fetch_with_retries
from pomogi.collector.rss import FeedParseError, parse_feed
from pomogi.collector.sources import MAX_CONSECUTIVE_FAILURES, SOURCES, Source
from pomogi.config import Settings
from pomogi.events.dedup import content_fingerprint, find_match
from pomogi.events.facts import FactChange, detect_change
from pomogi.llm.base import AllProvidersUnavailable
from pomogi.llm.router import LLMRouter
from pomogi.prayer.generator import PrayerGenerator, PrayerRejected
from pomogi.storage.base import ArticleRecord, EventRecord, Repository

log = logging.getLogger(__name__)
JOB_KEY = "pipeline"
JOB_TTL_SECONDS = 20 * 60
MAX_ATTEMPTS_PER_ARTICLE = 3


@dataclass
class RunReport:
    skipped_locked: bool = False
    sources_ok: int = 0
    sources_failed: int = 0
    sources_disabled: list[str] = field(default_factory=list)
    new_articles: int = 0
    reprints: int = 0
    processed: int = 0
    irrelevant: int = 0
    new_events: int = 0
    merged_into_existing: int = 0
    facts_added: int = 0
    deferred: bool = False  # LLM недоступен: оставшиеся статьи ждут следующего запуска
    errors: list[str] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Pipeline:
    def __init__(
        self,
        repo: Repository,
        router: LLMRouter,
        fetcher: FeedFetcher,
        settings: Settings,
        sources: Sequence[Source] = SOURCES,
        now: Callable[[], datetime] = _utcnow,
        sleep: Callable[[float], object] | None = None,
        prayers: PrayerGenerator | None = None,
    ) -> None:
        self.repo, self.router, self.fetcher, self.settings = repo, router, fetcher, settings
        self.sources, self.now = list(sources), now
        self._sleep = sleep
        self._prayers = prayers or PrayerGenerator(router)
        self._new_event_ids: list[int] = []
        self.max_event_age_days = (
            30 if settings.news_filter_mode == "mvp"
            else settings.max_event_age_days
        )

    # ---------- сбор ----------
    async def collect(self, report: RunReport) -> None:
        for src in self.sources:
            if not src.enabled:
                continue
            health = await self.repo.source_health(src.url)
            if health.disabled:
                report.sources_disabled.append(src.name)
                continue
            try:
                kwargs = {"sleep": self._sleep} if self._sleep else {}
                data = await fetch_with_retries(self.fetcher, src.url, **kwargs)  # type: ignore[arg-type]
                articles = parse_feed(data, src, now=self.now())
            except (FetchError, FeedParseError) as exc:
                report.sources_failed += 1
                h = await self.repo.record_source_result(src.url, False, str(exc)[:200], MAX_CONSECUTIVE_FAILURES)
                report.errors.append(f"{src.name}: {exc}")
                if h.disabled:
                    log.error("Источник %s отключён после %d ошибок подряд", src.name, h.consecutive_failures)
                continue
            await self.repo.record_source_result(src.url, True, None, MAX_CONSECUTIVE_FAILURES)
            report.sources_ok += 1
            for raw in articles:
                fp = content_fingerprint(f"{raw.title}\n{raw.text}")
                rec = await self.repo.add_article(raw, fp)
                if rec is None:
                    continue
                report.new_articles += 1
                first = await self.repo.find_article_by_fingerprint(fp)
                if first and first.id != rec.id and first.source_key != rec.source_key:
                    # перепечатка: не считается независимым подтверждением и не обрабатывается заново
                    await self.repo.mark_article(rec.id, "reprint", note=f"перепечатка статьи {first.id}")
                    report.reprints += 1

    # ---------- анализ ----------
    async def analyze(self, report: RunReport) -> None:
        now = self.now()
        self._new_event_ids = []
        pending = await self.repo.pending_articles(self.settings.max_articles_per_run)
        for art in pending:
            try:
                extraction = await extract_from_article(self.router, title=art.title, text=art.text)
            except AllProvidersUnavailable as exc:
                if not any(s["available"] for s in self.router.status().values()):
                    report.deferred = True  # квоты/сбои: откладываем остаток до следующего запуска
                    report.errors.append(f"LLM недоступен: {exc}")
                    return
                if art.attempts + 1 >= MAX_ATTEMPTS_PER_ARTICLE:
                    await self.repo.mark_article(art.id, "failed", note=str(exc)[:200])
                else:
                    await self.repo.mark_article(art.id, "new", note=str(exc)[:200])
                continue

            validated = validate_extraction(
                extraction,
                article_text=art.text,
                article_title=art.title,
                source_url=art.url,
                source_key=art.source_key,
                published_at=art.published_at,
                today=now.date(),
                max_age_days=self.max_event_age_days,
            )
            if not validated.relevant:
                await self.repo.mark_article(art.id, "irrelevant", note=validated.reason)
                report.irrelevant += 1
                continue
            await self._store(art, validated, report, now)
            report.processed += 1

        if self.settings.pregenerate_prayers:
            sleep_fn = self._sleep or asyncio.sleep
            for i, eid in enumerate(self._new_event_ids):
                if i > 0:
                    await sleep_fn(self.settings.pregenerate_delay_seconds)
                await self._pregenerate_prayer(eid)

    async def _store(self, art: ArticleRecord, v, report: RunReport, now: datetime) -> None:  # type: ignore[no-untyped-def]
        from pomogi.events.dedup import EventSignature

        sig = EventSignature(v.event_type, v.title, v.country, v.city, v.event_date)
        since = now - timedelta(days=self.max_event_age_days * 2)
        candidates = [(e.id, e.signature()) for e in await self.repo.recent_events(since)]
        event_id = find_match(sig, candidates)

        if event_id is None:
            event_id = await self.repo.create_event(
                EventRecord(
                    id=0, event_type=v.event_type, title=v.title, country=v.country, city=v.city,
                    event_date=v.event_date, summary=v.summary, published_at=art.published_at, created_at=now,
                    rescue_confirmed=v.rescue_confirmed, rescue_quote=v.rescue_quote,
                    primary_source_name=art.source_name, primary_source_url=art.url,
                )  # fmt: skip
            )
            report.new_events += 1
            self._new_event_ids.append(event_id)
        else:
            events = {e.id: e for e in await self.repo.recent_events(since)}
            ev = events[event_id]
            updates: dict[str, object] = {}
            if not ev.country and v.country:
                updates["country"] = v.country
            if not ev.city and v.city:
                updates["city"] = v.city
            if not ev.event_date and v.event_date:
                updates["event_date"] = v.event_date
            if v.rescue_confirmed and not ev.rescue_confirmed:
                updates.update(rescue_confirmed=True, rescue_quote=v.rescue_quote)
            if art.published_at > ev.published_at:
                updates["published_at"] = art.published_at
            if updates:
                await self.repo.update_event(event_id, **updates)
            report.merged_into_existing += 1

        await self.repo.add_event_source(event_id, art.id, art.source_key, art.url)
        for fact in v.facts.values():
            existing = await self.repo.list_facts(event_id)
            change = detect_change(existing, fact) or FactChange(
                fact.metric, None, fact.value, fact.source_key, fact.published_at, fact.source_url
            )
            if await self.repo.add_fact(event_id, art.id, fact):
                await self.repo.add_fact_history(event_id, change)
                report.facts_added += 1
        await self.repo.mark_article(art.id, "processed", event_id=event_id, note="; ".join(v.rejected)[:300] or None)

    async def _pregenerate_prayer(self, event_id: int) -> None:
        card = await self.repo.get_card(event_id)
        if card is None:
            return
        try:
            prayer = await self._prayers.generate(card)
        except (AllProvidersUnavailable, PrayerRejected) as exc:
            log.warning(
                "Предварительная молитва не сгенерирована для события %s: %s", event_id, exc
            )
            return
        await self.repo.save_pregenerated_prayer(event_id, prayer.text, prayer.provider)

    # ---------- запуск ----------
    async def run(self) -> RunReport:
        report = RunReport()
        now = self.now()
        if not await self.repo.acquire_job(JOB_KEY, JOB_TTL_SECONDS, now):
            report.skipped_locked = True
            log.info("Конвейер уже выполняется; запуск пропущен")
            return report
        status, detail = "ok", ""
        try:
            await self.collect(report)
            await self.analyze(report)
            await self.repo.purge_before(now - timedelta(days=self.max_event_age_days * 4))
            if report.deferred:
                status = "deferred"
        except Exception as exc:
            status, detail = "error", f"{type(exc).__name__}: {exc}"[:300]
            log.exception("Сбой конвейера")
            raise
        finally:
            await self.repo.finish_job(JOB_KEY, status, detail or str(report)[:300], self.now())
        return report
