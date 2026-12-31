"""A scoped README may be the only evidence. No real network, models or cards."""

from datetime import timedelta

import pytest
from test_discovery_pipeline import HUB
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import PATH, RULE
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import Hold, encoded
from pjt03.daily import early
from pjt03.discovery.hub_card import card_for, extract
from pjt03.discovery.matching import matches

SHA = "9" * 40
ORG = "https://huggingface.co/google/"
MODEL = "Orchid-2.1"
URL = ORG + MODEL
FEED = URL + "/raw/" + SHA + "/README.md"
RULE_CARD = dict(
    RULE,
    feed=FEED,
    prefix=ORG,
    page=True,
    hub_org="",
    issuer="Google",
    product="Orchid",
    source_kind="model_card",
    source_name="Google on Hugging Face",
)
README = b"""---
license: example
---
# Orchid-2.1
## Model Details
- **Evaluation results:** Kairo Lab reported that search accuracy rose from 76% to 84% after a ranking change.
- **Evaluation data**: The old system was tested on support tickets. The new system was tested on shorter FAQ questions.
- **Release date:** 2026-12-16T05:00:00Z
## Usage
Do not send this section or fetch https://example.org.
"""


def install(isolated, monkeypatch, body=README, sha=SHA):
    calls, get, _ = services(isolated, monkeypatch, empty=True)
    previous = get.side_effect

    def fetch(url, allowed, **kw):
        if url in (HUB.format("createdAt"), HUB.format("trendingScore")):
            return encoded([dict(id="google/" + MODEL, sha=sha, createdAt="2026-12-15T14:00:00Z")])
        if url == FEED:
            assert allowed == (FEED,) and kw["kind"] == "hub_card"
            return body
        return previous(url, allowed, **kw)

    get.side_effect = fetch
    assert wake(isolated) == "WAITING"
    call(isolated, PATH, RULE_CARD)
    isolated[1].at = early.START.replace(hour=18, minute=3)
    return calls, get


def test_direct_card_review_and_revocation(isolated, monkeypatch):
    store, clock = isolated
    calls, get = install(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    board = call(isolated, "admin/discovery")
    assert calls.count("article") == 1, board["items"][0]["reason"]
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert not call(isolated, "v1/news")["items"]
    row = store.get("NEWS", draft["id"])
    assert row["evidence"]["facts"] == [
        "Evaluation results: Kairo Lab reported that search accuracy rose from 76% to 84% after a ranking change.",
        "Evaluation data: The old system was tested on support tickets. The new system was tested on shorter FAQ questions.",
        "Release date: 2026-12-16T05:00:00Z",
    ]
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="確認済み",
        ),
    )
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    (item,) = call(isolated, "v1/news")["items"]
    assert call(isolated, "v1/news/" + item["entry_id"])["sources"] == [
        dict(issuer=RULE_CARD["source_name"], kind="model_card", published="2026-12-16", url=URL)
    ]
    assert item["source_names"] == [RULE_CARD["source_name"]]
    call(isolated, PATH, dict(action="remove", id=board["rules"][0]["id"]))
    assert not call(isolated, "v1/news")["items"]


def test_pin_and_issuer_required(isolated, monkeypatch):
    _, get, _ = services(isolated, monkeypatch)
    for patch in [
        dict(feed=FEED.replace(SHA, "main")),
        dict(feed=FEED.replace(SHA, "abc")),
        dict(feed=FEED.replace("README.md", "other.md")),
        dict(feed=FEED + "?download=true"),
        dict(feed=FEED.replace("google", "google-ai"), prefix=ORG.replace("google", "google-ai")),
        dict(issuer="Meta"),
        dict(feed=FEED.replace("Orchid", "Llama"), product="Llama"),
        dict(product="Orch"),
        dict(hub_org="google"),
        dict(unversioned=True),
        dict(page=False),
        dict(hub_card=True),
    ]:
        with pytest.raises(Hold):
            call(isolated, PATH, dict(RULE_CARD, **patch))
    assert not get.called


@pytest.mark.parametrize(
    ("body", "sha"),
    [
        (README, "0" * 40),
        (README.replace(b"Release date", b"Created at"), SHA),
        (README.replace(b"2026-12-16", b"2026-12-01"), SHA),
        (README.replace(b"Orchid-2.1", b"Orchid-2.11"), SHA),
    ],
)
def test_card_rejected_before_ai(isolated, monkeypatch, body, sha):
    calls, get = install(isolated, monkeypatch, body, sha)
    wake(isolated)
    assert "select" not in calls
    assert not call(isolated, "admin/desk")["articles"]
    assert not call(isolated, "v1/news")["items"]


def test_invalid_fields_and_date_only():
    now = early.START.replace(hour=18)
    card = card_for(FEED, "Google", "Orchid")
    for body in [
        README.replace(b"## Usage", b"Release date: 2026-12-10\n## Usage"),
        README.replace(b"Evaluation results:", b"Evaluation results: <script>"),
        README.replace(b"## Usage", b"Architecture: [Read](https://example.org)\n## Usage"),
        README.replace(b"2026-12-16T05:00:00Z", b"2026-12-16"),
        README.replace(b"2026-12-16T05:00:00Z", b"2026-12-16T05:00:00"),
        b"# Orchid-2.1\nRelease date: 2026-12-16T05:00:00Z",
    ]:
        with pytest.raises(ValueError):
            extract(card, body, now)
    body = README.replace(b"2026-12-16T05:00:00Z", b"2026-12-15")
    item = dict(
        id="1", reviewable=True, verified=False, url=URL, title="google/" + MODEL, routes=["hf_hub"]
    )
    day = now.date() + timedelta(days=1)
    (result,) = matches(dict(RULE_CARD, hub_card=True), [item], body, day, now.replace(hour=22))
    assert result["date"] == "2026-12-15"


@pytest.mark.parametrize("name", ["Orchid2.5-72B", "Orchid-v2.5", "Orchid-2.5-9B-Instruct"])
def test_pinned_model_variants_and_known_zone(name):
    rule = dict(RULE_CARD, hub_card=True, feed=FEED.replace(MODEL, name))
    now = early.START.replace(hour=18)
    day = now.date() + timedelta(days=1)
    item = dict(
        id="1",
        reviewable=True,
        verified=False,
        url=ORG + name,
        title="google/" + name,
        routes=["hf_hub"],
    )
    body = README.replace(MODEL.encode(), name.encode()).replace(
        b"2026-12-16T05:00:00Z", b"2026-12-15 (UTC)"
    )
    (result,) = matches(rule, [item], body, day, now)
    assert (result["release"], result["date"]) == ("2.5", "2026-12-15")
    assert not matches(rule, [dict(item, title=item["title"] + "-other")], body, day, now)
