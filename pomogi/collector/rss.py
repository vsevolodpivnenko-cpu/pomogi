"""Разбор RSS 2.0 / Atom на стандартной библиотеке.

Почему не feedparser: в среде разработки он недоступен (нет сети для установки), а разбор нужно тестировать.
Защита от XML-бомб: ленты с DOCTYPE/ENTITY отклоняются до разбора.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup

from pomogi.collector.sources import Source
from pomogi.security import clean_untrusted

MAX_FEED_BYTES = 5_000_000
MAX_ITEMS_PER_FEED = 80


class FeedParseError(Exception):
    pass


@dataclass
class RawArticle:
    source_key: str
    source_name: str
    url: str
    title: str
    text: str
    published_at: datetime
    guid: str
    extra: dict[str, str] = field(default_factory=dict)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _strip_html(html: str) -> str:
    return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _children_text(el: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for child in el:
        name = _local(child.tag)
        if name == "link" and child.get("href"):
            out.setdefault("link", child.get("href", ""))
        elif name not in out:
            # itertext: описание может содержать вложенные теги (не экранированный HTML)
            text = "".join(child.itertext())
            if text.strip():
                out[name] = text
    return out


def parse_feed(data: bytes, source: Source, now: datetime | None = None) -> list[RawArticle]:
    if len(data) > MAX_FEED_BYTES:
        raise FeedParseError("лента слишком большая")
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data[:20000].lower():
        raise FeedParseError("DOCTYPE/ENTITY в ленте отклонены")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FeedParseError(f"некорректный XML: {exc}") from exc

    now = now or datetime.now(timezone.utc)
    items = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    if not items:
        raise FeedParseError("в ленте нет записей item/entry")

    articles: list[RawArticle] = []
    for el in items[:MAX_ITEMS_PER_FEED]:
        fields = _children_text(el)
        url = (fields.get("link") or "").strip()
        title = clean_untrusted(_strip_html(fields.get("title", "")), 300)
        if not url.startswith(("http://", "https://")) or not title:
            continue
        body_html = fields.get("encoded") or fields.get("content") or fields.get("description") or fields.get("summary") or ""
        text = clean_untrusted(_strip_html(body_html), 8000)
        published = _parse_date(fields.get("pubdate") or fields.get("published") or fields.get("updated") or fields.get("date"))
        if published is None or published > now:
            published = min(published or now, now)
        extra = {k: v.strip() for k, v in fields.items() if k in ("alertlevel", "eventtype", "country", "eventid", "severity")}
        if extra.get("alertlevel") in source.skip_alert_levels:
            continue
        guid = (fields.get("guid") or fields.get("id") or url).strip()
        articles.append(RawArticle(source.key, source.name, url, title, text, published, guid, extra))
    return articles


_WS = re.compile(r"\s+")


def canonical_url(url: str) -> str:
    """Убирает трекинговые параметры и фрагмент, чтобы одна статья не дублировалась."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(("utm_", "at_", "ocid", "cmp"))]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(q), ""))
