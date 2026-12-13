"""Rehearse the 27th/28th cutover with no AWS account and no live articles."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pjt03.adapters.dynamo import Conflict
from pjt03.adapters.feed_http import Reply
from pjt03.collection.handover import hand_over
from pjt03.common.clock import CANDIDATE_START, JST, millis
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings

LAST = datetime(2026, 12, 27, 18, tzinfo=JST)


def test_only_source_limits_are_transferred(make_run, xml):
    old = make_run(
        Reply(200, xml, {"ETag": '"old"', "Retry-After": "21700"}), at=LAST, purpose="observe"
    )
    assert old.tick().status == "DONE"
    new = make_run(at=CANDIDATE_START, hours=(0, 6, 12, 18))
    args = old.store, new.store, "fixture", CANDIDATE_START
    key = hand_over(*args)
    assert new.state()["next_allowed_at"] == millis(CANDIDATE_START) + 100_000
    assert not {"last_success_slot", "etag", "snapshot_slot", "latest_slot"} & new.state().keys()
    assert not list(new.store.query("SRC#fixture", "RUN#"))
    assert new.tick().reason == "TOO_EARLY"
    assert not new.transport.requests
    assert new.tick(900).status == "DONE"
    assert new.transport.requests == [{}]
    after = new.state()
    assert hand_over(*args) == key and new.state() == after
    assert old.tick().status == "BLOCKED"


def test_stop_survives_cutover(make_run):
    old = make_run(Reply(403), at=LAST, purpose="observe")
    assert old.tick().reason == "FETCH_REFUSED"
    new = make_run(at=CANDIDATE_START, hours=(0,))
    hand_over(old.store, new.store, "fixture", CANDIDATE_START)
    assert new.tick().reason == "FETCH_REFUSED" and not new.transport.requests


def test_wrong_time_active_job_and_reverse_direction_are_rejected(make_run):
    old = make_run(Reply(503), at=LAST, purpose="observe")
    new = make_run(at=CANDIDATE_START, hours=(0,))
    with pytest.raises(ConfigError):
        hand_over(old.store, new.store, "fixture", CANDIDATE_START - timedelta(milliseconds=1))
    with pytest.raises(ConfigError):
        hand_over(new.store, old.store, "fixture", CANDIDATE_START)
    with pytest.raises(Conflict):
        hand_over(old.store, new.store, "fixture", CANDIDATE_START)
    assert old.tick().status == "WAITING"
    with pytest.raises(Conflict):
        hand_over(old.store, new.store, "fixture", CANDIDATE_START)
    assert not new.state() and "retired_at" not in old.state()
    old.clock.advance(6 * 3600)
    assert old.collector.collect(old.source, LAST).status == "MISSED"
    assert len(old.transport.requests) == 1
    hand_over(old.store, new.store, "fixture", CANDIDATE_START)
    assert new.state()["force_unconditional"]


def test_cutover_race_keeps_both_stores_intact(make_run, monkeypatch):
    old = make_run(Reply(403), at=LAST, purpose="observe")
    old.tick()
    new = make_run(at=CANDIDATE_START, hours=(0,))
    get = new.store.get

    def racing(*args):
        data = get(*args)
        row = old.state()
        row["next_allowed_at"] += 1
        old.store.commit(row)
        return data

    with monkeypatch.context() as m:
        m.setattr(new.store, "get", racing)
        with pytest.raises(Conflict):
            hand_over(old.store, new.store, "fixture", CANDIDATE_START)
    assert "retired_at" not in old.state()
    assert not new.state()


def test_dev_requires_mocked_local_input(make_run):
    with pytest.raises(ConfigError):
        Settings("course", "dev", None)
    with pytest.raises(ConfigError):
        Settings("local", "dev", LOCAL_ENDPOINT, True, True)
    r = make_run(at=LAST, purpose="dev")
    assert r.tick().reason == "NO_DUE_SLOT"
    r.source = replace(r.source, feed_url="https://example.org/feed/")
    assert r.tick().reason == "PURPOSE_DENIED"
    assert not r.transport.requests
