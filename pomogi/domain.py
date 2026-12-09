"""Доменные модели: перечисления, схема ответа LLM и проверенные факты."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class EventType(str, Enum):
    NATURAL = "natural"  # природные катастрофы
    TECHNOGENIC = "technogenic"  # техногенные аварии
    MASS_ACCIDENT = "mass_accident"  # массовые несчастные случаи


EVENT_TYPE_RU = {
    EventType.NATURAL: "природная катастрофа",
    EventType.TECHNOGENIC: "техногенная авария",
    EventType.MASS_ACCIDENT: "массовый несчастный случай",
}


class Metric(str, Enum):
    DEAD = "dead"
    INJURED = "injured"
    MISSING = "missing"


class FactStatus(str, Enum):
    VERIFIED = "verified"  # все независимые источники сходятся
    CONFLICTING = "conflicting"  # источники называют разные числа — одно не выбираем


# ---------- Схема ответа LLM (недоверенный вывод, проверяется валидатором) ----------


class _Loose(BaseModel):
    model_config = ConfigDict(extra="ignore")


class CountClaim(_Loose):
    value: int | None = Field(default=None, ge=0, le=10_000_000)
    evidence_quote: str | None = Field(default=None, max_length=600)


class FlagClaim(_Loose):
    value: bool = False
    evidence_quote: str | None = Field(default=None, max_length=600)


class ExtractionResult(_Loose):
    is_relevant: bool
    event_type: EventType | None = None
    title: str | None = Field(default=None, max_length=300)
    country: str | None = Field(default=None, max_length=80)
    city: str | None = Field(default=None, max_length=80)
    event_date: date | None = None
    summary: str | None = Field(default=None, max_length=800)
    dead: CountClaim = Field(default_factory=CountClaim)
    injured: CountClaim = Field(default_factory=CountClaim)
    missing: CountClaim = Field(default_factory=CountClaim)
    rescue_operation: FlagClaim = Field(default_factory=FlagClaim)


# ---------- Результат программной проверки ----------


@dataclass(frozen=True)
class ValidatedFact:
    metric: Metric
    value: int
    quote: str
    source_url: str
    source_key: str  # домен источника (для подсчёта независимости)
    published_at: datetime


@dataclass
class ValidatedExtraction:
    relevant: bool
    reason: str = ""
    event_type: EventType | None = None
    title: str | None = None
    country: str | None = None
    city: str | None = None
    event_date: date | None = None
    summary: str | None = None
    facts: dict[Metric, ValidatedFact] = field(default_factory=dict)
    rescue_confirmed: bool = False
    rescue_quote: str | None = None
    rejected: list[str] = field(default_factory=list)  # что отбросил валидатор и почему


# ---------- Карточка события (только из проверенных данных БД) ----------


@dataclass(frozen=True)
class FactState:
    metric: Metric
    status: FactStatus
    value: int | None  # None при конфликте
    candidates: tuple[int, ...]  # все значения, названные независимыми источниками

    @property
    def confirmed_positive(self) -> bool:
        """Достоверно известно, что категория непуста (даже если точное число спорно)."""
        return bool(self.candidates) and min(self.candidates) > 0


@dataclass(frozen=True)
class EventCard:
    event_id: int
    title: str
    event_type: EventType
    country: str | None
    city: str | None
    event_date: date | None
    published_at: datetime
    summary: str | None
    facts: dict[Metric, FactState]
    rescue_confirmed: bool
    source_name: str
    source_url: str
    corroborating_sources: int

    def place(self) -> str | None:
        parts = [p for p in (self.city, self.country) if p]
        return ", ".join(parts) if parts else None

    def state(self, metric: Metric) -> FactState | None:
        return self.facts.get(metric)
