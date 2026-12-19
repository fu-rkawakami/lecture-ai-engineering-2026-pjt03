"""Prepare one explicitly granted owner proposal without waking other routes."""

from datetime import timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily.desk import Desk, minute, occupied
from pjt03.daily.early import issue_date
from pjt03.discovery.publishers import RESEARCH_POSTS
from pjt03.discovery.types import Invalid
from pjt03.editorial.paper_pilot import DRAFTS, edit_events
from pjt03.run_control.costs import can_repair
from pjt03.run_control.policy import LEASE_MS

from .discovery import BOARD, _approval, _current, _deadline, _finish, _journal, _outcome, _plan
from .releases import ReleaseCalls, allowed


def prepare(store, clock, permit, fingerprint):
    desk = Desk(store, clock, permit)
    now = desk.now()
    day = issue_date(now, permit.purpose)
    key = day.isoformat()
    cutoff = _deadline(day, permit.purpose)
    binding = store.get("SETUP", "READY")
    plan = _plan(binding, now)
    night = store.get("NIGHT", key)
    board = store.get(BOARD, key)
    if (
        store.settings != OperationsLedger("early")
        or not plan
        or not _current(board, binding, plan, now)
        or board.get("ranked")
        or board.get("refresh_papers")
        or night.get("grant") != permit.grant
        or night.get("state") != "WAITING"
        or night.get("reason") != "AWAITING_PRIMARY"
        or night.get("started")
        or night.get("retry_at", 0) < millis(cutoff)
        or not cutoff - timedelta(hours=1) <= now
        or millis(now) + LEASE_MS >= millis(cutoff)
    ):
        raise Hold("WINDOW_CLOSED")
    requests = [
        req
        for req in board["requests"]
        if req.get("draft")
        and "rule_id" not in req
        and req["official"] in RESEARCH_POSTS
        and req["rights"]["approval"] == fingerprint
    ]
    if len(requests) != 1:
        raise Hold("PERMISSION_DENIED")
    req = requests[0]
    a = _approval(req, board["refs"])
    if (
        fingerprint != a.fingerprint
        or req["rights"]["event"] != a.event_id
        or req["rights"]["day"] != key
        or not allowed(binding, req["rights"], now)
    ):
        raise Hold("PERMISSION_CHANGED")
    if req["status"] != "PENDING" or any(r.get("advanced") for r in board["requests"]):
        return dict(state="ALREADY_CLAIMED")
    if night.get("until", 0) > millis(now):
        raise Hold("WINDOW_CLOSED")
    saved = occupied(desk.rows(), key)
    if saved >= DRAFTS or store.get("NEWS", a.event_id):
        raise Hold("DRAFT_LIMIT")

    # One per issue. The conditional revision covers a concurrent operator,
    # and STARTED is never replayed by the routine night job.
    req.update(status="STARTED", advanced=True)
    for item in board["view"]["items"]:
        if item["id"] in req["ids"]:
            item["reason"] = "OUTCOME_UNKNOWN"
    night["until"] = millis(now) + LEASE_MS
    store.commit(night, board, active_grant=permit.grant, setup_revision=binding["revision"])
    journal = _journal(store, clock, day, permit, plan)
    sender = ReleaseCalls(desk, day, journal, a, req["rights"])
    try:
        event = journal.resolve_evidence(a)
        sender.validate(event, desk.now())
    except (Hold, Invalid, OSError) as exc:
        reason = exc.reason if isinstance(exc, Hold) else "INVALID_PRIMARY"
        _finish(board["view"], req, None, reason, a, "")
        req["status"] = "HELD"
        store.commit(board, active_grant=permit.grant)
        return dict(state="HELD", reason=reason)

    def enqueue(row):
        sender.validate(event, desk.now())
        if millis(desk.now()) >= night["until"] or occupied(desk.rows(), key) >= DRAFTS:
            raise Hold("DRAFT_LIMIT")
        desk.enqueue(
            day, event, row, release=dict(rights=sender.rights, version=event.lead.version)
        )

    (row,) = edit_events(
        [event],
        permit.grant,
        minute(day, 7),
        sender,
        refill=True,
        already=saved,
        on_draft=enqueue,
        can_repair=lambda item: can_repair(store, day, item, sender),
        banned=permit.banned,
    )
    result = store.get("NEWS", a.event_id)
    if result.get("due") == key and result.get("release", {}).get("rights") == sender.rights:
        status = "DRAFT_REVIEW"
    elif row["status"] == "EXCLUDED":
        status = "DRAFT_EXCLUDED"
    else:
        status = "DRAFT_HELD"
    board = store.get(BOARD, key)
    req = next(r for r in board["requests"] if r == req)
    _finish(board["view"], req, event, "", a, status)
    _outcome(board, req, status, row)
    store.commit(board, active_grant=permit.grant)
    return dict(state=status, reason=row.get("reason"))
