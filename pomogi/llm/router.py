"""Маршрутизатор LLM: основной и резервный провайдеры, авто-переключение, бюджеты бесплатных квот.

Принципы:
* платных переходов нет: при исчерпании квоты провайдер отключается, а операция откладывается;
* 429 → провайдер отключается с экспоненциальной задержкой (учитывается Retry-After);
* суточная квота / собственный бюджет → отключение до 00:00 UTC;
* 5xx/таймауты → ограниченные повторы с экспоненциальной задержкой, затем переключение;
* невалидный ответ → следующий провайдер.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from pomogi.llm.base import (
    AllProvidersUnavailable,
    AuthError,
    InvalidResponse,
    LLMProvider,
    LLMRequest,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
)

log = logging.getLogger(__name__)
T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)

MAX_RATE_LIMIT_BACKOFF = 6 * 3600.0
DEFAULT_RATE_LIMIT_RETRIES = 2
DEFAULT_RATE_LIMIT_RETRY_DELAY = 15.0
UsageSink = Callable[[str, bool], Awaitable[None]]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _State:
    disabled_until: datetime | None = None
    rate_limit_streak: int = 0
    failure_streak: int = 0
    used_today: int = 0
    day: str = ""
    reason: str = ""


@dataclass
class LLMRouter:
    providers: list[LLMProvider]
    budgets: dict[str, int] = field(default_factory=dict)  # имя -> макс. запросов в сутки (UTC)
    initial_usage: dict[str, int] = field(default_factory=dict)  # из ProviderUsage на начало запуска
    usage_sink: UsageSink | None = None
    now: Callable[[], datetime] = _utcnow
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    max_attempts: int = 3
    base_delay: float = 1.0
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES
    rate_limit_retry_delay: float = DEFAULT_RATE_LIMIT_RETRY_DELAY
    _states: dict[str, _State] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        today = self.now().strftime("%Y-%m-%d")
        for p in self.providers:
            self._states[p.name] = _State(used_today=self.initial_usage.get(p.name, 0), day=today)

    def apply_usage(self, usage: dict[str, int]) -> None:
        """Подгружает суточные счётчики из хранилища (процесс GitHub Actions каждый раз стартует заново)."""
        for name, used in usage.items():
            if name in self._states:
                self._states[name].used_today = max(self._states[name].used_today, used)

    # ----- состояние -----
    def _state(self, name: str) -> _State:
        st = self._states[name]
        today = self.now().strftime("%Y-%m-%d")
        if st.day != today:  # новые сутки UTC: сбрасываем счётчики
            st.day, st.used_today, st.rate_limit_streak = today, 0, 0
        return st

    def _disable(self, name: str, until: datetime, reason: str) -> None:
        st = self._states[name]
        st.disabled_until, st.reason = until, reason
        log.warning("LLM-провайдер %s отключён до %s: %s", name, until.isoformat(timespec="seconds"), reason)

    def _next_utc_midnight(self) -> datetime:
        n = self.now()
        return (n + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    def available(self, name: str) -> bool:
        st = self._state(name)
        if st.disabled_until and st.disabled_until > self.now():
            return False
        budget = self.budgets.get(name)
        if budget is not None and st.used_today >= budget:
            self._disable(name, self._next_utc_midnight(), "исчерпан собственный суточный бюджет")
            return False
        return True

    def status(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for p in self.providers:
            st = self._state(p.name)
            out[p.name] = {
                "available": self.available(p.name),
                "used_today": st.used_today,
                "disabled_until": st.disabled_until.isoformat(timespec="seconds") if st.disabled_until else None,
                "reason": st.reason,
            }
        return out

    # ----- запросы -----
    async def _record(self, name: str, ok: bool) -> None:
        self._state(name).used_today += 1
        if self.usage_sink:
            try:
                await self.usage_sink(name, ok)
            except Exception:  # noqa: BLE001 - учёт не должен ломать работу
                log.exception("Не удалось записать ProviderUsage")

    async def _run(self, request: LLMRequest, parse: Callable[[str], T]) -> tuple[T, str]:
        errors: list[tuple[str, str, str]] = []
        for provider in self.providers:
            name = provider.name
            if not self.available(name):
                errors.append((name, "disabled", self._states[name].reason or "отключён"))
                continue
            for attempt in range(1, self.max_attempts + 1):
                try:
                    raw = await provider.generate(request)
                    await self._record(name, True)
                    st = self._state(name)
                    st.rate_limit_streak = st.failure_streak = 0
                    try:
                        return parse(raw), name
                    except InvalidResponse as exc:
                        errors.append((name, "invalid", str(exc)))
                        break  # следующий провайдер
                except RateLimited as exc:
                    await self._record(name, False)
                    st = self._state(name)
                    st.rate_limit_streak += 1
                    
                    # Retry the same provider on rate limit up to rate_limit_retries times
                    if attempt <= self.rate_limit_retries:
                        delay = self.rate_limit_retry_delay
                        if exc.retry_after and exc.retry_after > delay:
                            delay = exc.retry_after
                        await self.sleep(delay)
                        continue
                    
                    # All retries exhausted, disable provider and move to next
                    delay = min(60.0 * 2 ** (st.rate_limit_streak - 1), MAX_RATE_LIMIT_BACKOFF)
                    delay = max(delay, exc.retry_after or 0.0)
                    self._disable(name, self.now() + timedelta(seconds=delay), "429 rate limit")
                    errors.append((name, "rate_limit", str(exc)))
                    break
                except QuotaExhausted:
                    await self._record(name, False)
                    self._disable(name, self._next_utc_midnight(), "исчерпана бесплатная квота")
                    errors.append((name, "quota", "исчерпана бесплатная квота"))
                    break
                except AuthError as exc:
                    await self._record(name, False)
                    self._disable(name, self.now() + timedelta(hours=24), f"ошибка доступа: {exc}")
                    errors.append((name, "auth", str(exc)))
                    break
                except ProviderUnavailable as exc:
                    await self._record(name, False)
                    st = self._state(name)
                    st.failure_streak += 1
                    if attempt < self.max_attempts:
                        await self.sleep(self.base_delay * 2 ** (attempt - 1))
                        continue
                    if st.failure_streak >= 3:
                        self._disable(name, self.now() + timedelta(minutes=5), "серия сетевых ошибок")
                    errors.append((name, "unavailable", str(exc)))
                except InvalidResponse as exc:
                    await self._record(name, False)
                    errors.append((name, "invalid", str(exc)))
                    break
        raise AllProvidersUnavailable(
            message="; ".join(f"{n}: {d}" for n, _, d in errors) or "нет настроенных провайдеров",
            provider_errors=errors,
        )

    async def generate_text(
        self, *, system: str, user: str, temperature: float = 0.7, max_tokens: int = 700
    ) -> tuple[str, str]:
        """Возвращает (текст, имя провайдера)."""

        def parse(raw: str) -> str:
            text = raw.strip()
            if not text:
                raise InvalidResponse("пустой ответ")
            return text

        return await self._run(
            LLMRequest(system=system, user=user, temperature=temperature, max_tokens=max_tokens), parse
        )

    async def generate_model(
        self,
        model_cls: type[M],
        *,
        system: str,
        user: str,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 900,
    ) -> M:
        req = LLMRequest(system, user, json_schema, temperature, max_tokens)
        value, _ = await self._run(req, lambda raw: parse_json_model(model_cls, raw))
        return value


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_model(model_cls: type[M], raw: str) -> M:
    text = _FENCE_RE.sub("", raw.strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise InvalidResponse("в ответе нет JSON-объекта")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise InvalidResponse(f"некорректный JSON: {exc.msg}") from exc
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise InvalidResponse(f"ответ не соответствует схеме ({exc.error_count()} ошибок)") from exc
