"""Общие типы LLM-слоя. Приложение не зависит от конкретного поставщика."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class LLMError(Exception):
    """Базовая ошибка LLM-слоя."""


class RateLimited(LLMError):
    """429: превышен минутный/секундный лимит."""

    def __init__(self, message: str = "rate limited", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExhausted(LLMError):
    """Исчерпана суточная/месячная бесплатная квота."""


class AuthError(LLMError):
    """Неверный/отозванный ключ или нет доступа."""


class ProviderUnavailable(LLMError):
    """Сеть, таймаут, 5xx."""


class InvalidResponse(LLMError):
    """Ответ получен, но непригоден (не JSON, не проходит схему, заблокирован фильтром)."""


class AllProvidersUnavailable(LLMError):
    """Ни один провайдер не смог выполнить запрос; операцию нужно отложить."""

    def __init__(
        self,
        message: str = "ни один провайдер не доступен",
        provider_errors: list[tuple[str, str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        # Каждая запись: (имя провайдера, категория ошибки, деталь)
        # категории: "quota", "rate_limit", "auth", "unavailable", "invalid", "disabled"
        self.provider_errors: list[tuple[str, str, str]] = provider_errors or []


@dataclass(frozen=True)
class LLMRequest:
    system: str
    user: str
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.2
    max_tokens: int = 1024


class LLMProvider(Protocol):
    name: str

    async def generate(self, request: LLMRequest) -> str: ...


@dataclass(frozen=True)
class HttpResult:
    status: int
    data: Any  # разобранный JSON или None
    headers: dict[str, str]
    text: str


class HttpClient(Protocol):
    async def post_json(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> HttpResult: ...
