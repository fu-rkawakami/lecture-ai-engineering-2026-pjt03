"""Prepare one explicitly granted owner proposal without waking other routes."""

from datetime import timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily.desk import Desk, minute, occupied
from pjt03.daily.early import issue_date
from pjt03.discovery.publishers import RESEARCH_POSTS
from pjt03.discovery.types import Invalid
from pjt03.editorial import claims
from pjt03.editorial.checks import generated_article
from pjt03.editorial.claims import selection_data
from pjt03.editorial.paper_pilot import (
    GROUNDED_EDITION,
    article_selection,
    edit_events,
    generate_selected,
)
from pjt03.editorial.response import parse_response
from pjt03.run_control.costs import can_repair, exhausted_check
from pjt03.run_control.policy import LEASE_MS

from .discovery import BOARD, _approval, _current, _deadline, _finish, _journal, _outcome, _plan
from .releases import ReleaseCalls, allowed


def _proposal(store, now, day, approval, proposal_hash):
    cached = store.get("CACHE", "RELEASE_EDIT#" + approval.fingerprint)
    proposal = cached.get("proposal", {})
    if (
        cached.get("expires_at", 0) * 1000 <= millis(now)
        or cached["expires_at"] * 1000 > millis(minute(day, 7, 15))
        or set(proposal) != {"approval", "day", "version", "article"}
        or digest(encoded(proposal)) != proposal_hash
        or proposal.get("approval") != approval.fingerprint
        or proposal.get("day") != day.isoformat()
        or not proposal.get("version")
        or not exhausted_check(store, day, approval.event_id)
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    return proposal


def _verify_first_check(desk, day, sender, event, sel):
    """Bind the edit to the exact inputs of the failed check, including legacy limits."""
    pk = "PROBE#" + day.isoformat()

    def initial(stage):
        return desk.store.get(pk, "RUN#" + digest(encoded([event.event_id, stage, None])))

    first = initial("article")
    cached = desk.store.get("CACHE", first["request_hash"])
    if (
        first["status"] != "SETTLED"
        or cached.get("expires_at", 0) * 1000 <= millis(desk.now())
        or digest(cached["text"].encode()) != cached["hash"]
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    draft = generated_article(parse_response(cached["text"], "article"), sel, desk.permit.banned)
    sel = article_selection(sel, draft)
    prompt, data = sender.request(
        event,
        "check",
        dict(
            reference=claims.reference(sel, draft, (desk.permit.grant,)),
            sentences=claims.sentences(draft),
            criteria=claims.criteria(sel, draft),
        ),
    )
    limit = 8192 if sender.publisher_check else 4096
    if (
        sender.fingerprint(event, "check", (12288, limit), prompt, data, "initial")
        != initial("check")["request_hash"]
    ):
        raise Hold("EVIDENCE_CHANGED")


def _verify_edit(desk, day, sender, event, proposal, enqueue):
    from .comparison import _selection

    sel = _selection(desk.store, day.isoformat(), event, desk.now())
    _verify_first_check(desk, day, sender, event, sel)
    sender.editor_check = True

    def invoke(item, stage, **fields):
        if stage == "article":
            return proposal["article"]
        if stage == "check":
            fields["repair_phase"] = "editor_check"
        elif stage != "question":
            raise Hold("PURPOSE_DENIED")
        return sender(item, stage, **fields)

    row = dict(
        event_id=event.event_id, id=event.lead.version, status="HELD", selection=selection_data(sel)
    )
    generate_selected(
        sel, row, desk.permit.grant, invoke, desk.permit.banned, on_draft=enqueue, manual=True
    )
    return row


def prepare(store, clock, permit, fingerprint, *, proposal_hash=None):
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
        or now >= cutoff
        or (proposal_hash and now >= cutoff - timedelta(minutes=3))
        or (not proposal_hash and millis(now) + LEASE_MS >= millis(cutoff))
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
    proposal = None
    if proposal_hash:
        if not req.get("advanced") or req["status"] != "DRAFT_HELD" or "editor_check" in req:
            return dict(state="ALREADY_CLAIMED")
        proposal = _proposal(store, now, day, a, proposal_hash)
        req.update(editor_check=proposal_hash)
    elif req["status"] != "PENDING" or any(r.get("advanced") for r in board["requests"]):
        return dict(state="ALREADY_CLAIMED")
    if night.get("until", 0) > millis(now):
        raise Hold("WINDOW_CLOSED")
    saved = occupied(desk.rows(), key)
    limit = desk.issue_limit(day)
    if saved >= limit or store.get("NEWS", a.event_id):
        raise Hold("DRAFT_LIMIT")

    # One per issue. The conditional revision covers a concurrent operator,
    # and STARTED is never replayed by the routine night job.
    req.update(status="STARTED", advanced=True)
    for item in board["view"]["items"]:
        if item["id"] in req["ids"] or (proposal and item["id"] == a.event_id):
            item["reason"] = "OUTCOME_UNKNOWN"
    night["until"] = millis(now) + LEASE_MS
    store.commit(night, board, active_grant=permit.grant, setup_revision=binding["revision"])
    journal = _journal(store, clock, day, permit, plan)
    sender = ReleaseCalls(desk, day, journal, a, req["rights"])
    try:
        event = journal.resolve_evidence(
            a, expected_version=proposal["version"] if proposal else None
        )
        sender.validate(event, desk.now())
    except (Hold, Invalid, OSError) as exc:
        reason = exc.reason if isinstance(exc, Hold) else "INVALID_PRIMARY"
        if proposal:
            _outcome(board, req, "DRAFT_HELD")
        else:
            _finish(board["view"], req, None, reason, a, "")
            req["status"] = "HELD"
        night["until"] = 0
        store.commit(night, board, active_grant=permit.grant)
        return dict(state="HELD", reason=reason)

    def enqueue(row):
        sender.validate(event, desk.now())
        if millis(desk.now()) >= night["until"] or occupied(desk.rows(), key) >= limit:
            raise Hold("DRAFT_LIMIT")
        release = dict(rights=sender.rights, version=event.lead.version)
        if proposal:
            release.update(editor_proposal=True)
        desk.enqueue(day, event, row, release=release)

    if proposal:
        try:
            row = _verify_edit(desk, day, sender, event, proposal, enqueue)
        except Hold as exc:
            row = dict(status="HELD", reason=exc.reason)
    else:
        (row,) = edit_events(
            [event],
            permit.grant,
            minute(day, 7),
            sender,
            refill=True,
            product_review=day >= GROUNDED_EDITION,
            draft_limit=limit,
            already=saved,
            on_draft=enqueue,
            can_repair=lambda item: can_repair(store, day, item, sender),
            banned=permit.banned,
        )
    if "held_article" in row:
        from .release_edit import save_hold

        save_hold(desk, day, event, row, sender)
        row.pop("held_article")
        row.pop("held_findings")
    result = store.get("NEWS", a.event_id)
    if result.get("due") == key and result.get("release", {}).get("rights") == sender.rights:
        status = "DRAFT_REVIEW"
    elif row["status"] == "EXCLUDED":
        status = "DRAFT_EXCLUDED"
    else:
        status = "DRAFT_HELD"
    board = store.get(BOARD, key)
    req = next(r for r in board["requests"] if r == req)
    if not proposal:
        _finish(board["view"], req, event, "", a, status)
    _outcome(board, req, status, row)
    if proposal:
        req["editor_result"] = row.get("reason")
    night["until"] = 0
    store.commit(night, board, active_grant=permit.grant)
    return dict(state=status, reason=row.get("reason"))
