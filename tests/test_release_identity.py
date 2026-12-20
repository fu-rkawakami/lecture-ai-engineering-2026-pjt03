"""Deduplication does not grant permission to read or publish a different URL."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_discovery_pipeline import CURVE, FEED, URL
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import PATH, RULE
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import digest, encoded
from pjt03.daily import early
from pjt03.discovery.cloud_notes import PAGE
from pjt03.discovery.runs import Result
from pjt03.discovery.types import Hit
from pjt03.operations import discovery
from pjt03.operations.feed_rules import _offers
from pjt03.operations.release_identity import announcement_key, covered, mark_overlap

DAY = "2026-12-16"
GOOGLE = "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-aster/"
REQUEST = dict(
    draft=True,
    official=URL,
    issuer="Lab",
    product="Rain",
    release="1.0",
    date=DAY,
    change="Rain 1.0",
)


@pytest.mark.parametrize(
    "patch",
    [
        dict(issuer="Lab B"),
        dict(product="Rain Small"),
        dict(release="1.01"),
        dict(date="2026-12-17"),
        dict(change="Rain 1.0 in a new region"),
    ],
)
def test_declared_fields_are_all_required(patch):
    other = dict(REQUEST, official=URL + "-copy")
    for prior, requests in (({announcement_key(REQUEST)}, []), (set(), [REQUEST])):
        assert covered(other, prior, requests)
        assert not covered(dict(other, **patch), prior, requests)
        assert covered(dict(REQUEST, **patch), {URL})


def test_rejected_draft_not_revived_by_rss_mirror(isolated, monkeypatch):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    call(isolated, PATH, RULE)
    assert wake(isolated) == "WAITING"
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    article = next(i for i in call(isolated, "admin/desk")["articles"] if i["url"] == URL)
    call(
        isolated,
        "admin/decision",
        dict(
            id=article["id"],
            version=article["version"],
            action="reject",
            confirmed=True,
            reason="要点を再確認",
        ),
    )
    old = store.get("NEWS", article["id"])
    assert old["state"] == "REJECTED"
    assert old["release"]["rights"]["announcement_key"] == announcement_key(REQUEST)
    get_first = get.side_effect
    mirror = URL + "-mirror"

    def move(url, *args, **kwargs):
        raw = get_first(url, *args, **kwargs)
        return raw.replace(URL.encode(), mirror.encode()) if url in (CURVE, FEED) else raw

    get.side_effect = move
    clock.at = early.FIRST_RUN + timedelta(days=1)
    assert wake(isolated) == "WAITING"
    clock.at = clock.at.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    board = store.get(discovery.BOARD, "2026-12-18")
    assert not board["requests"]
    assert any(
        i["url"] == mirror and i["reason"] == "AUTO_DUPLICATE" for i in board["view"]["items"]
    )
    current = store.get("NEWS", article["id"])
    assert current["state"] == old["state"]
    assert current["release"] == old["release"]
    assert current["evidence"]["facts"] == []  # ordinary expiry still applies
    assert not store.get("NEWS", digest(encoded(("source", mirror))))


@pytest.mark.parametrize(
    "product,day,grant,hold",
    [
        ("Gemini Aster", DAY, "owner", True),
        ("Gemini Aster 2", DAY, "owner", False),
        ("Gemini Aster in CodeMender", DAY, "owner", False),
        ("Gemini Aster", "2026-12-17", "owner", False),
        ("Gemini Aster", DAY, "other", False),
    ],
)
def test_cloud_note_overlap_requires_manual_comparison(product, day, grant, hold):
    hit = Hit("durability", "discovery", product, GOOGLE, kind="primary", day=day, signal="Google")
    batch = SimpleNamespace(results=[Result("durability", "releases", "DONE", 1, (hit,))])
    prev = dict(
        sk=digest(encoded([PAGE, DAY, "Gemini Aster (GA)"])),
        item=dict(url=PAGE),
        grant=grant,
        release={},
        state="REJECTED",
    )
    store = SimpleNamespace(query=lambda pk, sk: [prev])
    item = dict(
        url=GOOGLE,
        reason="EVIDENCE_REQUIRED",
        reviewable=True,
        verified=False,
        routes=["durability"],
    )
    mark_overlap([item], batch, store, "owner")
    assert item["reviewable"]
    assert item["reason"] == ("REVIEW_OVERLAP" if hold else "EVIDENCE_REQUIRED")
    rule = dict(RULE, prefix=GOOGLE.rsplit("/", 2)[0] + "/")
    assert bool(list(_offers([("key", rule)], [item]))) is not hold


def test_only_precisely_bound_hub_page_is_alias(monkeypatch):
    from pjt03.discovery.publishers import Publication
    from pjt03.operations import release_identity

    post = Publication("Lab", "Rain", "1.0", "lab/Rain-1.0")
    monkeypatch.setattr(release_identity, "RESEARCH_POSTS", {URL: post})
    for origin in (post.model, URL):
        prior = {origin}
        release_identity.add_aliases(prior)
        assert prior == {post.model, URL}
    variant = {post.model + "-Q4"}
    release_identity.add_aliases(variant)
    assert URL not in variant


def test_incomplete_legacy_declaration_compares_urls_only():
    prior = dict(official=URL, draft=True)
    assert covered(REQUEST, set(), [prior])
    assert not covered(dict(REQUEST, official=URL + "-copy"), set(), [prior])
