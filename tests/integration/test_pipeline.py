"""Конвейер целиком на моках: фальшивая сеть, фальшивая LLM, in-memory хранилище.
Это проверка логики интеграции модулей, а не реальных внешних сервисов."""

from __future__ import annotations

from pomogi.collector.fetcher import FetchError
from pomogi.collector.sources import MAX_CONSECUTIVE_FAILURES
from pomogi.config import Settings
from pomogi.domain import FactStatus, Metric
from pomogi.llm.base import QuotaExhausted
from pomogi.pipeline import JOB_KEY
from pomogi.storage.memory import InMemoryRepository
from tests.conftest import NOW, run
from tests.helpers import (
    BBC,
    GUARDIAN,
    FakeFetcher,
    default_feeds,
    llm_responder,
    make_pipeline,
    make_router,
    nosleep,
    GOOD_PRAYER,
    REVIEW_OK,
)


def test_full_run_merges_two_sources_into_one_event_with_conflict():
    async def go():
        repo = InMemoryRepository()
        router, _ = make_router()
        report = await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()
        return repo, report

    repo, report = run(go())
    assert report.sources_ok == 2 and report.new_articles == 4
    assert report.reprints == 1  # дословная перепечатка не считается отдельным источником
    assert report.irrelevant == 1  # воздушный удар отсеян
    assert report.new_events == 1 and report.merged_into_existing == 1
    assert len(repo.events) == 1

    card = run(repo.get_card(1))
    dead = card.state(Metric.DEAD)
    # BBC=12, Guardian=15: произвольное число не выбирается
    assert dead.status is FactStatus.CONFLICTING and dead.value is None and dead.candidates == (12, 15)
    injured = card.state(Metric.INJURED)
    assert injured.status is FactStatus.VERIFIED and injured.value == 45
    assert card.state(Metric.MISSING) is None  # неизвестное не стало нулём
    assert card.rescue_confirmed and card.corroborating_sources == 2
    # история: появление 12 и 15 записано
    assert {(c.metric, c.new_value) for _, c in repo.history} >= {(Metric.DEAD, 12), (Metric.DEAD, 15)}
    # каждый факт хранит цитату и источник
    assert all(sf.fact.quote and sf.fact.source_url for sf in repo.facts)


def test_rerun_is_idempotent():
    async def go():
        repo = InMemoryRepository()
        router, prov = make_router()
        fetcher = FakeFetcher(default_feeds())
        await make_pipeline(repo, router, fetcher).run()
        counts = (len(repo.articles), len(repo.events), len(repo.facts), len(prov.calls))
        report = await make_pipeline(repo, router, fetcher).run()
        return repo, counts, report, prov

    repo, counts, report, prov = run(go())
    assert report.new_articles == 0 and report.processed == 0
    assert (len(repo.articles), len(repo.events), len(repo.facts), len(prov.calls)) == counts


def test_concurrent_run_is_skipped_by_job_lock():
    async def go():
        repo = InMemoryRepository()
        assert await repo.acquire_job(JOB_KEY, 600, NOW)  # «другой процесс» уже работает
        router, prov = make_router()
        fetcher = FakeFetcher(default_feeds())
        report = await make_pipeline(repo, router, fetcher).run()
        return report, fetcher, prov

    report, fetcher, prov = run(go())
    assert report.skipped_locked and not fetcher.calls and not prov.calls


def test_expired_job_lock_can_be_retaken_and_released_after_run():
    async def go():
        repo = InMemoryRepository()
        await repo.acquire_job(JOB_KEY, -1, NOW)  # зависший процесс: срок блокировки истёк
        router, _ = make_router()
        report = await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()
        again = await repo.acquire_job(JOB_KEY, 60, NOW)  # после запуска блокировка снята
        return report, again

    report, again = run(go())
    assert not report.skipped_locked and again


def test_llm_quota_exhausted_defers_and_next_run_completes():
    async def go():
        repo = InMemoryRepository()
        feeds = default_feeds()
        router1, _ = make_router([QuotaExhausted("daily")] * 20)
        r1 = await make_pipeline(repo, router1, FakeFetcher(feeds)).run()
        pending_after_first = len(await repo.pending_articles(100))
        events_after_first = len(repo.events)
        router2, _ = make_router()  # на следующий запуск квота восстановилась
        r2 = await make_pipeline(repo, router2, FakeFetcher(feeds)).run()
        return repo, r1, r2, pending_after_first, events_after_first

    repo, r1, r2, pending, events_first = run(go())
    assert r1.deferred and r1.processed == 0 and events_first == 0
    assert pending >= 2  # статьи не потеряны и не помечены как ошибочные
    assert not r2.deferred and len(repo.events) == 1
    assert repo.job_log[0][1] == "deferred" and repo.job_log[-1][1] == "ok"


