"""Fake SDK only. No real credentials, configuration, network or schedule."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import boto3
import preflight as p
import pytest

AT = "2027-02-22T14:00:00Z"
SLOT = datetime.fromisoformat(AT)
END = "2027-02-22T15:00:00Z"
EVENT = {"scheduled_at": AT}
CONTEXT = SimpleNamespace(
    invoked_function_arn="arn:aws:lambda:us-east-1:000000000000:function:pjt03-course-operations-preflight"
)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ACCOUNT_ID", "000000000000")
    monkeypatch.setenv("TABLE", p.TABLE)
    monkeypatch.setenv("UNTIL", END)
    monkeypatch.setenv("SLOTS", json.dumps([AT]))
    monkeypatch.setattr(p, "now", lambda: SLOT)
    db = Mock()
    monkeypatch.setattr(boto3, "client", Mock(return_value=db))
    db.get_item.return_value = {
        "Item": {
            **p.KEY,
            "purpose": {"S": "daily"},
            "grant": {"S": "a" * 64},
            "until": {"N": str(int(datetime.fromisoformat(END).timestamp()) * 1000)},
        }
    }
    return db


def fail(capsys, event=EVENT, context=CONTEXT):
    with pytest.raises(RuntimeError, match="^DAILY_PREFLIGHT_FAILED$"):
        p.handler(event, context)
    logs = capsys.readouterr()
    assert not logs.err and "sensitive" not in logs.out and "a" * 64 not in logs.out
    record = json.loads(logs.out)
    assert record.keys() <= {"check", "scheduled_at", "reason"}
    return record["reason"]


def test_duplicate_delivery_and_projection(client, capsys, monkeypatch):
    for at in (SLOT, SLOT + timedelta(minutes=3, milliseconds=-1)):
        monkeypatch.setattr(p, "now", lambda at=at: at)
        assert p.handler(EVENT, CONTEXT)["reason"] == "READY_MATCH"
    entries = capsys.readouterr().out.splitlines()
    assert len(entries) == 2 and entries[0] == entries[1]
    assert boto3.client.call_args.kwargs["config"].retries == {"total_max_attempts": 1}
    assert [c[0] for c in client.method_calls] == ["get_item", "close"] * 2
    args = client.get_item.call_args.kwargs
    assert args["TableName"] == "pjt03-course-operations-early"
    assert args["Key"] == {"pk": {"S": "DAILY#SETUP"}, "sk": {"S": "READY"}}
    assert args["ConsistentRead"] is True
    names = args["ExpressionAttributeNames"]
    assert {names[k] for k in args["ProjectionExpression"].split(", ")} == {
        "pk",
        "sk",
        "purpose",
        "grant",
        "until",
        "paused",
        "revoked",
    }


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"pk": {"S": "SETUP"}}, "INVALID"),
        ({"sk": {"S": "OWNER_RUN"}}, "INVALID"),
        ({"purpose": {"S": "early"}}, "INVALID"),
        ({"grant": {"S": "sensitive"}}, "INVALID"),
        ({"until": {"S": "sensitive"}}, "DEADLINE_MISMATCH"),
        ({"until": {"N": "0"}}, "DEADLINE_MISMATCH"),
        ({"paused": {"BOOL": False}}, "PAUSED"),
        ({"revoked": {"BOOL": True}}, "REVOKED"),
    ],
)
def test_abnormal_ready(client, capsys, change, reason):
    client.get_item.return_value["Item"].update(change)
    assert fail(capsys) == reason


def test_unknown_and_denied(client, capsys):
    del client.get_item.return_value["Item"]["grant"]
    assert fail(capsys) == "INVALID"
    client.get_item.return_value = {}
    assert fail(capsys) == "MISSING"
    client.get_item.side_effect = PermissionError("sensitive")
    assert fail(capsys) == "UNVERIFIED"


@pytest.mark.parametrize("offset", [-1, 180000, 3600000])
def test_outside_window(client, monkeypatch, capsys, offset):
    monkeypatch.setattr(p, "now", lambda: SLOT + timedelta(milliseconds=offset))
    assert fail(capsys) == "UNVERIFIED"
    client.get_item.assert_not_called()


def test_window_closes_during_read(client, monkeypatch, capsys):
    monkeypatch.setattr(p, "now", Mock(side_effect=[SLOT, SLOT + timedelta(minutes=3)]))
    assert fail(capsys) == "UNVERIFIED"
    client.get_item.assert_called_once()


def test_wrong_target_or_schedule(client, monkeypatch, capsys):
    assert fail(capsys, dict(EVENT, other="sensitive")) == "UNVERIFIED"
    assert fail(capsys, {"scheduled_at": END}) == "UNVERIFIED"
    assert fail(capsys, context=SimpleNamespace(invoked_function_arn="sensitive")) == "UNVERIFIED"
    monkeypatch.setenv("SLOTS", "[]")
    assert fail(capsys) == "UNVERIFIED"
    monkeypatch.setenv("SLOTS", json.dumps([AT]))
    monkeypatch.setenv("TABLE", "other")
    assert fail(capsys) == "UNVERIFIED"
    client.get_item.assert_not_called()
