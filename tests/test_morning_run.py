"""The daily morning function shares one lease across publication attempts."""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_operations import MORNING, call, mock_services, probe, start, wake, worker
from test_operations import env as env
from test_operations_discovery import run

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import FixtureClock, millis, slot_id
from pjt03.operations.morning import Interrupted, MorningRun

DAY = MORNING.date().isoformat()
KEY = "RUN#MORNING#" + DAY


def test_lease_expiry_and_stale_owner(env):
    store, clock = env
    start(env)
    grant = store.get("SETUP", "READY")["grant"]
    first = MorningRun(store, FixtureClock(MORNING), MORNING, 0, None)
    first.acquire(grant)
    assert first.row["lease_until"] == millis(MORNING) + 180_000
    clock.at = MORNING + timedelta(milliseconds=179_999)
    successor = MorningRun(store, clock, MORNING, 0, None)
    with pytest.raises(Interrupted, match="LEASE_BUSY"):
        successor.acquire(grant)
    clock.advance(0.001)
    successor.acquire(grant)
    # A stale owner's own clock may not have seen expiry. Fence the write
    # and the release in DynamoDB, and stop it before another probe.
    with pytest.raises(Interrupted, match="LEASE_LOST"):
        first.before_probe()
    with pytest.raises(Conflict):
        first.commit(dict(pk="ISSUE", sk=DAY), active_grant=grant)
    with pytest.raises(Interrupted, match="LEASE_LOST"):
        first.release("FAILED")
    assert not store.get("ISSUE", DAY)
    assert store.get("SCHEDULED", KEY)["owner"] == successor.row["owner"]
    successor.release("TIME_SLICE")


def test_cutoff_and_budget_are_independent_of_lease(env):
    store, clock = env
    start(env)
    clock.at = MORNING
    owner = MorningRun(store, clock, MORNING, 0, None)
    owner.acquire(store.get("SETUP", "READY")["grant"])
    clock.elapsed = 89.999
    assert owner.get("SETUP", "READY")
    with pytest.raises(Interrupted, match="TIME_SLICE"):
        owner.before_probe()  # 4 second request cannot fit
    clock.elapsed = 90
    with pytest.raises(Interrupted, match="TIME_SLICE"):
        owner.get("SETUP", "READY")
    clock.at = MORNING + timedelta(minutes=3)
    with pytest.raises(Interrupted, match="LEASE_LOST"):
        owner.release("FAILED")
    # A wall-clock jump must stop publication even with monotonic time left.
    clock.at = MORNING + timedelta(minutes=12, seconds=59)
    last = MorningRun(store, clock, clock.now(), clock.monotonic(), None)
    last.acquire(store.get("SETUP", "READY")["grant"])
    clock.at = MORNING + timedelta(minutes=15)
    with pytest.raises(Interrupted, match="TIME_SLICE"):
        last.get("SETUP", "READY")


def test_lambda_reserve_and_recovery(env, monkeypatch):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING
    context = Mock()
    context.get_remaining_time_in_millis.return_value = 30_000
    monkeypatch.setattr(worker, "Clock", lambda: clock)
    monkeypatch.setattr(worker, "client", lambda service: store.client)
    result = worker.morning(dict(scheduled_at=MORNING.isoformat()), context)
    assert result["state"] == "TIME_SLICE"
    assert store.get("SCHEDULED", slot_id(MORNING))["state"] == "TIME_SLICE"
    lease = store.get("SCHEDULED", KEY)
    assert lease["state"] == "TIME_SLICE" and "owner" not in lease
    assert not store.get("ISSUE", DAY)
    clock.advance(300)
    assert run(env, "morning") == "NO_PUBLICATION"


def test_slow_probe_resumes_without_republishing(env, monkeypatch):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    call(
        env,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="照合済み",
        ),
    )
    clock.at = MORNING
    original = probe.get

    def slow(**kwargs):
        clock.advance(90)
        return original(**kwargs)

    first = Mock(side_effect=slow)
    monkeypatch.setattr(probe, "get", first)
    assert run(env, "morning") == "TIME_SLICE"
    assert first.call_count == 1
    issue = store.get("ISSUE", DAY)
    assert issue["ids"] == [draft["id"]]
    assert not store.get("WEB_CHECK", DAY)
    clock.at = MORNING + timedelta(minutes=5)
    retry = Mock(side_effect=original)
    monkeypatch.setattr(probe, "get", retry)
    assert run(env, "morning") == "PUBLISHED"
    receipt = store.get("WEB_CHECK", DAY)
    assert receipt["state"] == "OK" and retry.call_count == 3
    clock.advance(300)
    assert run(env, "morning") == "PUBLISHED"
    assert retry.call_count == 3
    assert store.get("ISSUE", DAY) == issue
    assert store.get("WEB_CHECK", DAY) == receipt
    clock.advance(300)
    assert run(env, "morning") == "OK"


