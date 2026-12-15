"""T05/T10 checks must work without article, abstract, email or secret access."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import pack
from pjt03.adapters.dynamo import test_client as mock_client
from pjt03.common.clock import OBSERVE_START, FixtureClock, slot_id
from pjt03.entrypoints import observation_watch as watch

FIRST = OBSERVE_START.replace(hour=18)
SLOT = FIRST + timedelta(days=1)
SOURCE = "rss_" + "a" * 20
CTX = SimpleNamespace(
    invoked_function_arn="arn:aws:lambda:us-east-1:000000000000:function:" + watch.NAME
)


def test_deadlines():
    assert watch.due(FIRST) is None
    assert watch.due(SLOT + timedelta(minutes=14, seconds=59)) == FIRST
    assert watch.due(SLOT + timedelta(minutes=15)) == SLOT
    assert watch.due(watch.END - timedelta(minutes=1)) == FIRST + timedelta(days=13)
    assert watch.due(watch.END) is None


def test_missing_counter_is_not_a_confirmed_zero():
    state = dict(last_success_slot=slot_id(SLOT))
    run = dict(status="DONE", next_item=1, material_saved=1)
    assert watch.assess(SLOT, state, run, {}) == "MATERIAL"
    assert watch.assess(SLOT, state, dict(run, material_unavailable=0), {}) == "OK"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"status": "FAILED"}, "INCOMPLETE"),
        ({"status": "WAITING"}, "INCOMPLETE"),
        ({"reason": "GAP_SUSPECTED"}, "GAP"),
        ({"counts": {"held": 1}}, "GAP"),
        ({"material_saved": 0}, "MATERIAL"),
        ({"material_unavailable": 1}, "MATERIAL"),
        ({"next_item": 0}, "OK"),
        ({}, "OK"),
    ],
)
def test_quality(changes, reason):
    state = dict(last_success_slot=slot_id(SLOT))
    run = dict(status="DONE", next_item=2, material_saved=2, material_unavailable=0)
    run.update(changes)
    assert watch.assess(SLOT, state, run, {}) == reason
    assert watch.assess(SLOT, state, {}, {}) == "MISSING"
    assert watch.assess(SLOT, {"blocked": True}, run, {}) == "BLOCKED"
    assert watch.assess(FIRST, state, dict(status="DONE", next_item=149), {}) == "OK"
    assert watch.assess(SLOT, state, {"status": "DONE", "reason": "NOT_MODIFIED"}, {}) == "OK"
    assert (
        watch.assess(
            SLOT, state, {"status": "DONE", "reason": "GAP_SUSPECTED"}, {"status": "RESOLVED"}
        )
        == "OK"
    )


@pytest.fixture
def ddb(monkeypatch):
    with mock_aws():
        client = mock_client()
        client.create_table(
            TableName=watch.TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
        )
        client.put_item(
            TableName=watch.TABLE,
            Item=pack(
                dict(
                    pk="SRC#" + SOURCE,
                    sk="STATE",
                    private="UNTRUSTED",
                    last_success_slot=slot_id(SLOT),
                )
            ),
        )
        monkeypatch.setenv("SOURCE_ID", SOURCE)
        monkeypatch.setattr(watch, "Clock", lambda: FixtureClock(SLOT + timedelta(minutes=15)))
        yield client


@pytest.mark.parametrize("done", [True, False])
def test_log_only_monitor_reads_three_summaries(ddb, monkeypatch, capsys, done):
    key = slot_id(SLOT)
    if done:
        ddb.put_item(
            TableName=watch.TABLE,
            Item=pack(dict(pk="SRC#" + SOURCE, sk="RUN#" + key, status="DONE", next_item=0)),
        )
    calls = []
    requests = []

    def get_item(**kw):
        requests.append(kw)
        return ddb.get_item(**kw)

    def factory(name, **kw):
        calls.append(name)
        return SimpleNamespace(get_item=get_item)

    monkeypatch.setattr(watch.boto3, "client", factory)
    assert "private" not in watch.read(ddb, "SRC#" + SOURCE, "STATE")
    expected = dict(slot=key, status="OK" if done else "MISSING")
    assert watch.handler({}, CTX) == expected
    assert json.loads(capsys.readouterr().out) == expected
    assert calls == ["dynamodb"]
    assert [r["Key"]["sk"]["S"] for r in requests] == ["STATE", "RUN#" + key, "GAP#" + key]
    for request in requests:
        assert request["TableName"] == watch.TABLE
        assert request["Key"]["pk"]["S"] == "SRC#" + SOURCE
        assert request["ConsistentRead"] is True
        assert set(request["ExpressionAttributeNames"].values()) == set(watch.FIELDS)


def test_failed_read_preserves_slot_only(ddb, monkeypatch, capsys):
    def fail(**kwargs):
        raise TimeoutError("UNTRUSTED")

    monkeypatch.setattr(ddb, "get_item", fail)
    monkeypatch.setattr(watch.boto3, "client", lambda *args, **kwargs: ddb)
    expected = dict(slot=slot_id(SLOT), status="UNVERIFIED")
    assert watch.handler({}, CTX) == expected
    assert json.loads(capsys.readouterr().out) == expected


def test_invalid_input_or_closed_window_never_opens_client(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(watch.boto3, "client", lambda name, **kwargs: calls.append(name))
    monkeypatch.setenv("SOURCE_ID", SOURCE)
    monkeypatch.setattr(watch, "Clock", lambda: FixtureClock(SLOT + timedelta(minutes=15)))
    assert watch.handler({"override": "UNTRUSTED"}, CTX) == {"status": "UNVERIFIED"}
    other = SimpleNamespace(invoked_function_arn=CTX.invoked_function_arn + "-other")
    assert watch.handler({}, other) == {"status": "UNVERIFIED"}
    monkeypatch.setenv("SOURCE_ID", "UNTRUSTED")
    assert watch.handler({}, CTX) == {"status": "UNVERIFIED"}
    monkeypatch.setenv("SOURCE_ID", SOURCE)
    monkeypatch.setattr(watch, "Clock", lambda: FixtureClock(watch.END))
    assert watch.handler({}, CTX) == {"status": "OUTSIDE_WINDOW"}
    assert not calls
    assert "UNTRUSTED" not in capsys.readouterr().out
