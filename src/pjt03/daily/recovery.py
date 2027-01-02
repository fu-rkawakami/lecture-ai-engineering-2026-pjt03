"""Operator-confirmed actions on an existing ledger. No fetch, send or replay."""

import re
from dataclasses import asdict
from datetime import date

from pjt03.adapters.dynamo import Conflict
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
from pjt03.discovery.search import ROUTE as SEARCH_ROUTE
from pjt03.discovery.search import TOOL_MICROS
from pjt03.editorial.paper_pilot import DAILY_LIMITS
from pjt03.editorial.selection import Hold
from pjt03.run_control.allocations import row_budget_purpose, settle_share, settlement_total_pk
from pjt03.run_control.costs import Attempt, Budget, Route, Usage
from pjt03.run_control.policy import LEASE_MS

_MODEL_ATTEMPT = re.compile(r"TRY#([a-f0-9]{64})#([123])")
_WEB_ATTEMPT = re.compile(r"TRY#WEB#[A-Za-z0-9_-]+(?:#[A-Za-z0-9_-]+)*")
_USAGE_KEYS = frozenset({"inputs", "visible", "thinking", "cache_read", "cache_write"})


def _valid_iso_day(value: object) -> bool:
    if type(value) is not str:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _parse_usage(raw: object) -> Usage:
    if (
        type(raw) is not dict
        or set(raw) != _USAGE_KEYS
        or any(type(v) is not int or v < 0 for v in raw.values())
    ):
        raise Hold("INVALID_RECEIPT")
    return Usage(**raw)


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
        attempt_sk = receipt.get("attempt")
        if type(attempt_sk) is not str or not _valid_iso_day(receipt.get("day")):
            raise Hold("INVALID_RECEIPT")
        model_match = _MODEL_ATTEMPT.fullmatch(attempt_sk)
        web_match = (
            None if model_match else (len(attempt_sk) <= 100 and _WEB_ATTEMPT.fullmatch(attempt_sk))
        )
        if not model_match and not web_match:
            raise Hold("INVALID_RECEIPT")
        required_keys = common | {"day", "attempt"}
        if action == "charged":
            required_keys.add("usage")
        received_keys = set(receipt)
        if web_match and action == "charged" and "search_actions" in receipt:
            if received_keys != required_keys | {"search_actions"}:
                raise Hold("INVALID_RECEIPT")
        elif received_keys != required_keys:
            raise Hold("INVALID_RECEIPT")
        usage = _parse_usage(receipt["usage"]) if action == "charged" else None
        lease_now_ms = real_now_ms(store, now)
        if web_match:
            search_actions = 0
            if action == "charged":
                search_actions = receipt.get("search_actions", 0)
                if (
                    type(search_actions) is not int
                    or search_actions < 0
                    or usage.cache_read
                    or usage.cache_write
                    or not (usage.inputs or usage.outputs or search_actions)
                ):
                    raise Hold("INVALID_RECEIPT")
            row = store.get("PROBE#" + receipt["day"], attempt_sk)
            if (
                row.get("stage") != "web_search"
                or row.get("status") not in ("UNKNOWN", "RESERVED")
                or row.get("simulated") is not False
                or row.get("revision") != receipt["revision"]
                or type(row.get("reserved_at")) is not int
                or lease_now_ms < row["reserved_at"] + LEASE_MS
                or store.get("NIGHT", receipt["day"]).get("until", 0) > at
            ):
                raise Hold("UNSAFE_WINDOW")
            total = store.get(settlement_total_pk(store, row), "TOTAL")
            if (
                not total
                or total.get("reserved_micro_usd", -1) < row["reserved_micro_usd"]
                or (
                    type(store.settings) is OperationsLedger
                    and "providers" in total
                    and total.get("providers", {}).get("openai", {}).get("reserved", -1)
                    < row["reserved_micro_usd"]
                )
            ):
                raise Hold("BUDGET_BLOCKED")
            actual = 0
            if action == "charged":
                route = Route(**row["route"])
                if route != SEARCH_ROUTE:
                    raise Hold("ROUTE_DENIED")
                actual = route.micros(usage.inputs, usage.outputs) + search_actions * TOOL_MICROS
                row.update(usage=asdict(usage), search_actions=search_actions)
            if type(store.settings) is OperationsLedger and "providers" in total:
                settle_share(total, row, "openai", actual)
                total["providers"]["openai"]["reserved"] -= row["reserved_micro_usd"]
                total["providers"]["openai"]["spent"] += actual
            total["reserved_micro_usd"] -= row["reserved_micro_usd"]
            total["spent_micro_usd"] += actual
            overrun = max(0, actual - row["reserved_micro_usd"])
            overrun_triggered = overrun > 0 or (
                action == "charged" and search_actions > row.get("action_cap", 0)
            )
            reason = "COST_OVERRUN" if overrun_triggered else "MANUAL_RECONCILIATION"
            row.update(
                status="SETTLED",
                outcome="CHARGED_FAILURE" if action == "charged" else "CANCELLED",
                finished_at=lease_now_ms,
                actual_micro_usd=actual,
                overrun_micro_usd=overrun,
                reason=reason,
            )
            changes = [row, total, dict(**audit, attempt=attempt_sk, day=receipt["day"])]
            if overrun_triggered:
                scope = "dev_web_search" if row_budget_purpose(row) == "dev" else "web_search"
                stop = store.get("PROBE_STOP", scope) or dict(pk="PROBE_STOP", sk=scope)
                stop.update(stopped=True, reason="COST_OVERRUN", stopped_at=lease_now_ms)
                changes.append(stop)
            try:
                store.commit(*changes)
            except Conflict:
                raise Hold("RESERVATION_CONFLICT") from None
            return dict(state="RESOLVED", reference=reference)
        if usage and not (usage.inputs or usage.outputs):
            raise Hold("INVALID_RECEIPT")
        ticket = Attempt("PROBE#" + receipt["day"], model_match[1], int(model_match[2]))
        row = store.get(ticket.pk, ticket.sk)
        if (
            row.get("status") not in ("UNKNOWN", "RESERVED")
            or row["simulated"]
            or row["revision"] != receipt["revision"]
            or type(row.get("reserved_at")) is not int
            or lease_now_ms < row["reserved_at"] + LEASE_MS
            or store.get("NIGHT", receipt["day"]).get("until", 0) > at
        ):
            raise Hold("UNSAFE_WINDOW")
        total = store.get(settlement_total_pk(store, row), "TOTAL")
        if not total:
            raise Hold("BUDGET_BLOCKED")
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
