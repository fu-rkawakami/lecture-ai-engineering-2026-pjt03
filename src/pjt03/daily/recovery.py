"""Operator-confirmed actions on an existing ledger. No fetch, send or replay."""

import re
from datetime import date

from pjt03.common.clock import closed, millis
from pjt03.common.config import DailyLedger, OperationsLedger, Settings, digest, encoded
from pjt03.daily.desk import decision_key
from pjt03.daily.inbox import pk_for
from pjt03.daily.publication import named
from pjt03.daily.read_model import (
    article_stop_write,
    find_read_news_body_for_takedown,
    real_now_ms,
    stop_pk,
    takedown_decision_key,
    takedown_versions,
)
from pjt03.editorial.paper_pilot import DAILY_LIMITS
from pjt03.editorial.selection import Hold
from pjt03.run_control.costs import Attempt, Budget, Usage
from pjt03.run_control.policy import LEASE_MS


def resolve(store, now, receipt, *, course_grant=None):
    binding = store.get("SETUP", "READY")
    if store.settings == Settings("course", "candidate", None, True):
        if (
            not course_grant
            or binding.get("grant") != course_grant
            or not isinstance(receipt, dict)
            or receipt.get("action") != "resume"
            or receipt.get("target") != "source"
        ):
            raise Hold("PURPOSE_DENIED")
    elif type(store.settings) not in (DailyLedger, OperationsLedger):
        raise Hold("INVALID_RECEIPT")
    if (
        store.table != store.settings.table
        or binding.get("purpose") != store.settings.purpose
        or not isinstance(receipt, dict)
        or not isinstance(receipt.get("evidence"), str)
        or not re.fullmatch("[a-f0-9]{64}", str(receipt.get("evidence", "")))
        or type(receipt.get("revision")) is not int
    ):
        raise Hold("INVALID_RECEIPT")
    at = millis(now)
    action = receipt.get("action")
    reference = digest(encoded(receipt))
    audit = dict(pk="RESOLUTION", sk=reference, at=at, action=action, evidence=receipt["evidence"])
    common = {"action", "revision", "evidence"}
    if action == "hide":
        # A missing or expired permit must never prevent an emergency takedown.
        if set(receipt) != common | {"id"} or not named(receipt.get("id")):
            raise Hold("INVALID_RECEIPT")
        row = store.get("NEWS", receipt["id"])
        if not row and stop_pk(store) is not None:
            read_body = find_read_news_body_for_takedown(store, receipt["id"])
            if read_body is None or receipt["revision"] not in takedown_versions(
                store, receipt["id"], read_body
            ):
                raise Hold("REVISION_MISMATCH")
            grant, seal = read_body.get("grant"), read_body.get("seal")
            if named(grant) and grant != binding.get("grant"):
                raise Hold("PERMISSION_CHANGED")
            key = takedown_decision_key(
                store, receipt["id"], receipt["revision"], now, suffix="HIDE"
            )
            log = dict(
                **key,
                at=at,
                action="hide",
                evidence=receipt["evidence"],
                read_model_only=True,
            )
            missing = []
            if named(grant):
                log["grant"] = grant
            else:
                missing.append("grant")
            if named(seal):
                log["seal"] = seal
            else:
                missing.append("seal")
            if missing:
                log["missing_fields"] = missing
            extra, stop_checks = article_stop_write(store, receipt["id"], real_now_ms(store, now))
            store.commit(log, audit, *extra, unchanged=stop_checks)
            return dict(state="RESOLVED", reference=reference)
        if (
            not row
            or "archived_at" in row
            or row.get("state") not in ("PUBLISHED", "APPROVED")
            or row.get("revision") != receipt["revision"]
        ):
            raise Hold("REVISION_MISMATCH")
        grant, seal = row.get("grant"), row.get("seal")
        if named(grant) and grant != binding.get("grant"):
            raise Hold("PERMISSION_CHANGED")
        was_published = row["state"] == "PUBLISHED"
        row.update(state="HIDDEN", hidden_at=at)
        log = dict(
            **decision_key(store, row["sk"], row["revision"]),
            at=at,
            action="hide",
            evidence=receipt["evidence"],
        )
        missing = []
        if named(grant):
            log["grant"] = grant
        else:
            missing.append("grant")
        if named(seal):
            log["seal"] = seal
        else:
            missing.append("seal")
        if missing:
            log["missing_fields"] = missing
        extra, stop_checks = (
            article_stop_write(store, row["sk"], real_now_ms(store, now))
            if was_published
            else ((), ())
        )
        store.commit(row, log, audit, *extra, unchanged=stop_checks)
    elif action == "resume":
        target = receipt.get("target")
        extra = ("web_search", "dev_openai", "dev_google", "dev_web_search")
        if (
            set(receipt) != common | {"target"}
            or target not in ("source", "google", "openai", *extra)
            or (target in extra and type(store.settings) is not OperationsLedger)
            or binding.get("revoked")
            or closed(now, binding["until"])
        ):
            raise Hold("INVALID_RECEIPT")
        if target == "source":
            row = store.get(pk_for(store.settings.purpose), "STATE")
            if not row.get("blocked") or row.get("active") or row.get("lease_until", 0) > at:
                raise Hold("UNSAFE_WINDOW")
            row.update(blocked=False, blocked_reason="")
        else:
            row = store.get("PROBE_STOP", target)
            if not row.get("stopped") or any(
                r.get("active") for r in store.query("PROBE_PENDING", "")
            ):
                raise Hold("UNSAFE_WINDOW")
            row.update(stopped=False)
        if row["revision"] != receipt["revision"]:
            raise Hold("REVISION_MISMATCH")
        audit.update(target=target, revision_before=row["revision"])
        store.commit(row, audit, active_grant=binding["grant"])
    elif action in ("no_charge", "charged"):
        keys = common | {"day", "attempt"}
        if action == "charged":
            keys.add("usage")
        match = re.fullmatch(r"TRY#([a-f0-9]{64})#([123])", str(receipt.get("attempt", "")))
        if (
            set(receipt) != keys
            or not match
            or date.fromisoformat(receipt["day"]).isoformat() != receipt["day"]
        ):
            raise Hold("INVALID_RECEIPT")
        ticket = Attempt("PROBE#" + receipt["day"], match[1], int(match[2]))
        row = store.get(ticket.pk, ticket.sk)
        if (
            row.get("status") not in ("UNKNOWN", "RESERVED")
            or row["simulated"]
            or row["revision"] != receipt["revision"]
            or at < row["reserved_at"] + LEASE_MS
            or store.get("NIGHT", receipt["day"]).get("until", 0) > at
        ):
            raise Hold("UNSAFE_WINDOW")
        usage = Usage(**receipt["usage"]) if action == "charged" else None
        if usage and not (usage.inputs or usage.outputs):
            raise Hold("INVALID_RECEIPT")
        total = store.get("PROBE_DAY#" + row["cost_day"], "TOTAL")
        inputs, previous_cap = DAILY_LIMITS[row["stage"]]
        budget = Budget(
            store, total["limit_micro_usd"], inputs, row.get("max_output", previous_cap)
        )
        budget.settle(
            ticket,
            now,
            "CHARGED_FAILURE" if usage else "CANCELLED",
            usage=usage,
            reason="MANUAL_RECONCILIATION",
            resolution=dict(**audit, attempt=ticket.sk, day=receipt["day"]),
        )
    else:
        raise Hold("INVALID_RECEIPT")
    return dict(state="RESOLVED", reference=reference)
