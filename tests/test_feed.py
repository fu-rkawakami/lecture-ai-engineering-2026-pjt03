"""T01 / T11. No real announcements, participants or evaluation materials."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from pjt03.collection.feed import InvalidFeed, canonical_url, in_window, parse_feed
from pjt03.common.clock import JST, edition_day, millis, observation_day, schedule, slot_id
from pjt03.common.config import digest

NOW = datetime(2026, 12, 29, 18, tzinfo=JST)


def test_f01_boundary(xml, source):
    b = parse_feed(xml, source, "candidate", NOW)
    assert b.counts == dict(
        received=4, outside=1, held=0, duplicate=1, created=0, updated=0, known=0
    )
    assert len(b.items) == 2 and len(b.url_hashes) == 3
    assert {x["canonical_url"].split("/")[-1] for x in b.items} == {"late", "start"}
    assert all(x["categories"] == [] for x in b.items)
    assert b.oldest_at == millis(datetime(2026, 12, 27, 23, 59, 59, tzinfo=JST))


@pytest.mark.parametrize(
    ("when", "obs", "candidate"),
    [
        ("2026-12-13T18:00:00", False, False),
        ("2026-12-13T18:00:00.001", True, False),
        ("2026-12-27T18:00:00", True, False),
        ("2026-12-27T18:00:00.001", False, False),
        ("2026-12-27T23:59:59.999", False, False),
        ("2026-12-28T00:00:00", False, True),
        ("2027-01-24T23:59:59.999", False, True),
        ("2027-01-25T00:00:00", False, False),
    ],
)
def test_time_windows(when, obs, candidate):
    ms = millis(datetime.fromisoformat(when).replace(tzinfo=JST))
    assert in_window("observe", ms) is obs
    assert in_window("candidate", ms) is candidate


def test_source_schedule():
    assert observation_day(NOW) == date(2026, 12, 29)
    assert (
        observation_day(NOW + timedelta(milliseconds=1)) == edition_day(NOW) == date(2026, 12, 30)
    )
    start, end = schedule(NOW + timedelta(hours=7), (18,))
    assert start == NOW and end == NOW + timedelta(days=1)
    assert slot_id(start) == "20261229T0900Z"
    with pytest.raises(ValueError):
        millis(datetime(2026, 12, 13))


def test_canonicalization():
    url = "HTTPS://EXAMPLE.invalid:443/Case/?b=1&a=09&utm_source=test&b=2#note"
    assert canonical_url(url, ("utm_source",)) == "https://example.invalid/Case/?b=1&a=09&b=2"
    assert canonical_url("http://example.invalid:80", ()) == "http://example.invalid"
    assert canonical_url("http://example.invalid:99/a", ()) == "http://example.invalid:99/a"


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/x",
        "http://a@host.invalid",
        "javascript:alert(1)",
        "x",
        "https://host.invalid/ space",
    ],
)
def test_unsafe_links_not_retained(url):
    with pytest.raises(ValueError):
        canonical_url(url, ())


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"<rss/>",
        b"<html/>",
        b"<not xml",
        b"<!DOCTYPE rss><rss><channel/></rss>",
        b'<!DOCTYPE rss [<!ENTITY t "bad">]><rss><channel>&t;</channel></rss>',
    ],
)
def test_reject_invalid_xml(raw, source):
    with pytest.raises(InvalidFeed):
        parse_feed(raw, source, "candidate", NOW)


def test_bad_dates_are_held(source, xml):
    bad = xml.replace(b"28 Dec 2026 09:00:01 GMT", b"28 Dec 2026 09:00:01")
    bad = bad.replace(b"27 Dec 2026 15:00:00 GMT", b"30 Dec 2026 15:00:00 GMT")
    b = parse_feed(bad, source, "candidate", NOW)
    assert not b.items and b.uncertain and b.counts["held"] == 3


def test_evidence_hashes_are_opt_in(xml, source):
    node = "<description>  あ\u3099\r\n証拠 </description><content:encoded><![CDATA[<p>secret</p>]]></content:encoded>"
    payload = xml.replace(
        b"<rss ", b'<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" '
    ).replace(b"<item>", b"<item>" + node.encode())
    no = parse_feed(payload, source, "candidate", NOW)
    yes = parse_feed(payload, replace(source, allow_description_hash=True), "candidate", NOW)
    body = parse_feed(payload, replace(source, allow_body_hash=True), "candidate", NOW)
    for plain, desc, text in zip(no.items, yes.items, body.items, strict=True):
        assert "description_sha256" not in plain and "body_sha256" not in plain
        assert "description_sha256" not in text and "body_sha256" not in desc
        assert desc["description_sha256"] == digest("あ\u3099\n証拠".encode())
        assert text["body_sha256"] == digest(b"<p>secret</p>")
        assert desc["version_id"] == text["version_id"] == plain["version_id"]
    assert "証拠" not in repr(yes) and "secret" not in repr(body)


def test_categories_are_normalized(xml, source):
    payload = xml.replace(
        b"<item>", b"<item><category>b</category><category> a </category><category>b</category>"
    )
    assert all(
        x["categories"] == ["a", "b"] for x in parse_feed(payload, source, "candidate", NOW).items
    )
