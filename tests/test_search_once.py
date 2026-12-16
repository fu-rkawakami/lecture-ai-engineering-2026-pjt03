"""No real network, credentials or launch data."""

from types import SimpleNamespace
from unittest.mock import Mock

import boto3
import pytest
from moto import mock_aws
from test_discovery_pipeline import URL, reply

from pjt03.adapters.models import WireReply
from pjt03.common.clock import FixtureClock
from pjt03.entrypoints import search_once as probe


@pytest.fixture
def isolated(monkeypatch):
    with mock_aws():
        reg = "us-east-1"
        db = boto3.client("dynamodb", region_name=reg)
        db.create_table(
            TableName=probe.NAME,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        sm = boto3.client("secretsmanager", region_name=reg)
        arn = sm.create_secret(
            Name="pjt03-course-editorial/search-api-key", SecretString="sk-" + "a" * 32
        )["ARN"]
        ctx = SimpleNamespace(
            invoked_function_arn="arn:aws:lambda:us-east-1:"
            + arn.split(":")[4]
            + ":function:"
            + probe.NAME
        )
        monkeypatch.setenv("TABLE", probe.NAME)
        monkeypatch.setenv("EXPIRES_AT", probe.STOP.isoformat())
        monkeypatch.setenv("SEARCH_SECRET_ARN", arn)
        clock = FixtureClock(probe.START)
        monkeypatch.setattr(probe, "Clock", lambda: clock)
        send = Mock(return_value=WireReply(200, reply()))
        monkeypatch.setattr(probe, "send_search", send)
        yield db, ctx, clock, send


def test_one_request_only(isolated):
    db, ctx, clock, send = isolated
    req = dict(available_micro_usd=probe.RESERVE)
    report = probe.search_once(req, ctx)
    assert report["state"] == "DONE", report
    assert report["items"][0]["url"] == URL and report["tools"] == 1
    assert 0 < report["micro_usd"] <= probe.RESERVE <= 25000
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    row = db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]
    assert row["reserved"]["N"] == "0" and URL not in str(row)
    assert send.call_count == 1
    body = send.call_args.args[0]
    assert body["max_tool_calls"] == 1 and body["store"] is False
    assert body["input"] == probe.QUERY


def test_unknown_result_cannot_be_replayed(isolated):
    db, ctx, clock, send = isolated
    req = dict(available_micro_usd=probe.RESERVE)
    send.side_effect = TimeoutError("test credential")
    assert probe.search_once(req, ctx) == dict(state="UNCONFIRMED")
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    assert send.call_count == 1
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == str(
        probe.RESERVE
    )


def test_isolation(isolated, monkeypatch):
    _, ctx, clock, send = isolated
    valid = dict(available_micro_usd=probe.RESERVE)
    for data in [
        dict(valid, query="new query"),
        dict(available_micro_usd=probe.RESERVE - 1),
        dict(available_micro_usd=True),
        {},
    ]:
        assert probe.search_once(data, ctx)["state"] == "DENIED"
    clock.at = probe.STOP
    assert probe.search_once(valid, ctx)["state"] == "DENIED"
    clock.at = probe.START
    monkeypatch.setenv("SEARCH_SECRET_ARN", "wrong")
    assert probe.search_once(valid, ctx)["state"] == "DENIED"
    send.assert_not_called()


def test_missing_key_never_debits_or_replays(isolated, monkeypatch):
    db, ctx, _, send = isolated
    req = dict(available_micro_usd=probe.RESERVE)
    original = probe.client

    def missing(service):
        if service == "secretsmanager":
            raise ValueError("fake secret")
        return original(service)

    monkeypatch.setattr(probe, "client", missing)
    assert probe.search_once(req, ctx) == dict(state="NOT_SENT", micro_usd=0)
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == "0"
    send.assert_not_called()


def test_operator_preflight_counts_reservations():
    from pathlib import Path
    from runpy import run_path

    available = run_path(str(Path(__file__).parents[1] / "scripts/run_search_once.py"))["available"]
    db = Mock()
    night = dict(Item={"state": {"S": "DONE"}})
    total = dict(Item={"spent_micro_usd": {"N": "125"}, "reserved_micro_usd": {"N": "130"}})
    db.get_item.side_effect = [night, total, night, total, {"Item": {"state": {"S": "RUNNING"}}}]
    assert available(db, 45) == 2999700
    with pytest.raises(ValueError):
        available(db, 3000000 - probe.RESERVE)
    with pytest.raises(ValueError):
        available(db, 0)
