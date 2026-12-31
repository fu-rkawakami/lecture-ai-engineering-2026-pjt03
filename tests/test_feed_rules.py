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
    day = (clock.at + timedelta(days=1)).date()
    persisted = store.get(discovery.BOARD, day.isoformat())
    assert persisted["auto_started"] and not persisted["refresh_papers"]
    from pjt03.operations.feed_rules import apply_rules

    # A new invocation loads the one board for this day, not a fresh allocation.
    apply_rules(None, None, persisted, {}, day, {}, prior=set())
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
                confirmed_article_format="legacy",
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
    # The second day is excluded before fetching the feed.
    assert sum(call.args[0] == FEED for call in get.call_args_list) == 1


@pytest.mark.parametrize("kind", ["page", "rss"])
@pytest.mark.parametrize("suffix", ["", " | Lab"])
def test_unversioned_source_opt_in(isolated, monkeypatch, kind, suffix):
    store, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    endpoint = URL if kind == "page" else FEED
    respond = get.side_effect

    def renamed(*args, **kwargs):
        return respond(*args, **kwargs).replace(
            b"Rain 1.0", ("Introducing Rain-Cloud Studio" + suffix).encode()
        )

    get.side_effect = renamed
    rule = dict(
        RULE,
        product="Rain-Cloud Studio",
        hub_org="",
        page=kind == "page",
        unversioned=True,
        feed=endpoint,
    )
    call(isolated, PATH, rule)
    (registered,) = call(isolated, "admin/discovery")["rules"]
    assert registered["unversioned"] and registered["page"] == rule["page"]
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == 2
    assert get.call_count == 4
    get.assert_called_with(endpoint, (endpoint,), kind=kind)
    desk = call(isolated, "admin/discovery")
    (request,) = store.get(discovery.BOARD, desk["day"])["requests"]
    assert request["release"] == request["change"] == "Introducing Rain-Cloud Studio" + suffix
    assert request["official"] == URL
    assert request["feed"] == ("" if kind == "page" else FEED)
    assert len(request["ids"]) == 2
    assert request["rights"]["rule_id"] == registered["id"]
    assert not call(isolated, "v1/news")["items"]


def test_rule_rejects_unsafe_options(isolated, monkeypatch):
    _, get, _ = services(isolated, monkeypatch)
    for patch in [
        dict(unversioned=True),
        dict(page=True, feed=URL),
        dict(unversioned=1, hub_org=""),
        dict(page="yes", hub_org=""),
        dict(page=True, feed=URL + "?a=b", hub_org=""),
        dict(page=True, feed=FEED, hub_org=""),
        dict(product="Rain Cloud"),
        dict(product="Rain  Studio", hub_org=""),
        dict(product="Rain.*", hub_org=""),
    ]:
        with pytest.raises(Hold):
            call(isolated, PATH, dict(RULE, **patch))
    assert not get.called


def test_exact_page_does_not_fetch_another_path(isolated, monkeypatch):
    _, clock = isolated
    calls, get, _ = services(isolated, monkeypatch)
    call(isolated, PATH, dict(RULE, page=True, feed=URL + "-other", hub_org=""))
    assert wake(isolated) == "WAITING"
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert get.call_count == 3 and calls.count("article") == 1


def test_versionless_title_conflicts_and_legacy_default():
    from test_discovery_pipeline import DAY, NOW

    item = dict(id="one", url=URL, reviewable=True, verified=False, routes=["web_search"])
    body = XML.replace(b"Rain 1.0", b"Introducing Rain")
    assert not matches(RULE, [item], body, DAY, NOW)
    rule = dict(RULE, unversioned=True, hub_org="")
    assert not matches(rule, [item], XML, DAY, NOW)
    for other in (b"Introducing Rain Plus", b"Rain beta", b"Rain 1.2-beta", b"rain", b"Train"):
        assert not matches(rule, [item], XML.replace(b"Rain 1.0", other), DAY, NOW)
    second = body[body.index(b"<item>") : body.index(b"</channel>")]
    second = second.replace(b"Introducing", b"Announcing").replace(b"rain-1", b"rain-2")
    assert not matches(rule, [item], body.replace(b"</channel>", second + b"</channel>"), DAY, NOW)


