"""One signed RSS rule, simulated issuer and real approval state machine. No network."""

from datetime import timedelta

import pytest
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import FEED, PATH, RULE, URL
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.operations import discovery

NEW = "https://lab.example.org/announcements/drizzle-2"
DIRECT = dict(
    RULE,
    prefix="https://lab.example.org/announcements/",
    product="Drizzle",
    discover_from_feed=True,
)
DAY = "2026-12-17"


def setup(isolated, monkeypatch, rule=DIRECT, failure=False):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    base = get.side_effect

    def reply(url, allowed, **kwargs):
        response = base(url, allowed, **kwargs)
        if url == FEED:
            assert allowed == (FEED,)
            if failure:
                raise OSError()
            return response.replace(URL.encode(), NEW.encode()).replace(b"Rain 1.0", b"Drizzle 2.0")
        return response

    get.side_effect = reply
    assert wake(isolated) == "WAITING"
    call(isolated, PATH, rule)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    return store.get(discovery.BOARD, DAY), calls, get


def test_new_rss_lead_to_review_and_publication(isolated, monkeypatch):
    store, clock = isolated
    board, calls, get = setup(isolated, monkeypatch)
    assert board["feed_attempt"]["count"] == 1
    assert board["feed_attempt"]["state"] == "DONE"
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1
    assert all(c.args[0] != NEW for c in get.call_args_list)
    (product,) = [item for item in board["view"]["items"] if item["url"] == NEW]
    assert product["routes"] == ["official_rss"] and product["verified"]
    assert product["reason"] == "DRAFT_REVIEW" and calls.count("article") == 2
    assert not call(isolated, "v1/news")["items"]
    (article,) = [r for r in call(isolated, "admin/desk")["articles"] if r["id"] == product["id"]]
    assert article["state"] == "READY"
    (source_id,) = article["discovery_source_ids"]
    assert source_id.startswith("official_rss.")
    night = store.get("NIGHT", DAY)
    assert night["source_reached"][source_id] == 1
    assert night["source_outcomes"][source_id]["count"] == 1
    call(
        isolated,
        "admin/decision",
        dict(
            id=article["id"],
            version=article["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="架空例の照合",
        ),
    )
    clock.at = clock.at.replace(day=17, hour=7, minute=0)
    assert wake(isolated) == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 1
    call(isolated, PATH, dict(action="remove", id=board["feed_attempt"]["rule"]))
    assert not call(isolated, "v1/news")["items"]


def test_existing_permission_cannot_discover(isolated, monkeypatch):
    board, calls, get = setup(
        isolated, monkeypatch, dict(RULE, prefix=DIRECT["prefix"], product="Drizzle")
    )
    assert "feed_attempt" not in board and calls.count("article") == 1
    assert not any(c.args[0] == FEED for c in get.call_args_list)


def test_failed_fetch_is_not_repeated(isolated, monkeypatch):
    board, _, get = setup(isolated, monkeypatch, failure=True)
    assert (
        board["feed_attempt"]["state"] == "OUTCOME_UNKNOWN" and "count" not in board["feed_attempt"]
    )
    isolated[1].at += timedelta(minutes=15)
    wake(isolated)
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1


@pytest.mark.parametrize(
    "override",
    [
        dict(page=True, feed=URL),
        dict(discover_from_feed=1),
        dict(unversioned=True, hub_org=""),
        dict(discover_from_feed=False),
    ],
)
def test_reject_unscoped_or_non_rss(isolated, monkeypatch, override):
    services(isolated, monkeypatch)
    with pytest.raises(Hold):
        call(isolated, PATH, {**DIRECT, **override})


def test_shared_feed_get_and_existing_match(isolated, monkeypatch):
    _, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    base = get.side_effect

    def mixed(url, allowed, **kwargs):
        body = base(url, allowed, **kwargs)
        if url == FEED:
            first = body[body.index(b"<item>") : body.index(b"</channel>")]
            second = first.replace(URL.encode(), URL.encode() + b"-second").replace(
                b"Rain 1.0", b"Rain 2.0"
            )
            return body.replace(first, first + second)
        return body

    get.side_effect = mixed
    assert wake(isolated) == "WAITING"
    call(isolated, PATH, dict(RULE, discover_from_feed=True))
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    board = isolated[0].get(discovery.BOARD, DAY)
    assert board["feed_attempt"]["count"] == 1 and len(board["requests"]) == 2
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1
    assert sorted(
        i["url"] for i in board["view"]["items"] if i.get("automatic") and i["verified"]
    ) == [URL, URL + "-second"]
    assert calls.count("article") == 3


def test_single_discovery_grant(isolated, monkeypatch):
    services(isolated, monkeypatch)
    call(isolated, PATH, DIRECT)
    with pytest.raises(Hold):
        call(isolated, PATH, dict(DIRECT, feed=FEED + "-alt"))


def test_cold_resume_and_forged_ref_cannot_fetch(isolated, monkeypatch):
    from dataclasses import replace

    from pjt03.operations import runtime

    store, clock = isolated
    board, _, get = setup(isolated, monkeypatch)
    binding = store.get("SETUP", "READY")
    permit = runtime.active(store, clock.at)
    journal = discovery._journal(
        store, clock, (clock.at + timedelta(days=1)).date(), permit, binding["discovery_plan"]
    )
    a = discovery._approval(board["requests"][0], board["refs"])
    get.reset_mock()
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        journal.resolve_evidence(a)
    with pytest.raises(Hold):
        journal.resolve_evidence(replace(a, refs=(("official_rss", "bogus"),)))
    board["feed_attempt"]["state"] = "STARTED"
    store.commit(board)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        journal.resolve_evidence(a)
    get.assert_not_called()


@pytest.mark.parametrize(
    "state,count", [("DONE", 2), ("DONE", 0), ("STARTED", None), ("FAILED", None)]
)
def test_counts_exclude_credentials_and_uncertain_attempts(state, count):
    from pjt03.daily import funnel

    board = dict(
        view=dict(routes=[dict(id="web_search", status="DONE", count=10)], items=[]),
        feed_attempt=dict(state=state, rule="private", count=count),
    )
    run = {}
    funnel.capture(run, board)
    assert run["funnel"]["fetched"] == 10 + (count or 0)
    assert "rule" not in run["feed_attempt"]
    assert ("count" in run["feed_attempt"]) == (state == "DONE")
    if state == "STARTED":
        assert run["feed_attempt"]["state"] == "OUTCOME_UNKNOWN"


def test_five_distinct_direct_editions_in_owner_window(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=22, hour=16)
    calls, get, _ = services(isolated, monkeypatch, empty=True)
    base = get.side_effect

    def reply(url, allowed, **kwargs):
        data = base(url, allowed, **kwargs)
        if url != FEED:
            return data
        assert allowed == (FEED,)
        first = data[data.index(b"<item>") : data.index(b"</channel>")]
        units = [
            first.replace(b"Wed, 16", b"Tue, 22")
            .replace(URL.encode(), (NEW + str(i)).encode())
            .replace(b"Rain 1.0", f"Drizzle {i}.0".encode())
            for i in range(1, 6)
        ]
        return data.replace(first, b"".join(units))

    get.side_effect = reply
    call(isolated, PATH, DIRECT)
    for h, m in [(16, 0), (17, 0), (18, 3)]:
        clock.at = clock.at.replace(hour=h, minute=m)
        wake(isolated)
    board = store.get(discovery.BOARD, "2026-12-23")
    assert board["feed_attempt"]["count"] == 5
    assert sum(c.args[0] == FEED for c in get.call_args_list) == 1
    drafts = call(isolated, "admin/desk")["articles"]
    assert calls.count("article") == len(drafts) == 5
    assert all(r["state"] == "READY" for r in drafts)
    assert not call(isolated, "v1/news")["items"]
    for r in drafts:
        call(
            isolated,
            "admin/decision",
            dict(
                id=r["id"],
                version=r["version"],
                action="approve_both",
                confirmed=True,
                confirmed_article_format="legacy",
                reason="架空例",
            ),
        )
    clock.at = clock.at.replace(day=23, hour=7, minute=0)
    assert wake(isolated) == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 5


@pytest.mark.parametrize("reason", ["AUTO_LIMIT", "HISTORY_UNAVAILABLE"])
def test_no_slot_or_history_means_no_fetch(isolated, monkeypatch, reason):
    from unittest.mock import Mock

    from pjt03.daily.desk import Desk
    from pjt03.operations import feed_rules, runtime

    store, clock = isolated
    services(isolated, monkeypatch)
    call(isolated, PATH, DIRECT)
    assert wake(isolated) == "WAITING"
    clock.at = clock.at.replace(hour=18, minute=3)
    day = (clock.at + timedelta(days=1)).date()
    binding = store.get("SETUP", "READY")
    board = store.get(discovery.BOARD, DAY)
    desk = Desk(store, clock, runtime.active(store, clock.at))
    journal = Mock()
    if reason == "AUTO_LIMIT":
        monkeypatch.setattr(feed_rules, "MAX_AUTO_FETCHES", 0)
    else:
        monkeypatch.setattr(discovery, "overflow", Mock(side_effect=Hold("HISTORY_UNAVAILABLE")))
    feed_rules.apply_rules(desk, journal, board, binding, day, {}, prior=set())
    assert board["feed_attempt"]["state"] == reason
    journal.reserve_endpoint.assert_not_called()


def test_duplicate_or_invalid_entries_do_not_create_another_event():
    from test_discovery_pipeline import DAY as day
    from test_discovery_pipeline import NOW, XML

    from pjt03.operations import direct_feed

    rule = dict(RULE, discover_from_feed=True)

    def extract(body=XML, items=(), prior=(), scopes=()):
        return list(direct_feed.additions("k", rule, body, day, NOW, items, scopes, prior))

    assert len(extract()) == 1
    assert not extract(items=[{"url": URL + "/"}])
    assert not extract(prior={URL})
    assert not extract(items=[{"url": "https://huggingface.co/Example/Rain-1.0"}])
    assert not extract(scopes=[("other", dict(rule))])
    assert not extract(XML.replace(b"Official fact.", b""))
    assert extract(XML.replace(b"07 Feb", b"01 Feb"))
    assert not extract(XML.replace(b"07 Feb", b"31 Jan"))
    first = XML[XML.index(b"<item>") : XML.index(b"</channel>")]
    assert not extract(
        XML.replace(first, first + first.replace(URL.encode(), URL.encode() + b"-other"))
    )
