"""One synchronous private invocation. No schedule, URL, raw event logs or replay."""

import os
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime

import boto3
from botocore.config import Config

from pjt03.adapters import models
from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.clock import JST, Clock, millis, utc
from pjt03.common.config import PilotLedger, digest, encoded
from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import TOPIC_HASH, Hold, exact
from pjt03.entrypoints.editorial_check import REGION, TARGETS, _key
from pjt03.run_control.costs import ROUTES, Budget
from pjt03.run_control.model_policy import classify_failure

FUNCTION = PilotLedger.table
LOCK = ("PILOT", "ONCE")
MIN_TIME_MS = 150_000


class PaidCalls:
    """All paid requests share a durable one-shot lock, in addition to the daily ledger."""

    def __init__(self, store, clock, remaining, until, grant, keys, code_hash):
        self.store, self.clock, self.remaining = store, clock, remaining
        self.until, self.grant, self.keys = until, grant, keys
        self.code_hash = code_hash
        self.calls = []
        self.stop = ""
        self.allocated = 0

    def guard(self):
        if self.stop:
            raise Hold(self.stop)
        if self.remaining() < MIN_TIME_MS or millis(self.clock.now()) + MIN_TIME_MS >= millis(
            self.until
        ):
            self.stop = "WINDOW_CLOSED"
            raise Hold(self.stop)
        lock = self.store.get(*LOCK)
        if lock.get("grant") != self.grant or lock.get("active") is not True:
            self.stop = "PERMISSION_CHANGED"
            raise Hold(self.stop)

    def __call__(self, event, stage, **fields):
        self.guard()
        prompt, data = pilot.inputs(event, stage, **fields)
        route, limits = ROUTES[stage], pilot.LIMITS[stage]
        amount = route.micros(*limits)
        if self.allocated + amount > pilot.CAP:
            raise Hold("BUDGET_BLOCKED")
        budget = Budget(self.store, pilot.CAP, *limits)
        now = self.clock.now()
        day = now.astimezone(JST).date()
        fingerprint = digest(
            encoded(
                [
                    self.grant,
                    self.code_hash,
                    TOPIC_HASH,
                    stage,
                    asdict(route),
                    limits,
                    digest(prompt.encode()),
                    digest(data),
                ]
            )
        )
        ticket = budget.reserve(day, now, event.event_id, stage, fingerprint, simulated=False)
        try:
            self.guard()
            if self.clock.now().astimezone(JST).date() != day:
                raise Hold("RESERVATION_DAY_CHANGED")
        except Hold as exc:
            budget.settle(ticket, self.clock.now(), "CANCELLED", reason=exc.reason)
            raise
        self.allocated += amount
        call = dict(
            id=event.lead.version,
            stage=stage,
            model=route.model,
            request_hash=fingerprint,
            prompt_hash=digest(prompt.encode()),
            reserved_micro_usd=amount,
            actual_micro_usd=None,
            reason="OUTCOME_UNKNOWN",
        )
        self.calls.append(call)
        start = self.clock.monotonic()
        try:
            reply = models.send_once(
                route, prompt, data, limits[1], api_key=self.keys[route.provider]
            )
            text, usage = models.decode_reply(route, reply)
        except Exception:
            reply, text, usage = models.WireReply(0, {}), None, None
        call["elapsed_ms"] = int((self.clock.monotonic() - start) * 1000)
        at = self.clock.now()
        if reply.status != 200:
            decision = classify_failure(
                route.provider, reply.status, reply.code, reply.retry_after, at
            )
            self.stop = decision.reason
            call.update(reason=self.stop, http=reply.status)
            if reply.code in (
                "invalid_request_error",
                "unsupported_parameter",
                "invalid_value",
                "unsupported_value",
                "invalid_json_schema",
                "model_not_found",
                "context_length_exceeded",
            ):
                call["category"] = reply.code
            # Even a confirmed transient error ends this one-shot experiment.
            call["actual_micro_usd"] = budget.settle(
                ticket,
                at,
                "UNKNOWN" if decision.outcome == "UNKNOWN" else "STOPPED",
                reason=self.stop,
                stop_route=decision.stop,
            )
            raise Hold(self.stop)
        out_hash = digest(text.encode("utf-8", "surrogatepass")) if text else ""
        try:
            cost = budget.settle(ticket, at, "DONE", usage=usage, output_hash=out_hash)
        except Hold as exc:
            self.stop = exc.reason
            call.update(reason=self.stop)
            if self.stop == "USAGE_UNKNOWN":
                budget.settle(ticket, at, "UNKNOWN", reason=self.stop)
            raise
        call.update(usage=asdict(usage), actual_micro_usd=cost, output_hash=out_hash)
        if cost > amount:
            self.stop = call["reason"] = "COST_OVERRUN"
            raise Hold(self.stop)
        try:
            result = parse_response(text, stage)
        except Hold as exc:
            call["reason"] = exc.reason if text else "ENVELOPE"
            raise Hold(call["reason"]) from None
        call["reason"] = "PARSED"
        return result


