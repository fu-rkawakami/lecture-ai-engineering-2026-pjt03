"""EventBridge Scheduler invokes this job. No request can supply the clock or a source."""

from contextlib import closing
from datetime import datetime, timedelta

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, millis, slot_id
from pjt03.common.config import OperationsLedger
from pjt03.daily.jobs import tick
from pjt03.daily.retention import expire
from pjt03.operations.runtime import active, client, deadline, live


def execute(store, clock, event):
    now = clock.now().astimezone(JST)
    end = deadline()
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
    if (
        at.second
        or at.microsecond
        or (at.minute % 15 and (at.hour, at.minute) not in ((7, 5), (7, 10)))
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
            return execute(Store(db, OperationsLedger()), Clock(), event)
    except Exception:
        raise RuntimeError("OPERATIONS_JOB_FAILED") from None