def test_late_first_lease_blocks_five_past_but_not_ten_past(env, monkeypatch):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING + timedelta(minutes=2, seconds=59)
    first = MorningRun(store, clock, clock.at, clock.monotonic(), None)
    first.acquire(store.get("SETUP", "READY")["grant"])
    clock.at = MORNING + timedelta(minutes=5)
    assert run(env, "morning") == "LEASE_BUSY"
    assert run(env, "morning") == "DUPLICATE"
    assert not store.get("ISSUE", DAY)
    assert store.get("SCHEDULED", KEY)["owner"] == first.row["owner"]
    clock.advance(300)
    assert run(env, "morning") == "NO_PUBLICATION"
    assert store.get("WEB_CHECK", DAY)["state"] == "OK"
    assert "owner" not in store.get("SCHEDULED", KEY)


def test_last_slot_recovers_late_lease_after_timeout(env, monkeypatch):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING + timedelta(minutes=7, seconds=59)
    first = MorningRun(store, clock, clock.at, clock.monotonic(), None)
    first.acquire(store.get("SETUP", "READY")["grant"])
    clock.advance(121)
    wait = Mock(side_effect=clock.advance)
    monkeypatch.setattr("pjt03.operations.morning.sleep", wait)
    assert run(env, "morning") == "NO_PUBLICATION"
    wait.assert_called_once_with(59)
    assert store.get("WEB_CHECK", DAY)["state"] == "OK"


def test_morning_reloads_once_if_issue_conflicts(env, monkeypatch):
    from pjt03.daily.desk import Desk

    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING
    commit = Desk._commit
    attempts = []

    def race(self, issue, *rows, **options):
        attempts.append(issue["sk"])
        if len(attempts) == 1:
            raise Conflict
        return commit(self, issue, *rows, **options)

    monkeypatch.setattr(Desk, "_commit", race)
    assert run(env, "morning") == "NO_PUBLICATION"
    assert attempts == [DAY, DAY]
    assert store.get("WEB_CHECK", DAY)["attempts"] == 1


@pytest.mark.parametrize(
    "remaining, expected", [(120_000, "NO_PUBLICATION"), (113_000, "TIME_SLICE")]
)
def test_last_slot_reserves_lambda_time_before_sleep(env, monkeypatch, remaining, expected):
    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING + timedelta(minutes=7, seconds=59)
    old = MorningRun(store, clock, clock.at, clock.monotonic(), None)
    old.acquire(store.get("SETUP", "READY")["grant"])
    clock.advance(121)
    began = clock.monotonic()
    context = Mock()
    context.get_remaining_time_in_millis.side_effect = lambda: (
        remaining - int((clock.monotonic() - began) * 1000)
    )
    wait = Mock(side_effect=clock.advance)
    monkeypatch.setattr("pjt03.operations.morning.sleep", wait)
    monkeypatch.setattr(worker, "Clock", lambda: clock)
    monkeypatch.setattr(worker, "client", lambda service: store.client)
    assert worker.morning(dict(scheduled_at=clock.at.isoformat()), context)["state"] == expected
    if expected == "TIME_SLICE":
        wait.assert_not_called()
        assert store.get("SCHEDULED", KEY)["owner"] == old.row["owner"]
        assert not store.get("ISSUE", DAY)
    else:
        wait.assert_called_once_with(59)
        assert store.get("WEB_CHECK", DAY)["state"] == "OK"


def test_conflict_retry_cannot_write_after_takeover(env, monkeypatch):
    from pjt03.daily.desk import Desk

    store, clock = env
    mock_services(env, monkeypatch)
    start(env)
    clock.at = MORNING + timedelta(minutes=5)
    later = FixtureClock(MORNING + timedelta(minutes=10))
    successor = MorningRun(store, later, MORNING + timedelta(minutes=10), 0, None)
    commit = Desk._commit
    attempts = []

    def takeover(self, issue, *rows, **options):
        attempts.append(issue["sk"])
        if len(attempts) == 1:
            successor.acquire(store.get("SETUP", "READY")["grant"])
            raise Conflict
        return commit(self, issue, *rows, **options)

    monkeypatch.setattr(Desk, "_commit", takeover)
    assert run(env, "morning") == "LEASE_LOST"
    assert attempts == [DAY, DAY]
    assert not store.get("ISSUE", DAY)
    assert not store.get("WEB_CHECK", DAY)
    assert store.get("SCHEDULED", KEY)["owner"] == successor.row["owner"]
