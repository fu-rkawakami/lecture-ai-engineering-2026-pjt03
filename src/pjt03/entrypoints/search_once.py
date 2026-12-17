"""One isolated, synchronous discovery probe. Never accept query text or return generated prose."""

import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta

from pjt03.adapters import models
from pjt03.common.clock import Clock
from pjt03.discovery.parsers import citations
from pjt03.discovery.search import (
    OUTPUT_LIMIT,
    ROUTE,
    TOOL_MICROS,
    _outcome,
    search_body,
    send_search,
)
from pjt03.operations.runtime import client

NAME = "pjt03-course-search-once"
START = datetime(2026, 12, 16, 15, tzinfo=UTC)
STOP = START + timedelta(hours=13)
KEY = {"pk": {"S": "ONCE"}, "sk": {"S": "SEARCH#20261217"}}
QUERY = (
    "Find notable new AI model launches announced December 15–16, 2026. "
    "Prioritize primary sources from model developers. Provide up to five official announcement links as inline citations."
)
RESERVE = TOOL_MICROS + ROUTE.micros(131072, OUTPUT_LIMIT)


def _diagnosis(result):
    """Only local enums and counters. Never retain a failed response or its citations."""
    report = dict(state="UNCONFIRMED", http=result.status, reason="HTTP_FAILURE")
    if result.status != 200:
        return report
    body = result.body
    if not isinstance(body, dict):
        return dict(report, reason="OUTPUT_SHAPE")
    output = body.get("output")
    if not isinstance(output, list) or not all(isinstance(x, dict) for x in output):
        return dict(report, reason="OUTPUT_SHAPE")
    calls = [x for x in output if x.get("type") == "web_search_call"]
    report["observed_calls"] = len(calls)
    if (
        body.get("status") != "completed"
        or body.get("error") is not None
        or body.get("incomplete_details") is not None
    ):
        return dict(report, reason="RESPONSE_INCOMPLETE")
    if not body.get("model") or not models._valid_model(ROUTE, body):
        return dict(report, reason="MODEL_MISMATCH")
    _, usage = models.decode_reply(ROUTE, result)
    if usage is None:
        return dict(report, reason="USAGE_INVALID")
    if usage.cache_read or usage.cache_write:
        return dict(report, reason="CACHE_USAGE")
    if len(calls) != 1:
        return dict(report, reason="CALL_COUNT")
    if calls[0].get("status") != "completed":
        return dict(report, reason="CALL_INCOMPLETE")
    action = calls[0].get("action")
    if not isinstance(action, dict) or action.get("type") != "search":
        return dict(report, reason="ACTION_MISMATCH")
    return dict(report, reason="UNEXPECTED_OUTPUT")


def _search(key, clock):
    try:
        result = send_search(search_body(QUERY), key)
    except Exception:
        return dict(state="UNCONFIRMED", reason="TRANSPORT_UNKNOWN")
    try:
        decision, usage, count = _outcome(result, clock.now())
    except KeyError, TypeError, AttributeError, ValueError:
        decision = usage = count = None
    if not decision or decision.reason or not usage or count != 1:
        try:
            return _diagnosis(result)
        except Exception:
            return dict(state="UNCONFIRMED", reason="DIAGNOSIS_FAILED")
    cost = ROUTE.micros(usage.inputs, usage.outputs) + TOOL_MICROS
    report = dict(
        state="DONE" if cost <= RESERVE else "OVER_LIMIT",
        micro_usd=cost,
        inputs=usage.inputs,
        outputs=usage.outputs,
        tools=count,
    )
    try:
        # Treat all returned titles and URLs as untrusted metadata. No link fetching.
        items = {hit.url: hit.title for hit in citations(result.body)}
        report["items"] = [dict(title=v, url=k) for k, v in list(items.items())[:5]]
    except ValueError:
        report.update(state="INVALID_CITATIONS", items=[])
    return report


def _run(event, context, clock):
    arn = os.environ["SEARCH_SECRET_ARN"]
    end = datetime.fromisoformat(os.environ["EXPIRES_AT"])
    match = re.fullmatch(
        r"arn:aws:secretsmanager:us-east-1:([0-9]{12}):secret:pjt03-course-editorial/search-api-key-[a-zA-Z0-9]{6}",
        arn,
    )
    if (
        not match
        or context.invoked_function_arn != f"arn:aws:lambda:us-east-1:{match[1]}:function:{NAME}"
        or os.environ["TABLE"] != NAME
        or not START <= clock.now() < end - timedelta(seconds=95)
        or end > STOP
        or type(event) is not dict
        or event.keys() != {"available_micro_usd"}
        or type(event["available_micro_usd"]) is not int
        or not RESERVE <= event["available_micro_usd"] <= 3000000
        or RESERVE > 25000
    ):
        return dict(state="DENIED")
    with closing(client("dynamodb")) as db:
        # Conditional claim is never released, even on timeout, API rejection or a broken response.
        row = dict(
            KEY,
            state={"S": "RESERVED"},
            reserved={"N": str(RESERVE)},
            expires_at={"N": str(int((STOP + timedelta(days=1)).timestamp()))},
        )
        try:
            db.put_item(TableName=NAME, Item=row, ConditionExpression="attribute_not_exists(pk)")
        except db.exceptions.ConditionalCheckFailedException:
            return dict(state="ALREADY_CLAIMED")
        try:
            with closing(client("secretsmanager")) as sm:
                key = sm.get_secret_value(SecretId=arn, VersionStage="AWSCURRENT")["SecretString"]
        except Exception:
            key = None
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"sk-[a-zA-Z0-9_.-]{21,509}", key)
            or not START <= clock.now() < end - timedelta(seconds=90)
        ):
            report = dict(state="NOT_SENT", micro_usd=0)
        else:
            report = _search(key, clock)
        row["state"] = {"S": report["state"]}
        if "reason" in report:
            row["reason"] = {"S": report["reason"]}
            if "observed_calls" in report:
                row["observed_calls"] = {"N": str(report["observed_calls"])}
                if report["observed_calls"] > 1:
                    # A breach of max_tool_calls invalidates the one-call cost estimate.
                    report["blocked_micro_usd"] = event["available_micro_usd"]
                    row["reserved"] = {"N": str(report["blocked_micro_usd"])}
        if "micro_usd" in report:
            row.update(actual={"N": str(report["micro_usd"])}, reserved={"N": "0"})
        db.put_item(
            TableName=NAME,
            Item=row,
            ConditionExpression="#s = :r",
            ExpressionAttributeNames={"#s": "state"},
            ExpressionAttributeValues={":r": {"S": "RESERVED"}},
        )
        return report


def search_once(event, context):
    try:
        return _run(event, context, Clock())
    except Exception:
        return dict(state="UNCONFIRMED")
