from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.common.clock import JST
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings


def test_local_observation_must_not_use_cloud_table():
    settings = Settings("local", "observe", LOCAL_ENDPOINT, True, True)
    wrong = SimpleNamespace(meta=SimpleNamespace(endpoint_url="https://example.invalid"))
    with pytest.raises(ConfigError):
        Store(wrong, settings)


def test_redirect_is_not_followed(monkeypatch, source):
    calls = []

    class MockResponse:
        status = 302

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def getheaders(self):
            return [("Location", "https://redirect.example.invalid")]

        def read(self, *args):
            pytest.fail("unexpected body read")

    class Connection:
        def __init__(self, host, port, timeout, context):
            calls.append((host, port))
            self.sock = SimpleNamespace(settimeout=lambda x: None)

        def connect(self):
            pass

        def request(self, method, path, headers):
            assert method == "GET" and path == "/feed/"

        def getresponse(self):
            return MockResponse()

        def close(self):
            pass

    monkeypatch.setattr("pjt03.adapters.feed_http.HTTPSConnection", Connection)
    response = HttpsFeed({source.policy_id: source.fingerprint}).get(source, {})
    assert response.status == 302 and not response.headers
    assert calls == [("news.example.invalid", 443)]


def test_rolling_gap_even_with_one_shared_link(make_run, xml):
    new = xml.replace(b"27 Dec 2026", b"29 Dec 2026").replace(b"28 Dec 2026", b"29 Dec 2026")
    r = make_run(Reply(200, xml), Reply(200, new))
    r.tick()
    assert r.tick(86400).reason == "GAP_SUSPECTED"


def test_missing_first_attempt_and_late_event(make_run, xml):
    when = datetime(2026, 12, 29, 0, tzinfo=JST)
    r = make_run(Reply(200, xml), hours=(0, 6, 12, 18), at=when)
    assert r.tick(6 * 3600 + 900).status == "DONE"
    assert r.collector.collect(r.source, when).reason == "WINDOW_CLOSED"
    assert len(r.transport.requests) == 1


def test_daily_weekend_issue_does_not_reuse_weekday_etag(make_run):
    def daily(pub):
        return Reply(
            200,
            ("<rss><channel><pubDate>" + pub + "</pubDate></channel></rss>").encode(),
            {"ETag": "stale"},
        )

    r = make_run(
        daily("Fri, 01 Jan 2027 00:00:00 -0500"),
        daily("Mon, 04 Jan 2027 00:00:00 -0500"),
        kind="daily",
        at=datetime(2027, 1, 1, 18, tzinfo=JST),
    )
    assert r.tick().status == "DONE"
    assert r.tick(3 * 86400).reason == "OK"
    assert r.transport.requests == [{}, {}]


def test_content_digest_in_parts_not_article_id(make_run, xml):
    def response(value):
        return Reply(
            200, xml.replace(b"<item>", b"<item><description>" + value + b"</description>")
        )

    r = make_run(response(b"initial"), response(b"changed"))
    r.source = replace(r.source, allow_description_hash=True)
    a = r.tick()
    b = r.tick(86400)
    assert a.counts["created"] == 2 and b.counts["known"] == 2

    def observed(row):
        return next(r.store.query("JOB#fixture#" + row.slot_id, "PART#"))["items"][0]

    assert observed(a)["description_sha256"] != observed(b)["description_sha256"]
    assert observed(a)["version_id"] == observed(b)["version_id"]


def test_bad_retry_after_blocks_automatic_calls(make_run):
    r = make_run(Reply(429, headers={"Retry-After": "no idea"}))
    assert r.tick().reason == "FETCH_CONFIG_ERROR"
    assert r.tick(86400).status == "BLOCKED"
    assert len(r.transport.requests) == 1


def test_lost_lease_during_get_does_not_publish(make_run, monkeypatch, xml):
    r = make_run(Reply(200, xml))

    def delayed(*args):
        r.clock.advance(781)
        return Reply(200, xml)

    with monkeypatch.context() as m:
        m.setattr(r.transport, "get", delayed)
        assert r.tick().reason == "LEASE_LOST"
    assert not r.state().get("last_success_at")
    assert r.tick().reason == "OUTCOME_UNKNOWN"
    assert r.tick(119).counts["created"] == 2
