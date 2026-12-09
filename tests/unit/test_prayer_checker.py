import pytest

from pomogi.prayer.checker import PrayerBrief, check_prayer
from tests.helpers import GOOD_PRAYER


def brief(**over) -> PrayerBrief:
    base = dict(
        title="Earthquake", event_type_ru="природная катастрофа", place="Turkey", date_str=None,
        has_dead=True, has_injured=True, has_missing=False, has_rescuers=True, has_mourners=True,
    )  # fmt: skip
    base.update(over)
    return PrayerBrief(**base)


def test_good_prayer_passes():
    assert check_prayer(GOOD_PRAYER, brief()) == []


def test_digits_and_number_words_forbidden():
    assert any("цифры" in v for v in check_prayer(GOOD_PRAYER.replace("жизни", "12 жизней"), brief()))
    assert any("числительные" in v for v in check_prayer(GOOD_PRAYER.replace("дома", "десятки домов"), brief()))


def test_unconfirmed_missing_category_rejected():
    text = GOOD_PRAYER.replace("Укрепи спасателей", "Верни пропавших без вести домой. Укрепи спасателей")
    assert any("«missing»" in v for v in check_prayer(text, brief(has_missing=False)))


def test_confirmed_category_must_be_included():
    no_rescuers = GOOD_PRAYER.replace("Укрепи спасателей, что трудятся над завалами", "Укрепи тружеников")
    assert any("«rescuers»" in v for v in check_prayer(no_rescuers, brief()))


def test_dead_mentioned_when_no_dead_confirmed():
    vs = check_prayer(GOOD_PRAYER, brief(has_dead=False, has_mourners=False))
    assert any("«dead»" in v for v in vs)


def test_invented_groups_rejected():
    assert any("групп" in v for v in check_prayer(GOOD_PRAYER.replace("дома", "детей и дома"), brief()))


@pytest.mark.parametrize("bad", ["Это кара Божия за грехи.", "Так решила судьба решила.", "Текст одобрен РПЦ."])
def test_bad_theology_rejected(bad):
    text = GOOD_PRAYER.replace("Ибо Ты", bad + " Ибо Ты")
    assert any("богослов" in v for v in check_prayer(text, brief()))


def test_must_end_with_amen_and_have_doxology():
    no_amen = GOOD_PRAYER.rsplit("Аминь", 1)[0]
    assert any("Аминь" in v for v in check_prayer(no_amen, brief()))
    no_dox = GOOD_PRAYER.replace("славу воссылаем", "хвалу воссылаем")
    assert any("славословия" in v for v in check_prayer(no_dox, brief()))


def test_length_limits():
    assert any("длина" in v for v in check_prayer("Господи, помилуй меня. Слава Тебе. Аминь.", brief(
        has_dead=False, has_injured=False, has_rescuers=False, has_mourners=False)))


def test_markup_latin_meta_rejected():
    assert check_prayer("**" + GOOD_PRAYER, brief())
    assert any("латин" in v for v in check_prayer(GOOD_PRAYER.replace("Господи Боже", "Господи Gemini Боже", 1), brief()))
    assert any("нейросети" in v for v in check_prayer(GOOD_PRAYER.replace("Ибо Ты", "Эту молитву написала нейросеть. Ибо Ты"), brief()))


def test_living_and_dead_not_mixed_in_one_sentence():
    mixed = GOOD_PRAYER.replace(
        "Исцели, Милосердный, пострадавших, облегчи", "Упокой усопших и исцели пострадавших, облегчи"
    )
    assert any("смешаны" in v for v in check_prayer(mixed, brief()))


def test_requires_personal_petition():
    assert any("личного" in v for v in check_prayer(GOOD_PRAYER.replace("Не оставь и меня", "Не оставь нас"), brief()))
