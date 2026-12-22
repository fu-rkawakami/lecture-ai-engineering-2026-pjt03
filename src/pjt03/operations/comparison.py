"""One owner-only comparison against a completed empty-issue recovery.

No network fetches, publication, changes to original outcomes or retry lane.
Use the same references, selection for generation, judge and paid ledger.
"""

from datetime import timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk
from pjt03.editorial import claims
from pjt03.editorial.checks import generated_article
from pjt03.editorial.paper_pilot import article_selection, checked_selection
from pjt03.editorial.response import parse_response
from pjt03.editorial.selection import LECTURES, TOPICS
from pjt03.operations import cloud_updates, recovery

PK = "PROMPT_COMPARISON"


def guard(desk, due, eid, now):
    marker = desk.store.get(PK, due.isoformat())
    if not (
        desk.store.settings == OperationsLedger("early")
        and desk.permit.purpose == "early"
        and early.FIRST_RUN <= now < early.LAST
        and 8 <= now.hour < 15
        and now.date() + timedelta(days=1) == due
        and marker.get("state") == "RUNNING"
        and marker["grant"] == desk.permit.grant
        and eid in marker["events"]
        and millis(now) < marker["until"]
    ):
        raise Pause("WINDOW_CLOSED")


def _selection(store, day, event, now):
    records = [
        i
        for i in store.query("PROBE#" + day, "TRY#")
        if i["stage"] == "select"
        and i["event_id"] == event.event_id
        and not i.get("comparison")
        and i.get("outcome") == "DONE"
        and i["status"] == "SETTLED"
    ]
    if len(records) != 1:
        raise Hold("RECOVERY_UNAVAILABLE")
    row = records[0]
    cached = store.get("CACHE", row["request_hash"])
    if not cached or cached.get("expires_at", 0) * 1000 <= millis(now):
        raise Hold("RECOVERY_UNAVAILABLE")
    if digest(cached["text"].encode()) != row["output_hash"]:
        raise Hold("EVIDENCE_CHANGED")
    return checked_selection(event, parse_response(cached["text"], "select"))


def _evaluate(handler, event, stage, due):
    if stage == "select":
        output = handler(event, "select", lectures=LECTURES, topics=TOPICS)
        sel = checked_selection(event, output)
        return dict(
            state="RELATED" if sel.included else "EXCLUDED",
            primary=sel.primary,
            topic=sel.topic,
            strength=sel.strength,
        )
    sel = _selection(handler.desk.store, due.isoformat(), event, handler.desk.now())
    permit = handler.desk.permit
    draft = generated_article(
        handler(event, "article", selection=claims.selection_data(sel)), sel, permit.banned
    )
    sel = article_selection(sel, draft)
    grants = (permit.grant,)
    reply = handler(
        event,
        "check",
        reference=claims.reference(sel, draft, grants),
        sentences=claims.sentences(draft),
        criteria=claims.criteria(sel, draft),
    )
    proof = claims.verify_claims(draft, sel, grants, reply)
    return dict(state="VERIFIED", claims=len(proof.claims))


def compare(store, clock, permit, receipt_hash):
    desk = Desk(store, clock, permit)
    now = desk.now()
    desk.check(now)
    if not (
        store.settings == OperationsLedger("early")
        and permit.purpose == "early"
        and early.FIRST_RUN <= now < early.LAST
        and 8 <= now.hour < 15
    ):
        raise Hold("WINDOW_CLOSED")
    date = now.date() - timedelta(days=1)
    due = now.date() + timedelta(days=1)
    day = due.isoformat()
    if store.get(PK, day):
        return dict(state="DUPLICATE")
    binding = store.get("SETUP", "READY")
    previous = store.get(recovery.RECEIPT, date.isoformat())
    snapshot = store.get(recovery.SNAPSHOT, date.isoformat())
    if not (
        previous.get("state") == "DONE"
        and previous["due"] == day
        and previous["grant"] == permit.grant
        and digest(encoded(previous)) == receipt_hash
        and snapshot.get("snapshot_hash") == previous["snapshot_hash"]
        and not store.get("NIGHT", day)
        and not store.get("ISSUE", day)
    ):
        raise Hold("PERMISSION_DENIED")
    papers = recovery._papers(desk, date, due, snapshot)
    tasks = []
    if any(row["state"] == "EXCLUDED" for row in previous["products"]):
        choice = cloud_updates.scope(binding, due)
        if not choice:
            raise Hold("PERMISSION_CHANGED")
        notes, senders = cloud_updates._resume(
            desk, due, *choice, store.get("CLOUD_RECOVERY", day), comparison=True
        )
        for note in notes:
            if any(
                row["event_id"] == note.event_id and row["state"] == "EXCLUDED"
                for row in previous["products"]
            ):
                tasks.append((senders[note.event_id], note, "select"))
    paper = Calls(desk, due)
    checked = {
        a["event_id"]
        for a in store.query("PROBE#" + day, "TRY#")
        if a["stage"] == "check"
        and a["status"] == "SETTLED"
        and a.get("outcome") == "DONE"
        and not a.get("comparison")
    }
    for row in previous["papers"]:
        if row["state"] != "HELD":
            continue
        if row["origin"] in ("judge", "validation") and row["event_id"] in checked:
            tasks.append((paper, papers[row["event_id"]], "article"))
        elif not row["origin"] and row["reason"] in ("EVIDENCE_REQUIRED", "UNSAFE_TEXT"):
            tasks.append((paper, papers[row["event_id"]], "select"))
    if (
        not tasks
        or sum(t[2] == "select" for t in tasks) > 4
        or sum(t[2] == "article" for t in tasks) > 3
    ):
        raise Hold("COMPARISON_DENIED")
    marker = dict(
        pk=PK,
        sk=day,
        state="RUNNING",
        grant=permit.grant,
        receipt_hash=receipt_hash,
        events=[e.event_id for _, e, _ in tasks],
        results=[],
        started=millis(now),
        expires_at=snapshot["expires_at"],
        until=min(snapshot["expires_at"] * 1000, millis(now) + 600000),
    )
    store.commit(marker, active_grant=permit.grant, setup_revision=binding["revision"])
    for handler, event, stage in tasks:
        handler.comparison = True
        try:
            handler.guard(event)
            outcome = _evaluate(handler, event, stage, due)
        except Hold as exc:
            outcome = dict(state="HELD", reason=exc.reason)
            if detail := claims.premise_diagnostic(exc):
                outcome["premise_check"] = detail
            if isinstance(exc, claims.NumberMismatch):
                outcome.update(number_check=exc.detail)
        except Pause as exc:
            marker.update(state="PARTIAL", reason=exc.reason)
            return dict(state="PARTIAL", count=len(marker["results"]))
        except Exception:
            marker.update(state="PARTIAL", reason="UNEXPECTED_ERROR")
            raise
        finally:
            handler.comparison = False
            if marker["state"] == "PARTIAL":
                marker["finished"] = millis(desk.now())
                store.commit(marker, active_grant=permit.grant)
        marker["results"].append(dict(event=event.event_id, stage=stage, **outcome))
        store.commit(marker, active_grant=permit.grant)
    marker["state"] = "DONE"
    marker["finished"] = millis(desk.now())
    store.commit(marker, active_grant=permit.grant)
    return dict(state=marker["state"], count=len(marker["results"]))
