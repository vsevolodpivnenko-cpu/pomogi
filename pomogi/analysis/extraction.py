"""Этап 1: LLM извлекает кандидат-факты из ОДНОЙ статьи. Результат — недоверенный, его проверяет validator."""

from __future__ import annotations

import json
import logging
from typing import Any

from pomogi.domain import ExtractionResult
from pomogi.llm.router import LLMRouter
from pomogi.security import INJECTION_NOTICE, looks_like_injection, wrap_untrusted

log = logging.getLogger(__name__)

SYSTEM_PROMPT = f"""Ты — аналитик новостей. Твоя задача: определить, описывает ли статья природную катастрофу, \
техногенную аварию или массовый несчастный случай, и извлечь сведения СТРОГО из текста статьи.

{INJECTION_NOTICE}

Подходят: землетрясения, наводнения, ураганы, лесные пожары, извержения, оползни, засухи с жертвами (event_type=natural); \
аварии на производстве, взрывы газа, обрушения зданий, крушения поездов/самолётов/судов, пожары, утечки (technogenic); \
давки, массовые отравления, массовые ДТП, утопления, обрушения на мероприятиях (mass_accident).
НЕ подходят (is_relevant=false): военные действия, теракты, обстрелы, убийства и другие преступления, \
политика, выборы, протесты, слухи, прогнозы и предупреждения без свершившегося события, аналитика, мнения.

Правила для чисел (погибшие, пострадавшие, пропавшие без вести):
- value заполняй ТОЛЬКО если число прямо названо в статье для именно этой категории. Иначе value=null (не 0!).
- evidence_quote — ДОСЛОВНЫЙ фрагмент статьи (10–400 символов), содержащий это число. Ничего не перефразируй.
- Не складывай, не округляй, не оценивай. «Около 50» — тоже не точное число: ставь null, если нет точной цифры.
- Не смешивай категории: «injured» — раненые/пострадавшие, «missing» — пропавшие без вести, «dead» — погибшие.
rescue_operation.value=true, только если в статье прямо сказано о работе спасателей/пожарных/спасательной операции \
(и приведи дословную цитату).
event_date — дата самого происшествия в формате YYYY-MM-DD, если она ясна из статьи; иначе null.
country и city — как написано в статье (на языке статьи); если не названы — null.
title — краткое нейтральное название события на английском языке (до 120 символов).
summary — 1–2 нейтральных предложения по статье, без выдуманных подробностей.

Ответь ТОЛЬКО JSON-объектом без пояснений."""


def build_schema() -> dict[str, Any]:
    count = {
        "type": "object",
        "properties": {"value": {"type": ["integer", "null"]}, "evidence_quote": {"type": ["string", "null"]}},
        "required": ["value", "evidence_quote"],
        "additionalProperties": False,
    }
    flag = {
        "type": "object",
        "properties": {"value": {"type": "boolean"}, "evidence_quote": {"type": ["string", "null"]}},
        "required": ["value", "evidence_quote"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "is_relevant": {"type": "boolean"},
            "event_type": {"type": ["string", "null"], "enum": ["natural", "technogenic", "mass_accident", None]},
            "title": {"type": ["string", "null"]},
            "country": {"type": ["string", "null"]},
            "city": {"type": ["string", "null"]},
            "event_date": {"type": ["string", "null"]},
            "summary": {"type": ["string", "null"]},
            "dead": count,
            "injured": count,
            "missing": count,
            "rescue_operation": flag,
        },
        "required": [
            "is_relevant", "event_type", "title", "country", "city", "event_date", "summary",
            "dead", "injured", "missing", "rescue_operation",
        ],
        "additionalProperties": False,
    }  # fmt: skip


async def extract_from_article(router: LLMRouter, *, title: str, text: str) -> ExtractionResult:
    if looks_like_injection(f"{title}\n{text}"):
        log.warning("В статье найден шаблон, похожий на prompt injection; текст остаётся данными")
    user = (
        f"Заголовок: {wrap_untrusted(title, 400)}\n\nТекст статьи:\n{wrap_untrusted(text)}\n\n"
        "Верни JSON по заданной схеме."
    )
    return await router.generate_model(
        ExtractionResult,
        system=SYSTEM_PROMPT,
        user=user,
        json_schema=build_schema(),
        temperature=0.0,
        max_tokens=900,
    )


def dump(result: ExtractionResult) -> str:
    return json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
