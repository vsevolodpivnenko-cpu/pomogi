"""Webhook-сервер на aiogram 3 + aiohttp. НЕ ПРОВЕРЕНО В ЭТОЙ СРЕДЕ: aiogram/aiohttp недоступны для установки.

Сверено с документацией aiogram (docs.aiogram.dev, «Webhook»): SimpleRequestHandler(secret_token=...),
setup_application, Bot.set_webhook(secret_token=...). Бот только читает готовые события из БД и вызывает LLM
для молитвы; сбор новостей здесь не выполняется.

Режимы запуска:
  * вебхук (по умолчанию): требует TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET,
    PUBLIC_BASE_URL, DATABASE_URL — для продакшена на хостинге.
  * polling (--polling или POLLING=1): требует только TELEGRAM_BOT_TOKEN — для локальной
    разработки. Без DATABASE_URL используется InMemoryRepository; без LLM-ключей молитва
    недоступна, но /start и /help работают.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os

from pomogi.bot.service import BotService, Reply
from pomogi.config import Settings
from pomogi.logging_setup import setup_logging
from pomogi.security import parse_callback

log = logging.getLogger(__name__)
WEBHOOK_PATH = "/telegram/webhook"


def _markup(reply: Reply):  # type: ignore[no-untyped-def]
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    if not reply.buttons:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=b.text, callback_data=b.callback_data) for b in row] for row in reply.buttons]
    )


async def _edit_or_answer(
    message: Message,
    text: str,
    *,
    reply_markup=None,
    disable_web_page_preview: bool = True,
) -> None:
    from aiogram.exceptions import TelegramBadRequest

    try:
        await message.edit_text(
            text,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
    except TelegramBadRequest:
        await message.answer(
            text,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )


def build_dispatcher(service: BotService):  # type: ignore[no-untyped-def]
    from aiogram import Dispatcher, F, Router
    from aiogram.filters import Command, CommandStart
    from aiogram.types import CallbackQuery, Message

    router = Router()

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.from_user is None:
            return
        reply = await service.on_start(message.from_user.id)
        await message.answer(reply.text, reply_markup=_markup(reply))

    @router.message(Command("admin_status"))
    async def admin_status(message: Message) -> None:
        if message.from_user is None:
            return
        reply = await service.on_admin_status(message.from_user.id)
        if reply is not None:
            await message.answer(reply.text)

    @router.callback_query(F.data)
    async def on_callback(cb: CallbackQuery) -> None:
        from aiogram.exceptions import TelegramBadRequest

        try:
            await cb.answer(text="Составляю молитву, подождите…")
        except TelegramBadRequest:
            # query слишком стар — игнорируем, продолжаем обработку
            pass
        if cb.from_user is None or not isinstance(cb.message, Message):
            return
        parsed = parse_callback(cb.data)
        try:
            reply = await service.on_callback(cb.from_user.id, cb.data)
        except Exception:
            log.exception("Ошибка обработчика callback")
            await _edit_or_answer(cb.message, "Произошла ошибка. Попробуйте ещё раз позже.")
            return
        if reply is None:
            return
        # «ДАЛЕЕ» после молитвы — новое сообщение, молитва остаётся в предыдущем.
        # «ПОМОГИ» / «ПОМОЧЬ» — правка текущего сообщения (как раньше).
        if parsed is not None and parsed[0] == "next":
            try:
                await cb.message.answer(
                    reply.text,
                    reply_markup=_markup(reply),
                    disable_web_page_preview=reply.disable_preview,
                )
            except TelegramBadRequest:
                await _edit_or_answer(
                    cb.message,
                    reply.text,
                    reply_markup=_markup(reply),
                    disable_web_page_preview=reply.disable_preview,
                )
            return
        try:
            await _edit_or_answer(
                cb.message,
                reply.text,
                reply_markup=_markup(reply),
                disable_web_page_preview=reply.disable_preview,
            )
        except TelegramBadRequest:
            await cb.message.answer(
                "Не удалось обновить сообщение. Попробуйте ещё раз.",
                reply_markup=_markup(reply),
                disable_web_page_preview=reply.disable_preview,
            )

    dp = Dispatcher()
    dp.include_router(router)
    return dp


def _build_runtime_fallback(settings: Settings):
    """Fallback runtime без DATABASE_URL и LLM-ключей (для polling режима локальной разработки).

    Использует InMemoryRepository и пустой LLMRouter — молитва будет недоступна,
    но /start, /help и просмотр событий работают.
    """
    from datetime import datetime, timezone

    from pomogi.llm.router import LLMRouter
    from pomogi.prayer.generator import PrayerGenerator
    from pomogi.runtime import Runtime
    from pomogi.storage.memory import InMemoryRepository

    repo = InMemoryRepository()
    router = LLMRouter([], now=lambda: datetime.now(timezone.utc))
    prayers = PrayerGenerator(router)
    return Runtime(repo, router, prayers, _closers=[])


def create_app(settings: Settings):  # type: ignore[no-untyped-def]
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
    from aiohttp import web

    from pomogi.runtime import build_runtime

    settings.require("telegram_bot_token", "telegram_webhook_secret", "public_base_url", "database_url")
    runtime = build_runtime(settings)
    service = BotService(
        runtime.repo, runtime.prayers, settings.admin_user_ids, provider_status=runtime.router.status
    )
    bot = Bot(settings.telegram_bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher(service)

    async def on_startup(bot: Bot) -> None:
        from datetime import datetime, timezone

        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        runtime.router.apply_usage(await runtime.repo.usage_today(day))
        await bot.set_webhook(
            f"{settings.public_base_url}{WEBHOOK_PATH}",
            secret_token=settings.telegram_webhook_secret,
            allowed_updates=["message", "callback_query"],
        )
        log.info("Webhook установлен")

    async def on_shutdown(bot: Bot) -> None:
        await runtime.close()

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    app = web.Application()

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    app.router.add_get("/healthz", health)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=settings.telegram_webhook_secret).register(
        app, path=WEBHOOK_PATH
    )
    setup_application(app, dp, bot=bot)
    return app


def _run_polling(settings: Settings) -> None:
    """Запуск бота в режиме long-polling (без вебхука, без обязательных env var кромe токена)."""
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    if not settings.telegram_bot_token:
        log.error("Не задан TELEGRAM_BOT_TOKEN. Установите переменную окружения и перезапустите бота.")
        return

    try:
        from pomogi.runtime import build_runtime

        runtime = build_runtime(settings)
    except (RuntimeError, ImportError) as exc:
        log.warning("Не удалось собрать полный runtime (%s) — используется fallback (in-memory, без LLM).", exc)
        runtime = _build_runtime_fallback(settings)

    service = BotService(
        runtime.repo, runtime.prayers, settings.admin_user_ids, provider_status=runtime.router.status
    )
    bot = Bot(settings.telegram_bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher(service)

    log.info("Бот запущен в режиме long-polling")
    try:
        asyncio.run(dp.start_polling(bot, allowed_updates=["message", "callback_query"]))
    except KeyboardInterrupt:
        log.info("Бот остановлен пользователем")
    finally:
        try:
            asyncio.run(runtime.close())
        except Exception:  # noqa: BLE001
            log.exception("Ошибка при закрытии runtime")


def _run_webhook(settings: Settings) -> None:
    """Запуск в режиме вебхука (продакшен). Требует все обязательные env var."""
    from aiohttp import web

    settings.require("telegram_bot_token", "telegram_webhook_secret", "public_base_url", "database_url")
    port = int(os.environ.get("PORT", "8080"))
    web.run_app(create_app(settings), host="0.0.0.0", port=port)  # noqa: S104 - за прокси хостинга


def main() -> None:
    parser = argparse.ArgumentParser(description="Telegram-бот ПОМОГИ")
    parser.add_argument(
        "--polling",
        action="store_true",
        help="Режим long-polling (без вебхука; требует только TELEGRAM_BOT_TOKEN)",
    )
    args = parser.parse_args()

    polling = args.polling or os.environ.get("POLLING", "").lower() in ("1", "true", "yes", "on")

    settings = Settings.from_env()
    setup_logging(settings.log_level)

    if polling:
        _run_polling(settings)
    else:
        _run_webhook(settings)


if __name__ == "__main__":
    main()
