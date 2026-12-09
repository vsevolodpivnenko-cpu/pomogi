"""Сквозной сценарий: RSS → конвейер → БД → бот → молитва.
ВСЁ НА МОКАХ (фальшивые ленты и LLM, in-memory БД). Это проверка склейки модулей, а не реальных сервисов."""

from __future__ import annotations

import pytest

from pomogi.bot.service import PRAYER_FOOTER, BotService, _Limiter
from pomogi.llm.router import LLMRouter
from pomogi.prayer.generator import PrayerGenerator
from pomogi.storage.memory import InMemoryRepository
from tests.conftest import NOW, FakeProvider, run
from tests.helpers import FakeFetcher, default_feeds, llm_responder, make_pipeline, make_router, nosleep

pytestmark = pytest.mark.e2e


def test_news_to_prayer_end_to_end():
    async def go():
        repo = InMemoryRepository()
        router, _ = make_router()
        await make_pipeline(repo, router, FakeFetcher(default_feeds())).run()  # фон: пользователь ещё ничего не нажимал

        # бот работает отдельно от сбора: при нажатии «ПОМОГИ» ни сети, ни разбора лент нет
        bot_llm = FakeProvider("gemini", llm_responder)
        svc = BotService(repo, PrayerGenerator(LLMRouter([bot_llm], now=lambda: NOW, sleep=nosleep)),
                         limiter=_Limiter(min_gap=0.0), now=lambda: NOW)  # fmt: skip
        await svc.on_start(42)
        card = await svc.on_callback(42, "help")
        assert not bot_llm.calls  # показ карточки не обращается к LLM
        prayer = await svc.on_callback(42, card.buttons[0][0].callback_data)
        done = await svc.on_callback(42, prayer.buttons[0][0].callback_data)
        return card, prayer, done

    card, prayer, done = run(go())
    assert "Earthquake in eastern Turkey" in card.text
    assert "Погибших: источники расходятся (12–15)" in card.text and "Пострадавших: 45" in card.text
    assert "Подтверждено независимыми источниками: 2" in card.text
    assert "Господи" in prayer.text and prayer.text.rstrip().endswith(PRAYER_FOOTER)
    assert "нет новых" in done.text  # воздушный удар (военная новость) в ленту не попал
