"""Объединение публикаций об одном событии (без LLM, детерминированно)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

from pomogi.domain import EventType

_STOP = {
    "the", "and", "for", "with", "after", "from", "into", "over", "near", "that", "this", "has", "have",
    "was", "were", "are", "his", "her", "its", "new", "says", "say", "said", "least", "more", "than",
    "killed", "dead", "dies", "died", "injured", "missing", "people", "death", "toll", "rises", "rise",
    "hits", "hit", "strikes", "struck", "report", "reports", "latest", "live", "news",
}  # fmt: skip

TITLE_ONLY_THRESHOLD = 0.6
GEO_THRESHOLD = 0.4
MAX_DATE_GAP_DAYS = 3


@dataclass(frozen=True)
class EventSignature:
    event_type: EventType
    title: str
    country: str | None = None
    city: str | None = None
    event_date: date | None = None


def _norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"[^\w\s]", " ", s).strip()


def _tokens(title: str) -> set[str]:
    return {t for t in _norm(title).split() if len(t) >= 3 and t not in _STOP and not t.isdigit()}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def similarity(a: EventSignature, b: EventSignature) -> float:
    """0..1; 0 означает, что события заведомо разные (разные тип/страна/дата)."""
    if a.event_type != b.event_type:
        return 0.0
    ca, cb = _norm(a.country), _norm(b.country)
    if ca and cb and ca != cb:
        return 0.0
    if a.event_date and b.event_date and abs((a.event_date - b.event_date).days) > MAX_DATE_GAP_DAYS:
        return 0.0
    cia, cib = _norm(a.city), _norm(b.city)
    if cia and cib and cia != cib:
        return 0.0  # разные города одной страны — разные события

    title_sim = _jaccard(_tokens(a.title), _tokens(b.title))
    score = 0.6 * title_sim
    if ca and cb:
        score += 0.15
    if cia and cib:
        score += 0.15
    if a.event_date and b.event_date and abs((a.event_date - b.event_date).days) <= 1:
        score += 0.1
    return min(score, 1.0)


def is_same_event(a: EventSignature, b: EventSignature) -> bool:
    score = similarity(a, b)
    if score == 0.0:
        return False
    anchored = bool(_norm(a.country) and _norm(b.country)) or bool(_norm(a.city) and _norm(b.city))
    title_sim = _jaccard(_tokens(a.title), _tokens(b.title))
    if anchored:
        return score >= GEO_THRESHOLD and title_sim > 0.0
    return title_sim >= TITLE_ONLY_THRESHOLD


def find_match(sig: EventSignature, candidates: list[tuple[int, EventSignature]]) -> int | None:
    """Выбирает наиболее похожее событие среди кандидатов или None."""
    best: tuple[float, int] | None = None
    for event_id, other in candidates:
        if is_same_event(sig, other):
            s = similarity(sig, other)
            if best is None or s > best[0]:
                best = (s, event_id)
    return best[1] if best else None


def content_fingerprint(text: str) -> str:
    """Отпечаток текста для выявления перепечаток (одинаковое начало статьи у разных изданий)."""
    import hashlib

    norm = re.sub(r"\W+", " ", unicodedata.normalize("NFKC", text).lower()).strip()
    return hashlib.sha256(norm[:600].encode()).hexdigest()[:32]