def _carry(store, old, policy, first, after):
    """Only after an unresolved *first* selection. Never resend it or release its funds."""
    exact(after, "cost_day request_hash")
    day = date.fromisoformat(after["cost_day"]).isoformat()
    amount = ROUTES["select"].micros(*pilot.LIMITS["select"])
    eid = first.event_id
    key = digest(encoded([eid, "select", None]))
    pending = store.get("PROBE_PENDING", "PENDING#" + digest(encoded([eid, "select"])))
    ticket = store.get("PROBE#" + day, "TRY#" + key + "#1")
    if not (
        old.get("active") is False
        and "carried_micro_usd" not in old
        and all(old.get(k) == v for k, v in policy.items() if k not in ("code_hash", "expires_at"))
        and old.get("allocated_micro_usd") == old.get("pending_micro_usd") == amount
        and old.get("spent_micro_usd") == 0
        and pending.get("active") == key
        and ticket.get("event_id") == eid
        and ticket.get("status") == "UNKNOWN"
        and ticket.get("reason") == "OUTCOME_UNKNOWN"
        and ticket.get("stage") == "select"
        and ticket.get("request_hash") == after["request_hash"]
        and ticket.get("reserved_micro_usd") == amount
    ):
        raise Hold("CONTINUATION_DENIED")
    return amount


def execute(events, manifest, code_hash, store, clock, remaining, until, keys, after=None):
    if ceiling_invalid() or type(store.settings) is not PilotLedger or store.table != FUNCTION:
        raise Hold("CONFIG_INVALID")
    start = clock.now()
    if not MIN_TIME_MS < millis(until) - millis(start) <= 1_800_000 or remaining() < MIN_TIME_MS:
        raise Hold("WINDOW_CLOSED")
    policy = dict(
        purpose=pilot.PURPOSE,
        policy=pilot.POLICY,
        basis=pilot.TERMS,
        fields=["title", "abstract"],
        destinations=["openai", "google"],
        manifest=manifest,
        code_hash=code_hash,
        expires_at=millis(until),
        topic_hash=TOPIC_HASH,
        max_micro_usd=pilot.CAP,
    )
    grant = digest(encoded(policy))
    lock = dict(pk=LOCK[0], sk=LOCK[1], active=True, grant=grant, **policy)
    carried = 0
    previous = []
    if after is not None:
        old = store.get(*LOCK)
        carried = _carry(store, old, policy, events[0], after)
        lock.update(revision=old["revision"], carried_micro_usd=carried)
        previous.append(dict(old, sk="FIRST", revision=0))
    try:
        store.commit(lock, *previous)
    except Conflict:
        raise Hold("ALREADY_STARTED") from None
    calls = PaidCalls(store, clock, remaining, until, grant, keys, code_hash)
    calls.allocated = carried
    rows = pilot.run(events[1:] if carried else events, grant, start, calls)
    if carried:
        rows.insert(
            0,
            dict(
                id=events[0].lead.version,
                event_id=events[0].event_id,
                status="HELD",
                reason="OUTCOME_UNKNOWN",
            ),
        )
    totals = dict(
        allocated_micro_usd=calls.allocated,
        spent_micro_usd=sum(c["actual_micro_usd"] or 0 for c in calls.calls),
        pending_micro_usd=carried
        + sum(c["reserved_micro_usd"] for c in calls.calls if c["actual_micro_usd"] is None),
        elapsed_ms=millis(clock.now()) - millis(start),
    )
    if calls.stop != "PERMISSION_CHANGED":
        lock.update(active=False, **totals)
        store.commit(lock)
    return dict(
        result="STOPPED" if calls.stop else "FINISHED",
        stop=calls.stop,
        policy=policy,
        started_at=start.isoformat(),
        carried_micro_usd=carried,
        rows=rows,
        calls=calls.calls,
        **totals,
    )


def ceiling_invalid():
    return pilot.ceiling() > pilot.CAP or set(ROUTES) != set(pilot.LIMITS)


def handler(event, context):
    failure = "CONFIG_INVALID"
    try:
        if (
            os.environ.get("PJT03_ENV") != "course"
            or os.environ.get("PJT03_PURPOSE") != pilot.PURPOSE
            or os.environ.get("AWS_REGION") != REGION
            or context.function_name != FUNCTION
        ):
            return {"result": failure}
        after = event.get("continue_after") if type(event) is dict else None
        exact(event, "papers continue_after" if after is not None else "papers")
        manifest = os.environ["PJT03_MANIFEST"]
        events = pilot.load_batch(event["papers"], manifest)
        until = os.environ.get("PJT03_READ_UNTIL", "")
        if not until:
            return {"result": "WINDOW_CLOSED"}
        clock = Clock()
        expiry = utc(datetime.fromisoformat(until))
        if not MIN_TIME_MS < millis(expiry) - millis(clock.now()) <= 1_800_000:
            return {"result": "WINDOW_CLOSED"}
        code_hash = os.environ["PJT03_CODE_HASH"]
        config = Config(
            connect_timeout=3,
            read_timeout=6,
            proxies={},
            retries={"total_max_attempts": 1},
            ignore_configured_endpoint_urls=True,
        )
        failure = "LEDGER_UNAVAILABLE"
        with closing(boto3.client("dynamodb", region_name=REGION, config=config)) as db:
            store = Store(db, PilotLedger())
            if store.get(*LOCK) and after is None:
                return {"result": "ALREADY_STARTED"}
            failure = "SECRET_UNAVAILABLE"
            keys = {k: _key(v) for k, v in TARGETS.items()}
            if not all(keys.values()):
                return {"result": failure}
            failure = "RECONCILE_LEDGER"
            return execute(
                events,
                manifest,
                code_hash,
                store,
                clock,
                context.get_remaining_time_in_millis,
                expiry,
                keys,
                after,
            )
    except Hold as exc:
        return {"result": exc.reason}
    except Exception:
        return {"result": failure}
