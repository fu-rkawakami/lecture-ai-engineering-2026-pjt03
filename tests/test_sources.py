"""A04. All tests inject a transport. No live RSS, AWS, or stored reader data."""

import json
from dataclasses import replace
from datetime import datetime

import pytest

from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.administration.policy import Invalid, public_url
from pjt03.administration.registry import Registry
from pjt03.common.clock import JST, FixtureClock


def form(**updates):
    return dict(
        dict(
            name="講義ニュース",
            feed_url="https://feeds.example.org/news/",
            terms="https://feeds.example.org/terms",
            reviewed_on="2026-12-14",
            allow_fetch=True,
            allow_metadata=True,
            allow_model_input=False,
            min_interval_s=120,
            hours_jst=[6, 18],
            feed_kind="rolling",
            issue_weekdays=list(range(7)),
        ),
        **updates,
    )


def rss():
    return Reply(
        200,
        b"""<rss><channel><item><title>old</title><link>https://news.example.org/first</link><pubDate>Thu, 10 Dec 2026 00:00:00 GMT</pubDate><description>never save</description></item><item><title>hidden</title><link>https://news.example.org/second</link><pubDate>Mon, 14 Dec 2026 00:00:00 GMT</pubDate></item></channel></rss>""",
    )


@pytest.fixture
def catalog(tmp_path):
    return Registry(
        tmp_path / "sources.local.json",
        FixtureClock(datetime(2026, 12, 14, 12, tzinfo=JST)),
        FixtureTransport(rss(), rss()),
    )


def do(c, op, sid="", fields=None):
    return c.command(dict(op=op, id=sid, revision=c.view()["revision"], fields=fields or {}))


def test_approve_preview_pause_and_reopen(catalog):
    c = catalog
    sid = do(c, "save", fields=form())["id"]
    assert not c.active() and not c.transport.requests
    with pytest.raises(Invalid, match="TEST_REQUIRED"):
        do(c, "enable", sid)
    result = do(c, "test", sid)
    assert result["preview"]["received"] == 2
    assert [i["title"] for i in result["preview"]["articles"]] == ["old"]
    assert len(c.transport.requests) == 1
    assert not any(s in c.path.read_text() for s in ("never save", "hidden", "first", "second"))
    with pytest.raises(Invalid, match="WAIT"):
        do(c, "test", sid)
    do(c, "enable", sid)
    (src,) = Registry(c.path, c.clock, c.transport).active()
    assert src.hours_jst == (6, 18) and not src.allow_model_input
    do(c, "pause", sid)
    assert not c.active()
    do(c, "enable", sid)
    assert c.active() == (src,)
    do(c, "save", sid, form(hours_jst=[8]))
    assert not c.active()
    with pytest.raises(Invalid, match="TEST_REQUIRED"):
        do(c, "enable", sid)
    assert not c.path.stat().st_mode & 0o077


@pytest.mark.parametrize(
    "overrides",
    [
        dict(allow_fetch=False),
        dict(allow_metadata=False),
        dict(terms=""),
        dict(reviewed_on=""),
        dict(reviewed_on="2026-12-15"),
        dict(expires_on="2026-12-13"),
    ],
)
def test_incomplete_policy_never_fetches(catalog, overrides):
    c = catalog
    sid = do(c, "save", fields=form(**overrides))["id"]
    with pytest.raises(Invalid):
        do(c, "test", sid)
    assert not c.active() and not c.transport.requests


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/rss",
        "https://localhost/",
        "https://127.0.0.1/",
        "https://[::1]/",
        "https://x.local/",
        "https://user:pwd@" + "example.org/",
        "https://example.org:8080/",
        "https://example.org/#fragment",
        "https://foo.invalid/rss",
        "https://example.org/rss?token=value",
        "https://example.org/\n",
        "file:///news",
    ],
)
def test_public_rss_only(url):
    with pytest.raises(Invalid):
        public_url(url)


def test_duplicate_and_stale_writes(catalog):
    c = catalog
    rev = c.view()["revision"]
    sid = do(c, "save", fields=form())["id"]
    with pytest.raises(Invalid, match="CONFLICT"):
        c.command(dict(revision=rev, op="pause", id=sid, fields={}))
    with pytest.raises(Invalid, match="DUPLICATE"):
        do(c, "save", fields=form(feed_url="https://FEEDS.example.org:443/news/"))
    with pytest.raises(Invalid):
        do(c, "save", sid, form(hours_jst=[8, 8]))
    with pytest.raises(Invalid):
        do(c, "save", sid, form(enabled=True))
    assert len(c.view()["entries"]) == 1


def test_url_change_retires_old_source_without_reusing_state(catalog):
    c = catalog
    sid = do(c, "save", fields=form())["id"]
    do(c, "test", sid)
    do(c, "enable", sid)
    new = do(c, "save", sid, form(feed_url="https://other.example.org/feed"))["id"]
    assert new != sid and not c.active()
    assert c.view()["entries"][0]["status"] == "RETIRED"
    with pytest.raises(Invalid):
        do(c, "enable", sid)
    with pytest.raises(Invalid):
        do(c, "test", new)


def test_reject_broken_rss_and_stale_approval(catalog):
    c = catalog
    sid = do(c, "save", fields=form())["id"]
    c.transport = FixtureTransport(Reply(200, b"<feed/>"), Reply(403))
    assert do(c, "test", sid)["error"] == "INVALID_FEED"
    c.clock.advance(120)
    assert do(c, "test", sid)["error"] == "FETCH_REFUSED"
    c.clock.advance(120)
    with pytest.raises(Invalid, match="BLOCKED"):
        do(c, "test", sid)
    assert not c.active()
    with pytest.raises(Invalid, match="REVIEW"):
        do(c, "save", sid, form())
    c.clock.advance(86400)
    do(c, "save", sid, form(reviewed_on=c.clock.now().astimezone(JST).date().isoformat()))
    assert not c.active() and c.view()["entries"][0]["status"] == "UNTESTED"


