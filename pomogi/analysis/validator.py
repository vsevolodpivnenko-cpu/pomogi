"""Программная проверка вывода LLM. LLM — не источник фактов.

Правила для каждого числа:
1. Цитата дословно присутствует в тексте статьи (после нормализации пробелов/регистра/кавычек).
2. Число присутствует внутри цитаты (цифрами или английским словом).
3. Ближайшее к числу слово-признак соответствует категории (погибшие / пострадавшие / пропавшие).
Не подтверждённое значение отбрасывается и остаётся неизвестным (не 0).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta

from pomogi.domain import (
    CountClaim,
    ExtractionResult,
    Metric,
    ValidatedExtraction,
    ValidatedFact,
)

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": 100,
}  # fmt: skip

_KEYWORDS: dict[Metric, re.Pattern[str]] = {
    Metric.DEAD: re.compile(
        r"(?i)\b(kill\w*|dead|death\w*|died|die|dies|fatalit\w*|perish\w*|drown\w*|lives lost|lost their lives|bodies)\b"
    ),
    Metric.INJURED: re.compile(r"(?i)\b(injur\w*|wound\w*|hurt|hospitali[sz]ed|casualt\w*)\b"),
    Metric.MISSING: re.compile(r"(?i)\b(missing|unaccounted|disappear\w*|still trapped|trapped)\b"),
}

_RESCUE_RE = re.compile(
    r"(?i)\b(rescue\w*|rescuer\w*|firefighter\w*|search and|emergency crews|emergency services|"
    r"first responders?|search teams?|paramedic\w*)\b"
)

# Тематические стоп-слова: военные, криминальные, политические темы (запасной фильтр поверх LLM)
_EXCLUDE_RE = re.compile(
    r"(?i)\b(airstrikes?|air strikes?|missiles?|shelling|shelled|drone strikes?|ceasefire|cease-fire|"
    r"war|invasion|troops|military offensive|massacre|shooting|shot dead|gunmen|gunman|stabbing|stabbed|"
    r"murder\w*|homicide|terror\w*|hostages?|election\w*|coup|protesters?|riot\w*|"
    r"обстрел\w*|ракетн\w*|теракт\w*|убийств\w*)\b"
)

MAX_QUOTE_LEN = 450
MIN_QUOTE_LEN = 12


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = (
        text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
        .replace("–", "-").replace("—", "-").replace(" ", " ")
    )  # fmt: skip
    return re.sub(r"\s+", " ", text).strip()


_NUM_TOKEN = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+)(?![\w])")


def _number_positions(text: str) -> list[tuple[int, int]]:
    """Список (значение, позиция) всех чисел в тексте: цифры и английские слова-числительные."""
    found: list[tuple[int, int]] = []
    for m in _NUM_TOKEN.finditer(text):
        found.append((int(m.group(1).replace(",", "")), m.start()))
    low = text.lower()
    tokens = list(re.finditer(r"[a-z]+(?:-[a-z]+)?", low))
    for i, t in enumerate(tokens):
        word = t.group(0)
        parts = word.split("-")
        if len(parts) == 2 and parts[0] in _WORD_NUMBERS and parts[1] in _WORD_NUMBERS:
            if _WORD_NUMBERS[parts[0]] >= 20 and _WORD_NUMBERS[parts[1]] < 10:
                found.append((_WORD_NUMBERS[parts[0]] + _WORD_NUMBERS[parts[1]], t.start()))
                continue
        if word in _WORD_NUMBERS and word != "hundred":
            # «a hundred» / «one hundred» обрабатываем отдельно
            nxt = tokens[i + 1].group(0) if i + 1 < len(tokens) else ""
            if nxt == "hundred":
                found.append((_WORD_NUMBERS[word] * 100, t.start()))
            else:
                found.append((_WORD_NUMBERS[word], t.start()))
    return found


def _closest_metric(quote: str, pos: int) -> Metric | None:
    """К какой категории относится число: ближайшее слово-признак в окне вокруг числа."""
    best: tuple[int, Metric] | None = None
    for metric, rx in _KEYWORDS.items():
        for m in rx.finditer(quote):
            dist = min(abs(m.start() - pos), abs(m.end() - pos))
            if dist <= 70 and (best is None or dist < best[0]):
                best = (dist, metric)
    return best[1] if best else None


def verify_count(claim: CountClaim, metric: Metric, article_text: str) -> tuple[int | None, str, str | None]:
    """Возвращает (значение|None, нормализованная цитата|'', причина отказа|None)."""
    if claim.value is None:
        return None, "", None  # модель честно сказала «неизвестно»
    quote = (claim.evidence_quote or "").strip()
    if not quote:
        return None, "", f"{metric.value}: нет подтверждающей цитаты"
    if not (MIN_QUOTE_LEN <= len(quote) <= MAX_QUOTE_LEN):
        return None, "", f"{metric.value}: цитата неподходящей длины"
    if normalize(quote) not in normalize(article_text):
        return None, "", f"{metric.value}: цитаты нет в тексте статьи"
    positions = [p for v, p in _number_positions(quote) if v == claim.value]
    if not positions:
        return None, "", f"{metric.value}: число {claim.value} отсутствует в цитате"
    if not any(_closest_metric(quote, p) == metric for p in positions):
        return None, "", f"{metric.value}: число в цитате относится к другой категории"
    return claim.value, quote, None


def validate_extraction(
    result: ExtractionResult,
    *,
    article_text: str,
    article_title: str,
    source_url: str,
    source_key: str,
    published_at: datetime,
    today: date | None = None,
    max_age_days: int = 14,
) -> ValidatedExtraction:
    today = today or datetime.now().date()
    out = ValidatedExtraction(relevant=False)

    if not result.is_relevant:
        out.reason = "модель: не подходит по теме"
        return out
    if result.event_type is None:
        out.reason = "нет типа события"
        return out
    if not (result.title or "").strip():
        out.reason = "нет названия события"
        return out

    haystack = f"{article_title}\n{article_text}"
    if _EXCLUDE_RE.search(f"{result.title}\n{result.summary or ''}\n{article_title}"):
        out.reason = "исключено стоп-словами (война/криминал/политика)"
        return out

    body_norm = normalize(haystack)

    # Дата происшествия: не в будущем, не слишком старая, не позже публикации
    event_date = result.event_date
    if event_date is not None:
        if event_date > today + timedelta(days=1):
            out.rejected.append("event_date: дата в будущем")
            event_date = None
        elif event_date < today - timedelta(days=max_age_days):
            out.reason = "событие слишком старое"
            return out
        elif event_date > published_at.date() + timedelta(days=1):
            out.rejected.append("event_date: позже даты публикации")
            event_date = None
    elif published_at.date() < today - timedelta(days=max_age_days):
        out.reason = "публикация слишком старая"
        return out

    # География: оставляем только то, что реально встречается в тексте
    def keep_geo(value: str | None, name: str) -> str | None:
        if not value or not value.strip():
            return None
        if normalize(value) in body_norm:
            return value.strip()
        out.rejected.append(f"{name}: «{value}» не найдено в тексте")
        return None

    out.country = keep_geo(result.country, "country")
    out.city = keep_geo(result.city, "city")

    out.relevant = True
    out.event_type = result.event_type
    out.title = (result.title or "").strip()[:200]
    out.summary = (result.summary or "").strip() or None
    out.event_date = event_date

    for metric, claim in (
        (Metric.DEAD, result.dead),
        (Metric.INJURED, result.injured),
        (Metric.MISSING, result.missing),
    ):
        value, quote, reason = verify_count(claim, metric, haystack)
        if reason:
            out.rejected.append(reason)
        elif value is not None:
            out.facts[metric] = ValidatedFact(
                metric=metric, value=value, quote=quote, source_url=source_url,
                source_key=source_key, published_at=published_at,
            )  # fmt: skip

    if result.rescue_operation.value:
        q = (result.rescue_operation.evidence_quote or "").strip()
        if q and MIN_QUOTE_LEN <= len(q) <= MAX_QUOTE_LEN and normalize(q) in body_norm and _RESCUE_RE.search(q):
            out.rescue_confirmed = True
            out.rescue_quote = q
        else:
            out.rejected.append("rescue_operation: не подтверждено цитатой")

    return out
