"""Сборка зависимостей: БД, LLM-провайдеры (основной → резервный), генератор молитв."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from pomogi.config import Settings
from pomogi.llm.gemini import GeminiProvider
from pomogi.llm.deepseek import DeepSeekProvider
from pomogi.llm.http import HttpxClient
from pomogi.llm.router import LLMRouter
from pomogi.prayer.generator import PrayerGenerator
from pomogi.storage.base import Repository

log = logging.getLogger(__name__)


@dataclass
class Runtime:
    repo: Repository
    router: LLMRouter
    prayers: PrayerGenerator
    _closers: list[Callable[[], Awaitable[None]]]

    async def close(self) -> None:
        for c in self._closers:
            try:
                await c()
            except Exception:  # noqa: BLE001
                log.exception("Ошибка при закрытии ресурса")


def build_router(settings: Settings, http: HttpxClient, repo: Repository | None = None, usage: dict[str, int] | None = None) -> LLMRouter:
    providers: list = []
    budgets: dict[str, int] = {}
    if settings.gemini_api_key:
        providers.append(GeminiProvider(settings.gemini_api_key, settings.gemini_model, http))
        budgets["gemini"] = settings.gemini_daily_budget
    if settings.deepseek_api_key:
        providers.append(DeepSeekProvider(settings.deepseek_api_key, settings.deepseek_model, http))
        budgets["deepseek"] = settings.deepseek_daily_budget
    if not providers:
        raise RuntimeError("Не задан ни один LLM-ключ (GEMINI_API_KEY / DEEPSEEK_API_KEY)")

    async def sink(provider: str, ok: bool) -> None:
        if repo is not None:
            await repo.add_usage(provider, ok, datetime.now(timezone.utc).strftime("%Y-%m-%d"))

    return LLMRouter(providers=providers, budgets=budgets, initial_usage=usage or {}, usage_sink=sink)


def build_runtime(settings: Settings) -> Runtime:
    from pomogi.storage.sql_repo import SqlRepository, make_session_factory

    settings.require("database_url")
    sf, dispose = make_session_factory(settings.database_url)
    repo = SqlRepository(sf)
    http = HttpxClient()
    router = build_router(settings, http, repo)  # счётчики за сутки подгружаются в jobs.py при запуске
    return Runtime(repo, router, PrayerGenerator(router), [http.aclose, dispose])
