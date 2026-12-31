"""Логика бота без привязки к aiogram: сценарий ПОМОГИ → ПОМОЧЬ → ДАЛЕЕ, тексты, клавиатуры, антиспам."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pomogi.domain import EVENT_TYPE_RU, EventCard, FactState, FactStatus, Metric
from pomogi.llm.base import AllProvidersUnavailable
from pomogi.prayer.generator import PrayerGenerator, PrayerRejected
from pomogi.security import is_admin, parse_callback
from pomogi.storage.base import Repository

log = logging.getLogger(__name__)

BTN_HELP, BTN_PRAY, BTN_NEXT = "ПОМОГИ", "ПОМОЧЬ", "ДАЛЕЕ"
PRAYER_FOOTER = (
    "<i>Авторский текст, составленный нейросетью по проверенным сообщениям СМИ. "
    "Не является молитвой, утверждённой Церковью.</i>"
)


def _is_quota_exhausted(st: dict[str, object]) -> bool:
    reason = str(st.get("reason", ""))
    return "квота" in reason or "бюджет" in reason


_PROVIDER_RU = {"gemini": "Гемини", "groq": "Грок"}


def _format_provider_errors(errors: list[tuple[str, str, str]]) -> str:
    parts: list[str] = []
    for name, category, _detail in errors:
        provider = _PROVIDER_RU.get(name, name)
        if category == "quota":
            parts.append(f"{provider} исчерпал лимит токенов")
        elif category == "rate_limit":
            parts.append(f"{provider} временно перегружен (лимит запросов)")
        elif category == "auth":
            parts.append(f"{provider} ошибка доступа")
        elif category == "unavailable":
            parts.append(f"{provider} недоступен")
        elif category == "invalid":
            parts.append(f"{provider} некорректный ответ")
        elif category == "disabled":
            parts.append(f"{provider} отключён")
        else:
            parts.append(f"{provider} ошибка")
    return " / ".join(parts)


@dataclass(frozen=True)
class Button:
    text: str
    callback_data: str


@dataclass(frozen=True)
class Reply:
    text: str  # HTML (parse_mode=HTML)
    buttons: tuple[tuple[Button, ...], ...] = ()
    disable_preview: bool = True


def _count_text(label: str, state: FactState | None) -> str:
    if state is None:
        return f"{label}: неизвестно"
    if state.status is FactStatus.CONFLICTING:
        lo, hi = min(state.candidates), max(state.candidates)
        return f"{label}: источники расходятся ({lo}–{hi})"
    return f"{label}: {state.value}"


def render_card(card: EventCard) -> str:
    place = card.place()
    meta = [EVENT_TYPE_RU[card.event_type]]
    if place:
        meta.append(place)
    when = card.event_date or card.published_at.date()
    meta.append(when.strftime("%d.%m.%Y"))
    lines = [
        f"🔴 <b>{html.escape(card.title)}</b>",
        html.escape(" · ".join(meta)),
        "",
        html.escape(_count_text("Погибших", card.state(Metric.DEAD))),
        html.escape(_count_text("Пострадавших", card.state(Metric.INJURED))),
        html.escape(_count_text("Пропавших без вести", card.state(Metric.MISSING))),
    ]
    if card.corroborating_sources > 1:
        lines.append(f"Подтверждено независимыми источниками: {card.corroborating_sources}")
    if card.source_url.startswith(("http://", "https://")):
        lines += ["", f'Источник: <a href="{html.escape(card.source_url, quote=True)}">{html.escape(card.source_name)}</a>']
    return "\n".join(lines)


def _kb(*rows: tuple[Button, ...]) -> tuple[tuple[Button, ...], ...]:
    return tuple(rows)


@dataclass
class _Limiter:
    """Простой скользящий лимит на пользователя (защита бесплатной LLM-квоты)."""

    per_hour: int = 20
    min_gap: float = 1.0
    clock: Callable[[], float] = time.monotonic
    _hits: dict[int, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def allow(self, user_id: int) -> bool:
        now = self.clock()
        q = self._hits[user_id]
        while q and now - q[0] > 3600:
            q.popleft()
        if q and now - q[-1] < self.min_gap:
            return False
        if len(q) >= self.per_hour:
            return False
        q.append(now)
        return True


class BotService:
    def __init__(
        self,
        repo: Repository,
        prayers: PrayerGenerator,
        admin_ids: frozenset[int] = frozenset(),
        provider_status: Callable[[], dict[str, dict[str, object]]] | None = None,
        limiter: _Limiter | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self.repo, self.prayers, self.admin_ids = repo, prayers, admin_ids
        self._status = provider_status
        self._limiter = limiter or _Limiter()
        self._now = now
        self._sleep = sleep or asyncio.sleep
        self._locks: dict[tuple[int, int], asyncio.Lock] = {}

    # ----- экраны -----
    def start_screen(self) -> Reply:
        return Reply(
            "🔵 <b>ПОМОГИ</b>\n\nНовости о бедствиях и авариях — и краткая молитва о пострадавших.",
            _kb((Button(BTN_HELP, "help"),)),
        )

    async def _show_next(self, user_id: int) -> Reply:
        card = await self.repo.next_event_for_user(user_id, self._now())
        if card is None:
            return Reply(
                "Пока нет новых подходящих событий. Загляните позже.",
                _kb((Button(BTN_HELP, "help"),)),
            )
        await self.repo.mark_event_seen(user_id, card.event_id)
        return Reply(render_card(card), _kb((Button(BTN_PRAY, f"pray:{card.event_id}"),)), disable_preview=True)

    async def _pray(self, user_id: int, event_id: int) -> Reply:
        card = await self.repo.get_card(event_id)
        next_row = (Button(BTN_NEXT, f"next:{event_id}"),)
        if card is None:
            return Reply("Это событие больше недоступно.", _kb(next_row))

        saved = await self.repo.get_prayer(user_id, event_id)
        if saved is not None:
            return Reply(f"{html.escape(saved.text)}\n\n{PRAYER_FOOTER}", _kb(next_row))

        lock = self._locks.setdefault((user_id, event_id), asyncio.Lock())
        if lock.locked():
            return Reply("Молитва уже составляется, подождите немного.", _kb((Button(BTN_PRAY, f"pray:{event_id}"),)))
        try:
            async with lock:
                return await self._pray_locked(user_id, event_id, card, next_row)
        finally:
            if not lock.locked():
                self._locks.pop((user_id, event_id), None)

    async def _pray_locked(
        self, user_id: int, event_id: int, card: EventCard, next_row: tuple[Button, ...]
    ) -> Reply:
        saved = await self.repo.get_prayer(user_id, event_id)  # повторная проверка под замком
        if saved is not None:
            return Reply(f"{html.escape(saved.text)}\n\n{PRAYER_FOOTER}", _kb(next_row))
        pre = await self.repo.get_pregenerated_prayer(event_id)
        if pre is not None:
            text, provider = pre
            stored = await self.repo.save_prayer(user_id, event_id, text, provider)
            return Reply(f"{html.escape(stored.text)}\n\n{PRAYER_FOOTER}", _kb(next_row))
        retry_row = (Button(BTN_PRAY, f"pray:{event_id}"),)
        if not self._limiter.allow(user_id):
            return Reply("Слишком часто. Подождите немного и нажмите «ПОМОЧЬ» ещё раз.", _kb(retry_row, next_row))
        MAX_ATTEMPTS = 3
        RETRY_DELAY = 10  # seconds — даём провайдерам время восстановиться
        reply: Reply | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                # Небольшая пауза перед генерацией, чтобы не перегружать провайдеров
                if attempt == 1:
                    await self._sleep(2)
                prayer = await self.prayers.generate(card, review=False)
                stored = await self.repo.save_prayer(
                    user_id, event_id, prayer.text, prayer.provider
                )
                reply = Reply(f"{html.escape(stored.text)}\n\n{PRAYER_FOOTER}", _kb(next_row))
                break
            except PrayerRejected as exc:
                log.warning(
                    "Молитва не отправлена (попытка %d/%d): %s", attempt, MAX_ATTEMPTS, exc
                )
                if attempt == MAX_ATTEMPTS:
                    reply = Reply(
                        "Сейчас не удалось составить проверенный текст молитвы. Попробуйте позже.",
                        _kb(retry_row, next_row),
                    )
                    break
                await self._sleep(RETRY_DELAY)
            except AllProvidersUnavailable as exc:
                log.warning(
                    "Все провайдеры недоступны (попытка %d/%d): %s", attempt, MAX_ATTEMPTS, exc
                )
                if attempt == MAX_ATTEMPTS:
                    if exc.provider_errors:
                        reason = _format_provider_errors(exc.provider_errors)
                    else:
                        reason = str(exc)
                    reply = Reply(
                        html.escape(reason),
                        _kb(retry_row, next_row),
                    )
                    break
                # При полном отключении провайдеров ждём дольше
                await self._sleep(RETRY_DELAY * 3)
        assert reply is not None
        return reply

    # ----- вход -----
    async def on_start(self, telegram_id: int) -> Reply:
        await self.repo.upsert_user(telegram_id)
        return self.start_screen()

    async def on_callback(self, telegram_id: int, data: str | None) -> Reply | None:
        parsed = parse_callback(data)
        if parsed is None:
            log.info("Отклонён некорректный callback_data")
            return None
        await self.repo.upsert_user(telegram_id)
        action, arg = parsed
        if action in ("help", "next"):
            return await self._show_next(telegram_id)
        assert arg is not None
        return await self._pray(telegram_id, arg)

    async def on_admin_status(self, telegram_id: int) -> Reply | None:
        if not is_admin(telegram_id, self.admin_ids):
            return None  # не раскрываем наличие команды
        stats = await self.repo.stats()
        lines = ["<b>Статус</b>"] + [f"{k}: {v}" for k, v in stats.items()]
        if self._status:
            for name, st in self._status().items():
                lines.append(
                    f"LLM {html.escape(name)}: {'доступен' if st['available'] else 'отключён'}, запросов сегодня: {st['used_today']}"
                )
        return Reply("\n".join(lines))
