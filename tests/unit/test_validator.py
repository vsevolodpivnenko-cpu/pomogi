from datetime import date, datetime, timezone

from pomogi.analysis.validator import validate_extraction
from pomogi.domain import CountClaim, EventType, ExtractionResult, FlagClaim, Metric

TEXT = (
    "A powerful earthquake struck eastern Turkey on Monday. At least 12 people were killed and 45 injured, "
    "officials said. Rescue teams search the rubble for survivors. Three people remain missing."
)
PUB = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
TODAY = date(2026, 12, 8)


def make(**over) -> ExtractionResult:
    base = dict(
        is_relevant=True, event_type=EventType.NATURAL, title="Earthquake in Turkey", country="Turkey",
        event_date=date(2026, 12, 7), summary="Quake.",
    )  # fmt: skip
    base.update(over)
    return ExtractionResult(**base)


def validate(res: ExtractionResult, text: str = TEXT, title: str = "Quake hits Turkey"):
    return validate_extraction(
        res, article_text=text, article_title=title, source_url="https://x/1", source_key="bbc.co.uk",
        published_at=PUB, today=TODAY, max_age_days=14,
    )  # fmt: skip


def test_accepts_supported_numbers():
    q = "At least 12 people were killed and 45 injured"
    v = validate(make(dead=CountClaim(value=12, evidence_quote=q), injured=CountClaim(value=45, evidence_quote=q)))
    assert v.relevant
    assert v.facts[Metric.DEAD].value == 12
    assert v.facts[Metric.INJURED].value == 45
    assert Metric.MISSING not in v.facts  # неизвестное не превращается в 0


def test_unknown_stays_unknown_not_zero():
    v = validate(make())
    assert v.relevant and v.facts == {}


def test_rejects_quote_not_in_article():
    v = validate(make(dead=CountClaim(value=30, evidence_quote="Officials confirmed 30 people were killed")))
    assert Metric.DEAD not in v.facts
    assert any("цитаты нет в тексте" in r for r in v.rejected)


def test_rejects_number_absent_from_quote():
    v = validate(make(dead=CountClaim(value=99, evidence_quote="At least 12 people were killed and 45 injured")))
    assert Metric.DEAD not in v.facts
    assert any("отсутствует в цитате" in r for r in v.rejected)


def test_does_not_mix_categories():
    # 45 — это раненые; модель выдала их за погибших
    v = validate(make(dead=CountClaim(value=45, evidence_quote="At least 12 people were killed and 45 injured")))
    assert Metric.DEAD not in v.facts
    assert any("другой категории" in r for r in v.rejected)


def test_word_number_accepted_for_missing():
    v = validate(make(missing=CountClaim(value=3, evidence_quote="Three people remain missing.")))
    assert v.facts[Metric.MISSING].value == 3


def test_quote_matching_ignores_case_and_spacing():
    v = validate(make(dead=CountClaim(value=12, evidence_quote="at least 12   PEOPLE were killed")))
    assert v.facts[Metric.DEAD].value == 12


def test_missing_quote_rejected():
    v = validate(make(dead=CountClaim(value=12, evidence_quote=None)))
    assert Metric.DEAD not in v.facts


def test_geo_not_in_text_is_dropped():
    v = validate(make(country="Japan", city="Tokyo"))
    assert v.country is None and v.city is None
    assert len(v.rejected) == 2


def test_future_event_date_dropped():
    v = validate(make(event_date=date(2026, 12, 20)))
    assert v.relevant and v.event_date is None


def test_too_old_event_rejected():
    v = validate(make(event_date=date(2026, 10, 1)))
    assert not v.relevant and "старое" in v.reason


def test_event_before_publication_logic():
    # событие «позже» публикации — недостоверная дата
    old_pub = datetime(2026, 12, 1, tzinfo=timezone.utc)
    v = validate_extraction(
        make(event_date=date(2026, 12, 7)), article_text=TEXT, article_title="t", source_url="u",
        source_key="k", published_at=old_pub, today=TODAY,
    )  # fmt: skip
    assert v.event_date is None


def test_irrelevant_from_model():
    assert not validate(make(is_relevant=False)).relevant


def test_war_news_excluded_by_stopwords():
    v = validate(make(title="Airstrike kills 10 in city"), text="An airstrike killed 10 people.")
    assert not v.relevant and "стоп" in v.reason


def test_rescue_requires_quote_in_text():
    ok = validate(make(rescue_operation=FlagClaim(value=True, evidence_quote="Rescue teams search the rubble")))
    bad = validate(make(rescue_operation=FlagClaim(value=True, evidence_quote="Rescue teams arrived at dawn")))
    assert ok.rescue_confirmed and not bad.rescue_confirmed


def test_requires_type_and_title():
    assert not validate(make(event_type=None)).relevant
    assert not validate(make(title="  ")).relevant


def test_comma_numbers():
    text = "Floods killed 1,250 people across the region, authorities said."
    v = validate(
        make(country=None, dead=CountClaim(value=1250, evidence_quote="Floods killed 1,250 people across the region")),
        text=text,
    )
    assert v.facts[Metric.DEAD].value == 1250
