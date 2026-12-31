"""New opt-in grant only. Mock providers, real daily approval and revocation."""

from datetime import timedelta

import pytest
from test_discovery_pipeline import DAY, NOW, XML
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import FEED, PATH, RULE, URL
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.operations import discovery, media_feed

OTHER = "https://lab.example.org/models/glow-9"
GRANT = dict(
    RULE,
    hub_org="",
    source_kind="report",
    source_name="架空通信",
    report_headlines=True,
    discover_from_feed=True,
    outlet_reviewed=True,
    additional_products=[dict(issuer="Outside Labs", product="Glow Sky")],
)


def mixed(body):
    first = body[body.index(b"<item>") : body.index(b"</channel>")]
    second = first.replace(URL.encode(), OTHER.encode()).replace(
        b"Rain 1.0", b"Outside Labs launches Glow Sky 9"
    )
    return body.replace(first, first.replace(b"Rain 1.0", b"Lab releases Rain 1.0") + second)


def test_two_vendors_one_get_attribution_and_revoke(isolated, monkeypatch):
    store, clock = isolated
    _, get, _ = services(isolated, monkeypatch)
    base = get.side_effect
    get.side_effect = lambda url, allowed, **kw: (
        mixed(base(url, allowed, **kw)) if url == FEED else base(url, allowed, **kw)
    )
    assert wake(isolated) == "WAITING"
    call(isolated, PATH, GRANT)
    (rule,) = call(isolated, "admin/discovery")["rules"]
    assert rule["additional_products"] == GRANT["additional_products"]
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    board = store.get(discovery.BOARD, "2026-12-17")
    assert board["media_attempts"][rule["id"]]["count"] == 1
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1
    assert not any(c.args[0] in (URL, OTHER) for c in get.call_args_list)
    items = [i for i in board["view"]["items"] if i.get("url") == OTHER]
    assert len(items) == 1 and items[0]["routes"] == ["report_rss"]
    rows = [a for a in call(isolated, "admin/desk")["articles"] if a.get("source") == "架空通信"]
    assert len(rows) == 2
    assert not call(isolated, "v1/news")["items"]
    for a in rows:
        assert a["state"] == "READY" and a["source_kind"] == "report"
        call(
            isolated,
            "admin/decision",
            dict(
                id=a["id"],
                version=a["version"],
                action="approve_both",
                confirmed=True,
                confirmed_article_format="legacy",
                reason="架空の報道を確認",
            ),
        )
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    articles = call(isolated, "v1/news")["items"]
    assert len(articles) == 2
    sources = [call(isolated, "v1/news/" + a["entry_id"])["sources"][0] for a in articles]
    assert {s["url"] for s in sources} == {URL, OTHER}
    assert all(s["kind"] == "report" and s["issuer"] == "架空通信" for s in sources)
    call(isolated, PATH, dict(action="remove", id=rule["id"]))
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize(
    "change",
    [
        dict(outlet_reviewed=False),
        dict(outlet_reviewed=1),
        dict(report_headlines=False),
        dict(hub_org="Lab"),
        dict(source_kind="model_card"),
        dict(additional_products=[dict(issuer="lab", product="Rain")]),
        dict(additional_products=[dict(issuer="Lab", product="Bad", other="x")]),
        dict(additional_products=[None]),
        dict(additional_products="any"),
        dict(feed="https://www.reddit.com/rss", prefix="https://www.reddit.com/news/"),
    ],
)
def test_outlet_review_is_explicit(isolated, monkeypatch, change):
    services(isolated, monkeypatch)
    with pytest.raises(Hold):
        call(isolated, PATH, GRANT | change)


def test_report_does_not_infer_vendor_or_follow_rumours():
    assert not media_feed.rows(GRANT, XML, DAY, NOW)
    assert len(media_feed.rows(GRANT, mixed(XML), DAY, NOW)) == 2
    for indicator in (
        "Rumoured launch",
        "匿名筋",
        "last week",
        "広告記事",
        "reprinted",
        "unconfirmed",
    ):
        assert not media_feed.rows(
            GRANT, mixed(XML).replace(b"Official fact.", indicator.encode()), DAY, NOW
        )
    assert not media_feed.rows(GRANT, mixed(XML), DAY + timedelta(days=8), NOW)
    assert not media_feed.rows(GRANT, mixed(XML).replace(b"/models/", b"/else/"), DAY, NOW)


def test_two_outlets_equal_release_and_revoked_receipt(isolated, monkeypatch):
    from pjt03.operations import runtime
    from pjt03.operations.direct_feed import verify

    store, clock = isolated
    _, get, _ = services(isolated, monkeypatch)
    base = get.side_effect
    second = "https://other.example.org/rss"

    def reply(url, allowed, **kw):
        if url not in (FEED, second):
            return base(url, allowed, **kw)
        body = base(FEED, (FEED,), **kw).replace(URL.encode(), OTHER.encode())
        if url == second:
            return body.replace(b"lab.example.org", b"other.example.org").replace(
                b"Rain 1.0", b"Outside Labs introduces Glow Sky 9.0"
            )
        return body.replace(b"Rain 1.0", b"Outside Labs announces Glow Sky 9")

    get.side_effect = reply
    assert wake(isolated) == "WAITING"
    call(isolated, PATH, GRANT)
    call(
        isolated,
        PATH,
        dict(
            GRANT, feed=second, prefix="https://other.example.org/models/", source_name="別の通信社"
        ),
    )
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    board = store.get(discovery.BOARD, "2026-12-17")
    assert sorted(a["count"] for a in board["media_attempts"].values()) == [0, 1]
    (request,) = board["requests"]
    a = discovery._approval(request, board["refs"])
    binding = store.get("SETUP", "READY")
    journal = discovery._journal(
        store,
        clock,
        clock.at.date() + timedelta(days=1),
        runtime.active(store, clock.at),
        binding["discovery_plan"],
    )
    verify(journal.runs, a, binding)
    board["media_attempts"][request["rule_id"]]["state"] = "FAILED"
    store.commit(board)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        verify(journal.runs, a, binding)
