"""EventBridge Scheduler invokes this job. No request can supply the clock or a source."""

from contextlib import closing
from datetime import datetime, timedelta

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, millis, slot_id
from pjt03.daily import early
from pjt03.daily.jobs import tick
from pjt03.daily.retention import expire
from pjt03.operations.runtime import active, client, deadline, ledger, live


def execute(store, clock, event):
    now = clock.now().astimezone(JST)
    end = deadline()
    if store.settings != ledger() or store.table != store.settings.table:
        raise ValueError
    binding = store.get("SETUP", "READY")
    if not binding:
        return {"state": "NOT_CONFIGURED"}
    if millis(now) >= min(end, binding["until"]) or "revoked" in binding:
        if "revoked" not in binding:
            binding["revoked"] = True
            store.commit(binding)
        return dict(state="EXPIRED", removed=expire(store, now, revoke=True))
    if not live() or "paused" in binding:
        expire(store, now)
        return dict(state="DISABLED")
    if set(event) != {"scheduled_at"}:
        raise ValueError
    at = datetime.fromisoformat(event["scheduled_at"])
    if at.utcoffset() is None:
        raise ValueError
    at = at.astimezone(JST)
    if store.settings.purpose == "early":
        valid_slot = early.START.replace(hour=18, minute=18) <= at < early.STOP and (
            (at.hour == 7 and at.minute in (0, 5, 10, 15))
            or (
                (at.hour < 7 or at.hour >= 18)
                and at.minute % 15 == 3
                and (at.hour, at.minute) != (18, 3)
            )
        )
    else:
        valid_slot = at.minute % 15 == 0 or (at.hour, at.minute) in ((7, 5), (7, 10))
    if (
        at.second
        or at.microsecond
        or not valid_slot
        or not timedelta() <= now - at < timedelta(minutes=3)
    ):
        raise ValueError
    permit = active(store, now)
    row = dict(pk="SCHEDULED", sk=slot_id(at), started=millis(now), state="RUNNING")
    try:
        store.commit(row, active_grant=permit.grant)
    except Conflict:
        if store.get(row["pk"], row["sk"]):
            return dict(state="DUPLICATE")
        raise
    try:
        result = tick(store, clock, permit)
        row["state"] = result["state"]
    except Exception:
        row["state"] = "FAILED"
        raise
    finally:
        row["finished"] = millis(clock.now())
        store.commit(row)
    return dict(state=row["state"])


def job(event, context):
    try:
        with closing(client("dynamodb")) as db:
            return execute(Store(db, ledger()), Clock(), event)
    except Exception:
        raise RuntimeError("OPERATIONS_JOB_FAILED") from None
