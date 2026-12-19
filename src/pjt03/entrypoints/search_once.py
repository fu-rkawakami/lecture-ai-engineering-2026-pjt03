"""One isolated, synchronous discovery probe. Never accept query text or return generated prose."""

import os
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta

from pjt03.adapters import models
from pjt03.common.clock import Clock
from pjt03.discovery.parsers import citations
from pjt03.discovery.search import (
    ROUTE,
    TOOL_MICROS,
    search_body,
    send_search,
)
from pjt03.operations.runtime import client

NAME = "pjt03-course-search-once"
START = datetime(2026, 12, 16, 15, tzinfo=UTC)
STOP = START + timedelta(hours=13)
INITIAL_KEY = {"pk": {"S": "ONCE"}, "sk": {"S": "SEARCH#20261217"}}
PRIOR_KEY = {"pk": {"S": "ONCE"}, "sk": {"S": "SEARCH#20261217#DIAGNOSTIC"}}
DIAGNOSTIC = "20261217-candidates"
KEY = {"pk": {"S": "ONCE"}, "sk": {"S": "SEARCH#20261217#CANDIDATES"}}
PRIOR_HELD = 3_000_000
EXTRA = 50_000
OUTPUT_LIMIT = 2048  # Preserve the original one-off probe contract.
MAX_CALLS = 3
INITIAL_RESERVED = 24132
QUERY = (
    "Find notable new AI model launches announced December 15–16, 2026. "
    "Prioritize primary sources from model developers. Provide up to five official announcement links as inline citations."
)
RESERVE = MAX_CALLS * TOOL_MICROS + ROUTE.micros(131072, OUTPUT_LIMIT)


def _diagnosis(result):
    """Classify using local enums and counters before separate private citation extraction."""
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
    # Count completed search actions separately from page reads. Never keep URLs or queries.
    counts = dict(search=0, open_page=0, find_in_page=0, other=0, unfinished=0)
    for call in calls:
        action = call.get("action")
        kind = action.get("type") if isinstance(action, dict) else None
        if call.get("status") != "completed":
            counts["unfinished"] += 1
        elif kind in ("search", "open_page", "find_in_page"):
            counts[kind] += 1
        else:
            counts["other"] += 1
    report["actions"] = counts
    # Retain only enumerated causes and bounded counts, never provider text.
    details = body.get("incomplete_details")
    if isinstance(details, dict) and details.get("reason") in (
        "max_output_tokens",
        "content_filter",
        "max_tool_calls",
    ):
        report["incomplete_reason"] = details["reason"]
    if isinstance(body.get("usage"), dict):
        for field in ("input_tokens", "output_tokens"):
            value = body["usage"].get(field)
            if type(value) is int and 0 <= value <= 1_000_000:
                report[field] = value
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
    report["token_micro_usd"] = ROUTE.micros(usage.inputs, usage.outputs)
    if not 1 <= len(calls) <= MAX_CALLS:
        return dict(report, reason="CALL_COUNT")
    if counts["unfinished"]:
        return dict(report, reason="CALL_INCOMPLETE")
    if counts["other"] or not counts["search"]:
        return dict(report, reason="ACTION_MISMATCH")
    if any(x.get("type") not in ("message", "reasoning", "web_search_call") for x in output):
        return dict(report, reason="UNEXPECTED_OUTPUT")
    return dict(report, reason="REVIEW_ACTIONS")


def _extract(result, report):
    """Return up to five untrusted references only to the operator. No URL fetching."""
    if report.get("reason") not in (
        "REVIEW_ACTIONS",
        "CALL_COUNT",
        "ACTION_MISMATCH",
        "USAGE_INVALID",
        "CACHE_USAGE",
    ):
        return report
    if not report.get("actions", {}).get("search") or report["actions"]["unfinished"]:
        return report
    try:
        items = {hit.url: hit.title[:300] for hit in citations(result.body)}
    except ValueError, KeyError, TypeError, AttributeError:
        items = None
    refs = [dict(title=v, url=k) for k, v in list((items or {}).items())[:5]]
    if report["reason"] != "REVIEW_ACTIONS":
        report["quarantined_items"] = refs
        return report
    cost = report["token_micro_usd"] + report["actions"]["search"] * TOOL_MICROS
    if (
        cost > RESERVE
        or report.get("input_tokens", 131073) > 131072
        or report.get("output_tokens", OUTPUT_LIMIT + 1) > OUTPUT_LIMIT
    ):
        return dict(report, reason="COST_LIMIT", quarantined_items=refs)
    report.pop("reason")
    report.update(
        state="DONE" if items is not None else "INVALID_CITATIONS",
        tools=report["actions"]["search"],
        micro_usd=cost,
        items=refs,
    )
    return report


def _search(key):
    try:
        result = send_search(
            dict(search_body(QUERY), max_tool_calls=MAX_CALLS, max_output_tokens=OUTPUT_LIMIT), key
        )
    except Exception:
        return dict(state="UNCONFIRMED", reason="TRANSPORT_UNKNOWN")
    try:
        return _extract(result, _diagnosis(result))
    except Exception:
        return dict(state="UNCONFIRMED", reason="DIAGNOSIS_FAILED")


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
        or event.keys() != {"available_micro_usd", "diagnostic"}
        or event["diagnostic"] != DIAGNOSTIC
        or type(event["available_micro_usd"]) is not int
        or not RESERVE <= event["available_micro_usd"] <= EXTRA
    ):
        return dict(state="DENIED")
    with closing(client("dynamodb")) as db:
        first = db.get_item(TableName=NAME, Key=INITIAL_KEY, ConsistentRead=True).get("Item", {})
        if (
            first.get("state") != {"S": "UNCONFIRMED"}
            or first.get("reserved") != {"N": str(INITIAL_RESERVED)}
            or "actual" in first
        ):
            return dict(state="DENIED")
        prior = db.get_item(TableName=NAME, Key=PRIOR_KEY, ConsistentRead=True).get("Item", {})
        if (
            prior.get("state") != {"S": "UNCONFIRMED"}
            or prior.get("reason") != {"S": "CALL_COUNT"}
            or prior.get("reserved") != {"N": str(PRIOR_HELD - INITIAL_RESERVED)}
            or "actual" in prior
        ):
            return dict(state="DENIED")
        # Conditional claim is never released, even on timeout, API rejection or a broken response.
        row = dict(
            KEY,
            state={"S": "RESERVED"},
            reserved={"N": str(event["available_micro_usd"])},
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
            report = _search(key)
        row["state"] = {"S": report["state"]}
        if "reason" in report:
            row["reason"] = {"S": report["reason"]}
        if "http" in report:
            for field in ("input_tokens", "output_tokens", "token_micro_usd"):
                if field in report:
                    row[field] = {"N": str(report[field])}
            if "actions" in report:
                row["actions"] = {"M": {k: {"N": str(n)} for k, n in report["actions"].items()}}
            if "observed_calls" in report:
                row["observed_calls"] = {"N": str(report["observed_calls"])}
        if "micro_usd" not in report and event["available_micro_usd"] > RESERVE:
            report["blocked_micro_usd"] = event["available_micro_usd"]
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
