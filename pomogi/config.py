"""Конфигурация из переменных окружения. Секреты нигде не логируются."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from pydantic import BaseModel, Field, field_validator

_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


class Settings(BaseModel):
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    public_base_url: str = ""
    admin_user_ids: frozenset[int] = frozenset()

    database_url: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"

    news_filter_mode: str = "strict"
    max_event_age_days: int = Field(default=14, ge=1, le=365)
    max_articles_per_run: int = Field(default=100, ge=1, le=200)
    pregenerate_prayers: bool = True
    pregenerate_delay_seconds: int = Field(default=12, ge=0, le=60)
    max_article_chars: int = Field(default=1500, ge=100, le=5000)
    llm_rate_limit_retries: int = Field(default=2, ge=0, le=5)
    llm_rate_limit_retry_delay_seconds: float = Field(default=15.0, ge=1.0, le=60.0)
    log_level: str = "INFO"

    @field_validator("telegram_webhook_secret")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        if v and not _SECRET_RE.match(v):
            raise ValueError("TELEGRAM_WEBHOOK_SECRET: допустимы только A-Z a-z 0-9 _ - (1-256 символов)")
        return v

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            # пустая переменная (например, неопределённая vars.* в GitHub Actions) = «не задано» → значение по умолчанию
            return e.get(name, "").strip() or default

        admins: set[int] = set()
        for part in get("ADMIN_USER_IDS").split(","):
            part = part.strip()
            if part.isdigit():
                admins.add(int(part))

        def num(name: str, default: int) -> int:
            raw = get(name)
            return int(raw) if raw.isdigit() else default

        def flag(name: str, default: bool) -> bool:
            raw = get(name)
            if raw == "":
                return default
            return raw.lower() not in ("0", "false", "no", "off")

        return cls(
            telegram_bot_token=get("TELEGRAM_BOT_TOKEN"),
            telegram_webhook_secret=get("TELEGRAM_WEBHOOK_SECRET"),
            public_base_url=get("PUBLIC_BASE_URL").rstrip("/"),
            admin_user_ids=frozenset(admins),
            database_url=get("DATABASE_URL"),
            gemini_api_key=get("GEMINI_API_KEY"),
            gemini_model=get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            groq_api_key=get("GROQ_API_KEY"),
            groq_model=get("GROQ_MODEL", "openai/gpt-oss-20b"),
            news_filter_mode=get("NEWS_FILTER_MODE", "strict").lower(),
            max_event_age_days=num("MAX_EVENT_AGE_DAYS", 14),
            max_articles_per_run=num("MAX_ARTICLES_PER_RUN", 25),
            pregenerate_prayers=flag("PREGENERATE_PRAYERS", True),
            pregenerate_delay_seconds=num("PREGENERATE_DELAY_SECONDS", 12),
            max_article_chars=num("MAX_ARTICLE_CHARS", 1500),
            llm_rate_limit_retries=num("LLM_RATE_LIMIT_RETRIES", 2),
            llm_rate_limit_retry_delay_seconds=float(get("LLM_RATE_LIMIT_RETRY_DELAY_SECONDS", "15.0")),
            log_level=get("LOG_LEVEL", "INFO").upper() or "INFO",
        )

    def require(self, *names: str) -> None:
        """Падает с понятной ошибкой, если обязательные настройки не заданы (значений не показывает)."""
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise RuntimeError("Не заданы переменные окружения: " + ", ".join(m.upper() for m in missing))
