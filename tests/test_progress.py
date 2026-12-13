"""T01, T05: DynamoDB transactions, replay, revision fences and gap evidence."""

from datetime import datetime

import pytest

from pjt03.adapters.dynamo import Conflict
from pjt03.adapters.feed_http import Reply
from pjt03.collection import persistence
from pjt03.collection.persistence import resolve_gap
from pjt03.common.clock import JST, millis
from pjt03.common.config import digest
from pjt03.entrypoints.demo import demo
from pjt03.run_control.job import Job

DAY = 86400
LAST = "Tue, 29 Dec 2026 05:05:00 GMT"


def test_demo():
    result = demo()
    assert [x["今回の新規"] for x in result] == [2, 0, 0]
    assert [x["模擬GET"] for x in result] == [1, 0, 1]


def test_first_replay_same_and_update(make_run, xml):
    changed = xml.replace("架空の更新".encode(), "架空の新しい更新".encode())
    r = make_run(Reply(200, xml), Reply(200, xml), Reply(200, changed))
    a = r.tick()
    assert a.counts["created"] == 2
    assert r.tick().reason == "ALREADY_DONE"
    assert len(r.transport.requests) == 1
    b = r.tick(DAY)
    assert b.counts["known"] == 2 and b.counts["created"] == 0
    c = r.tick(DAY)
    assert (c.counts["updated"], c.counts["known"]) == (1, 1)
    pk = "ARTICLE#" + digest(b"https://news.example.invalid/start")
    assert len(list(r.store.query(pk, "VER#"))) == 2
    assert r.state()["last_success_slot"] == c.slot_id
    assert not r.store.get("SRC#fixture", "GAP#" + b.slot_id)


@pytest.mark.parametrize(
    ("validators", "expected"),
    [
        ({"last-modified": LAST}, {"If-Modified-Since": LAST}),
        ({"ETag": '"sample"', "Last-Modified": LAST}, {"If-None-Match": '"sample"'}),
        ({}, {}),
    ],
)
def test_validators(make_run, xml, validators, expected):
    r = make_run(Reply(200, xml, validators), Reply(304))
    first = r.tick()
    second = r.tick(DAY)
    assert r.transport.requests == [{}, expected]
    state = r.state()
    assert state["snapshot_slot"] == first.slot_id
    if expected:
        assert second.reason == "NOT_MODIFIED" and second.counts["received"] == 0
        assert state["last_success_slot"] == second.slot_id
    else:
        assert second.reason == "INVALID_FEED"
        assert state["last_success_slot"] == first.slot_id


def test_empty_broken_and_valid(make_run, xml):
    r = make_run(
        Reply(200, xml, {"etag": "v1"}),
        Reply(200, b"<rss><channel/></rss>"),
        Reply(200, b"bad"),
        Reply(200, xml),
    )
    a = r.tick()
    b = r.tick(DAY)
    assert b.status == "DONE" and b.counts["received"] == 0
    assert r.state()["snapshot_slot"] == a.slot_id
    assert r.tick(DAY).reason == "INVALID_FEED"
    assert r.state()["last_success_slot"] == b.slot_id
    assert r.tick(DAY).counts["known"] == 2
    assert r.transport.requests == [{}, {"If-None-Match": "v1"}, {}, {}]


def test_open_gap_requires_evidence(make_run, xml):
    # Same publication times; no shared URL. A following 304 cannot resolve the gap.
    r = make_run(
        Reply(200, xml),
        Reply(200, xml.replace(b".invalid/", b".invalid/other/"), {"ETag": "v2"}),
        Reply(304),
    )
    r.tick()
    s = r.tick(DAY)
    assert s.reason == "GAP_SUSPECTED" and s.counts["created"] == 2
    assert r.tick(DAY).reason == "NOT_MODIFIED"
    key = "GAP#" + s.slot_id
    assert r.store.get("SRC#fixture", key)["status"] == "OPEN"
    now = millis(r.clock.now())
    assert not resolve_gap(r.store, "fixture", s.slot_id, "", now)
    assert resolve_gap(r.store, "fixture", s.slot_id, "test-history-1", now)
    assert r.store.get("SRC#fixture", key)["status"] == "RESOLVED"
    assert not resolve_gap(r.store, "fixture", s.slot_id, "other", now)


def test_daily_issue_replaces_all_urls(make_run, xml):
    def issue(day, body):
        return body.replace(
            b"<channel>", f"<channel><pubDate>{day} Dec 2026 00:00:00 -0500</pubDate>".encode()
        )

    r = make_run(
        Reply(200, issue("Tue, 29", xml)),
        Reply(
            200,
            issue(
                "Wed, 30",
                xml.replace(b"/start", b"/abc")
                .replace(b"/late", b"/xyz")
                .replace(b"/before", b"/old"),
            ),
        ),
        Reply(200, issue("Wed, 30", xml)),
        kind="daily",
    )
    assert r.tick().reason == "OK"
    assert r.tick(DAY).reason == "OK"
    assert r.tick(DAY).reason == "GAP_SUSPECTED"


