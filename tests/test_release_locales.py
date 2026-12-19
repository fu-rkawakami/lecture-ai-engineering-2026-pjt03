"""Only synthetic announcements. No discovery URL is a fetch target."""

import pytest
from test_discovery_pipeline import DAY, FEED, NOW, URL, XML
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import PATH, RULE
from test_operations import call, wake
from test_operations import env as env
from test_owner_products import ITEM

from pjt03.daily import early
from pjt03.discovery.matching import matches
from pjt03.operations import products

PRIMARY = "https://openai.com/index/rain-1/"
JA = "https://openai.com/ja-JP/index/rain-1/"
ZH = "https://openai.com/zh-Hans-CN/index/rain-1"
RSS = "https://openai.com/example-feed.xml"
SCOPE = dict(RULE, issuer="OpenAI", feed=RSS, prefix="https://openai.com/index/", hub_org="")


def test_only_exact_scoped_rss_can_match_a_translated_citation():
    body = XML.replace(URL.encode(), PRIMARY.encode()).replace(b"Rain 1.0", b"Introducing Rain-1.0")
    hint = dict(id="a", url=JA, reviewable=True, verified=False, routes=["web_search"], cited=True)
    assert matches(SCOPE, [hint], body, DAY, NOW)[0]["official"] == PRIMARY
    for change in (
        dict(cited=False),
        dict(url=JA + "other"),
        dict(routes=["durability"]),
        dict(url=ZH + "0"),
    ):
        assert not matches(SCOPE, [hint | change], body, DAY, NOW)
    assert not matches(SCOPE, [hint], body.replace(PRIMARY.encode(), JA.encode()), DAY, NOW)
    assert not matches(SCOPE, [hint], body.replace(b"Rain-1.0", b"Rain-1.0-turbo"), DAY, NOW)
    assert not matches(SCOPE, [hint], body.replace(b"Rain-1.0", b"Rain-2025"), DAY, NOW)


@pytest.mark.parametrize("existing", [None, "READY", "PUBLISHED", "REJECTED", "HIDDEN", "DAMAGED"])
def test_translations_go_to_one_pending_draft_unless_already_covered(
    isolated, monkeypatch, existing
):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    original = get.side_effect

    def fetch(url, allowed, **kw):
        if url == RSS:
            assert allowed == (RSS,)
            return (
                original(FEED, (FEED,), **kw)
                .replace(URL.encode(), PRIMARY.encode())
                .replace(b"Rain 1.0", b"Introducing Rain-1.0")
            )
        return original(url, allowed, **kw)

    get.side_effect = fetch
    annotations = search.return_value.body["output"][1]["content"][0]["annotations"]
    for annotation, url in zip(annotations, [JA, ZH], strict=True):
        annotation.update(url=url, title="Introducing Rain-1.0")
    if existing:
        feature = dict(ITEM, sources={"OpenAI": JA})
        batch = products.batch(
            [feature], "owner", store.get("SETUP", "READY")["grant"], clock.now()
        )
        next(iter(batch["records"].values())).update(state=existing, at=clock.now().isoformat())
        if existing == "DAMAGED":
            next(iter(batch["records"].values()))["item"]["title"] = "架空の破損記録"
            existing = None
        store.commit(batch)
    call(isolated, PATH, SCOPE)
    assert wake(isolated) == "WAITING"
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    drafts = [r for r in call(isolated, "admin/desk")["articles"] if r["url"] == PRIMARY]
    requests = [c.args[0] for c in get.call_args_list]
    assert not {PRIMARY, JA, ZH}.intersection(requests)
    assert search.call_count == 2
    assert requests.count(RSS) == (0 if existing else 1)
    if existing:
        assert not drafts
        assert calls.count("article") == 1
    else:
        assert [r["state"] for r in drafts] == ["READY"]
        assert calls.count("article") == 2
        assert not call(isolated, "v1/news")["items"]
