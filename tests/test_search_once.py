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
        db.put_item(
            TableName=probe.NAME,
            Item=dict(probe.INITIAL_KEY, state={"S": "UNCONFIRMED"}, reserved={"N": "24132"}),
        )
        db.put_item(
            TableName=probe.NAME,
            Item=dict(
                probe.PRIOR_KEY,
                state={"S": "UNCONFIRMED"},
                reserved={"N": "2975868"},
                reason={"S": "CALL_COUNT"},
            ),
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
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    report = probe.search_once(req, ctx)
    assert report["state"] == "DONE", report
    assert report["items"][0]["url"] == URL and report["tools"] == 1
    assert 0 < report["micro_usd"] <= probe.RESERVE <= 50000
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    row = db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]
    assert row["reserved"]["N"] == "0" and URL not in str(row)
    assert send.call_count == 1
    body = send.call_args.args[0]
    assert body["max_tool_calls"] == 3 and body["store"] is False
    assert body["input"] == probe.QUERY


def test_unknown_result_cannot_be_replayed(isolated):
    db, ctx, clock, send = isolated
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    send.side_effect = TimeoutError("test credential")
    assert probe.search_once(req, ctx) == dict(state="UNCONFIRMED", reason="TRANSPORT_UNKNOWN")
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    assert send.call_count == 1
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == str(
        probe.RESERVE
    )


def test_isolation(isolated, monkeypatch):
    _, ctx, clock, send = isolated
    valid = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    for data in [
        dict(valid, query="new query"),
        dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE - 1),
        dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=True),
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
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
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
    assert available(db, 45) == probe.EXTRA - 300
    with pytest.raises(ValueError):
        available(db, probe.EXTRA - probe.RESERVE)
    with pytest.raises(ValueError):
        available(db, 0)


def test_operator_uses_boto_clients_and_blocks_second_invocation(tmp_path, monkeypatch):
    import sys
    from io import BytesIO
    from pathlib import Path
    from runpy import run_path

    main = run_path(str(Path(__file__).parents[1] / "scripts/run_search_once.py"))["main"]
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_search_once", "--other-micro-usd", "0"])
    monkeypatch.setitem(main.__globals__, "datetime", Mock(now=lambda tz: probe.START))
    with mock_aws():
        session = boto3.Session(region_name="us-east-1")
        db = session.client("dynamodb")
        fn = session.client("lambda")
        for client in (db, fn):
            monkeypatch.setattr(client, "close", Mock(wraps=client.close))
        monkeypatch.setattr(boto3, "Session", Mock(return_value=session))

        def make_client(service, config):
            assert config.retries == {"total_max_attempts": 1}
            assert config.read_timeout > 90
            return {"dynamodb": db, "lambda": fn}[service]

        monkeypatch.setattr(session, "client", make_client)
        monkeypatch.setattr(
            db, "get_item", Mock(side_effect=[{"Item": {"state": {"S": "DONE"}}}, {}] * 2)
        )
        monkeypatch.setattr(
            fn, "invoke", Mock(return_value={"Payload": BytesIO(b'{"state":"DONE"}')})
        )
        main()
        db.close.assert_called_once()
        fn.close.assert_called_once()
        with pytest.raises(FileExistsError):
            main()
        fn.invoke.assert_called_once()
        assert fn.invoke.call_args.kwargs["InvocationType"] == "RequestResponse"


@pytest.mark.parametrize(
    "reason",
    [
        "USAGE_INVALID",
        "MODEL_MISMATCH",
        "RESPONSE_INCOMPLETE",
        "CACHE_USAGE",
        "CALL_COUNT",
        "ACTION_MISMATCH",
        "OUTPUT_SHAPE",
        "CALL_INCOMPLETE",
        "UNEXPECTED_OUTPUT",
    ],
)
def test_diagnosis_does_not_expose_or_replay_response(isolated, reason):
    db, ctx, _, send = isolated
    body = reply()
    match reason:
        case "USAGE_INVALID":
            del body["usage"]
        case "MODEL_MISMATCH":
            body["model"] = "private"
        case "RESPONSE_INCOMPLETE":
            body["incomplete_details"] = {"reason": "private"}
        case "CACHE_USAGE":
            body["usage"]["input_tokens_details"]["cached_tokens"] = 1
        case "CALL_COUNT":
            body["output"].pop(0)
        case "ACTION_MISMATCH":
            del body["output"][0]["action"]
        case "CALL_INCOMPLETE":
            body["output"][0]["status"] = "private"
        case "OUTPUT_SHAPE":
            body["output"] = None
        case "UNEXPECTED_OUTPUT":
            body["output"].append({"type": "private"})
    send.return_value = WireReply(200, body)
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    report = probe.search_once(req, ctx)
    assert report["state"] == "UNCONFIRMED" and report["reason"] == reason
    row = db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]
    assert row["reason"]["S"] == reason and row["reserved"]["N"] == str(probe.RESERVE)
    assert "private" not in str((report, row)) and URL not in str(row)
    assert "items" not in report
    assert probe.search_once(req, ctx) == dict(state="ALREADY_CLAIMED")
    send.assert_called_once()


