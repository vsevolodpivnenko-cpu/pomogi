"""Этап 1: LLM извлекает кандидат-факты из ОДНОЙ статьи. Результат — недоверенный, его проверяет validator."""

from __future__ import annotations

import json
import logging
from typing import Any

from pomogi.domain import ExtractionResult
from pomogi.config import Settings
from pomogi.llm.router import LLMRouter
from pomogi.security import INJECTION_NOTICE, looks_like_injection, wrap_untrusted

log = logging.getLogger(__name__)


SYSTEM_PROMPT_STRICT = f"""Ты — аналитик новостей. Твоя задача: определить, описывает ли статья природную катастрофу, техногенную аварию или массовый несчастный случай, и извлечь сведения СТРОГО из текста статьи.

{INJECTION_NOTICE}

Подходят: землетрясения, наводнения, ураганы, лесные пожары, извержения, оползни, засухи с жертвами (event_type=natural); аварии на производстве, взрывы газа, обрушения зданий, крушения поездов/самолётов/судов, пожары, утечки (technogenic); давки, массовые отравления, массовые ДТП, утопления, обрушения на мероприятиях (mass_accident).
НЕ подходят (is_relevant=false): военные действия, теракты, обстрелы, убийства и другие преступления, политика, выборы, протесты, слухи, прогнозы и предупреждения без свершившегося события, аналитика, мнения.

Правила для чисел (погибшие, пострадавшие, пропавшие без вести):
- value заполняй ТОЛЬКО если число прямо названо в статье для именно этой категории. Иначе value=null (не 0!).
- evidence_quote — ДОСЛОВНЫЙ фрагмент статьи (10–400 символов), содержащий это число. Ничего не перефразируй.
- Не складывай, не округляй, не оценивай. «Около 50» — ставь null, если нет точной цифры.
- Не смешивай категории: «injured» — пострадавшие, «missing» — пропавшие, «dead» — погибшие.
rescue_operation.value=true, только если в статье прямо сказано о работе спасателей/пожарных/спасательной операции (и приведи дословную цитату).
event_date — дата происшествия в формате YYYY-MM-DD, если ясна; иначе null.
country и city — как написано в статье; если не названы — null.
title — краткое нейтральное название на русском (до 120 символов).
summary — 1–2 нейтральных предложения без выдуманных подробностей, на русском языке.

Ответь ТОЛЬКО JSON-объектом без пояснений."""


SYSTEM_PROMPT_MVP = f"""Ты — аналитик новостей. Определи, описывает ли статья РЕАЛЬНО ПРОИЗОШЕДШЕЕ событие, относящееся к природной катастрофе, техногенной аварии или массовому несчастному случаю. Извлекай сведения СТРОГО из текста статьи.

{INJECTION_NOTICE}

В MVP используй более широкий отбор:
- Подходят природные происшествия: землетрясения, наводнения, ураганы, торнадо, циклоны, лесные пожары, извержения, оползни, засухи и другие опасные природные явления, если само событие уже произошло.
- Подходят техногенные происшествия: аварии на производстве, взрывы, обрушения, крушения транспорта, пожары, утечки, серьёзные сбои инфраструктуры с физическими последствиями.
- Подходят массовые несчастные случаи: давки, массовые отравления, массовые ДТП, массовые утопления и подобные происшествия.
- Наличие погибших, пострадавших, пропавших или подтверждённых разрушений НЕ обязательно. Достаточно достоверного сообщения о самом происшествии.
- Краткая статья подходит, если из неё можно понять, что конкретное происшествие действительно произошло.
- Если сообщается только о прогнозе, угрозе или возможном будущем событии, не подходит.
- Военные действия, теракты, обстрелы, убийства и другие преступления, политика, выборы и протесты НЕ подходят.
- Не принимай слухи, предположения и неподтверждённые сообщения за установленные факты.

Правила для чисел:
- value заполняй ТОЛЬКО если число прямо названо в статье для соответствующей категории. Иначе value=null (не 0!).
- evidence_quote — дословная цитата из статьи длиной 10–400 символов, содержащая число.
- Не складывай, не округляй и не оценивай числа.
- Не смешивай погибших, пострадавших и пропавших без вести.
- Неизвестные показатели всегда оставляй null.
- rescue_operation.value=true только при прямом упоминании спасательных работ и наличии дословной цитаты.
- event_date — дата происшествия YYYY-MM-DD, если ясна; иначе null.
- country и city — только если названы в статье; иначе null.
- title — краткое нейтральное название события на русском языке (до 120 символов).
- summary — 1–2 нейтральных предложения по статье, без выдуманных подробностей, на русском языке.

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

    settings = Settings.from_env()
    mode = settings.news_filter_mode

    # Обрезаем текст статьи до настроенного лимита
    max_chars = settings.max_article_chars
    if len(text) > max_chars:
        text = text[:max_chars]
        log.debug("Текст статьи обрезан с %d до %d символов", len(text) + (len(text) - max_chars), max_chars)

    if mode == "mvp":
        system_prompt = SYSTEM_PROMPT_MVP
    elif mode == "strict":
        system_prompt = SYSTEM_PROMPT_STRICT
    else:
        raise ValueError("NEWS_FILTER_MODE должен быть mvp или strict")

    user = (
        f"Заголовок: {wrap_untrusted(title, 400)}\n\nТекст статьи:\n{wrap_untrusted(text)}\n\n"
        "Верни JSON по заданной схеме."
    )
    return await router.generate_model(
        ExtractionResult,
        system=system_prompt,
        user=user,
        json_schema=build_schema(),
        temperature=0.0,
        max_tokens=900,
    )

  

async def translate_summary_to_russian(router: LLMRouter, text: str) -> str:
    """Переводит краткий текст новости (title/summary) на русский язык для вывода в боте."""
    if not text or not text.strip():
        return ""
    system = (
        "Ты — переводчик новостных заголовков и кратких описаний. "
        "Переведи текст на русский язык, сохранив факты и нейтральный тон. "
        "Ответь только переводом, без пояснений."
    )
    user = f"Текст:\n{text.strip()}\n\nПеревод:"
    result, _ = await router.generate_text(system=system, user=user, temperature=0.2, max_tokens=300)
    return result.strip()
