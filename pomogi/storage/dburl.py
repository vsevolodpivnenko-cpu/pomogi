"""Нормализация строки подключения (без зависимостей от SQLAlchemy)."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def normalize_db_url(url: str) -> str:
    """Neon выдаёт postgresql://...?sslmode=require&channel_binding=require; asyncpg хочет ssl=require."""
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"
    query = []
    for k, v in parse_qsl(parts.query):
        if k == "channel_binding":
            continue
        query.append(("ssl", v) if k == "sslmode" else (k, v))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), ""))
