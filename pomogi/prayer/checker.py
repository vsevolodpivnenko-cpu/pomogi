"""Программная проверка текста молитвы против проверенной карточки события.

Проверка консервативна: лучше отклонить подходящий текст, чем отправить молитву с выдумкой.
Богословская проверка здесь — формальная (структура, запретные утверждения); оценку по существу
она не заменяет (см. ARCHITECTURE_DECISIONS.md, раздел 4).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pomogi.domain import EVENT_TYPE_RU, EventCard, Metric

MIN_WORDS, MAX_WORDS = 100, 180


@dataclass(frozen=True)
class PrayerBrief:
    title: str
    event_type_ru: str
    place: str | None
    date_str: str | None
    has_dead: bool
    has_injured: bool
    has_missing: bool
    has_rescuers: bool
    has_mourners: bool


def build_brief(card: EventCard) -> PrayerBrief:
    def positive(metric: Metric) -> bool:
        st = card.state(metric)
        return bool(st and st.confirmed_positive)

    dead, injured, missing = positive(Metric.DEAD), positive(Metric.INJURED), positive(Metric.MISSING)
    return PrayerBrief(
        title=card.title,
        event_type_ru=EVENT_TYPE_RU[card.event_type],
        place=card.place(),
        date_str=card.event_date.strftime("%d.%m.%Y") if card.event_date else None,
        has_dead=dead,
        has_injured=injured,
        has_missing=missing,
        has_rescuers=card.rescue_confirmed,
        has_mourners=dead or missing,
    )


_DEAD = ("погиб", "усопш", "умерш", "скончал", "преставл", "покойн", "упокой", "жертв", "безвременн", "почивш")
_INJURED = ("ранен", "пострада", "увеч", "исцел", "травм", "больн", "болящ")
_MISSING = ("пропавш", "без вести", "безвест", "разыск")
_RESCUERS = ("спасател", "пожарн", "медик")
_REQUIRED = {
    "dead": ("упокой", "упокое"),
    "injured": ("исцел", "укреп", "утеш"),
    "missing": ("пропавш", "без вести"),
    "rescuers": ("спасател",),
    "mourners": ("скорб", "утеш", "родствен", "близк"),
}
_NUMBER_WORDS = {
    "два", "две", "двое", "двух", "три", "трое", "трёх", "трех", "четыре", "пять", "шесть", "семь",
    "восемь", "девять", "десять", "десятки", "десятков", "сто", "сотни", "сотен", "тысяча", "тысячи",
    "тысяч", "сорок", "пятьдесят", "миллион", "миллионы",
}  # fmt: skip
# Группы пострадавших, которых модель легко «додумывает»: в молитве о событии они запрещены всегда.
_INVENTED_GROUPS = (
    "младен", "детей", "детск", "дети", "ребён", "ребен", "женщин", "мужчин", "старц", "пассажир", "пилот",
    "туристов", "школьник", "шахтёр", "шахтер", "рабочих", "паломник", "студент",
)  # fmt: skip
_BAD_THEOLOGY = re.compile(
    r"(?i)(наказал|кара\b|карой|за грехи|по грехам|гнев божий|месть|судьба решила|"
    r"аллах|будда|карм[аы]|гороскоп|заговор|заклинан|одобрен\w* (рпц|церков|патриарх)|"
    r"утверждён\w* (рпц|церков|патриарх)|рпц)"
)
_META = re.compile(r"(?i)(нейросет|искусственн\w+ интеллект|языков\w+ модел|\bбот\b|chatgpt|gemini|\bии\b)")
_SENT_SPLIT = re.compile(r"[.!?;:\n]+")
_VOCATIVE = ("господи", "боже", "владыко", "отче", "христе", "всемилостив", "милосерд")


def _words(text: str) -> list[str]:
    return re.findall(r"[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)*", text)


def _has(text_lower: str, roots: tuple[str, ...]) -> bool:
    return any(r in text_lower for r in roots)


def check_prayer(text: str, brief: PrayerBrief) -> list[str]:
    """Возвращает список нарушений; пустой список — проверка пройдена."""
    v: list[str] = []
    t = text.strip()
    low = t.lower().replace("ё", "е")
    words = _words(t)

    if not MIN_WORDS <= len(words) <= MAX_WORDS:
        v.append(f"длина {len(words)} слов; нужно {MIN_WORDS}–{MAX_WORDS}")
    if re.search(r"\d", t):
        v.append("в тексте есть цифры (числа в молитве не используем)")
    used = {w.lower() for w in words} & _NUMBER_WORDS
    if used:
        v.append("числительные в молитве запрещены: " + ", ".join(sorted(used)))
    if re.search(r"[A-Za-z]", t):
        v.append("латинские буквы в тексте")
    if re.search(r"[*#_`<>\[\]]|[\U0001F300-\U0001FAFF☀-➿]", t):
        v.append("разметка или эмодзи")
    if _META.search(t):
        v.append("упоминание бота/нейросети")
    if _BAD_THEOLOGY.search(t):
        v.append("богословски недопустимое утверждение (кара/месть/чужие религии/ссылка на РПЦ)")
    for g in _INVENTED_GROUPS:
        if g.replace("ё", "е") in low:
            v.append(f"упомянуты неподтверждённые группы людей («{g}»)")
            break

    # структура
    head = " ".join(w.lower() for w in words[:15])
    if not any(h in head for h in _VOCATIVE):
        v.append("нет обращения к Господу в начале")
    if not words or words[-1].lower() != "аминь":
        v.append("текст не заканчивается словом «Аминь»")
    tail = " ".join(w.lower() for w in words[int(len(words) * 0.6) :])
    if "слав" not in tail:
        v.append("нет славословия перед «Аминь»")
    if not re.search(r"\b(меня|мне|мной)\b", low):
        v.append("нет личного прошения")

    # категории: ни лишнего, ни пропущенного
    flags = {
        "dead": (brief.has_dead, _DEAD),
        "injured": (brief.has_injured, _INJURED),
        "missing": (brief.has_missing, _MISSING),
        "rescuers": (brief.has_rescuers, _RESCUERS),
    }
    for name, (present, roots) in flags.items():
        if not present and _has(low, roots):
            v.append(f"упомянута категория «{name}», наличие которой не подтверждено")
        if present and not _has(low, _REQUIRED[name]):
            v.append(f"не включена подтверждённая категория «{name}»")
    if brief.has_mourners and not _has(low, _REQUIRED["mourners"]):
        v.append("нет прошения о скорбящих")

    # живые и умершие не смешиваются
    for sentence in _SENT_SPLIT.split(low):
        about_dead = _has(sentence, ("упокой", "усопш", "погибш", "почивш", "скончавш", "умерш"))
        about_living = _has(sentence, ("исцел", "здрав", "выздоров", "пострадавш", "раненым", "раненых"))
        if about_dead and about_living:
            v.append("в одном предложении смешаны умершие и живые")
            break
    return v
