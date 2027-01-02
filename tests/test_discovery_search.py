"""Charged search runs only with injected wire replies and an in-memory ledger."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from moto import mock_aws

from pjt03.adapters.dynamo import Store
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.models import WireReply
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.discovery.search import QUERIES, ROUTE, Search, SearchPolicy


def response():
    return WireReply(
        200,
        dict(
            status="completed",
            model=ROUTE.model,
            usage=dict(
                input_tokens=100,
                output_tokens=20,
                input_tokens_details={"cached_tokens": 0},
                output_tokens_details={"reasoning_tokens": 10},
            ),
            output=[
                dict(type="web_search_call", status="completed", action={"type": "search"}),
                dict(
                    type="message",
                    role="assistant",
                    content=[dict(type="output_text", text="private-reply")],
                ),
            ],
        ),
    )


@pytest.fixture
def search():
    with mock_aws():
        client = fixture_client()
        client.create_table(
            TableName=OperationsLedger.table,
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            BillingMode="PAY_PER_REQUEST",
        )
        store = Store(client, OperationsLedger())
        clock = FixtureClock(datetime(2027, 2, 7, 18, tzinfo=JST))
        policy = SearchPolicy(
            max_inputs=10000, until=millis(clock.now() + timedelta(days=2)), bounds_verified=True
        )
        store.commit(
            dict(
                pk="SETUP",
                sk="READY",
                purpose="daily",
                grant="g",
                limit=280000,
                until=policy.until,
                web_search=policy.fingerprint,
            )
        )
        yield Search(
            store,
            clock,
            date(2027, 2, 8),
            "g",
            280000,
            Mock(return_value="private-key"),
            policy=policy,
            send=Mock(return_value=response()),
            budget_purpose="daily",
        )


def total(search):
    return search.store.get("PROBE_DAY#2027-02-07", "TOTAL")


def test_one_search_per_language_even_after_midnight(search):
    for language in ("ja", "en"):
        assert search(language) == response().body
        body, key = search.send.call_args.args
        assert key == "private-key"
        assert body["input"] == QUERIES[language]
        assert body["reasoning"] == {"effort": "high"}
        assert body["tools"] == [{"type": "web_search"}]
        assert body["max_tool_calls"] == 20 and body["store"] is False
        row = search.store.get("PROBE#2027-02-08", "TRY#WEB#" + language)
        assert row["reserved_micro_usd"] == 255096
        assert row["actual_micro_usd"] == 10020
        assert "private-" not in repr(row)
    assert row["development"] is False
    assert total(search)["allocation"] == {"daily": {"openai": dict(spent=20040, reserved=0)}}
    assert total(search)["spent_micro_usd"] == 20040
    assert total(search)["reserved_micro_usd"] == 0
    search.clock.advance(6 * 3600)
    for language in ("ja", "en"):
        with pytest.raises(Hold, match="ALREADY_SETTLED"):
            search(language)
    assert search.send.call_count == 2


@pytest.mark.parametrize("change", ["actions", "effort"])
def test_search_change_requires_new_binding(search, monkeypatch, change):
    if change == "actions":
        monkeypatch.setattr("pjt03.discovery.search.MAX_SEARCH_ACTIONS", 4)
    else:
        monkeypatch.setattr("pjt03.discovery.search.ROUTE", replace(ROUTE, effort="low"))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        search("ja")
    search.key.assert_not_called()
    search.send.assert_not_called()
    assert not total(search)


def test_no_grant_no_access(search):
    for client in (
        replace(search, policy=None),
        replace(search, policy=replace(search.policy, bounds_verified=False)),
        replace(search, grant="other"),
        replace(search, policy=replace(search.policy, max_inputs=1)),
        replace(search, limit_micro_usd=3000001),
    ):
        with pytest.raises(Hold):
            client("ja")
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        search("untrusted")
    search.clock.advance(13 * 3600)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        search("ja")
    search.key.assert_not_called()
    search.send.assert_not_called()


def test_revoked_while_loading_key(search):
    def revoke():
        search.store.commit(dict(search.store.get("SETUP", "READY"), revoked=True))
        return "key"

    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        replace(search, key=revoke)("ja")
    search.send.assert_not_called()
    assert total(search)["reserved_micro_usd"] == 0


@pytest.mark.parametrize(
    ("status", "code"),
    [(402, ""), (429, "api_key_spend_limit_exceeded"), (429, "credit_balance_exhausted")],
)
def test_stop_on_billing_error(search, status, code):
    search.send.return_value = WireReply(status, {}, code)
    with pytest.raises(Hold, match="BILLING_BLOCKED"):
        search("en")
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("ja")
    search.send.assert_called_once()
    assert total(search)["reserved_micro_usd"] == 0


@pytest.mark.parametrize(
    "failure", [TimeoutError("private-key"), WireReply(503, {}), WireReply(200, {})]
)
def test_uncertain_cost_retained_without_retry(search, failure):
    search.send.side_effect = [failure]
    with pytest.raises(Hold, match="UNKNOWN"):
        search("en")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        search("en")
    assert total(search)["reserved_micro_usd"] == 255096
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        search("ja")
    search.send.assert_called_once()


@pytest.mark.parametrize("count", [2, 3, 10])
def test_multiple_search_actions_release_unused_reservation(search, count):
    output = search.send.return_value.body["output"]
    output[:0] = [output[0]] * (count - 1)
    search("ja")
    assert total(search)["spent_micro_usd"] == 10000 * count + 20
    assert total(search)["reserved_micro_usd"] == 0
    assert not search.store.get("PROBE_STOP", "openai").get("stopped")
    assert search.send.call_count == 1


def test_excess_actions_charge_all_and_stop(search):
    output = search.send.return_value.body["output"]
    output[:0] = [output[0]] * 25
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    assert total(search)["spent_micro_usd"] == 260020
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("en")


def test_reservation_competes_with_existing_model_spend(search):
    search.store.commit(
        dict(
            pk="PROBE_DAY#2027-02-07",
            sk="TOTAL",
            spent_micro_usd=27000,
            providers=dict(openai=dict(spent=27000, reserved=1000)),
            reserved_micro_usd=1000,
            limit_micro_usd=280000,
        )
    )
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        search("ja")
    search.send.assert_not_called()


def test_competing_search_cannot_send_during_key_load(search):
    def load_key():
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            search("ja")
        return "private-key"

    replace(search, key=load_key)("ja")
    search.send.assert_called_once()


def test_input_limit_violation_stops_route_even_if_total_within_reservation(search):
    search.send.return_value.body["usage"]["input_tokens"] = search.policy.max_inputs + 1
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("en")
    assert total(search)["spent_micro_usd"] == 11011


def test_auxiliary_actions_settle_one_search_without_ledger_leaks(search):
    reply = response()
    reply.body["output"][:1] = [
        dict(type="web_search_call", status="completed", action={"type": "search"}),
        dict(
            type="web_search_call",
            status="completed",
            action={"type": "open_page", "url": "https://private.example/page"},
        ),
        dict(
            type="web_search_call",
            status="completed",
            action={
                "type": "find_in_page",
                "url": "https://private.example/page",
                "pattern": "private-needle",
            },
        ),
    ]
    search.send.return_value = reply
    assert search("ja") == reply.body
    body, _ = search.send.call_args.args
    assert body["max_output_tokens"] == 8192
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    day = total(search)
    stop = search.store.get("PROBE_STOP", "openai")
    assert row["reserved_micro_usd"] > 0
    assert row["actual_micro_usd"] == 10020
    assert day["spent_micro_usd"] == 10020
    assert day["reserved_micro_usd"] == 0
    assert not stop.get("stopped")
    ledger = repr((row, day, stop))
    for secret in ("https://", "private.example", "private-reply", "private-needle", "private-key"):
        assert secret not in ledger
    with pytest.raises(Hold):
        search("ja")
    assert search.send.call_count == 1


@pytest.mark.parametrize(
    "item",
    [
        dict(type="web_search_call", status="completed", action={"type": "unknown"}),
        dict(type="web_search_call", status="completed", action={}),
        dict(type="web_search_call", status="completed"),
        dict(type="web_search_call", status="in_progress", action={"type": "search"}),
        dict(
            type="web_search_call",
            status="searching",
            action={"type": "open_page", "url": "https://private.example/page"},
        ),
        dict(
            type="web_search_call",
            status="incomplete",
            action={
                "type": "find_in_page",
                "url": "https://private.example/page",
                "pattern": "private-needle",
            },
        ),
        dict(type="web_search_call", status="failed", action={"type": "search"}),
    ],
)
def test_unrecognized_or_unfinished_action_stays_held(search, item):
    reply = response()
    reply.body["output"].insert(1, item)
    search.send.return_value = reply
    with pytest.raises(Hold):
        search("ja")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    reserved = row["reserved_micro_usd"]
    assert reserved > 0
    assert total(search)["reserved_micro_usd"] == reserved
    assert total(search).get("spent_micro_usd", 0) == 0
    with pytest.raises(Hold):
        search("ja")
    assert search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")["reserved_micro_usd"] == reserved
    assert total(search)["reserved_micro_usd"] == reserved
    assert search.send.call_count == 1


@pytest.mark.parametrize("status", ["incomplete", "in_progress", "failed", None])
def test_incomplete_response_stays_held(search, status):
    reply = response()
    if status is None:
        reply.body.pop("status")
    else:
        reply.body["status"] = status
    search.send.return_value = reply
    with pytest.raises(Hold):
        search("ja")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    reserved = row["reserved_micro_usd"]
    assert reserved > 0
    assert total(search)["reserved_micro_usd"] == reserved
    assert total(search).get("spent_micro_usd", 0) == 0
    with pytest.raises(Hold):
        search("ja")
    assert search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")["reserved_micro_usd"] == reserved
    assert total(search)["reserved_micro_usd"] == reserved
    assert search.send.call_count == 1


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("max_output_tokens", "INCOMPLETE_MAX_OUTPUT_TOKENS"),
        ("max_tool_calls", "INCOMPLETE_MAX_TOOL_CALLS"),
        ("content_filter", "INCOMPLETE_CONTENT_FILTER"),
        (["private"], "RESPONSE_INCOMPLETE"),
    ],
)
def test_incomplete_detail_is_allowlisted(search, value, reason):
    search.send.return_value.body.update(status="incomplete", incomplete_details={"reason": value})
    with pytest.raises(Hold, match=reason):
        search("ja")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["reason"] == reason and "private" not in repr(row)
    assert total(search)["reserved_micro_usd"] == 255096


def test_auxiliary_cap_and_price_are_separate(search):
    search.send.return_value.body["output"].extend(
        [dict(type="web_search_call", status="completed", action={"type": "open_page"})] * 25
    )
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    assert total(search)["spent_micro_usd"] == 10020
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("en")


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("timeout", "TIMEOUT"),
        ("oversized", "REPLY_TOO_LARGE"),
        ("truncated", "REPLY_TRUNCATED"),
        ("interrupted", "REPLY_TRUNCATED"),
        ("malformed", "INVALID_JSON"),
    ],
)
def test_search_wire_diagnostics_retain_reservation(search, monkeypatch, failure, expected):
    from http.client import IncompleteRead

    from test_model_adapters import FakeHTTP, FakeResponse

    from pjt03.adapters import models
    from pjt03.discovery.search import send_search

    errors = {
        "timeout": TimeoutError("private-timeout"),
        "oversized": FakeResponse(200, b"x" * (models.MAX_REPLY_BYTES + 1)),
        "truncated": FakeResponse(200, b"{}", length=1),
        "interrupted": IncompleteRead(b"private-partial-response"),
        "malformed": FakeResponse(200, b'{"private":false,"private":true}'),
    }
    fake = FakeHTTP(errors[failure])
    monkeypatch.setattr(models, "HTTPSConnection", fake)
    client = replace(search, send=send_search)
    for _ in range(2):
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            client("ja")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["status"] == "UNKNOWN"
    assert row["diagnostics"] == {"transport": expected}
    assert total(search)["reserved_micro_usd"] == row["reserved_micro_usd"] == 255096
    assert "private" not in repr(row)
    assert len(fake.calls) == 1


def test_search_failure_diagnostics_record_only_safe_observations(search):
    body = search.send.return_value.body
    body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    body["output"].insert(1, {"type": "web_search_call", "action": {"type": "private-action"}})
    with pytest.raises(Hold, match="INCOMPLETE_MAX_OUTPUT_TOKENS"):
        search("en")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#en")
    assert row["diagnostics"] == {
        "response": "RECEIVED",
        "usage_present": True,
        "tool_calls": 2,
        "actions": {"search": {"completed": 1}, "other": {"missing": 1}},
    }
    assert "private" not in repr(row)
    assert total(search)["reserved_micro_usd"] == row["reserved_micro_usd"] == 255096
    assert total(search)["spent_micro_usd"] == 0


def partial_reply():
    from test_discovery_pipeline import reply

    body = reply()
    msg = body["output"][-1]
    msg["status"] = "completed"
    body["output"].insert(
        1,
        dict(
            type="web_search_call",
            status="failed",
            action={"type": "open_page", "url": "https://private.example/page"},
        ),
    )
    return WireReply(200, body)


def test_partial_open_page_preserves_metadata_and_reservation(search):
    from pjt03.discovery.search import Recovered

    wire = partial_reply()
    msg = wire.body["output"][-1]
    anns = msg["content"][0]["annotations"]
    anns[1]["end_index"] = 100000
    anns.append(anns[0])
    search.send.return_value = wire
    result = search("ja")
    assert isinstance(result, Recovered) and len(result.items) == 1
    assert result.items[0].url == anns[0]["url"]
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["status"] == "UNKNOWN" and row["reason"] == "CALL_INCOMPLETE"
    assert row["diagnostics"]["actions"] == {"search": {"completed": 1}, "open_page": {"failed": 1}}
    assert row["diagnostics"]["recovered_urls"] == 1
    assert row["diagnostics"]["reported_tokens"]["inputs"] == 100
    assert total(search)["reserved_micro_usd"] == 255096
    assert total(search)["spent_micro_usd"] == 0
    for private in ("private", "https://", "Do not store", "Cited"):
        assert private not in repr(row)
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        search("ja")
    assert search.send.call_count == 1


@pytest.mark.parametrize(
    "problem",
    [
        "no_search",
        "unfinished_message",
        "missing_status",
        "wrong_role",
        "over_input",
        "over_output",
        "over_calls",
        "invalid_usage",
        "bad_model",
        "other_tool",
        "invalid_action",
        "no_citations",
        "filtered",
    ],
)
def test_partial_search_requires_independently_usable_message(search, problem):
    wire = partial_reply()
    body = wire.body
    output = body["output"]
    msg = output[-1]
    match problem:
        case "no_search":
            output[0]["status"] = "failed"
        case "unfinished_message":
            msg["status"] = "incomplete"
        case "missing_status":
            msg.pop("status")
        case "wrong_role":
            msg["role"] = "user"
        case "over_input":
            body["usage"]["input_tokens"] = 10001
        case "over_output":
            body["usage"]["output_tokens"] = 8193
        case "over_calls":
            output[:0] = [output[0]] * 25
        case "invalid_usage":
            body.pop("usage")
        case "bad_model":
            body["model"] = "other"
        case "other_tool":
            output.append(dict(type="other"))
        case "invalid_action":
            output.append(
                dict(type="web_search_call", status="completed", action={"type": ["private"]})
            )
        case "no_citations":
            msg["content"][0]["annotations"] = []
        case "filtered":
            body["incomplete_details"] = {"reason": "content_filter"}
    search.send.return_value = wire
    with pytest.raises(Hold):
        search("en")
    assert total(search)["reserved_micro_usd"] >= 255096
    if problem in ("over_input", "over_output", "over_calls"):
        with pytest.raises(Hold, match="ROUTE_BLOCKED"):
            search("ja")
    assert total(search)["spent_micro_usd"] == 0
    assert "private" not in repr(search.store.get("PROBE#2027-02-08", "TRY#WEB#en"))


def test_diagnostics_never_store_provider_labels(search):
    body = search.send.return_value.body
    body["output"].extend(
        [
            dict(type="web_search_call", status=["private"], action={"type": {"private": True}}),
            dict(type="web_search_call", status="private", action={"type": "private"}),
        ]
    )
    with pytest.raises(Hold):
        search("en")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#en")
    assert row["diagnostics"]["actions"]["other"] == {"other": 2}
    assert "private" not in repr(row)


@pytest.mark.parametrize("completed", [25, 26])
def test_partial_overrun_counts_failed_call_and_blocks_next_language(search, completed):
    wire = partial_reply()
    output = wire.body["output"]
    output[:0] = [output[0]] * (completed - 1)
    search.send.return_value = wire
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    expected = 255096 + (completed - 24) * 10000
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["status"] == "UNKNOWN"
    assert row["reserved_micro_usd"] == expected
    assert total(search)["providers"]["openai"] == {"reserved": expected, "spent": 0}
    assert total(search)["reserved_micro_usd"] == expected
    assert total(search)["allocation"] == {"daily": {"openai": dict(spent=0, reserved=expected)}}
    assert "recovered_urls" not in row["diagnostics"]
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("en")
    assert search.send.call_count == 1


@pytest.mark.parametrize(
    "body,reason,shape",
    [({}, "EMPTY_RESPONSE_UNKNOWN", "EMPTY"), (["private"], "OUTPUT_SHAPE", "INVALID_SHAPE")],
)
def test_missing_reply_preserves_budget_without_raw_response(search, body, reason, shape):
    search.send.return_value = WireReply(200, body)
    with pytest.raises(Hold, match=reason):
        search("en")
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#en")
    from pjt03.daily.route_outcomes import _summary

    assert _summary(dict(status="HELD", count=0, reason=reason))["reason"] == reason
    assert row["diagnostics"] == {"response": shape}
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        search("ja")
    assert row["status"] == "UNKNOWN" and "private" not in repr(row)
    assert total(search)["reserved_micro_usd"] == row["reserved_micro_usd"] > 0
    assert search.send.call_count == 1


def test_completed_mixed_actions_count_against_operation_cap_but_only_search_is_billed(search):
    body = search.send.return_value.body
    body["output"][1:1] = [
        dict(type="web_search_call", status="completed", action={"type": kind})
        for kind in ["search"] * 5 + ["open_page", "find_in_page"] * 2
    ]
    assert search("ja") == body
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["diagnostics"]["tool_calls"] == 10 and row["search_actions"] == 6
    assert total(search)["spent_micro_usd"] == ROUTE.micros(100, 20) + 60000


@pytest.mark.parametrize("count", [21, 25])
def test_excess_over_request_within_reservation(search, count):
    reply = response()
    reply.body["output"][:0] = [reply.body["output"][0]] * (count - 1)
    search.send.return_value = reply
    assert search("ja") == reply.body
    body, _ = search.send.call_args.args
    assert body["max_tool_calls"] == 20 and body["store"] is False
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    expected = ROUTE.micros(100, 20) + 10000 * count
    assert row["reserved_micro_usd"] == 255096
    assert row["actual_micro_usd"] == expected
    assert row["diagnostics"]["tool_calls"] == count
    from pjt03.operations.insights import search_counts

    day = search.day.isoformat()
    assert search_counts([row, dict(row, pk="PROBE#2027-02-09", requested_actions=1)], day) == {
        "ja": dict(reported=count, completed=count, requested=20, cap=25)
    }
    assert search_counts([dict(row, action_cap=None)], day) == {
        "ja": dict(reported=count, completed=count)
    }
    assert not search_counts(
        [dict(row, sk="TRY#WEB#diagnostic"), dict(row, diagnostics={"tool_calls": False})], day
    )
    assert row["search_actions"] == count
    assert total(search)["spent_micro_usd"] == expected
    assert total(search)["reserved_micro_usd"] == 0
    assert not search.store.get("PROBE_STOP", "openai").get("stopped")
    with pytest.raises(Hold, match="ALREADY_SETTLED"):
        search("ja")
    assert search.send.call_count == 1


@pytest.mark.parametrize("interrupted", [False, True])
def test_search_at_requested_limit_preserves_unknown_cost_and_never_retries(search, interrupted):
    from pjt03.discovery.search import Recovered
    from pjt03.operations.insights import search_counts

    wire = partial_reply()
    output = wire.body["output"]
    output[1]["status"] = "ignored"
    output[:0] = [output[0]] * 19
    search.send.return_value = wire
    if interrupted:
        wire.body.update(status="incomplete", incomplete_details={"reason": "max_tool_calls"})
        with pytest.raises(Hold, match="INCOMPLETE_MAX_TOOL_CALLS"):
            search("ja")
    else:
        assert isinstance(search("ja"), Recovered)
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["status"] == "UNKNOWN"
    assert search_counts([row], search.day.isoformat())["ja"] == dict(
        reported=21, completed=20, requested=20, cap=25
    )
    assert total(search)["reserved_micro_usd"] == 255096
    assert not search.store.get("PROBE_STOP", "openai").get("stopped")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        search("ja")
    assert search.send.call_count == 1


def test_legacy_policy_does_not_expand_until_reapproved(search):
    from dataclasses import asdict

    from pjt03.common.config import digest, encoded
    from pjt03.discovery.search import OUTPUT_LIMIT, TOOL_MICROS

    policy = search.policy
    old = digest(encoded([asdict(policy), asdict(ROUTE), QUERIES, TOOL_MICROS, OUTPUT_LIMIT, 10]))
    assert old == policy.legacy_fingerprint != policy.fingerprint
    search.store.commit(dict(search.store.get("SETUP", "READY"), web_search=old))
    wire = partial_reply()
    wire.body["output"][:0] = [wire.body["output"][0]] * 9
    search.send.return_value = wire
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    assert search.send.call_args.args[0]["max_tool_calls"] == 8
    row = search.store.get("PROBE#2027-02-08", "TRY#WEB#ja")
    assert row["action_cap"] == 10 and row["diagnostics"]["tool_calls"] == 11
    assert row["reserved_micro_usd"] == 115096
    assert search.store.get("PROBE_STOP", "web_search")["stopped"]
    assert not search.store.get("PROBE_STOP", "openai").get("stopped")


def test_search_grant_change_during_key_access_blocks_send(search):
    def downgrade():
        search.store.commit(
            dict(search.store.get("SETUP", "READY"), web_search=search.policy.legacy_fingerprint)
        )
        return "key"

    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        replace(search, key=downgrade)("ja")
    search.send.assert_not_called()
    assert total(search)["reserved_micro_usd"] == 0


def test_partial_legacy_boundary_recovers_links_under_new_limit(search):
    from pjt03.discovery.search import Recovered

    wire = partial_reply()
    wire.body["output"][:0] = [wire.body["output"][0]] * 9
    search.send.return_value = wire
    assert isinstance(search("ja"), Recovered)
    assert total(search)["reserved_micro_usd"] == 255096
    assert not search.store.get("PROBE_STOP", "web_search").get("stopped")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        search("ja")


@pytest.mark.parametrize("code", [401, 402, 403])
def test_auth_and_billing_still_stop_openai(search, code):
    search.send.return_value = WireReply(code, {})
    with pytest.raises(Hold, match="AUTH_BLOCKED|BILLING_BLOCKED"):
        search("ja")
    assert search.store.get("PROBE_STOP", "openai")["stopped"]
    assert not search.store.get("PROBE_STOP", "web_search").get("stopped")


@pytest.mark.parametrize("partial", [False, True])
def test_web_overrun_stops_only_search_and_resume_keeps_ledger(search, partial):
    from pjt03.daily.recovery import resolve

    wire = partial_reply() if partial else response()
    output = wire.body["output"]
    output[:0] = [output[0]] * (24 if partial else 25)
    search.send.return_value = wire
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search("ja")
    stop = search.store.get("PROBE_STOP", "web_search")
    assert stop["stopped"]
    assert not search.store.get("PROBE_STOP", "openai").get("stopped")
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        search("en")
    # The same ledger still admits the selection and verification calls.
    from pjt03.run_control.costs import Budget

    budget = Budget(search.store, search.limit_micro_usd, 128, 128)
    for stage in ("select", "check"):
        task = budget.reserve(
            search.day,
            search.clock.now(),
            "event",
            stage,
            "fixed",
            simulated=False,
            budget_purpose="daily",
        )
        budget.settle(task, search.clock.now(), "CANCELLED")
    key = ("PROBE#2027-02-08", "TRY#WEB#ja")
    original = search.store.get(*key)
    daily = total(search)
    receipt = dict(
        action="resume", target="web_search", revision=stop["revision"], evidence="d" * 64
    )
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        resolve(search.store, search.clock.now(), dict(receipt, revision=0))
    resolve(search.store, search.clock.now(), receipt)
    assert not search.store.get("PROBE_STOP", "web_search")["stopped"]
    assert total(search) == daily and search.store.get(*key) == original
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN" if partial else "ALREADY_SETTLED"):
        search("ja")
    assert search.send.call_count == 1


def test_diagnostic_overrun_does_not_disable_regular_search(search):
    binding = search.store.get("SETUP", "READY")
    binding.update(limit=3_000_000)
    search.store.commit(binding)
    search = replace(search, limit_micro_usd=binding["limit"])
    wire = response()
    output = wire.body["output"]
    output[:0] = [output[0]] * 25
    search.send.return_value = wire
    with pytest.raises(Hold, match="COST_OVERRUN"):
        search._request("TRY#WEB#DIAGNOSTIC#ONCE", "diagnostic", budget_purpose="dev")
    assert search.store.get("PROBE_STOP", "dev_web_search")["stopped"]
    search.send.return_value = response()
    search("ja")
