"""Persist aggregate discovery results before the candidate board expires at 06:45."""

from datetime import date

from pjt03.common.config import OperationsLedger, digest, encoded

from . import funnel

COMPLETE = {"DONE", "EMPTY"}
_INTERNAL = {"BUDGET_BLOCKED", "MISSING_KEY", "INTERVAL", "RESERVATION_CONFLICT"}
_REASONS = _INTERNAL | {
    "BILLING_BLOCKED",
    "AUTH_BLOCKED",
    "ROUTE_BLOCKED",
    "OUTCOME_UNKNOWN",
    "INCOMPLETE_MAX_OUTPUT_TOKENS",
    "INCOMPLETE_MAX_TOOL_CALLS",
    "INCOMPLETE_CONTENT_FILTER",
    "RESPONSE_INCOMPLETE",
    "RESPONSE_ERROR",
    "MODEL_MISMATCH",
    "USAGE_INVALID",
    "CACHE_USAGE",
    "OUTPUT_SHAPE",
    "EMPTY_RESPONSE_UNKNOWN",
    "UNEXPECTED_OUTPUT",
    "CALL_INCOMPLETE",
    "ACTION_MISMATCH",
    "NO_SEARCH",
    "USAGE_UNKNOWN",
    "COST_OVERRUN",
    "TEMPORARY_FAILURE",
    "INVALID_RESPONSE",
    "PERMISSION_DENIED",
    "FETCH_CONFIG_ERROR",
    "FETCH_REFUSED",
    "WINDOW_CLOSED",
}


_RECORD_OUTCOMES = {
    "before_grant",
    "expired",
    "expires_before_review",
    "permission",
    "not_yet",
    "stale",
    "identity_mismatch",
    "identity_unconfirmed",
    "insufficient_evidence",
    "excluded",
    "too_large",
    "unknown",
    "pinned",
}


def _summary(row):
    status, count = row.get("status"), row.get("count")
    if (
        not isinstance(status, str)
        or status not in COMPLETE | {"PARTIAL", "HELD"}
        or type(count) is not int
        or count < 0
        or (status == "EMPTY" and count)
        or (status == "DONE" and not count)
    ):
        return dict(status="PENDING", count=None, reason="UNCONFIRMED")
    reason = row.get("reason")
    if status in COMPLETE:
        reason = ""
    elif not isinstance(reason, str) or reason not in _REASONS:
        reason = "UNCONFIRMED"
    return dict(status=status, count=None if status == "HELD" else count, reason=reason)


def recorded_outcome(row):
    """Read back the stored summary. HELD loses its count at capture, not its reason."""
    if not isinstance(row, dict):
        return _summary({})
    if row.get("status") == "HELD" and row.get("count") is None:
        return _summary(dict(row, count=0))
    return _summary(row)


def capture(store, run, tally=None):
    """Never treat a disabled route as required or an unobserved one as empty."""
    if not isinstance(store.settings, OperationsLedger):
        return
    from . import source_outcomes

    binding = store.get("SETUP", "READY")
    plan = binding.get("discovery_plan")
    if not plan:
        run.pop("record_counts", None)
        previous = (run.get("source_outcomes") or {}).get("arxiv", {})
        if (
            binding.get("grant") == run["grant"]
            and run["state"] in ("WAITING", "FAILED")
            and previous.get("status") in (None, "PENDING")
        ):
            run["source_outcomes"] = {
                "arxiv": source_outcomes.papers(0, run.get("reason") or "UNKNOWN")
                if run["state"] == "FAILED"
                else dict(status="PENDING")
            }
        return
    from pjt03.operations.discovery import BOARD, _manual_papers_missing

    fingerprint = digest(encoded(plan))
    board = store.get(BOARD, run["sk"])
    view = board.get("view") or {}
    if (
        board.get("grant") == binding.get("grant") == run["grant"]
        and board.get("plan") == fingerprint
        and isinstance(view, dict)
        and view.get("day") == run["sk"]
        and isinstance(view.get("routes"), list)
    ):
        index = {
            r["id"]: r
            for r in view["routes"]
            if isinstance(r, dict) and isinstance(r.get("id"), str)
        }
        run["route_outcomes"] = {r: _summary(index.get(r, {})) for r in plan["routes"]}
        run.pop("durability_dated_count", None)
        dated = index.get("durability", {}).get("dated_count")
        count = run["route_outcomes"].get("durability", {}).get("count")
        if type(dated) is int and type(count) is int and 0 <= dated <= count:
            run["durability_dated_count"] = dated
        run.pop("record_counts", None)
        counts = board.get("record_counts")
        if (
            run["route_outcomes"].get("durability", {}).get("status") in COMPLETE
            and isinstance(counts, dict)
            and counts.keys() <= _RECORD_OUTCOMES
            and all(type(n) is int and n >= 0 for n in counts.values())
        ):
            run["record_counts"] = dict(counts)
        run["route_plan"] = fingerprint
        papers_pending = _manual_papers_missing(
            store, binding, date.fromisoformat(run["sk"]), existing=board
        )
        source_outcomes.capture(run, board, binding, papers_pending=papers_pending)
        funnel.capture(run, board, tally)
        if board.get("progress"):
            run["discovery_progress"] = board["progress"]
    elif (
        run.get("route_plan") != fingerprint
        or board
        or binding.get("grant") != run["grant"]
        or set(run.get("route_outcomes", {})) != set(plan["routes"])
    ):
        run.pop("durability_dated_count", None)
        run.pop("record_counts", None)
        run.pop("route_plan", None)
        run.pop("source_outcomes", None)
        if binding.get("grant") == run["grant"]:
            # The plan identifies expected sources, never import counts from another board.
            missing = {"sk": run["sk"]}
            source_outcomes.capture(missing, {}, binding)
            run["source_outcomes"] = missing["source_outcomes"]
        run.pop("discovery_progress", None)
        run.pop("funnel", None)
        run["route_outcomes"] = {r: _summary({}) for r in plan["routes"]}
    if run["state"] == "DONE" and failure_causes(run):
        run.update(state="PARTIAL", reason="DISCOVERY_PARTIAL")


def failure_causes(run):
    # A refused fetch alone does not establish which party was at fault.
    return sorted(
        {
            "internal" if row["reason"] in _INTERNAL else "unknown"
            for row in run.get("route_outcomes", {}).values()
            if row["status"] not in COMPLETE
        }
    )
