"""Offline URL comparison for one synthetic feed. No grants, fetching or draft creation."""

import pytest
from test_discovery_pipeline import DAY, FEED, NOW, URL, XML
from test_feed_rules import RULE

from pjt03.discovery import matching
from pjt03.discovery.primary import _rss
from pjt03.discovery.types import Invalid
from pjt03.operations.feed_rules import _offers

ITEM = dict(id="c1", url=URL, routes=["web_search"], reviewable=True, verified=False, reason="")
DUP = XML[XML.index(b"<item>") : XML.index(b"</channel>")]


def _existing(items, data=XML):
    return {
        r["official"]
        for _, rule, cands in _offers([("k", RULE)], items)
        for r in matching.matches(rule, cands, data, DAY, NOW)
    }


def _direct(rule, data, *, opt_in=False, day=DAY, now=NOW):
    if opt_in is not True or rule != RULE or rule["feed"] != FEED:
        return set()
    urls = set()
    try:
        releases = matching._releases(rule, data, day, now)
    except Invalid:
        return set()
    for rel in releases:
        try:
            _, _, facts = _rss(data, rel["official"])
        except Invalid:
            continue
        if any(f.strip() for f in facts):
            urls.add(rel["official"])
    return urls


def test_direct_vs_existing_without_and_with_candidate():
    assert _direct(RULE, XML) == set()
    assert matching.matches(RULE, [], XML, DAY, NOW) == []
    assert _existing([]) == set()
    assert _existing([ITEM]) | _direct(RULE, XML, opt_in=True) == {URL}
    assert _existing([ITEM]) == {URL}
    assert _direct(RULE, XML, opt_in=True) == {URL}
    rels = matching._releases(RULE, XML, DAY, NOW)
    assert len(rels) == 1 and set(rels[0]) == {"official", "release", "change", "date"}


@pytest.mark.parametrize(
    "rule,opt_in",
    [
        (RULE, False),
        (RULE, 1),
        ({**RULE, "feed": FEED + "/other"}, True),
        ({**RULE, "page": True}, True),
        ({**RULE, "unversioned": True}, True),
    ],
)
def test_direct_opt_in_and_scope_guards(monkeypatch, rule, opt_in):
    monkeypatch.setattr(matching, "_releases", lambda *_: pytest.fail("unexpected"))
    assert _direct(rule, XML, opt_in=opt_in) == set()


@pytest.mark.parametrize(
    "data,expected_existing",
    [
        (XML.replace(b"Official fact.", b"   "), {URL}),
        (XML.replace(b"<description>Official fact.</description>", b""), {URL}),
        (XML.replace(b"Rain 1.0", b"Rain"), set()),
        (XML.replace(b"/models/", b"/other/"), set()),
        (
            XML.replace(
                b"</channel>",
                DUP.replace(b"rain-1", b"rain-alt").replace(b"1.0", b"1.0.0") + b"</channel>",
            ),
            set(),
        ),
        (XML.replace(b"</channel>", DUP + b"</channel>"), set()),
        (XML.replace(b"05:00:00 GMT", b"12:00:00 GMT"), set()),
        (XML.replace(b"Sun, 07 Feb 2027 05:00:00", b"Thu, 04 Feb 2027 21:59:59"), set()),
    ],
)
def test_direct_negative_cases(data, expected_existing):
    assert _direct(RULE, data, opt_in=True) == set()
    assert _existing([ITEM], data) == expected_existing


def test_direct_invalid_xml_and_exact_freshness_boundary():
    assert _direct(RULE, b"<rss>", opt_in=True) == set()
    boundary = XML.replace(b"Sun, 07 Feb 2027 05:00:00", b"Thu, 04 Feb 2027 22:00:00")
    assert _direct(RULE, boundary, opt_in=True) == {URL}
