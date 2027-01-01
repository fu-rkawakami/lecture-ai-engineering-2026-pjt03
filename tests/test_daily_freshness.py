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
            confirmed_article_format="legacy",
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


def test_one_more_morning_uses_the_original_week(signed):
    tomorrow = MORNING + timedelta(days=1)
    age = 96 * 3600_000
    assert issue(signed, age, limit=0)["carry"] == 1
    assert issue(signed, age, now=tomorrow)["ids"] == [signed["sk"]]
    assert issue(signed, age, now=tomorrow, limit=0)["carry"] == 0
    assert not issue(signed, age, now=tomorrow + timedelta(days=1))["ids"]
    # On the third morning this source is still only 65 hours old.
    recent = 17 * 3600_000
    assert issue(signed, recent, limit=0)["carry"] == 1
    assert issue(signed, recent, now=tomorrow, limit=0)["carry"] == 0
    assert not issue(signed, recent, now=tomorrow + timedelta(days=1))["ids"]
    edge = 168 * 3600_000 - 24 * 3600_000 - 15 * 60_000
    assert issue(signed, edge, now=tomorrow)["ids"]
    assert not issue(signed, edge + 1, now=tomorrow)["ids"]
    assert issue(signed, edge + 1, limit=0)["age_overflow"] == 1
    assert not issue(signed, edge, now=tomorrow + timedelta(minutes=15, milliseconds=1))["ids"]


def test_no_week_extension_without_a_valid_carry(signed):
    signed["carry_until"] += 1
    assert issue(signed, 96 * 3600_000, limit=0)["carry"] == 0
    signed.pop("carry_until", None)
    tomorrow = MORNING + timedelta(days=1)
    assert issue(signed, 48 * 3600_000, now=tomorrow)["ids"] == [signed["sk"]]
    assert issue(signed, 48 * 3600_000 + 1, now=tomorrow)["stale"] == 1
    assert not issue(signed, 96 * 3600_000, now=tomorrow)["ids"]


def test_approved_hours_follow_target_morning(isolated, signed, monkeypatch):
    from pjt03.daily.desk import Desk

    _, clock = isolated
    monkeypatch.setattr(Desk, "rows", lambda self, saved=None: [signed])

    def hours():
        return call(isolated, "admin/desk")["articles"][0]["freshness_hours"]

    assert hours() == 168
    clock.at = MORNING + timedelta(days=1, minutes=-20)
    assert hours() == 168
    signed.pop("carry_until")
    signed["seal"] = article_seal(signed)
    assert hours() == 72


def test_approved_hours_after_morning_issue_is_final(isolated, signed, monkeypatch):
    from pjt03.daily.desk import Desk

    store, clock = isolated
    monkeypatch.setattr(Desk, "rows", lambda self, saved=None: [signed])
    clock.at = MORNING + timedelta(minutes=5)

    def hours():
        return call(isolated, "admin/desk")["articles"][0]["freshness_hours"]

    signed.pop("carry_until")
    signed["seal"] = article_seal(signed)
    assert hours() == 168
    published, _ = prepare_issue([], {}, MORNING, signed["grant"], limit=5)
    store.commit(published)
    assert hours() == 72


def test_empty_discovery_uses_issue_day(isolated):
    from pjt03.operations.discovery import dashboard

    _, clock = isolated
    clock.at = minute(FIRST - timedelta(days=1), 15, 59)
    before = dashboard(*isolated)
    assert before["day"] == "2026-12-23" and before["freshness_hours"] == 72
    clock.advance(60)
    after = dashboard(*isolated)
    assert after["day"] == "2026-12-24" and after["freshness_hours"] == 168


def test_week_carry_after_the_first_purge(isolated, monkeypatch):
    store, clock = isolated
    clock.at = minute(FIRST - timedelta(days=1), 16)
    calls = mock_services(
        isolated, monkeypatch, lambda at, **kw: ir(at=at - timedelta(days=4), **kw)
    )
    assert wake(isolated) == "DONE"
    (row,) = store.query("NEWS", "")
    assert early.carry_deadline(row) == millis(minute(FIRST + timedelta(days=1), 7, 15)) // 1000
    assert not early.carry_deadline(dict(row, freshness_version="unknown"))
    clock.at = minute(FIRST, 7)
    wake(isolated)
    assert not call(isolated, "v1/news")["items"]
    clock.advance(900)
    wake(isolated)
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["carried"] and draft["facts"] and not draft["approval_closed"]
    assert draft["freshness_hours"] == 168
    clock.at = minute(FIRST + timedelta(days=1), 6, 45)
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="確認",
        ),
    )
    assert not store.get("NEWS", row["sk"])["evidence"]["facts"]
    clock.advance(900)
    wake(isolated)
    published = call(isolated, "v1/news")["items"][0]
    assert published["date"] == str(FIRST + timedelta(days=1))
    assert "freshness_hours" not in published
    assert "freshness_hours" not in call(isolated, "admin/desk")["articles"][0]
    assert calls == ["rss", "select", "article", "check", "question"]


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


@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_six_decision_after_carry_cleanup(isolated, monkeypatch, repaired, action):
    from test_six_articles import approval, paper

    store, clock = isolated
    clock.at = minute(FIRST - timedelta(days=1), 16)
    paper(isolated, monkeypatch, fail=int(repaired))
    (row,) = store.query("NEWS", "")
    assert ("previous" in row) == repaired
    clock.at = minute(FIRST, 7)
    wake(isolated)
    clock.advance(900)
    wake(isolated)
    clock.at = minute(FIRST + timedelta(days=1), 6, 40)
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["carried"] and "previous" not in store.get("NEWS", row["sk"])
    request = (
        approval(draft)
        if action == "approve"
        else dict(
            id=draft["id"], version=draft["version"], action=action, confirmed=False, reason="確認"
        )
    )
    call(isolated, "admin/decision", request)
    reviewed = call(isolated, "admin/desk")["articles"][0]
    assert reviewed.get("freshness_hours") == (168 if action == "approve" else None)
    assert store.get("NEWS", row["sk"])["state"] == (
        "APPROVED" if action == "approve" else "REJECTED"
    )


def test_carry_cleanup_does_not_rebind_invalid_draft(isolated, monkeypatch):
    from test_six_articles import paper

    from pjt03.common.config import Hold
    from pjt03.daily.approval import check_draft_version
    from pjt03.daily.retention import _clear_news

    store, clock = isolated
    clock.at = minute(FIRST - timedelta(days=1), 16)
    paper(isolated, monkeypatch, fail=1)
    (row,) = store.query("NEWS", "")
    assert "previous" in row
    row["draft_binding"] = "invalid"
    store.commit(row)
    _clear_news(store, row["review_until"])
    saved = store.get("NEWS", row["sk"])
    assert "previous" not in saved
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        check_draft_version(saved)