def test_policy_edit_invalidates_tested_fingerprint(catalog):
    c = catalog
    sid = do(c, "save", fields=form())["id"]
    do(c, "test", sid)
    do(c, "enable", sid)
    body = json.loads(c.path.read_text())
    body["entries"][0]["fields"]["allow_model_input"] = True
    c.path.write_text(json.dumps(body))
    assert not c.active()


def test_source_metrics_keep_related_and_adopted_separate(make_run):
    from datetime import timedelta

    from pjt03.administration.metrics import measure
    from pjt03.delivery.edition import Book
    from pjt03.editorial.review import Review
    from pjt03.entrypoints.rehearsal import rehearse

    n = rehearse(make_run(purpose="dev").store)[0]
    book = Book()
    reviews = []
    for report in n.reports:
        if report.status == "READY":
            row = Review(report)
            row.approve_article(row.article_id, n.delivery_at - timedelta(hours=1), "試験")
            reviews.append(row)
    book.publish(n.delivery_at, reviews)
    result = measure(n.reports * 2, book, n.delivery_at)
    assert len(result) == 4
    assert sum(r["candidates"] for r in result.values()) == 7
    assert sum(r["adopted"] for r in result.values()) == 4
    assert result["rehearsal"]["related"] == 2 and result["rehearsal"]["adopted"] == 1
    assert result["relay"]["related"] == 1 and result["relay"]["candidates"] == 2
    assert measure([], book, n.delivery_at) == {}
    r = n.reports[0]
    for entry in r.event.stories:
        assert (
            measure([replace(r, selection=None, status="HELD")], Book(), n.delivery_at)[
                entry.source.source_id
            ]["judged"]
            == 0
        )


def test_explicit_observation_reads_live_registry_and_stops(catalog, make_run):
    from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings
    from pjt03.entrypoints.observe import RegisteredFeed, run_registered

    c = catalog
    r = make_run(purpose="observe")
    sid = do(c, "save", fields=form())["id"]
    do(c, "test", sid)
    do(c, "enable", sid)
    with pytest.raises(ConfigError):
        run_registered(r.store, c, code_rev="test")
    # Only configuration changes for the fake store. Its client stays in Moto/DynamoDB Local.
    r.store.settings = Settings("local", "observe", LOCAL_ENDPOINT, True, True)

    def dispatch_once():
        return run_registered(r.store, c, code_rev="test")

    c.clock.advance(1800)
    assert not dispatch_once()["results"]
    c.clock.advance(19800)
    result = dispatch_once()
    assert result["results"][0]["counts"]["created"] == 1
    assert len(c.transport.requests) == 2
    (src,) = c.active()
    stale = RegisteredFeed(c, (src,))
    do(c, "pause", sid)
    c.clock.advance(86400)
    assert not dispatch_once()["results"]
    assert stale.get(src, {}).reason == "SOURCE_DISABLED"
    assert len(c.transport.requests) == 2


def test_dns_rejects_mixed_public_and_private_results(monkeypatch):
    import socket

    from pjt03.administration.policy import PublicConnection
    from pjt03.common.config import ConfigError

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(2, 1, 6, "", (addr, 443)) for addr in ["8.8.8.8", "127.0.0.1"]],
    )
    with pytest.raises(ConfigError, match="NON_PUBLIC"):
        PublicConnection("feeds.example.org").connect()


def test_disabled_during_test_does_not_overwrite_edit(catalog, monkeypatch):
    c = catalog
    sid = do(c, "save", fields=form())["id"]

    def fetch(*args):
        do(c, "save", sid, form(terms=""))
        return rss()

    monkeypatch.setattr(c.transport, "get", fetch)
    with pytest.raises(Invalid, match="CONFLICT"):
        do(c, "test", sid)
    assert not c.active() and c.view()["entries"][0]["status"] == "REVIEW"


def test_summary_only_persists_counts(catalog, make_run):
    from datetime import timedelta

    from pjt03.delivery.edition import Book
    from pjt03.entrypoints.rehearsal import rehearse

    r = rehearse(make_run(purpose="dev").store)[0].reports[0]
    c = catalog
    sid = do(c, "save", fields=form())["id"]
    do(c, "test", sid)
    do(c, "enable", sid)
    (src,) = c.active()
    event = replace(r.event, stories=(replace(r.event.lead, source=src),))
    report = replace(r, event=event)
    now = c.clock.now()
    c.record_metrics([report, report], Book(), now)
    assert Registry(c.path, c.clock, c.transport).view()["metrics"][sid]["candidates"] == 1
    assert r.event.lead.title not in c.path.read_text()
    assert not c.view()["metrics"][sid]["adopted"]
    with pytest.raises(Invalid, match="CONFLICT"):
        c.record_metrics([], Book(), now - timedelta(seconds=1))
    with pytest.raises(Invalid, match="MISSING"):
        c.record_metrics([r], Book(), now)
    with pytest.raises(Invalid, match="CONFIG"):
        do(c, "save", sid, form(metrics={"candidates": 4}))
    do(c, "save", sid, form(feed_url="https://feeds.example.org/renamed"))
    assert list(c.view()["metrics"]) == [sid]


def test_equivalent_root_paths_cannot_bypass_interval(catalog):
    do(catalog, "save", fields=form(feed_url="https://feeds.example.org"))
    with pytest.raises(Invalid, match="DUPLICATE"):
        do(catalog, "save", fields=form(feed_url="https://feeds.example.org/"))
