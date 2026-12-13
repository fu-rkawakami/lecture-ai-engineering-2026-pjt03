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
