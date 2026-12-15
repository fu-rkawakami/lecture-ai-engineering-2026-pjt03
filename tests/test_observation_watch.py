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
TOPIC = "arn:aws:sns:us-east-1:000000000000:pjt03-course-observe-alerts"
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
        monkeypatch.delenv("ALERT_TOPIC", raising=False)
        monkeypatch.setattr(watch, "Clock", lambda: FixtureClock(SLOT + timedelta(minutes=15)))
        yield client


def test_read_only_default(ddb, monkeypatch, capsys):
    def factory(name, **kw):
        assert name == "dynamodb"
        return ddb

    monkeypatch.setattr(watch.boto3, "client", factory)
    assert "private" not in watch.read(ddb, "SRC#" + SOURCE, "STATE")
    assert watch.handler({}, CTX) == dict(
        slot=slot_id(SLOT), status="MISSING", notification="DISABLED"
    )
    assert ddb.scan(TableName=watch.TABLE)["Count"] == 1
    assert watch.handler({"override": "UNTRUSTED"}, CTX)["status"] == "UNVERIFIED"
    monkeypatch.setenv("ALERT_TOPIC", "UNTRUSTED")
    assert watch.handler({}, CTX)["status"] == "UNVERIFIED"
    assert "UNTRUSTED" not in capsys.readouterr().out


@pytest.mark.parametrize("lost", [False, True])
def test_no_duplicate_on_lost_response(ddb, monkeypatch, capsys, lost):
    out = []

    def publish(**kw):
        out.append(kw)
        if lost:
            raise TimeoutError("UNTRUSTED")
        return {"MessageId": "UNTRUSTED"}

    monkeypatch.setattr(
        watch.boto3,
        "client",
        lambda service, **kw: ddb if service == "dynamodb" else SimpleNamespace(publish=publish),
    )
    monkeypatch.setenv("ALERT_TOPIC", TOPIC)
    assert watch.handler({}, CTX)["notification"] == ("RECONCILE" if lost else "ACCEPTED")
    assert watch.handler({}, CTX)["notification"] == "ALREADY_RESERVED"
    assert len(out) == 1 and out[0]["TopicArn"] == TOPIC
    assert "2026-12-15" in out[0]["Message"] and "F01" in out[0]["Message"]
    assert "UNTRUSTED" not in json.dumps(out) + capsys.readouterr().out
