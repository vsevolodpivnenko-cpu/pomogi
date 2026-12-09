"""Точка входа фоновых задач: `python -m pomogi.jobs run | export | status`.

Запускается по расписанию (GitHub Actions). Повторный/параллельный запуск безопасен: блокировка в ProcessingJob.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime, timezone

from pomogi.config import Settings
from pomogi.logging_setup import setup_logging

log = logging.getLogger(__name__)


async def _run() -> int:
    from pomogi.collector.fetcher import HttpxFeedFetcher
    from pomogi.pipeline import Pipeline
    from pomogi.runtime import build_runtime

    settings = Settings.from_env()
    settings.require("database_url")
    rt = build_runtime(settings)
    fetcher = HttpxFeedFetcher()
    try:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rt.router.apply_usage(await rt.repo.usage_today(day))
        report = await Pipeline(rt.repo, rt.router, fetcher, settings).run()
        log.info("Итог запуска: %s", report)
        print(json.dumps(report.__dict__, ensure_ascii=False, default=str, indent=2))
        # Недоступность LLM/части источников — штатная ситуация (задача отложена), а не сбой запуска
        return 0
    finally:
        await fetcher.aclose()
        await rt.close()


async def _export(path: str) -> int:
    """Выгрузка событий и фактов в JSON — «ручной бэкап» (на Neon Free нет расписанных бэкапов)."""
    from sqlalchemy import select

    from pomogi.storage import sql_models as m
    from pomogi.storage.sql_repo import make_session_factory

    settings = Settings.from_env()
    settings.require("database_url")
    sf, dispose = make_session_factory(settings.database_url)
    try:
        async with sf() as s:
            events = [
                {c.name: getattr(e, c.name) for c in m.DisasterEvent.__table__.columns}
                for e in await s.scalars(select(m.DisasterEvent))
            ]
            facts = [
                {c.name: getattr(f, c.name) for c in m.EventFact.__table__.columns}
                for f in await s.scalars(select(m.EventFact))
            ]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"events": events, "facts": facts}, fh, ensure_ascii=False, default=str, indent=1)
        print(f"Выгружено событий: {len(events)}, фактов: {len(facts)} → {path}")
        return 0
    finally:
        await dispose()


async def _status() -> int:
    from pomogi.runtime import build_runtime

    settings = Settings.from_env()
    rt = build_runtime(settings)
    try:
        print(json.dumps(await rt.repo.stats(), ensure_ascii=False))
        print(json.dumps(rt.router.status(), ensure_ascii=False, default=str))
        return 0
    finally:
        await rt.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pomogi.jobs")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="сбор и анализ новостей")
    ex = sub.add_parser("export", help="выгрузка БД в JSON")
    ex.add_argument("--out", default="backups/pomogi-export.json")
    sub.add_parser("status", help="счётчики и состояние LLM-провайдеров")
    args = parser.parse_args(argv)
    setup_logging(Settings.from_env().log_level)
    if args.cmd == "run":
        return asyncio.run(_run())
    if args.cmd == "export":
        return asyncio.run(_export(args.out))
    return asyncio.run(_status())


if __name__ == "__main__":
    sys.exit(main())