def test_interrupt_after_one_item_resume_no_get(make_run, monkeypatch):
    r = make_run()
    original = persistence._write_one

    def stop(job, item):
        original(job, item)
        raise RuntimeError("simulated termination")

    with monkeypatch.context() as m:
        m.setattr(persistence, "_write_one", stop)
        with pytest.raises(RuntimeError):
            r.tick()
    state = r.state()
    assert "last_success_slot" not in state
    assert r.record(state["active_slot"])["next_item"] == 1
    assert r.tick(779.999).reason == "LEASE_BUSY"
    result = r.tick(0.001)
    assert result.status == "DONE" and result.counts["created"] == 2
    assert result.attempt_no == 1 and result.resume_count == 1
    assert len(r.transport.requests) == 1


def test_resume_verified_pages_before_promotion(make_run, monkeypatch):
    r = make_run()

    def interrupt(*args):
        raise RuntimeError()

    with monkeypatch.context() as m:
        m.setattr(persistence, "_promote", interrupt)
        with pytest.raises(RuntimeError):
            r.tick()
    result = r.tick(780)
    assert result.status == "DONE" and len(r.transport.requests) == 1


def test_partial_pages_do_not_leak_into_next_attempt(make_run, monkeypatch, xml):
    r = make_run(Reply(200, xml), Reply(200, xml.replace(b"/start", b"/changed")))
    orig = r.store.commit

    def stop(*rows, **kwargs):
        if rows[-1]["sk"].startswith("PART#1#000001"):
            raise RuntimeError()
        orig(*rows, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(r.store, "commit", stop)
        m.setattr("pjt03.collection.snapshot.PAGE_BYTES", 150)
        with pytest.raises(RuntimeError):
            r.tick()
    assert r.tick(780).status == "WAITING"
    done = r.tick(120)
    assert done.attempt_no == 2 and done.counts["created"] == 2
    assert r.record(done.slot_id)["staged_attempt"] == 2
    assert not r.store.get("ARTICLE#" + digest(b"https://news.example.invalid/start"), "META")
    assert r.store.get("ARTICLE#" + digest(b"https://news.example.invalid/changed"), "META")


def test_stale_revision_and_lease_do_not_write(make_run):
    r = make_run()
    key = "20261229T0900Z"
    values = dict(
        config_hash="a",
        code_rev="b",
        source_hash="c",
        dependency_hash="d",
        slot_at=millis(r.clock.now()),
        next_slot_at=millis(r.clock.now()) + DAY * 1000,
        end_at=millis(r.clock.now()) + DAY * 1000,
    )
    old = Job.acquire(r.store, r.clock, "fixture", key, values)
    saved = dict(old.run)
    r.clock.advance(780)
    current = Job.acquire(r.store, r.clock, "fixture", key, values)
    with pytest.raises(Conflict):
        r.store.commit(
            saved, dict(pk="wrong", sk="insert"), guard=(old.owner, millis(r.clock.now()))
        )
    assert not r.store.get("wrong", "insert")
    assert r.record(key)["owner"] == current.owner
    with pytest.raises(Conflict):
        r.store.commit(current.run, guard=("wrong", millis(r.clock.now())))
    assert current.run["revision"] == r.record(key)["revision"]


def test_budget_pause_and_revision_mismatch(make_run):
    r = make_run()
    r.collector.remaining_s = lambda: 130
    early = r.tick()
    assert early.reason == "TIME_SLICE" and early.attempt_no == 0
    r.collector.remaining_s = lambda: 600
    r.collector.code_rev = "different"
    assert r.tick(900).reason == "REVISION_MISMATCH"
    r.collector.code_rev = "test"
    assert r.tick().status == "DONE"
    assert len(r.transport.requests) == 1


def test_observation_window_and_activation(make_run, xml):
    early = datetime(2026, 12, 14, 0, tzinfo=JST)
    r = make_run(Reply(200, xml), purpose="observe", hours=(0, 6, 12, 18), at=early)
    r.collector.activated_at = datetime(2026, 12, 14, 0, 1, tzinfo=JST)
    assert r.tick().reason == "NO_DUE_SLOT"
    assert r.tick(21600).counts["held"] == 4
    assert r.store.table.startswith("pjt03-local-observe")
    assert len(r.transport.requests) == 1
