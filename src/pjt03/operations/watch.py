"""F05 independent scheduler. Read only the evidence, never wake the worker."""

import json
import os
from contextlib import closing
from datetime import datetime, time, timedelta

from pjt03.adapters.dynamo import Store, pack, unpack
from pjt03.common.clock import JST, Clock, millis, slot_id, utc
from pjt03.daily import early
from pjt03.daily.harvest import DAILY_START
from pjt03.daily.web_check import confirmed_at
from pjt03.operations.runtime import client, deadline, ledger

# Keep aligned with the watch role's DynamoDB attribute allowlist.
FIELDS = {
    "SETUP": "purpose grant until paused revoked",
    "SCHEDULED": "started state",
    "NIGHT": "grant state",
    "ISSUE": "grant at ids seals partial",
    "WEB_CHECK": "issue at state",
    "MONITOR": "published at state",
}


def read(store, pk, sk):
    fields = {f"#n{i}": key for i, key in enumerate(FIELDS[pk].split())}
    result = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=store.partition(pk), sk=sk)),
        ConsistentRead=True,
        ProjectionExpression=", ".join(fields),
        ExpressionAttributeNames=fields,
    )
    return unpack(result.get("Item", {}))


def check_start(store, target, grant):
    started = target - timedelta(minutes=15)
    scheduled = read(store, "SCHEDULED", slot_id(started))
    if not scheduled:
        return "MISSING_START"
    if not millis(started) <= scheduled["started"] < millis(started + timedelta(minutes=3)):
        return "LATE_START"
    night = read(store, "NIGHT", early.issue_date(target, store.settings.purpose).isoformat())
    if night.get("grant") != grant or scheduled.get("state") not in ("DONE", "WAITING"):
        return "START_INCOMPLETE"
    # The scheduled retry may already have reacquired a waiting batch.
    if scheduled["state"] == "WAITING" and night.get("state") == "RUNNING":
        return "OK"
    return "OK" if night.get("state") in ("DONE", "WAITING") else "START_INCOMPLETE"


def check_delivery(store, target, grant):
    key = target.date().isoformat()
    issue = read(store, "ISSUE", key)
    if not issue or issue.get("grant") != grant:
        return "MISSING_ISSUE"
    if issue.get("partial") is not False:
        return "PARTIAL"
    issue["sk"] = key
    if confirmed_at(issue, read(store, "WEB_CHECK", key)) is None:
        return "WEB_UNCONFIRMED"
    # At 07:15 the worker may still be running its own monitor. At 07:18
    # independently check that the monitor itself ran on time and agreed.
    if target.minute == 18:
        monitor = read(store, "MONITOR", key)
        due = target.replace(minute=15)
        if not (
            monitor.get("state") == "OK"
            and monitor.get("published") == len(issue["ids"])
            and millis(due) <= monitor.get("at", 0) < millis(due + timedelta(minutes=1))
        ):
            return "MONITOR_UNCONFIRMED"
    return "OK"


def inspect(event, now, result):
    settings = ledger()
    if settings.purpose == "early":
        # Nothing is scheduled any more, so there is no evidence to read or alarm on.
        return "OUTSIDE_WINDOW"
    now = utc(now).astimezone(JST)
    if millis(now) >= deadline():
        return "EXPIRED"
    if set(event) != {"scheduled_at"}:
        raise ValueError
    target = utc(datetime.fromisoformat(event["scheduled_at"])).astimezone(JST)
    if not timedelta() <= now - target < timedelta(minutes=3):
        raise ValueError
    start = datetime.combine(target.date(), early.opening(settings.purpose), JST)
    if target == start + timedelta(minutes=15):
        phase = "START"
    elif target.time() in (time(7, 15), time(7, 18)):
        phase = "DELIVERY" if target.minute == 15 else "MONITOR"
    else:
        raise ValueError
    result.update(phase=phase, scheduled_at=target.isoformat())
    first = DAILY_START.replace(hour=18)
    if not first <= target < first + timedelta(days=14):
        return "OUTSIDE_WINDOW"
    with closing(client("dynamodb")) as db:
        store = Store(db, settings)
        setup = read(store, "SETUP", "READY")
        if not setup or setup.get("purpose") != settings.purpose or not setup.get("grant"):
            return "NO_GRANT"
        if "revoked" in setup or millis(now) >= setup["until"]:
            return "EXPIRED"
        if "paused" in setup:
            return "PAUSED"
        check = check_start if phase == "START" else check_delivery
        return check(store, target, setup["grant"])


def handler(event, context):
    result = {"check": "delivery_watch"}
    try:
        if (
            context.invoked_function_arn
            != f"arn:aws:lambda:us-east-1:{os.environ['ACCOUNT_ID']}:function:pjt03-course-operations-watch"
        ):
            raise ValueError
        now = Clock().now()
        result["checked_at"] = now.astimezone(JST).isoformat()
        reason = inspect(event, now, result)
    except Exception:
        # Neither event data, identifiers nor SDK exceptions belong in logs.
        reason = "UNVERIFIED"
    result["reason"] = reason
    print(json.dumps(result, sort_keys=True))
    if reason not in ("OK", "PAUSED", "EXPIRED", "OUTSIDE_WINDOW"):
        # Emit the native Lambda Errors metric. This separate role cannot retry or publish.
        raise RuntimeError("DELIVERY_WATCH_FAILURE") from None
    return result
