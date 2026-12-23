"""Offline controls for M-1 discovery. No feed or headline is taken from a real site."""

from datetime import timedelta

import pytest
from test_discovery_pipeline import DAY, NOW, URL, XML
from test_feed_rules import RULE

from pjt03.common.clock import millis
from pjt03.common.config import Hold
from pjt03.discovery.description import description_facts
from pjt03.discovery.matching import matches
from pjt03.discovery.types import Invalid
from pjt03.operations.feed_rules import _validate

REPORT = dict(
    RULE,
    product="Rain Cloud",
    source_kind="report",
    source_name="Weekly",
    report_headlines=True,
    hub_org="",
)
ITEM = dict(id="x", url=URL, reviewable=True, verified=False, routes=["web_search"], cited=True)
LEAD = "Lab introduces Rain Cloud 3 with new features"


def feed(title):
    return XML.replace(b"Rain 1.0", title.encode())


@pytest.mark.parametrize(
    "title",
    [
        LEAD,
        "Lab’s Rain Cloud 3 adds layers to edit images",
        "Lab's new image model Rain Cloud 3 brings layers to editors | Weekly",
        "Lab、Rain Cloud 3を発表　画像編集に対応",
        "Labが「Rain Cloud 3」を公開",
    ],
)
def test_report_requires_exact_url_scope_and_freshness(title):
    data = feed(title)
    (hit,) = matches(REPORT, [ITEM], data, DAY, NOW)
    assert hit["release"] == "3" and hit["change"] == " ".join(title.split())
    assert hit["ids"] == ["x"]
    for rule in (
        dict(REPORT, issuer="Labs"),
        dict(REPORT, product="Rain"),
        dict(REPORT, hub_org="Lab"),
        dict(REPORT, source_kind="model_card"),
        RULE,
    ):
        assert not matches(rule, [ITEM], data, DAY, NOW)
    assert not matches(REPORT, [dict(ITEM, url=URL + "a")], data, DAY, NOW)
    assert matches(REPORT, [ITEM], data, DAY.replace(day=12), NOW)
    assert not matches(REPORT, [ITEM], data, DAY.replace(day=15), NOW)


@pytest.mark.parametrize(
    "title",
    [
        "Lab’s Rain Cloud 3 gets delayed",
        "Lab announces Rain Cloud 3 with postponed launch",
        "Lab、Rain Cloud 3を発表　国内提供は見送り",
        "Lab、Rain Cloud 3を発表　来月から",
        "Lab Rain Cloud 3 vs Rival Storm 4: Which cloud platform wins?",
        "Lab「Rain Cloud 3」とRain Cloud 2の違いを徹底比較",
        "Rumor: Lab might unveil Rain Cloud 3 at next year's summit",
        "LabのRain Cloud 3、来月発表か",
        "Lab launches Rain Cloud 3 Pro with enterprise tools",
        "Labが軽量版「Rain Cloud 3 Lite」を国内で提供開始",
        "Lab's Rain Cloud 30 update breaks legacy connectors",
        "Lab denies reports that Rain Cloud 3 has been released",
        "Lab、Rain Cloud 3の年内発売を否定",
        "Lab announces Rain Cloud 2 and 3 deprecation timeline",
        "LabのRain Cloud 3/4向けパッチが公開",
        "Lab's Rain Cloud 3 or 4 could merge into a single tier",
        "Lab’s Rain Cloud 3 gets faster than competitors",
        "Lab launches Rain Cloud 3 with another model",
        "Lab introduces Rain Cloud 3 with preview features",
        "Lab releases Rain Cloud 3-rc1",
        "Lab releases Rain Cloud 3.0.0.1.2",
        "Lab、Rain Cloud 3を発表　前作と比較",
        "Lab、Rain Cloud 3を発表　公開延期",
        "Lab、Rain Cloud 3を発表か",
        "Lab、Rain Cloud 3を発表　正式提供は来月の予定",
        "Lab announces Rain Cloud 3?",
        "Lab releases Rain Cloud 3 | Different Weekly",
        LEAD + " more" * 25,
    ],
)
def test_report_uncertain_or_wrong_product(title):
    assert not matches(REPORT, [ITEM], feed(title), DAY, NOW)


@pytest.mark.parametrize(
    "other_title",
    [
        "Rain Cloud 3.0",
        "Lab’s Rain Cloud 3 gets delayed",
        "Lab、Rain Cloud 3の提供を延期",
        "Rain Cloud 3 Pro",
    ],
)
def test_report_ambiguity_across_short_and_long_titles(other_title):
    body = feed(other_title).split(b"<channel>")[1].split(b"</channel>")[0]
    other = body.replace(URL.encode(), (URL + "-another").encode())
    assert not matches(
        REPORT, [ITEM], feed(LEAD).replace(b"</channel>", other + b"</channel>"), DAY, NOW
    )


def test_existing_report_grant_remains_exact():
    old = dict(REPORT, product="Rain")
    del old["report_headlines"]
    assert matches(old, [ITEM], feed("Rain 3"), DAY, NOW)
    assert not matches(old, [ITEM], feed("Lab launches Rain 3 with new features"), DAY, NOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"report_headlines": 1},
        {"source_kind": "official"},
        {"hub_org": "Lab"},
        {"unversioned": True},
        {"page": True, "feed": URL},
    ],
)
def test_extra_matching_requires_explicit_permission_for_versioned_report_feed(changes):
    rule = dict(REPORT, product="Rain", until=DAY.isoformat())
    limit = millis(NOW + timedelta(days=4))
    _validate(rule, NOW, limit)
    with pytest.raises(Hold):
        _validate({**rule, **changes}, NOW, limit)


IMAGE = (
    '<p><img width="30" height="20" src="https://images.example.org/p.jpg" '
    'alt="Not a claim" style="height: auto;" class="thumb" decoding="async" /></p>'
)


def test_report_thumbnail_is_never_evidence():
    paragraph = "<p>Only <b>this</b> claim.</p>"
    assert description_facts(IMAGE + paragraph, report=True) == ["Only this claim."]
    with pytest.raises(Invalid):
        description_facts(IMAGE + paragraph)


@pytest.mark.parametrize(
    "markup",
    [
        IMAGE,
        IMAGE + IMAGE + "<p>claim</p>",
        '<p>not<img src="a"/>true</p>',
        IMAGE.replace("width=", "onload=") + "claim",
        IMAGE.replace("width=", "src=") + "claim",
        IMAGE + "<p hidden>secret</p>",
        IMAGE + "<script>unknown</script>",
        IMAGE + '<p class="hidden">unknown</p>',
        IMAGE + "<p>unfinished",
        IMAGE.replace("img ", "image ") + "claim",
    ],
)
def test_report_rejects_hiding_or_mixing_text(markup):
    with pytest.raises(Invalid):
        description_facts(markup, report=True)
