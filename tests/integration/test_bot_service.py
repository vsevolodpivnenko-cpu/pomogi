"""Сценарий бота на уровне BotService (без aiogram — он недоступен в этой среде)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from pomogi.bot.service import PRAYER_FOOTER, BotService, _Limiter
from pomogi.domain import Metric, ValidatedFact
from pomogi.llm.base import AllProvidersUnavailable, ProviderUnavailable, QuotaExhausted
from pomogi.llm.router import LLMRouter
from pomogi.prayer.generator import PrayerGenerator, PrayerRejected
from pomogi.storage.memory import InMemoryRepository
from tests.conftest import NOW, FakeProvider, run
from tests.helpers import GOOD_PRAYER, llm_responder, nosleep, seed_event

U = 1001


def make(script=llm_responder, providers=None, **kw):
    repo = InMemoryRepository()
    if providers is None:
        providers = [FakeProvider("gemini", script)]
    router = LLMRouter(providers, now=lambda: NOW, sleep=nosleep)
    svc = BotService(repo, PrayerGenerator(router), kw.pop("admin_ids", frozenset()), provider_status=router.status,
                     limiter=kw.pop("limiter", _Limiter(min_gap=0.0, per_hour=100)), now=lambda: NOW)  # fmt: skip
    return repo, svc, providers


def texts(reply):
    return [b.text for row in reply.buttons for b in row]


def test_start_shows_help_button():
    repo, svc, _ = make()
    r = run(svc.on_start(U))
    assert texts(r) == ["ПОМОГИ"] and r.buttons[0][0].callback_data == "help" and U in repo.users


def test_no_events_message():
    _, svc, _ = make()
    r = run(svc.on_callback(U, "help"))
    assert "нет новых" in r.text and texts(r) == ["ПОМОГИ"]


def test_full_user_flow_help_pray_next():
    async def go():
        repo, svc, providers = make()
        e1 = await seed_event(repo, published=NOW - timedelta(hours=5), title="Older flood in Peru")
        e2 = await seed_event(repo, title="Fresh earthquake in Turkey")
        card = await svc.on_callback(U, "help")
        assert "Fresh earthquake" in card.text and texts(card) == ["ПОМОЧЬ"]  # самое свежее событие первым
        assert card.buttons[0][0].callback_data == f"pray:{e2}"
        prayer = await svc.on_callback(U, f"pray:{e2}")
        assert PRAYER_FOOTER in prayer.text and "Господи" in prayer.text and texts(prayer) == ["ДАЛЕЕ"]
        nxt = await svc.on_callback(U, prayer.buttons[0][0].callback_data)
        assert "Older flood" in nxt.text  # сначала показанное не повторяется
        done = await svc.on_callback(U, "next:" + str(e1))
        return done, e1, e2

    done, _, _ = run(go())
    assert "нет новых" in done.text


def test_card_shows_unknown_and_conflict_and_escapes_html():
    async def go():
        repo, svc, _ = make()
        eid = await seed_event(repo, dead=12, injured=None, title="Quake <b>bold</b> & co")
        await repo.add_fact(eid, 2, ValidatedFact(Metric.DEAD, 15, "q", "https://g/1", "theguardian.com", NOW))
        return await svc.on_callback(U, "help")

    t = run(go()).text
    assert "Погибших: источники расходятся (12–15)" in t
    assert "Пострадавших: неизвестно" in t and "Пропавших без вести: неизвестно" in t
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; co" in t and "<b>bold</b>" not in t
    assert "Погибших: 0" not in t  # неизвестное не показывается нулём


def test_prayer_is_idempotent_no_second_llm_call():
    async def go():
        repo, svc, providers = make()
        eid = await seed_event(repo)
        r1 = await svc.on_callback(U, f"pray:{eid}")
        calls = len(providers[0].calls)
        r2 = await svc.on_callback(U, f"pray:{eid}")
        return r1, r2, calls, len(providers[0].calls), repo

    r1, r2, c1, c2, repo = run(go())
    assert r1.text == r2.text and c1 == c2 and len(repo.prayers) == 1


def test_double_tap_runs_generation_once():
    class Slow(FakeProvider):
        async def generate(self, request):
            await asyncio.sleep(0.02)
            return await super().generate(request)

    async def go():
        repo = InMemoryRepository()
        prov = Slow("gemini", llm_responder)
        svc = BotService(repo, PrayerGenerator(LLMRouter([prov], now=lambda: NOW, sleep=nosleep)),
                         limiter=_Limiter(min_gap=0.0), now=lambda: NOW)  # fmt: skip
        eid = await seed_event(repo)
        a, b = await asyncio.gather(svc.on_callback(U, f"pray:{eid}"), svc.on_callback(U, f"pray:{eid}"))
        return a, b, prov, svc

    a, b, prov, svc = run(go())
    assert sum("составляется" in r.text for r in (a, b)) == 1
    assert sum(1 for c in prov.calls if "православной традиции" in c.system) == 1  # один черновик
    assert svc._locks == {}  # замки не копятся


def test_invalid_callbacks_are_ignored_without_side_effects():
    repo, svc, providers = make()
    for bad in (None, "", "pray:abc", "pray:1; DROP TABLE", "admin", "x" * 200):
        assert run(svc.on_callback(U, bad)) is None
    assert not repo.users and not providers[0].calls


def test_prayer_for_unknown_event():
    _, svc, providers = make()
    r = run(svc.on_callback(U, "pray:999"))
    assert "недоступно" in r.text and not providers[0].calls


def test_prayer_not_sent_when_checks_fail_and_not_saved():
    bad = GOOD_PRAYER.replace("жизни", "12 жизней")

    async def go():
        repo, svc, providers = make([bad] * 6)
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo

    r, repo = run(go())
    assert "не удалось" in r.text and "ПОМОЧЬ" in texts(r) and GOOD_PRAYER[:20] not in r.text
    assert repo.prayers == {}


def test_llm_down_gives_polite_retry(monkeypatch):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, _ = make([QuotaExhausted("daily")])
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo

    r, repo = run(go())
    assert "Гемини отключён" in r.text and repo.prayers == {}


def test_llm_down_combined_error_message(monkeypatch):
    """Пользователь видит причину по каждому провайдеру через слэш."""
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo = InMemoryRepository()
        providers = [
            FakeProvider("gemini", [QuotaExhausted("daily")]),
            FakeProvider("groq", [ProviderUnavailable("503")] * 3),
        ]
        router = LLMRouter(providers, now=lambda: NOW, sleep=nosleep)
        svc = BotService(
            repo, PrayerGenerator(router),
            provider_status=router.status,
            limiter=_Limiter(min_gap=0.0, per_hour=100), now=lambda: NOW,
        )
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo

    r, repo = run(go())
    assert "Гемини отключён / Грок отключён" in r.text
    assert repo.prayers == {}


def test_rate_limiter_protects_free_quota():
    now = [0.0]
    lim = _Limiter(per_hour=2, min_gap=5.0, clock=lambda: now[0])
    assert lim.allow(1)
    assert not lim.allow(1)  # слишком быстро
    now[0] = 6.0
    assert lim.allow(1)
    now[0] = 12.0
    assert not lim.allow(1)  # лимит в час исчерпан
    assert lim.allow(2)  # другие пользователи не затронуты
    now[0] = 3700.0
    assert lim.allow(1)


def test_limited_prayer_request_does_not_call_llm():
    async def go():
        repo, svc, providers = make(limiter=_Limiter(per_hour=0, min_gap=0.0))
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), providers[0]

    r, prov = run(go())
    assert "Слишком часто" in r.text and not prov.calls


def test_admin_command_is_restricted():
    async def go():
        repo, svc, _ = make(admin_ids=frozenset({7}))
        await seed_event(repo)
        return await svc.on_admin_status(U), await svc.on_admin_status(7)

    stranger, admin = run(go())
    assert stranger is None  # обычному пользователю бот не отвечает и не раскрывает команду
    assert "events: 1" in admin.text and "LLM gemini" in admin.text


def test_retry_success_on_second_attempt(monkeypatch):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, providers = make([PrayerRejected(["тестовая ошибка"]), GOOD_PRAYER])
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo, providers

    r, repo, providers = run(go())
    assert GOOD_PRAYER[:20] in r.text and "не удалось" not in r.text
    assert len(providers[0].calls) == 2
    assert len(repo.prayers) == 1


def test_retry_success_on_third_attempt(monkeypatch):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, providers = make([PrayerRejected(["e1"]), PrayerRejected(["e2"]), GOOD_PRAYER])
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo, providers

    r, repo, providers = run(go())
    assert GOOD_PRAYER[:20] in r.text
    assert len(providers[0].calls) == 3
    assert len(repo.prayers) == 1


def test_retry_failure_after_three_attempts(monkeypatch):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, providers = make(
            [PrayerRejected(["e"]), PrayerRejected(["e"]), PrayerRejected(["e"])]
        )
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo, providers

    r, repo, providers = run(go())
    assert "не удалось" in r.text and "ПОМОЧЬ" in texts(r)
    assert repo.prayers == {}
    assert len(providers[0].calls) == 3


def test_retry_provider_failure_then_success(monkeypatch):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, providers = make([AllProvidersUnavailable("все недоступны"), GOOD_PRAYER])
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo, providers

    r, repo, providers = run(go())
    assert GOOD_PRAYER[:20] in r.text
    assert len(providers[0].calls) == 2
    assert len(repo.prayers) == 1


def test_retry_logs_attempt_numbers(monkeypatch, caplog):
    monkeypatch.setattr("pomogi.bot.service.asyncio.sleep", nosleep)
    async def go():
        repo, svc, providers = make(
            [PrayerRejected(["err"]), PrayerRejected(["err"]), PrayerRejected(["err"])]
        )
        eid = await seed_event(repo)
        return await svc.on_callback(U, f"pray:{eid}"), repo

    with caplog.at_level(logging.WARNING, logger="pomogi.bot.service"):
        r, repo = run(go())
    assert "не удалось" in r.text
    assert "попытка 1/3" in caplog.text
    assert "попытка 2/3" in caplog.text
    assert "попытка 3/3" in caplog.text
