"""F05 watchdog, including complete absence of the worker and 07:15 callback races."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services, start, wake

from pjt03.adapters.dynamo import pack, unpack
from pjt03.common.clock import FixtureClock, millis, slot_id, utc
from pjt03.common.config import OperationsLedger
from pjt03.daily import early
from pjt03.daily.harvest import DAILY_START
from pjt03.daily.web_check import _identity
from pjt03.operations import watch

CTX = SimpleNamespace(
    invoked_function_arn="arn:aws:lambda:us-east-1:000000000000:function:pjt03-course-operations-watch"
)


@pytest.fixture(params=["early", "daily"])
def session(request, monkeypatch, capsys):
    purpose = request.param
    owner = purpose == "early"
    start = early.FIRST_RUN if owner else DAILY_START.replace(hour=18)
    end = early.STOP if owner else DAILY_START + timedelta(days=16)
    day = (start + timedelta(days=1)).replace(hour=7, minute=15)
    key = day.date().isoformat()
    clock = FixtureClock(start)
    prefix = "" if owner else "DAILY#"
    for name, value in dict(
        ACCOUNT_ID="000000000000",
        TABLE=OperationsLedger.table,
        PURPOSE=purpose,
        UNTIL=end.isoformat(),
    ).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(watch, "Clock", lambda: clock)
    tables = {
        "SETUP": dict(grant="private", purpose=purpose, until=millis(end)),
        "SCHEDULED": dict(started=millis(start), state="DONE"),
        "NIGHT": dict(grant="private", state="DONE"),
        "ISSUE": dict(
            grant="private",
            at=millis(day - timedelta(minutes=15)),
            sk=key,
            partial=False,
            ids=[],
            seals=[],
        ),
        "MONITOR": dict(state="OK", published=0, at=millis(day)),
    }
    tables["WEB_CHECK"] = dict(issue=_identity(tables["ISSUE"]), at=millis(day), state="OK")
    calls = []

    def read(**args):
        db_key = unpack(args["Key"])
        pk = db_key["pk"].removeprefix(prefix)
        assert args["TableName"] == OperationsLedger.table and args["ConsistentRead"]
        assert db_key["pk"] == prefix + pk
        assert db_key["sk"] == {"SCHEDULED": slot_id(start), "SETUP": "READY"}.get(pk, key)
        attrs = args["ExpressionAttributeNames"]
        assert args["ProjectionExpression"] == ", ".join(attrs)
        assert set(attrs.values()) == set(watch.FIELDS[pk].split())
        calls.append(pk)
        if pk in tables:
            return {"Item": pack({k: v for k, v in tables[pk].items() if k in attrs.values()})}
        return {}

    def factory(service):
        assert service == "dynamodb"
        return SimpleNamespace(get_item=read, close=lambda: None)

    monkeypatch.setattr(watch, "client", factory)

    def run(target, reason="OK", *, delay=7, extra=None):
        calls.clear()
        clock.at = utc(target + timedelta(seconds=delay))
        event = dict(scheduled_at=utc(target).isoformat(), **(extra or {}))
        if reason in ("OK", "PAUSED", "EXPIRED", "OUTSIDE_WINDOW"):
            result = watch.handler(event, CTX)
            assert result["reason"] == reason
        else:
            with pytest.raises(RuntimeError, match="^DELIVERY_WATCH_FAILURE$"):
                watch.handler(event, CTX)
        log = capsys.readouterr().out
        assert "private" not in log and json.loads(log)["reason"] == reason
        return calls.copy()

    return SimpleNamespace(
        run=run, rows=tables, start=start + timedelta(minutes=15), day=day, end=end
    )


def test_independent_run(session):
    s = session
    assert s.run(s.start) == ["SETUP", "SCHEDULED", "NIGHT"]
    assert s.run(s.day) == ["SETUP", "ISSUE", "WEB_CHECK"]
    assert s.run(s.day + timedelta(minutes=3)) == ["SETUP", "ISSUE", "WEB_CHECK", "MONITOR"]
    del s.rows["SCHEDULED"]
    del s.rows["ISSUE"]
    s.run(s.start, "MISSING_START")
    s.run(s.day, "MISSING_ISSUE")


def test_failed_start_and_retry_race(session):
    s = session
    s.rows["SCHEDULED"]["state"] = "FAILED"
    s.run(s.start, "START_INCOMPLETE")
    s.rows["SCHEDULED"]["state"] = "WAITING"
    s.rows["NIGHT"]["state"] = "RUNNING"
    s.run(s.start)
    s.rows["NIGHT"]["grant"] = "stale"
    s.run(s.start, "START_INCOMPLETE")
    s.rows["SCHEDULED"]["started"] += 180000
    s.run(s.start, "LATE_START")


@pytest.mark.parametrize(
    ("table", "changes", "reason"),
    [
        ("ISSUE", {"partial": True}, "PARTIAL"),
        ("ISSUE", {"grant": "old"}, "MISSING_ISSUE"),
        ("ISSUE", {"ids": ["private"]}, "WEB_UNCONFIRMED"),
        ("WEB_CHECK", {"state": "CHECK_REQUIRED"}, "WEB_UNCONFIRMED"),
        ("WEB_CHECK", {"issue": "another"}, "WEB_UNCONFIRMED"),
    ],
)
def test_never_certify_partial_or_changed_edition(session, table, changes, reason):
    session.rows[table].update(changes)
    session.run(session.day, reason)


def test_late_web_or_missing_monitor(session):
    s = session
    s.rows["WEB_CHECK"]["at"] += 1
    s.run(s.day, "WEB_UNCONFIRMED")
    s.rows["WEB_CHECK"]["at"] -= 1
    s.rows["MONITOR"]["at"] += 60000
    s.run(s.day + timedelta(minutes=3), "MONITOR_UNCONFIRMED")
    del s.rows["MONITOR"]
    s.run(s.day)
    s.run(s.day + timedelta(minutes=3), "MONITOR_UNCONFIRMED")


def test_closed_or_bad_event_never_opens_worker(session):
    s = session
    assert not s.run(s.start - timedelta(days=1), "OUTSIDE_WINDOW")
    assert not s.run(s.end, "EXPIRED")
    assert not s.run(s.start, "UNVERIFIED", delay=180)
    assert not s.run(s.start, "UNVERIFIED", extra={"key": "private"})
    s.rows["SETUP"]["paused"] = True
    assert s.run(s.start, "PAUSED") == ["SETUP"]
    s.rows["SETUP"]["revoked"] = True
    assert s.run(s.start, "EXPIRED") == ["SETUP"]


def test_sdk_error_never_exposes_content(session, monkeypatch):
    def broken(*_):
        raise ValueError("private")

    monkeypatch.setattr(watch, "client", broken)
    session.run(session.day, "UNVERIFIED")


@pytest.mark.parametrize("environment", ["env", "isolated"])
def test_watch_real_worker_records_without_waking_job(request, monkeypatch, environment):
    # Mock DynamoDB and service calls only. Read the actual receipt shapes from the worker.
    stack = request.getfixturevalue(environment)
    store, clock = stack
    if environment == "env":
        start(stack)
        calls = mock_services(stack, monkeypatch)
    else:
        calls = mock_services(stack, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    monkeypatch.setattr(watch, "Clock", lambda: clock)
    monkeypatch.setattr(watch, "client", lambda service: store.client)

    def reason():
        return watch.handler(dict(scheduled_at=clock.now().isoformat()), CTX)["reason"]

    assert wake(stack) == "DONE"
    initial = list(calls)
    clock.advance(900)
    assert reason() == "OK"
    clock.at = clock.now().astimezone(watch.JST).replace(hour=7, minute=0) + timedelta(days=1)
    assert wake(stack) == "NO_PUBLICATION"
    clock.advance(900)
    assert reason() == "OK"
    assert wake(stack) == "OK"
    clock.advance(180)
    assert reason() == "OK"
    assert calls == initial