def test_failover_to_backup_provider_inside_pipeline():
    async def go():
        from pomogi.llm.router import LLMRouter
        from tests.conftest import FakeProvider
        from tests.helpers import nosleep

        repo = InMemoryRepository()
        primary = FakeProvider("gemini", [QuotaExhausted("daily")] * 20)
        backup = FakeProvider("groq", llm_responder)
        router = LLMRouter([primary, backup], now=lambda: NOW, sleep=nosleep)
        await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()
        return repo, primary, backup

    repo, primary, backup = run(go())
    assert len(primary.calls) == 1 and backup.calls and len(repo.events) == 1


def test_unavailable_source_is_disabled_not_faked():
    async def go():
        repo = InMemoryRepository()
        router, _ = make_router()
        feeds = {BBC.url: FetchError("HTTP 503"), GUARDIAN.url: default_feeds()[GUARDIAN.url]}
        fetcher = FakeFetcher(feeds)
        reports = []
        for _ in range(MAX_CONSECUTIVE_FAILURES + 1):
            reports.append(await make_pipeline(repo, router, fetcher).run())
        return repo, reports, fetcher

    repo, reports, fetcher = run(go())
    assert (await_health := run(repo.source_health(BBC.url))).disabled and await_health.last_error
    assert reports[-1].sources_disabled == ["BBC"]
    assert fetcher.calls.count(BBC.url) < len(reports) * 3  # отключённый источник больше не опрашивается
    assert all(sf.fact.source_key == "theguardian.com" for sf in repo.facts)  # данные BBC не выдуманы


def test_malformed_feed_counts_as_failure():
    async def go():
        repo = InMemoryRepository()
        router, _ = make_router()
        fetcher = FakeFetcher({BBC.url: b"<html>not a feed</html>", GUARDIAN.url: default_feeds()[GUARDIAN.url]})
        return await make_pipeline(repo, router, fetcher).run()

    report = run(go())
    assert report.sources_failed == 1 and report.sources_ok == 1


def test_old_event_not_stored():
    async def go():
        from pomogi.collector.sources import Source
        from tests.conftest import rss_feed, rss_item

        repo = InMemoryRepository()
        old = rss_feed(
            rss_item("Old quake", "https://x/old", "A quake killed 5 people in Peru long ago.", pub="Mon, 01 Sep 2026 10:00:00 GMT")
        )
        router, _ = make_router(lambda r: llm_responder(r) if "аналитик" not in r.system else
                                __import__("tests.conftest", fromlist=["x"]).extraction_json(event_date="2026-09-01", country=None))
        src = Source("x.com", "X", "https://f.example/x")
        await make_pipeline(repo, router, FakeFetcher({src.url: old}), sources=(src,)).run()
        return repo

    assert run(go()).events == {}


def test_hallucinated_numbers_never_reach_database():
    """Модель выдумывает число и цитату, которых нет в статье — запись в БД не создаётся."""

    def lying(request):
        if "аналитик новостей" in request.system:
            from tests.conftest import extraction_json

            return extraction_json(
                title="Earthquake in eastern Turkey",
                dead={"value": 500, "evidence_quote": "Officials confirmed 500 people were killed"},
                injured={"value": 45, "evidence_quote": "At least 12 people were killed and 45 injured"},  # 45 раненых — верно
            )
        return llm_responder(request)

    async def go():
        repo = InMemoryRepository()
        router, _ = make_router(lying)
        await make_pipeline(repo, router, FakeFetcher({BBC.url: default_feeds()[BBC.url]}), sources=(BBC,)).run()
        return repo

    repo = run(go())
    metrics = {sf.fact.metric: sf.fact.value for sf in repo.facts}
    assert Metric.DEAD not in metrics and metrics[Metric.INJURED] == 45


def test_pregenerated_prayer_created_for_new_event():
    async def go():
        repo = InMemoryRepository()
        router, _ = make_router()
        report = await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()
        return repo, report

    repo, report = run(go())
    assert report.new_events == 1
    assert len(repo.preg_prayers) == 1
    eid = next(iter(repo.events))
    text, provider = repo.preg_prayers[eid]
    assert "Господи" in text and provider == "gemini"


