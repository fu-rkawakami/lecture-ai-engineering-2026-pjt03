"""A recurring grant is separate from editorial approval. No provider calls."""

from datetime import timedelta

import pytest
from test_discovery_pipeline import FEED, URL, XML
from test_early_discovery import request_draft, services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.discovery.matching import matches
from pjt03.operations import discovery
from pjt03.reader.contract import ApiError

PATH = "admin/discovery/rules"
RULE = dict(
    action="add",
    feed=FEED,
    prefix="https://lab.example.org/models/",
    issuer="Lab",
    product="Rain",
    hub_org="Example",
    interval=300,
    basis="https://lab.example.org/license",
    draft_basis="https://lab.example.org/rights",
    until="2026-12-27",
    confirmed=True,
)


def test_reuse_without_new_search_and_revoke_after_publication(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    assert call(isolated, "admin/discovery")["rules"] == []
    with pytest.raises(ApiError):
        call(isolated, PATH, RULE, user="reader")
    call(isolated, PATH, RULE)
    view = call(isolated, "admin/discovery")
    (rule,) = view["rules"]
    assert rule["feed"] == FEED and view["rules_until"] == "2026-12-27"
    assert get.call_count == 3
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == 2 and search.call_count == 2
    assert get.call_count == 4 and get.call_args.args[0] == FEED
    (product,) = [i for i in call(isolated, "admin/discovery")["items"] if i["url"] == URL]
    assert product["verified"] and product["automatic"] and product["reason"] == "DRAFT_REVIEW"
    assert not call(isolated, "v1/news")["items"]
    for draft in call(isolated, "admin/desk")["articles"]:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve_both",
                confirmed=True,
                reason="確認済み",
            ),
        )
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 2
    call(isolated, PATH, dict(action="remove", id=rule["id"]))
    call(isolated, PATH, RULE)
    assert call(isolated, "admin/discovery")["rules"][0]["id"] != rule["id"]
    assert len(call(isolated, "v1/news")["items"]) == 1
    clock.advance(900)
    wake(isolated)
    assert not store.get("NEWS", product["id"])["evidence"]["facts"]


def test_bad_rules(isolated, monkeypatch):
    _, get, _ = services(isolated, monkeypatch)
    for patch in [
        dict(confirmed=False),
        dict(feed="https://arxiv.org/feed"),
        dict(prefix="https://lab.example.org/"),
        dict(prefix="https://lab.example.org/models/../"),
        dict(prefix="https://lab.example.org.evil.net/models/"),
        dict(interval=True),
        dict(hub_org="bad/name"),
        dict(product=".*"),
        dict(until="2026-12-28"),
        dict(until="2026-12-15"),
        dict(basis="http://bad.com"),
        dict(draft_basis=""),
    ]:
        with pytest.raises(Hold):
            call(isolated, PATH, dict(RULE, **patch))
    call(isolated, PATH, RULE)
    with pytest.raises(Hold):
        call(isolated, PATH, RULE)
    assert not get.called


@pytest.mark.parametrize(
    "case", ["manual", "expired", "removed", "malformed", "no-match", "ambiguous", "late"]
)
def test_fail_closed(isolated, monkeypatch, case):
    _, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    if case == "late":
        clock.at = early.START.replace(hour=18)
    call(isolated, PATH, dict(RULE, until="2026-12-16" if case == "expired" else RULE["until"]))
    view = call(isolated, "admin/discovery")
    if case == "manual":
        request_draft(isolated, view, feed=FEED)
    elif case == "removed":
        call(isolated, PATH, dict(action="remove", id=view["rules"][0]["id"]))
    elif case == "malformed":
        get.side_effect = lambda *a, **kw: b"<rss"
    elif case == "no-match":
        get.side_effect = lambda *a, **kw: XML
    elif case == "ambiguous":
        call(isolated, PATH, dict(RULE, feed=FEED + "2"))
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == 1 + (case == "manual")
    assert get.call_count == 3 + (case in ("manual", "malformed", "no-match"))
    board = isolated[0].get(discovery.BOARD, view["day"])
    assert len(board["requests"]) == int(case == "manual")


def test_exact_links_org_and_version():
    from test_discovery_pipeline import DAY, NOW

    def item(url, route="web_search"):
        return dict(id=url, reviewable=True, verified=False, routes=[route], url=url)

    hub = "https://huggingface.co/Example/Rain-1.0"
    items = [
        item(URL),
        item(hub, "hf_hub"),
        item(hub + "-Q4", "hf_hub"),
        item(hub.replace("Example", "Copy"), "hf_hub"),
    ]
    (match,) = matches(RULE, items, XML, DAY, NOW)
    assert match["ids"] == [URL, hub]
    for title in ("Rain 1.0-Plus", "Drain 1.0", "Rain 1.0 or 2.0", "Rain 1.0.2-beta"):
        assert not matches(RULE, items, XML.replace(b"Rain 1.0", title.encode()), DAY, NOW)
    for link in (URL + "/../bad", URL + "%2Fextra", URL.replace(".org/", ".org.evil.net/")):
        assert not matches(RULE, [item(link)], XML.replace(URL.encode(), link.encode()), DAY, NOW)
    more = XML[XML.index(b"<item>") : XML.index(b"</channel>")]
    for second in (
        more,
        more.replace(URL.encode(), URL.encode() + b"-b"),
        more.replace(URL.encode(), URL.encode() + b"-c").replace(b"Rain 1.0", b"Rain 1.0.0"),
    ):
        assert not matches(
            RULE, items, XML.replace(b"</channel>", second + b"</channel>"), DAY, NOW
        )

    assert not matches(RULE, items, XML.replace(b" GMT", b" -0000"), DAY, NOW)


def test_next_edition_does_not_reuse_a_published_or_queued_release(isolated, monkeypatch):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    call(isolated, PATH, RULE)
    for offset in (0, 1):
        clock.at = early.FIRST_RUN + timedelta(days=offset)
        assert wake(isolated) == "WAITING"
        clock.at = clock.at.replace(hour=18, minute=3)
        assert wake(isolated) == "DONE"
    view = call(isolated, "admin/discovery")
    board = store.get(discovery.BOARD, view["day"])
    assert len(view["rules"]) == 1 and not board["requests"]
    assert all(i["reason"] == "AUTO_DUPLICATE" for i in view["items"] if i["url"] == URL)
    assert sum(call.args[0] == FEED for call in get.call_args_list) == 2