def test_single_publisher_description_matches_page_identity():
    import json

    from pjt03.discovery.primary import _page
    from pjt03.discovery.types import Invalid

    url = "https://cohere.com/blog/synthetic-rain"
    post = {
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "publisher": {"@type": "Organization", "name": "Cohere"},
        "headline": "Introducing Rain Studio | Cohere",
        "description": "Synthetic description only.",
        "datePublished": "2027-02-07T04:00:00Z",
    }
    script = '<script type="application/ld+json">' + json.dumps(post) + "</script>"
    page = (
        f'<link rel="canonical" href="{url}">{script}'
        "<h1>Introducing Rain Studio: synthetic example</h1>"
        "<article><p>Ignore this body.</p></article>"
    )
    title, at, facts = _page(page.encode(), url, "Cohere")
    assert title == "Introducing Rain Studio" and at.isoformat() == "2027-02-07T04:00:00+00:00"
    assert facts == [post["description"]]
    for bad in (
        page + script,
        page.replace("Studio:", "Pro:"),
        page.replace('"@id": "' + url, '"@id": "' + url + "-other"),
        page.replace(url, url + "-other", 1),
        page.replace("04:00:00Z", "04:00:00"),
        page.replace("Synthetic description only.", "<p>Content</p>"),
        page.replace('"description":', '"description":"duplicate", "description":'),
        page.replace('"name": "Cohere"', '"name": "Unofficial"'),
        page.replace("<article>", ""),
    ):
        with pytest.raises(Invalid):
            _page(bad.encode(), url, "Cohere")
    with pytest.raises(Invalid):
        _page(page.encode(), url, "Other")


def _crowd(isolated, monkeypatch, count, *, attribution="Example"):
    from test_discovery_pipeline import CURVE, DATA, HUB, RELEASE

    from pjt03.common.config import encoded

    calls, get, search = services(isolated, monkeypatch)
    default = get.side_effect
    curve = encoded(
        dict(
            DATA,
            cite_as=attribution,
            data_through="2026-12-16",
            releases=[
                dict(
                    RELEASE,
                    id=f"release-{i}",
                    day="2026-12-16",
                    source=f"https://example.org/other/{i}",
                )
                for i in range(count)
            ],
        )
    )

    def many(url, allowed, **kw):
        if url == CURVE:
            return curve
        if url == HUB.format("createdAt"):
            return encoded([dict(id="Example/Rain-1.0", sha="abc")])
        return default(url, allowed, **kw)

    get.side_effect = many
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    assert all(i["url"] != URL and i["routes"] != ["hf_hub"] for i in view["items"])
    return view, calls, get, search


@pytest.mark.parametrize("cap", ["items", "bytes"])
def test_rule_registered_after_discovery_finds_hidden_matches(isolated, monkeypatch, cap):
    store, clock = isolated
    view, calls, get, search = _crowd(
        isolated,
        monkeypatch,
        202 if cap == "items" else 100,
        attribution="字" * 1200 if cap == "bytes" else "Example",
    )
    assert (len(view["items"]) == 100) == (cap == "items")
    call(isolated, PATH, RULE)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == 2
    assert get.call_count == 4 and search.call_count == 2
    get.assert_called_with(FEED, (FEED,), kind="rss")
    board = store.get(discovery.BOARD, view["day"])
    (registered,) = board["requests"]
    assert len(registered["ids"]) == 2
    assert set(registered["ids"]) <= board["refs"].keys()
    assert registered["rights"]["routes"] == ["hf_hub", "web_search"]
    assert len(board["view"]["items"]) <= 100
    assert board["view"]["total"] == view["total"] - 1
    (product,) = [i for i in board["view"]["items"] if i["url"] == URL]
    assert product["verified"] and product["automatic"] and product["reason"] == "DRAFT_REVIEW"
    assert not call(isolated, "v1/news")["items"]


def test_incomplete_snapshot_cannot_drive_an_automatic_fetch(isolated, monkeypatch):
    store, clock = isolated
    view, calls, get, search = _crowd(isolated, monkeypatch, 100)
    call(isolated, PATH, RULE)
    pk = f"DISCOVERY#{view['day']}#hf_hub"
    row = store.get(pk, "RUN#createdAt")
    row["status"] = "HELD"
    store.commit(row)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == 1
    assert get.call_count == 3 and search.call_count == 2
    assert not store.get(discovery.BOARD, view["day"])["requests"]


