"""EventBridge Scheduler invokes this job. No request can supply the clock or a source."""

import os
from contextlib import closing
from datetime import datetime, timedelta

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, millis, slot_id
from pjt03.common.diagnostics import (
    emit_job_exception_log,
    job_log_scope,
    safe_elapsed_ms,
    safe_job_reason,
)
from pjt03.daily import early
from pjt03.daily.jobs import tick
from pjt03.daily.retention import expire, expire_news
from pjt03.operations.morning import publish
from pjt03.operations.runtime import active, client, deadline, ledger, live
from pjt03.run_control.costs import scheduled_editorial


def execute(store, clock, event, *, lane=None, began=None, context=None):
    if began is None:
        began = clock.monotonic()
    now = clock.now().astimezone(JST)
    end = deadline()
    if store.settings != ledger() or store.table != store.settings.table:
        raise ValueError
    if lane == "morning" and store.settings.purpose != "daily":
        raise ValueError
    if lane == "morning" and millis(now) >= end:
        return dict(state="EXPIRED")
    binding = store.get("SETUP", "READY")
    if not binding:
        return {"state": "NOT_CONFIGURED"}
    if lane == "morning" and (now.hour, now.minute) >= (7, 15):
        try:
            expire_news(store, now)
        except Conflict:
            # A concurrent withdrawal may have already cleared the evidence.
            expire_news(store, now)
    if millis(now) >= min(end, binding["until"]) or "revoked" in binding:
        if lane == "morning":
            return dict(state="EXPIRED")
        if "revoked" not in binding:
            binding["revoked"] = True
            store.commit(binding)
        return dict(state="EXPIRED", removed=expire(store, now, revoke=True))
    if not live() or "paused" in binding:
        if lane != "morning":
            expire(store, now)
        return dict(state="DISABLED")
    if event.get("action") == "prepare_press":
        if (
            lane != "job"
            or store.settings.purpose != "early"
            or event != {"action": "prepare_press", "edition": str(now.date() + timedelta(days=1))}
        ):
            return dict(state="INVALID_REQUEST")
        from pjt03.daily.desk import Desk

        from .press_intake import run as prepare_press

        return prepare_press(Desk(store, clock, active(store, now)), now.date() + timedelta(days=1))
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and event.get("action") == "recover_reviewed_facts"
        and set(event)
        == {"action", "event_id", "edition", "operation_id", "target_revision", "recovery_kind"}
    ):
        from .fact_replay import run

        return run(
            store,
            clock,
            active(store, now),
            event["event_id"],
            select_only=None,
            recovery=event,
        )
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and set(event) == {"action", "event_id"}
        and event["action"] in ("select_reviewed_facts", "replay_reviewed_facts")
    ):
        from .fact_replay import run

        return run(
            store,
            clock,
            active(store, now),
            event["event_id"],
            select_only=event["action"] == "select_reviewed_facts",
        )
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and event == {"action": "diagnose_search"}
    ):
        from .search_diagnostic import diagnose

        return diagnose(store, clock, active(store, now))
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and event in ({"action": "supplement_garden"}, {"action": "review_garden_modes"})
    ):
        from .cloud_updates import supplement_garden

        return supplement_garden(
            store, clock, active(store, now), review_modes=event["action"] == "review_garden_modes"
        )
    if lane == "job" and store.settings.purpose == "early" and event == {"action": "recover_empty"}:
        from pjt03.operations.recovery import recover

        return recover(store, clock, active(store, now))
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and set(event) == {"action", "proposal_hash"}
        and event["action"] == "check_nomination"
    ):
        from pjt03.operations.recovery import review_nomination

        return review_nomination(store, clock, active(store, now), event["proposal_hash"])
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and set(event) == {"action", "receipt_hash"}
        and event["action"] == "compare_prompts"
    ):
        from pjt03.operations.comparison import compare

        return compare(store, clock, active(store, now), event["receipt_hash"])
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and set(event) == {"action", "approval"}
        and event["action"] == "prepare_release"
    ):
        from .prepare_release import prepare

        return prepare(store, clock, active(store, now), event["approval"])
    if (
        lane == "job"
        and store.settings.purpose == "early"
        and set(event) == {"action", "approval", "proposal_hash"}
        and event["action"] == "verify_editor_revision"
    ):
        from .prepare_release import prepare

        if type(event["proposal_hash"]) is not str or len(event["proposal_hash"]) != 64:
            raise ValueError
        return prepare(
            store,
            clock,
            active(store, now),
            event["approval"],
            proposal_hash=event["proposal_hash"],
        )
    if set(event) != {"scheduled_at"}:
        raise ValueError
    at = datetime.fromisoformat(event["scheduled_at"])
    if at.utcoffset() is None:
        raise ValueError
    at = at.astimezone(JST)
    if store.settings.purpose == "early":
        valid_slot = early.scheduled(at)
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
    expected = "morning" if permit.purpose == "daily" and 7 <= at.hour < 18 else "job"
    if lane is not None and lane != expected:
        # Wrong-lane attempts must not consume the scheduled slot.
        key = "REJECT#" + lane + "#" + slot_id(at)
        if store.get("SCHEDULED", key):
            return dict(state="REJECTED")
        store.commit(
            dict(
                pk="SCHEDULED",
                sk=key,
                started=millis(now),
                finished=millis(now),
                state="REJECTED",
            ),
            active_grant=permit.grant,
        )
        return dict(state="REJECTED")
    row = dict(pk="SCHEDULED", sk=slot_id(at), started=millis(now), state="RUNNING")
    try:
        store.commit(row, active_grant=permit.grant)
    except Conflict:
        if store.get(row["pk"], row["sk"]):
            return dict(state="DUPLICATE")
        raise
    try:
        if lane == "morning" and at.hour == 7 and at.minute < 15:
            result = publish(store, clock, permit, now, began, context)
        else:
            with scheduled_editorial(store, now):
                result = tick(store, clock, permit, scheduled_start=now if lane else None)
        row["state"] = result["state"]
    except Exception as exc:
        row["state"] = "FAILED"
        row["reason"] = safe_job_reason(exc)
        emit_job_exception_log(
            exc,
            stage=lane or "job",
            purpose=store.settings.purpose,
            target_day=early.issue_date(at, store.settings.purpose).isoformat(),
            elapsed_ms=safe_elapsed_ms(began, clock.monotonic()),
        )
        raise
    finally:
        row["finished"] = millis(clock.now())
        store.commit(row)
    return dict(state=row["state"])


def _invoke(event, lane, context=None):
    clock = Clock()
    began = clock.monotonic()
    if os.environ.get("CHECK_ONLY") == "true":
        return dict(state="DISABLED")
    with job_log_scope():
        try:
            with closing(client("dynamodb")) as db:
                return execute(
                    Store(db, ledger()), clock, event, lane=lane, began=began, context=context
                )
        except Exception as exc:
            emit_job_exception_log(
                exc,
                stage=lane,
                purpose=os.environ.get("PURPOSE"),
                elapsed_ms=safe_elapsed_ms(began, clock.monotonic()),
            )
            raise RuntimeError("OPERATIONS_JOB_FAILED") from None


def job(event, context):
    return _invoke(event, "job")


def morning(event, context):
    return _invoke(event, "morning", context)
