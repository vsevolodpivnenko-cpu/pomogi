"""Список источников. Включайте только те, что реально отвечают; недоступные отключаются автоматически."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    key: str  # стабильный идентификатор (домен для подсчёта независимости)
    name: str
    url: str
    enabled: bool = True
    skip_alert_levels: tuple[str, ...] = ()  # для GDACS: пропускать «Green»
    verified_live: bool = False  # проверен ли адрес живым запросом при разработке


SOURCES: tuple[Source, ...] = (
    # GDACS: официальная система оповещений ООН/ЕС. 8.12.2026 WebFetch получил только 302-редирект на www.gdacs.org
    # и зациклился (https→http→https) — содержимое ленты НЕ подтверждено. Наш загрузчик следует редиректам (до 3).
    Source("gdacs.org", "GDACS", "https://gdacs.org/xml/rss_7d.xml", skip_alert_levels=("Green",)),
    # Адреса BBC и Guardian перечислены в каталоге feeder.co (проверено 8.12.2026); сами ленты живьём не открывались.
    Source("bbc.co.uk", "BBC News — World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    Source("bbc.co.uk", "BBC News — Science & Environment", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"),
    Source("theguardian.com", "The Guardian — World", "https://www.theguardian.com/world/rss"),
    Source("theguardian.com", "The Guardian — Environment", "https://www.theguardian.com/uk/environment/rss"),
    # Африка
    Source("news24.com", "News24 — Africa", "https://www.news24.com/rss"),
    Source("aljazeera.com", "Al Jazeera — Africa", "https://www.aljazeera.com/xml/rss/all.xml"),
    # Южная Америка
    Source("mercopress.com", "MercoPress", "https://en.mercopress.com/rss"),
    Source("bbc.co.uk", "BBC News — Latin America", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml"),
    # Азия
    Source("channelnewsasia.com", "Channel NewsAsia", "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    Source("bbc.co.uk", "BBC News — Asia", "https://feeds.bbci.co.uk/news/world/asia/rss.xml"),
    # Австралия
    Source("abc.net.au", "ABC News Australia", "https://www.abc.net.au/news/feed/2942460/rss.xml"),
    Source("sbs.com.au", "SBS News", "https://www.sbs.com.au/news/feed"),
    # Reuters (RSS закрыт в 2019) и AP (RSS не работает с 2024, robots.txt просит не ходить) — не используются.
    # CNBC — бизнес-новости, по теме не подходит.
)  # fmt: skip

MAX_CONSECUTIVE_FAILURES = 5  # после этого источник отключается до ручного включения
