"""IAM operator only. Complete one checked owner proposal without model calls or approval."""

from dataclasses import asdict
from datetime import date

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily import early, quality
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import NEWS, Desk, decision_key
from pjt03.daily.followup import _source
from pjt03.daily.revision import QUIZ, fields_for
from pjt03.discovery.primary import early_window
from pjt03.editorial import checks, claims
from pjt03.operations import runtime


def _window(now, day, row):
    # Carry-over extends review only. Do not edit after the original deadline.
    if not (
        early_window(now)
        and early.issue_date(now, "early") == day
        and row["ready_at"] <= millis(now) < min(row["review_until"], row["expires_at"]) * 1000
    ):
        raise Hold("WINDOW_CLOSED")


def fill_question(store, clock, identifier, version, question):
    """Add a validated question to an untouched v1. Leave both decisions to the owner."""
    if store.settings != OperationsLedger("early"):
        raise Hold("PURPOSE_DENIED")
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)
    row = store.get(NEWS, identifier)
    if (
        type(version) is not int
        or version != 1
        or row.get("revision") != version
        or row.get("state") != "READY"
        or row.get("release", {}).get("editor_proposal") is not True
        or row.get("with_question") is not False
        or row["item"]["question"] is not None
        or row["item"]["id"] != identifier
        or {"seal", "approved_at", "listed", "published_revision", "retired_hash", "expired"}
        & row.keys()
    ):
        raise Hold("REVISION_MISMATCH")
    day = date.fromisoformat(row["due"])
    desk.check(desk.now(), row["grant"])
    _window(desk.now(), day, row)
    if (
        not row.get("selection")
        or not row["evidence"].get("facts")
        or quality.judge(row) != "pass"
        or row.get("proof_binding") != proof_binding(row)
    ):
        raise Hold("EVIDENCE_CHANGED")

    # Recover the approved source from the pinned evidence, never fetch or invoke the sender.
    sel, _ = _source(desk, day, row)
    item = row["item"]
    draft = checks.article({k: item[k] for k in fields_for(item)}, sel, permit.banned)
    if (
        sel.topic != item["topic"]
        or sel.reason != item["why"]
        or claims.reference(sel, draft, (permit.grant,)) != row["evidence"]["reference"]
    ):
        raise Hold("EVIDENCE_CHANGED")
    quiz = checks.question(question, sel, permit.banned)
    checks.check_hints(draft, quiz, sel)

    before = digest(encoded(item))
    item["question"] = asdict(quiz)
    issue = row.pop("question_issue", None)
    now = desk.now()
    _window(now, day, row)
    quality.record(row, now, "edit_question", None, fields=QUIZ)
    log = dict(
        **decision_key(store, identifier, version),
        at=millis(now),
        action="edit_question",
        reason="未承認の原稿に設問を手動追加",
        origin="owner_iam",
        **({"previous_issue": issue} if issue else {}),
        grant=permit.grant,
        before=before,
        after=digest(encoded(item)),
    )
    desk._commit(row, log)
    return dict(state=row["state"], revision=row["revision"])