def test_multiple_calls_hold_remaining_budget(isolated):
    db, ctx, _, send = isolated
    body = reply()
    body["output"].extend([body["output"][0]] * 3)
    send.return_value = WireReply(200, body)
    report = probe.search_once(dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=50000), ctx)
    assert report["reason"] == "CALL_COUNT" and report["blocked_micro_usd"] == 50000
    assert report["actions"]["search"] == 4
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == "50000"


@pytest.mark.parametrize("status,reason", [(200, "OUTPUT_SHAPE"), (403, "HTTP_FAILURE")])
def test_invalid_response_shape(isolated, status, reason):
    db, ctx, _, send = isolated
    send.return_value = WireReply(status, None)
    report = probe.search_once(
        dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE), ctx
    )
    assert report["reason"] == reason
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == str(
        probe.RESERVE
    )


def test_only_explicit_diagnostic_and_prior_reservation(isolated):
    db, ctx, _, send = isolated
    old = dict(available_micro_usd=probe.RESERVE)
    req = dict(old, diagnostic=probe.DIAGNOSTIC)
    for data in [old, dict(req, diagnostic="arbitrary"), dict(req, available_micro_usd=3000000)]:
        assert probe.search_once(data, ctx) == {"state": "DENIED"}
    first = db.get_item(TableName=probe.NAME, Key=probe.INITIAL_KEY)["Item"]
    db.put_item(TableName=probe.NAME, Item=dict(first, state={"S": "DONE"}))
    assert probe.search_once(req, ctx) == {"state": "DENIED"}
    send.assert_not_called()
    db.put_item(TableName=probe.NAME, Item=first)
    body = reply()
    body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    send.return_value = WireReply(200, body)
    report = probe.search_once(req, ctx)
    assert report["incomplete_reason"] == "max_output_tokens"
    assert report["observed_calls"] == 1 and report["output_tokens"] == 20
    assert db.get_item(TableName=probe.NAME, Key=probe.INITIAL_KEY)["Item"] == first
    assert probe.search_once(req, ctx) == {"state": "ALREADY_CLAIMED"}
    send.assert_called_once()


@pytest.mark.parametrize("action", ["open_page", "find_in_page", "other"])
def test_page_actions_are_not_counted_as_searches(isolated, action):
    db, ctx, _, send = isolated
    body = reply()
    body["output"].append(
        dict(type="web_search_call", status="completed", action={"type": action, "url": URL})
    )
    send.return_value = WireReply(200, body)
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    report = probe.search_once(req, ctx)
    assert report["state"] == ("UNCONFIRMED" if action == "other" else "DONE")
    assert report["actions"]["search"] == report["actions"][action] == 1
    row = db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]
    assert row["actions"]["M"]["search"]["N"] == "1"
    assert row["input_tokens"]["N"] == "100" and row["output_tokens"]["N"] == "20"
    assert URL not in str(row)


def test_invalid_action_with_larger_token_cost_holds_budget(isolated):
    db, ctx, _, send = isolated
    body = reply()
    body["output"][0]["action"] = {"type": "other"}
    body["usage"]["input_tokens"] = 500000
    send.return_value = WireReply(200, body)
    report = probe.search_once(dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=50000), ctx)
    assert report["reason"] == "ACTION_MISMATCH" and report["blocked_micro_usd"] == 50000
    assert db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"]["reserved"]["N"] == "50000"


def test_search_once_two_completed_searches_done(isolated):
    db, ctx, clock, send = isolated
    body = reply()
    body["output"].insert(1, dict(body["output"][0]))
    send.return_value = WireReply(200, body)

    report = probe.search_once(
        dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE),
        ctx,
    )

    assert report["state"] == "DONE"
    assert report["tools"] == 2
    assert report["items"][0]["url"] == URL


def test_search_once_four_searches_unconfirmed_and_already_claimed(isolated):
    db, ctx, clock, send = isolated
    body = reply()
    body["output"] = [dict(body["output"][0]) for _ in range(4)] + body["output"][1:]
    raw_text = body["output"][-1]["content"][0]["text"]
    send.return_value = WireReply(200, body)

    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.RESERVE)
    report = probe.search_once(req, ctx)

    assert report["state"] == "UNCONFIRMED"
    assert not report.get("items")
    assert report["quarantined_items"][0]["url"] == URL

    item_str = str(db.get_item(TableName=probe.NAME, Key=probe.KEY)["Item"])
    assert URL not in item_str
    assert raw_text not in item_str

    repeat = probe.search_once(req, ctx)
    assert repeat["state"] == "ALREADY_CLAIMED"


def test_lost_response_holds_all_extra_funds_and_preserves_both_prior_rows(isolated):
    db, ctx, _, send = isolated

    def read(key):
        return db.get_item(TableName=probe.NAME, Key=key)["Item"]

    previous = [read(k) for k in (probe.INITIAL_KEY, probe.PRIOR_KEY)]
    send.side_effect = TimeoutError()
    req = dict(diagnostic=probe.DIAGNOSTIC, available_micro_usd=probe.EXTRA)
    assert probe.search_once(req, ctx)["blocked_micro_usd"] == probe.EXTRA
    assert read(probe.KEY)["reserved"]["N"] == str(probe.EXTRA)
    assert previous == [read(k) for k in (probe.INITIAL_KEY, probe.PRIOR_KEY)]
    send.assert_called_once()
