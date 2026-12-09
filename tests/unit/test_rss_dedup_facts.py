from datetime import date, datetime, timezone

import pytest

from pomogi.collector.rss import FeedParseError, canonical_url, parse_feed
from pomogi.collector.sources import Source
from pomogi.domain import EventType, Metric, FactStatus, ValidatedFact
from pomogi.events.dedup import EventSignature, content_fingerprint, find_match, is_same_event
from pomogi.events.facts import detect_change, independent_sources, resolve
from tests.conftest import NOW, rss_feed, rss_item

SRC = Source("bbc.co.uk", "BBC", "https://feeds.example/rss.xml")


# ---------- RSS ----------
def test_parse_rss_basic():
    data = rss_feed(rss_item("Quake in Turkey", "https://bbc.co.uk/a?utm_source=x", "<p>12 killed &amp; 45 hurt</p>"))
    [a] = parse_feed(data, SRC, now=NOW)
    assert a.title == "Quake in Turkey"
    assert a.text == "12 killed & 45 hurt"
    assert a.published_at == datetime(2026, 12, 7, 10, tzinfo=timezone.utc)


def test_parse_atom():
    atom = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Flood</title>
    <link href="https://x.org/f"/><id>tag:1</id><updated>2026-12-07T09:00:00Z</updated><summary>River burst</summary></entry></feed>"""
    [a] = parse_feed(atom, SRC, now=NOW)
    assert a.url == "https://x.org/f" and a.guid == "tag:1" and a.text == "River burst"


def test_doctype_rejected_xml_bomb():
    bomb = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><rss><channel><item><title>&lol;</title></item></channel></rss>'
    with pytest.raises(FeedParseError):
        parse_feed(bomb, SRC, now=NOW)


def test_malformed_and_empty_feed():
    with pytest.raises(FeedParseError):
        parse_feed(b"<rss><channel>", SRC, now=NOW)
    with pytest.raises(FeedParseError):
        parse_feed(rss_feed(), SRC, now=NOW)


def test_skips_items_without_valid_link_or_title():
    data = rss_feed(rss_item("", "https://x/1", "d"), rss_item("T", "javascript:alert(1)", "d"), rss_item("OK", "https://x/2", "d"))
    assert [a.title for a in parse_feed(data, SRC, now=NOW)] == ["OK"]


def test_future_pubdate_clamped_to_now():
    data = rss_feed(rss_item("T", "https://x/1", "d", pub="Fri, 01 Jan 2027 00:00:00 GMT"))
    [a] = parse_feed(data, SRC, now=NOW)
    assert a.published_at == NOW


def test_gdacs_green_skipped():
    gd = Source("gdacs.org", "GDACS", "u", skip_alert_levels=("Green",))
    xml = b"""<?xml version="1.0"?><rss xmlns:gdacs="http://www.gdacs.org" version="2.0"><channel>
    <item><title>Green flood alert</title><link>https://g/1</link><pubDate>Mon, 07 Dec 2026 07:31:12 GMT</pubDate><gdacs:alertlevel>Green</gdacs:alertlevel></item>
    <item><title>Orange cyclone</title><link>https://g/2</link><pubDate>Mon, 07 Dec 2026 07:31:12 GMT</pubDate><gdacs:alertlevel>Orange</gdacs:alertlevel></item>
    </channel></rss>"""
    arts = parse_feed(xml, gd, now=NOW)
    assert [a.title for a in arts] == ["Orange cyclone"] and arts[0].extra["alertlevel"] == "Orange"


def test_canonical_url_strips_tracking():
    assert canonical_url("HTTPS://BBC.co.uk/a?utm_source=x&id=5#frag") == "https://bbc.co.uk/a?id=5"


def test_control_chars_stripped_from_text():
    data = rss_feed(rss_item("T", "https://x/1", "hello​‮ world"))
    assert parse_feed(data, SRC, now=NOW)[0].text == "hello world"


# ---------- дедупликация ----------
def sig(title, country=None, city=None, d=None, t=EventType.NATURAL):
    return EventSignature(t, title, country, city, d)


def test_same_event_different_headlines_merge():
    a = sig("Powerful earthquake strikes eastern Turkey", "Turkey", None, date(2026, 12, 7))
    b = sig("Turkey earthquake: rescuers search rubble after earthquake in eastern Turkey", "Turkey", None, date(2026, 12, 7))
    assert is_same_event(a, b)


def test_different_country_never_merges():
    assert not is_same_event(sig("Earthquake hits region", "Turkey"), sig("Earthquake hits region", "Japan"))


def test_far_dates_do_not_merge():
    a = sig("Flood in Pakistan", "Pakistan", d=date(2026, 12, 1))
    b = sig("Flood in Pakistan", "Pakistan", d=date(2026, 12, 7))
    assert not is_same_event(a, b)


def test_different_type_or_city_do_not_merge():
    assert not is_same_event(sig("Fire in Delhi", "India", t=EventType.TECHNOGENIC), sig("Fire in Delhi", "India"))
    assert not is_same_event(sig("Fire at market", "India", "Delhi"), sig("Fire at market", "India", "Mumbai"))


def test_without_geo_requires_high_title_similarity():
    assert not is_same_event(sig("Explosion at factory"), sig("Explosion near school"))
    assert is_same_event(sig("Gas explosion at chemical factory"), sig("Gas explosion at chemical factory"))


def test_find_match_picks_best():
    cands = [(1, sig("Flood in Pakistan", "Pakistan", d=date(2026, 12, 7))), (2, sig("Earthquake in Peru", "Peru"))]
    assert find_match(sig("Floods hit Pakistan", "Pakistan", d=date(2026, 12, 7)), cands) == 1
    assert find_match(sig("Volcano erupts", "Chile"), cands) is None


def test_fingerprint_detects_reprints():
    assert content_fingerprint("Hello,  World! Quake.") == content_fingerprint("hello world quake")
    assert content_fingerprint("a b c") != content_fingerprint("a b d")


# ---------- факты ----------
def fact(metric, value, key, hour, url="u"):
    return ValidatedFact(metric, value, "q", url, key, datetime(2026, 12, 7, hour, tzinfo=timezone.utc))


def test_agreement_is_verified():
    st = resolve(Metric.DEAD, [fact(Metric.DEAD, 12, "bbc", 10), fact(Metric.DEAD, 12, "guardian", 11)])
    assert st.status is FactStatus.VERIFIED and st.value == 12


def test_conflict_not_resolved_to_arbitrary_number():
    st = resolve(Metric.DEAD, [fact(Metric.DEAD, 12, "bbc", 10), fact(Metric.DEAD, 15, "guardian", 11)])
    assert st.status is FactStatus.CONFLICTING and st.value is None and st.candidates == (12, 15)
    assert st.confirmed_positive


def test_same_source_update_replaces_its_old_number():
    st = resolve(Metric.DEAD, [fact(Metric.DEAD, 12, "bbc", 10), fact(Metric.DEAD, 20, "bbc", 14)])
    assert st.status is FactStatus.VERIFIED and st.value == 20


def test_other_metrics_not_mixed():
    assert resolve(Metric.INJURED, [fact(Metric.DEAD, 12, "bbc", 10)]) is None


def test_independent_sources_counts_domains_once():
    facts = [fact(Metric.DEAD, 12, "bbc", 10), fact(Metric.INJURED, 5, "bbc", 11), fact(Metric.DEAD, 12, "gdacs", 12)]
    assert independent_sources(facts) == 2


def test_detect_change_records_history():
    old = [fact(Metric.DEAD, 12, "bbc", 10)]
    ch = detect_change(old, fact(Metric.DEAD, 20, "bbc", 14))
    assert ch and ch.old_value == 12 and ch.new_value == 20
    assert detect_change(old, fact(Metric.DEAD, 12, "bbc", 14)) is None  # то же значение
    assert detect_change(old, fact(Metric.DEAD, 20, "guardian", 14)) is None  # другой источник — не «изменение»
    assert detect_change(old, fact(Metric.DEAD, 5, "bbc", 9)) is None  # более старая публикация
