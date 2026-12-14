"""No wall-clock wait or real RSS access. Exercise the 14-day Scheduler cadence."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pjt03.adapters.feed_http import Reply
from pjt03.collection.monitor import check_observation, observation_slots
from pjt03.common.clock import JST
from pjt03.common.config import ConfigError
from pjt03.entrypoints.collect import dispatch

START = datetime(2026, 12, 14, tzinfo=JST)
HOURS = (0, 6, 12, 18)


def test_not_due_unstarted_and_not_enabled(make_run):
    r = make_run(at=START, purpose="observe", hours=HOURS)
    now = START + timedelta(hours=7, minutes=15)

    def read(source, when):
        return check_observation(r.store, source, when, now)

    assert read(replace(r.source, hours_jst=(18,)), START)["status"] == "NOT_DUE"
    assert read(r.source, now)["status"] == "NOT_YET_ACTIVE"
    missing = read(r.source, START)
    assert missing["unstarted"] == 2 and missing["status"] == "CHECK"
    assert read(replace(r.source, enabled=False), START)["status"] == "SOURCE_DISABLED"
    assert not r.transport.requests
    assert not list(r.store.query("SRC#fixture", "RUN#"))


def test_invalid_monitor_purpose(make_run):
    r = make_run()
    with pytest.raises(ConfigError):
        check_observation(r.store, r.source, START, START)


def test_observation_does_not_display_content(make_run):
    r = make_run(Reply(403), at=START, purpose="observe", hours=HOURS)
    r.tick()
    report = check_observation(r.store, r.source, START, START)
    assert report["status"] == "BLOCKED" and report["missed"] == 1
    assert not {"title", "url", "items", "payload"} & report.keys()


def test_nothing_due_before_first_slot(make_run):
    r = make_run(at=START, purpose="observe")
    out = dispatch({"scheduled_at": START.isoformat()}, r.collector, (r.source,))
    assert out["status"] == "SKIPPED" and out["reason"] == "NO_DUE_SLOT"
    assert not r.transport.requests


def test_missing_tick_then_304_needs_full_snapshot(make_run, xml):
    snapshot = Reply(200, xml, {"ETag": '"one"'})
    r = make_run(snapshot, Reply(304), snapshot, hours=HOURS)
    first = r.tick()
    assert first.status == "DONE"
    # The 00:00 slot has no invocation. The 06:00 validator cannot fill the gap.
    assert r.tick(12 * 3600).reason == "INVALID_FEED"
    assert "unobserved_since" in r.state()
    assert r.state()["force_unconditional"]
    assert r.tick(6 * 3600).status == "DONE"
    assert r.transport.requests == [{}, {}, {}]
    assert "unobserved_since" not in r.state()


def test_one_time_budget_for_all_sources(make_run, monkeypatch):
    r = make_run()
    sources = (r.source, replace(r.source, source_id="fixture_b"))
    get = r.transport.get

    def slow(*args):
        result = get(*args)
        r.clock.advance(580)
        return result

    monkeypatch.setattr(r.transport, "get", slow)
    event = {"scheduled_at": r.clock.now().isoformat()}
    out = dispatch(event, r.collector, sources)
    first, second = out["results"]
    assert out["status"] == "INCOMPLETE"
    assert first["status"] == "DONE"
    assert second["reason"] == "TIME_SLICE" and second["attempt_no"] == 0
    assert len(r.transport.requests) == 1


def test_slow_reservation_does_not_send_over_budget(make_run, monkeypatch):
    r = make_run()
    commit = r.store.commit

    def delayed_commit(*rows, **kwargs):
        commit(*rows, **kwargs)
        if any(row.get("status") == "RESERVED" for row in rows):
            r.clock.advance(2)

    monkeypatch.setattr(r.store, "commit", delayed_commit)
    out = r.collector.collect(r.source, r.clock.now(), invocation_start=-574)
    assert out.reason == "TIME_SLICE" and out.attempt_no == 1
    assert not r.transport.requests
    assert r.tick(898).status == "DONE"
    assert len(r.transport.requests) == 1


def test_14_days_of_scheduled_checks(make_run, xml):
    # An unchanged representation after the first snapshot. No IDs or article content in the report.
    rss = xml.replace(b"27 Dec 2026", b"13 Dec 2026").replace(b"28 Dec 2026", b"13 Dec 2026")
    rss = rss.replace(b"14:59:59", b"08:59:59").replace(b"15:00:00", b"09:01:00")
    first = Reply(200, rss, {"ETag": '"fixture"'})
    # Order of actual requests: first feed at 00, 06, 12, 18. Other feeds start at 18.
    r = make_run(
        first,
        Reply(304),
        Reply(304),
        Reply(304),
        first,
        first,
        *[Reply(304)] * 78,
        at=START,
        purpose="observe",
        hours=HOURS,
    )
    sources = (
        r.source,
        replace(r.source, source_id="fixture_b", hours_jst=(18,)),
        replace(r.source, source_id="fixture_c", hours_jst=(18,)),
    )
    assert [len(observation_slots(s)) for s in sources] == [56, 14, 14]
    expected = [0, 0, 0]
    for _ in range(14 * 96):
        at = r.clock.now()
        output = dispatch({"scheduled_at": at.isoformat()}, r.collector, sources)
        assert output["status"] == "DONE"
        assert len(output["results"]) == 3
        for i, (s, row) in enumerate(zip(sources, output["results"], strict=True)):
            if at in observation_slots(s):
                assert row["status"] == "DONE" and row["reason"] in ("OK", "NOT_MODIFIED")
                expected[i] += 1
            else:
                assert row["reason"] in ("NO_DUE_SLOT", "ALREADY_DONE")
        assert len(r.transport.requests) == sum(expected)
        if at.astimezone(JST).time().isoformat() == "07:15:00":
            for s in sources:
                summary = check_observation(r.store, s, START, at)
                assert summary["status"] in ("OK", "NOT_DUE")
        r.clock.advance(900)
    assert len(r.transport.requests) == 84 and expected == [56, 14, 14]
    for count, source in zip(expected, sources, strict=True):
        report = check_observation(r.store, source, START, r.clock.now())
        assert report["done"] == report["due"] == count and report["status"] == "OK"


def test_custom_evening_hours_do_not_create_slots_outside_observation(make_run):
    first = START
    r = make_run(at=first, purpose="observe", hours=(10, 18, 21))
    r.collector.activated_at = START - timedelta(hours=6)
    slots = observation_slots(r.source)
    assert len(slots) == 41
    assert slots[0] == first + timedelta(hours=10)
    assert slots[-1] == START + timedelta(days=13, hours=18)
    assert r.tick().reason == "NO_DUE_SLOT"
    assert not r.transport.requests
    outcome = r.tick((13 * 24 + 21) * 3600)
    assert outcome.slot_id == "20261227T0900Z"
    assert outcome.reason == "GAP_SUSPECTED"  # the earlier 13 days were deliberately skipped
    assert r.tick(15 * 60).reason == "ALREADY_DONE"
    assert r.tick(3 * 3600).reason == "NO_DUE_SLOT"
    assert len(r.transport.requests) == 1
