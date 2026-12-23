"""Synthetic December boundary checks. Never reopen an older issue or extend retention."""

from datetime import timedelta

import pytest
from test_cloud_notes import feed
from test_discovery_pipeline import DAY, NOW, XML
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_feed_rules import RULE
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.common.clock import millis
from pjt03.daily import early
from pjt03.daily.approval import article_seal, is_approved, proof_binding
from pjt03.daily.desk import minute
from pjt03.daily.publication import prepare_issue
from pjt03.discovery.cloud_notes import notes
from pjt03.discovery.matching import _releases

FIRST = early.WEEK_FIRST
MORNING = minute(FIRST, 7)


@pytest.fixture
def signed(isolated, monkeypatch):
    store, clock = isolated
    clock.at = minute(FIRST - timedelta(days=1), 16)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (draft,) = store.query("NEWS", "")
    assert draft["freshness_version"] == early.WEEK_VERSION
    assert draft["proof_binding"] == proof_binding(draft)
    assert draft["proof_binding"] != proof_binding(dict(draft, freshness_version="other"))
    assert draft["review_until"] == millis(minute(FIRST, 7, 15)) // 1000
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["sk"],
            version=1,
            action="approve",
            confirmed=True,
            reason="架空の出典",
        ),
    )
    row = store.get("NEWS", draft["sk"])
    assert is_approved(row)
    assert not is_approved(dict(row, freshness_version="other"))
    return row


def issue(row, age_ms, *, now=MORNING, limit=5):
    row = dict(row, published_at=millis(MORNING) - age_ms)
    row["seal"] = article_seal(row)
    return prepare_issue([row], {}, now, row["grant"], limit=limit)[0]


def test_first_issue_inclusive_window_only(signed):
    age = 168 * 3600_000
    assert issue(signed, age)["ids"] == [signed["sk"]]
    assert issue(signed, age + 1)["stale"] == 1
    assert issue(signed, age, now=MORNING + timedelta(milliseconds=1))["stale"] == 1
    assert not issue(signed, -1)["ids"]
    assert not issue(dict(signed, deadline=millis(MORNING)), age)["ids"]
    del signed["freshness_version"]
    assert issue(signed, early.MAX_AGE)["ids"] == [signed["sk"]]
    assert issue(signed, early.MAX_AGE + 1)["stale"] == 1


def test_missed_and_overflow_do_not_get_a_second_week(signed):
    assert issue(signed, 96 * 3600_000, limit=0)["carry"] == 0
    signed.pop("carry_until", None)
    tomorrow = MORNING + timedelta(days=1)
    assert issue(signed, 48 * 3600_000, now=tomorrow)["ids"] == [signed["sk"]]
    assert issue(signed, 48 * 3600_000 + 1, now=tomorrow)["stale"] == 1
    assert not issue(signed, 96 * 3600_000, now=tomorrow)["ids"]


def test_feed_calendar_edge_and_actual_instant():
    # Feb 8, 07:00 JST minus exactly seven days is Jan 31 in UTC.
    edge = XML.replace(b"07 Feb 2027 05:00:00", b"31 Jan 2027 22:00:00")
    assert len(_releases(RULE, edge, DAY, NOW)) == 1
    assert not _releases(RULE, edge.replace(b"22:00:00", b"21:59:59"), DAY, NOW)
    assert early.freshness_hours(FIRST - timedelta(days=1)) == 72
    assert early.freshness_hours(FIRST) == 168
    assert not notes(feed(), FIRST - timedelta(days=1), MORNING - timedelta(days=2))
    assert notes(feed(), FIRST, MORNING - timedelta(days=1))
    assert not notes(feed(), FIRST + timedelta(days=2), MORNING)


def test_date_only_record_is_not_an_exact_timestamp():
    from test_discovery_board import _batch, _hit, _res

    from pjt03.common.config import Hold
    from pjt03.discovery.board import project
    from pjt03.discovery.briefs import _fresh

    edge = _hit("durability", "d1", "Edge day", day="2026-12-17")
    prior = _hit("durability", "d2", "Previous", day="2026-12-16")
    batch = _batch(results=[_res("durability", "DONE", [edge, prior])])
    assert project(batch, FIRST - timedelta(days=1), ("durability",))["total"] == 0
    assert project(batch, FIRST, ("durability",))["total"] == 1
    at = millis(MORNING)
    with pytest.raises(Hold, match="OUTSIDE_WINDOW"):
        _fresh(edge.day, None, at, at)
    _fresh("2026-12-18", None, at, at)
    with pytest.raises(Hold, match="OUTSIDE_WINDOW"):
        _fresh("2026-12-18", None, millis(MORNING + timedelta(days=1)), at)
