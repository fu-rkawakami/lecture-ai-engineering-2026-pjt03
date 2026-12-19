"""Owner-only Google release notes. The public endpoint is never called in these tests."""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_cloud_notes import DAY, FEATURE, feed
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.daily.desk import Desk, minute
from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.types import Invalid
from pjt03.operations import cloud_updates as updates
from pjt03.operations import discovery, feed_rules, runtime


@pytest.fixture
def job(isolated):
    store, clock = isolated
    binding = store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["durability"],
            metadata=True,
            search_bounds_verified=False,
            policy_id="test",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(binding)
    permit = runtime.active(store, clock.at)
    desk = Desk(store, clock, permit)
    journal = discovery._journal(store, clock, DAY, permit, binding["discovery_plan"])
    journal.runs.get = Mock(return_value=feed())
    clock.at = minute(DAY - timedelta(days=1), 17, 15)
    return desk, journal


def register(desk, **changes):
    rule = dict(
        updates.SCOPE,
        interval=60,
        until=early.LAST.date().isoformat(),
        action="add",
        confirmed=True,
    )
    rule.update(changes)
    feed_rules.manage(desk.store, desk.clock, rule)
    (key,) = desk.store.get("SETUP", "READY")["feed_rules"]
    return key


def remove(desk, key):
    feed_rules.manage(desk.store, desk.clock, dict(action="remove", id=key))


def test_approved_feature_can_resume_but_not_after_withdrawal(job):
    desk, journal = job
    key = register(desk)
    desk.clock.advance(3600)
    (event,), calls = updates.collect(desk, DAY, journal)
    handler = calls[event.event_id]
    handler.guard(event)
    assert handler.rights["rule_id"] == key
    assert handler.rights["event"] == event.event_id
    assert handler.rights["version"] == event.lead.version
    assert handler.rights["license"] == cloud.LICENSE
    assert handler.rights["review_until"] == millis(minute(DAY, 7, 15)) // 1000
    assert handler.request(event, "select", {})[1].find(b"gemini-marble") >= 0
    assert not desk.store.get("NEWS", event.event_id)
    desk.clock.advance(900)
    (again,), resumed = updates.collect(desk, DAY, journal)
    assert event == again
    assert resumed[event.event_id].rights == handler.rights
    journal.runs.get.assert_called_once_with(cloud.FEED, (cloud.FEED,), kind="rss")
    remove(desk, key)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        resumed[event.event_id].guard(event)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        updates.collect(desk, DAY, journal)


def test_unapproved_or_late_feed_does_not_fetch(job):
    desk, journal = job
    assert updates.collect(desk, DAY, journal) == ([], {})
    desk.clock.advance(3600)
    register(desk)
    assert updates.collect(desk, DAY, journal) == ([], {})
    journal.runs.get.assert_not_called()


def test_replay_rejects_modified_cache(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    updates.collect(desk, DAY, journal)
    cached = desk.store.get("CACHE", f"CLOUD_NOTES#{DAY}")
    cached["rows"][0]["facts"] = ["Unverified content."]
    desk.store.commit(cached)
    with pytest.raises(Hold, match="EVIDENCE_CHANGED"):
        updates.collect(desk, DAY, journal)
    assert journal.runs.get.call_count == 1


def test_rejects_withdrawal_during_fetch(job):
    desk, journal = job
    key = register(desk)
    desk.clock.advance(3600)

    def revoke(*args, **kwargs):
        remove(desk, key)
        return feed()

    journal.runs.get.side_effect = revoke
    with pytest.raises((Hold, Conflict)):
        updates.collect(desk, DAY, journal)
    assert not desk.store.get("CACHE", f"CLOUD_NOTES#{DAY}")
    assert not desk.store.get("SETUP", "READY")["primary_approvals"]


def test_ambiguous_response_cannot_retry_or_grant(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    journal.runs.get.return_value = feed(FEATURE + FEATURE)
    with pytest.raises(Invalid):
        updates.collect(desk, DAY, journal)
    with pytest.raises(Hold, match="CLOUD_UNCONFIRMED"):
        updates.collect(desk, DAY, journal)
    assert not desk.store.get("SETUP", "READY")["primary_approvals"]
    assert journal.runs.get.call_count == 1


def test_separate_identities_on_one_page(job):
    desk, journal = job
    register(desk)
    desk.clock.advance(3600)
    journal.runs.get.return_value = feed(
        FEATURE + FEATURE.replace("Marble", "Stone").replace("marble", "stone")
    )
    events, calls = updates.collect(desk, DAY, journal)
    assert len(events) == len(calls) == 2
    assert len({e.event_id for e in events}) == 2
    for e in events:
        calls[e.event_id].guard(e)
    with pytest.raises(Hold):
        calls[events[0].event_id].validate(events[1], desk.now())


def test_recovery_target_is_not_submitted_again_at_night(job):
    desk, journal = job
    desk.clock.at = minute(DAY, 10)
    register(desk)
    issue = DAY + timedelta(days=1)
    journal.runs.day = issue
    target = FEATURE.replace("Marble", "Helium").replace("marble", "helium")
    journal.runs.get.return_value = feed(target + FEATURE)
    (event,), _ = updates.collect(desk, issue, journal, recovery_title="Gemini Helium (GA)")
    assert event.lead.title == "Gemini Helium (GA)"
    desk.clock.at = minute(DAY, 18, 3)
    (other,), _ = updates.collect(desk, issue, journal)
    assert other.lead.title == "Gemini Marble (GA)"
    assert len(desk.store.get("SETUP", "READY")["primary_approvals"]) == 2