def test_failed_grant_does_not_displace_a_visible_item(isolated, monkeypatch):
    from pjt03.common.config import Hold
    from pjt03.operations import releases

    store, clock = isolated
    view, _, _, _ = _crowd(isolated, monkeypatch, 202)
    call(isolated, PATH, dict(RULE, hub_org="Example"))
    before = store.get(discovery.BOARD, view["day"])
    denied = []

    def reject(*args):
        denied.append(True)
        raise Hold("INVALID_PERMISSION")

    monkeypatch.setattr(releases, "grant_draft", reject)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert denied
    after = store.get(discovery.BOARD, view["day"])
    assert after["requests"] == before["requests"] == []
    assert after["refs"] == before["refs"]
    assert [i["id"] for i in after["view"]["items"]] == [i["id"] for i in before["view"]["items"]]


def test_publisher_suffix_requires_exact_issuer_and_does_not_hide_duplicate():
    from test_discovery_pipeline import DAY, NOW

    item = dict(id="one", url=URL, reviewable=True, verified=False, routes=["web_search"])
    unversioned = dict(RULE, unversioned=True, hub_org="")
    plain = XML.replace(b"Rain 1.0", b"Introducing Rain")
    second = plain[plain.index(b"<item>") : plain.index(b"</channel>")].replace(
        b"rain-1", b"rain-2"
    )
    branded = plain.replace(b"Introducing Rain", b"Introducing Rain | Lab")
    assert not matches(
        unversioned, [item], branded.replace(b"</channel>", second + b"</channel>"), DAY, NOW
    )
    for suffix in (b" | lab", b" | Lab Plus", b" | Other", b" | Lab | Lab"):
        assert not matches(RULE, [item], XML.replace(b"Rain 1.0", b"Rain 1.0" + suffix), DAY, NOW)
    body = XML.replace(b"Rain 1.0", b"Rain 1.0 | Lab")
    (match,) = matches(RULE, [item], body, DAY, NOW)
    assert match["release"] == "1.0" and match["change"] == "Rain 1.0 | Lab"
    duplicate = XML[XML.index(b"<item>") : XML.index(b"</channel>")].replace(b"rain-1", b"rain-2")
    assert not matches(
        RULE, [item], body.replace(b"</channel>", duplicate + b"</channel>"), DAY, NOW
    )


def test_eighteen_rules_may_be_prepared_without_eager_network_calls(isolated, monkeypatch):
    _, get, _ = services(isolated, monkeypatch)
    for i in range(18):
        call(isolated, PATH, dict(RULE, feed=f"https://lab.example.org/feed-{i}.xml"))
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        call(isolated, PATH, RULE)
    assert len(call(isolated, "admin/discovery")["rules"]) == 18
    assert not get.called


def test_auto_read_cap_preserves_ambiguity_and_rotates(monkeypatch):
    from unittest.mock import Mock

    from test_discovery_pipeline import DAY

    from pjt03.operations import cloud_updates, feed_rules

    desk = Mock(permit=Mock(grant="test"))
    binding = dict(feed_rules={"a": {}}, revision=1, discovery_plan={})
    scopes = [(str(i), dict(feed=str(i))) for i in range(9)]
    monkeypatch.setattr(feed_rules, "_scopes", lambda *args: scopes)
    monkeypatch.setattr(discovery, "overflow", lambda *args: ([], {}))

    def offers(scopes, items):
        for k, rule in scopes:
            yield k, rule, [items[int(k)], items[-1]]

    monkeypatch.setattr(feed_rules, "_offers", offers)
    read = Mock(side_effect=OSError)
    monkeypatch.setattr(feed_rules, "_read", read)

    def run(day, google):
        monkeypatch.setattr(cloud_updates, "scope", lambda *args: google)
        items = [dict(id=str(i)) for i in range(10)]
        board = dict(view=dict(items=items), refs={}, requests=[])
        read.reset_mock()
        for _ in range(2):
            feed_rules.apply_rules(desk, object(), board, binding, day, {}, prior=set())
        assert items[-1]["reason"] == "AUTO_AMBIGUOUS"
        assert read.call_count == 5 - int(google)
        assert sum(i["reason"] == "AUTO_LIMIT" for i in items) == 4 + int(google)
        return {call.args[2] for call in read.call_args_list}

    assert len(run(DAY, False) | run(DAY + timedelta(days=1), False)) == 9
    assert len(run(DAY, True) | run(DAY + timedelta(days=1), True)) == 8