def test_pregenerated_prayer_not_regrown_on_rerun():
    """При повторном прогоне новые молитвы не добавляются, LLM не вызывается лишний раз."""
    async def go():
        repo = InMemoryRepository()
        router, prov = make_router()
        fetcher = FakeFetcher(default_feeds())
        await make_pipeline(repo, router, fetcher).run()
        prayers_first = len(repo.preg_prayers)
        calls_first = len(prov.calls)
        report = await make_pipeline(repo, router, fetcher).run()
        return repo, report, prayers_first, calls_first, len(prov.calls)

    repo, report, prayers_first, calls_first, calls_second = run(go())
    assert report.new_events == 0
    assert len(repo.preg_prayers) == prayers_first
    assert calls_second == calls_first


def test_pregenerate_prayers_flag_disabled_skips_generation():
    async def go():
        from pomogi.pipeline import Pipeline

        repo = InMemoryRepository()
        router, _ = make_router()
        settings = Settings()
        settings.pregenerate_prayers = False
        pipeline = Pipeline(
            repo, router, FakeFetcher(default_feeds()), settings, sources=(BBC, GUARDIAN)
        )
        report = await pipeline.run()
        return repo, report

    repo, report = run(go())
    assert report.new_events == 1
    assert len(repo.preg_prayers) == 0


def test_pregenerate_prayer_provider_failure_does_not_abort_pipeline():
    """Генерация молитвы падает — конвейер не прерывается, событие остаётся."""
    from pomogi.llm.base import ProviderUnavailable

    async def go():
        repo = InMemoryRepository()

        def script(request):
            if "строгий редактор" in request.system or "Ты помогаешь составить" in request.system:
                raise ProviderUnavailable("boom")
            return llm_responder(request)

        router, _ = make_router(script)
        report = await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()
        return repo, report

    repo, report = run(go())
    assert report.new_events == 1
    assert len(repo.preg_prayers) == 0
    assert len(repo.events) == 1


def test_pregenerate_prayer_delay_between_events():
    """Между предгенерацией молитв для разных событий есть пауза pregenerate_delay_seconds."""
    import asyncio
    from pomogi.config import Settings
    from pomogi.pipeline import Pipeline

    async def go():
        repo = InMemoryRepository()
        # Create a feed with TWO articles that will create TWO new events in one run
        from tests.conftest import rss_feed, rss_item, extraction_json
        from pomogi.collector.sources import Source
        SRC = Source("test", "Test", "https://f.example/test")
        feed = rss_feed(
            rss_item("Major flood in Germany", "https://test.example/a1", "Heavy rains caused severe flooding in Germany. At least 5 people died and 30 were injured. Rescue teams working around the clock.", pub="Wed, 09 Dec 2026 10:00:00 GMT"),
            rss_item("Earthquake in Japan", "https://test.example/a2", "Strong earthquake hit Japan. At least 3 people killed and 15 injured. Search and rescue operations ongoing.", pub="Wed, 09 Dec 2026 11:00:00 GMT"),
        )
        
        settings = Settings(pregenerate_delay_seconds=5)
        
        # Need to track sleep calls
        sleeps: list[float] = []
        
        async def tracking_sleep(d: float) -> None:
            sleeps.append(d)
            return await nosleep(d)
        
        # Custom responder that handles both articles
        def multi_responder(request):
            if "строгий редактор" in request.system:
                return REVIEW_OK
            if "аналитик новостей" in request.system:
                u = request.user
                if "Germany" in u:
                    return extraction_json(
                        title="Major flood in Germany",
                        country="Germany",
                        event_type="natural",
                        dead={"value": 5, "evidence_quote": "5 people died"},
                        injured={"value": 30, "evidence_quote": "30 were injured"},
                        rescue_operation={"value": True, "evidence_quote": "Rescue teams working around the clock"},
                    )
                elif "Japan" in u:
                    return extraction_json(
                        title="Earthquake in Japan",
                        country="Japan",
                        event_type="natural",
                        dead={"value": 3, "evidence_quote": "3 people killed"},
                        injured={"value": 15, "evidence_quote": "15 injured"},
                        rescue_operation={"value": True, "evidence_quote": "Search and rescue operations ongoing"},
                    )
            return GOOD_PRAYER
        
        router, _ = make_router(multi_responder)
        fetcher = FakeFetcher({SRC.url: feed})
        pipeline = Pipeline(
            repo, router, fetcher, settings, sources=(SRC,), sleep=tracking_sleep
        )
        await pipeline.run()
        
        return sleeps

    sleeps = run(go())
    # Should have one sleep of 5 seconds between the two pregenerations
    assert 5.0 in sleeps or any(abs(s - 5.0) < 0.01 for s in sleeps)
