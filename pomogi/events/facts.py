"""Слияние проверенных фактов по событию, обнаружение противоречий и история изменений.

Правила:
* от каждого независимого источника (домена) берётся его последнее по времени значение;
* если все источники сходятся — статус VERIFIED и значение известно;
* если названы разные числа — CONFLICTING: произвольное число НЕ выбирается, значение = None;
* изменение значения у того же источника (число жертв выросло) пишется в историю.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pomogi.domain import FactState, FactStatus, Metric, ValidatedFact


@dataclass(frozen=True)
class FactChange:
    metric: Metric
    old_value: int | None
    new_value: int
    source_key: str
    changed_at: datetime
    source_url: str


def resolve(metric: Metric, facts: list[ValidatedFact]) -> FactState | None:
    """Определяет состояние метрики по всем фактам события (None — ничего не известно)."""
    mine = [f for f in facts if f.metric == metric]
    if not mine:
        return None
    latest: dict[str, ValidatedFact] = {}
    for f in sorted(mine, key=lambda x: x.published_at):
        latest[f.source_key] = f
    values = sorted({f.value for f in latest.values()})
    if len(values) == 1:
        return FactState(metric, FactStatus.VERIFIED, values[0], tuple(values))
    return FactState(metric, FactStatus.CONFLICTING, None, tuple(values))


def independent_sources(facts: list[ValidatedFact]) -> int:
    return len({f.source_key for f in facts})


def detect_change(existing: list[ValidatedFact], new: ValidatedFact) -> FactChange | None:
    """Если этот же источник раньше называл другое число — возвращает запись для истории."""
    prev = [f for f in existing if f.metric == new.metric and f.source_key == new.source_key]
    if not prev:
        return None
    last = max(prev, key=lambda f: f.published_at)
    if new.published_at <= last.published_at or last.value == new.value:
        return None
    return FactChange(new.metric, last.value, new.value, new.source_key, new.published_at, new.source_url)
