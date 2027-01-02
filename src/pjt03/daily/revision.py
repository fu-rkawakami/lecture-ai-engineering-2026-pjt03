"""Operator edits cannot attest to their own evidence. Only the evening worker can."""

from dataclasses import asdict
from datetime import date, timedelta

from pjt03.common.clock import EPOCH, JST, millis
from pjt03.common.config import digest, encoded
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily import quality, warnings
from pjt03.daily.approval import (
    article_seal,
    bind_draft,
    is_approved,
    proof_binding,
)
from pjt03.daily.calls import Calls, Pause, check_input
from pjt03.daily.desk import NEWS, check_news_version, decision_key, minute
from pjt03.daily.harvest import _source
from pjt03.daily.read_model import is_article_stopped, is_legacy_article_id
from pjt03.daily.window import collection_window
from pjt03.editorial.checks import article, article_fields, check_hints, question, six_article
from pjt03.editorial.claims import JudgeHold, reference, sentences, verify_claims
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.selection import Hold, plain, saved_selection
from pjt03.run_control.costs import real_now_ms, retry_waiting

FIELDS = dict(
    title="見出し", summary="要約", explanation="解説", focus="着眼点", discussion="議論の問い"
)
BODY_LABELS = dict(
    detail="詳しい内容", example="活用例（架空）", significance="注目する理由と注意点"
)


SIX_LABELS = dict(
    title="見出し",
    summary="要約",
    detail="詳しい内容",
    explanation="講義とのつながり",
    focus="着目ポイント",
    discussion="考える問い",
)


def fields_for(item):
    if item.get("article_format") == "six":
        return SIX_LABELS
    labels = {**FIELDS, **BODY_LABELS} if any(k in item for k in BODY_LABELS) else FIELDS
    return {**labels, "related_note": "関連講義の視点"} if "related_note" in item else labels


QUIZ = dict(
    situation="状況",
    choices="判断の選択肢",
    reasons="理由の選択肢",
    conditions="条件",
    rationale="解説",
    answer="正解の番号",
)


def _context(desk, row):
    now = desk.now()
    desk.check(now, row["grant"])
    if not desk.readable(row):
        raise Hold("PERMISSION_CHANGED")
    bind_source_end(row["sk"], row.get("retention_until"))
    if desk.permit.purpose not in ("daily", "rehearsal", "early"):
        raise Hold("PURPOSE_DENIED")
    if (
        now >= minute(date.fromisoformat(row["due"]), 6, 45)
        or millis(now) // 1000 >= row["review_until"]
    ):
        raise Hold("WINDOW_CLOSED")
    w = collection_window(now, desk.permit.purpose, False)
    source = _source(now, w.start, w.end, desk.permit.purpose)
    ev = row["evidence"]
    version = ev["source_version"]
    day = (EPOCH + timedelta(milliseconds=row["published_at"])).astimezone(JST).date()
    story = Story(
        row["item"]["url"],
        ev["original_title"],
        row["published_at"],
        version,
        tuple(ev["facts"]),
        Announcement("arXiv", version.rsplit("v", 1)[0], day, version, ""),
        source,
        row["description_hash"],
    )
    event = Event(row["sk"], (story,))
    check_input(event, desk.permit, now)
    return saved_selection(event, row["selection"])


def _validate(desk, row, sel):
    item = row["item"]
    draft = article({k: item[k] for k in article_fields(item)}, sel, desk.permit.banned)
    if item.get("question"):
        check_hints(draft, question(item["question"], sel, desk.permit.banned), sel)
    return draft


def edit(desk, ident, version, kind, values, reason, *, review=None):
    row = desk.store.get(NEWS, ident)
    if (
        "archived_at" in row
        or "release" in row
        or is_article_stopped(desk.store, ident)
        or is_legacy_article_id(desk.store, ident)
        or (row and not desk.readable(row))
    ):
        raise Hold("PURPOSE_DENIED")
    if row.get("revision") != version or row.get("state") not in ("READY", "APPROVED", "HELD"):
        raise Hold("REVISION_MISMATCH")
    if not desk._known(row):
        raise Hold("PERMISSION_CHANGED")
    six = check_news_version(desk.store, row)
    sel = _context(desk, row)
    approved = row["state"] == "APPROVED"
    if approved and not is_approved(row):
        raise Hold("REVISION_MISMATCH")
    item = row["item"]
    before = digest(encoded(item))
    original = item.get("question") if kind == "question" else item
    if desk.permit.purpose in ("daily", "early") and isinstance(values, dict) and original:
        fields = [k for k, v in values.items() if encoded(original.get(k)) != encoded(v)]
        quality.record(row, desk.now(), "edit_" + kind, review, fields=fields)
    if kind == "article" and values.keys() == fields_for(item).keys():
        parse = six_article if six else article
        item.update(asdict(parse(values, sel, desk.permit.banned)))
        row.update(state="RECHECK", with_question=False, review_version=version + 1, retry_at=0)
        warnings.set_proof(row["evidence"])
        row.pop("judge_hold", None)
        for k in ("seal", "approved_at", "approval", "issue", "proof_binding"):
            row.pop(k, None)
    elif kind == "question" and item.get("question") and values.keys() == QUIZ.keys():
        item["question"] = dict(values, topic=item["topic"])
        row["with_question"] = False
        if approved:
            row["seal"] = article_seal(row)
    else:
        raise Hold("INVALID_ACTION")
    _validate(desk, row, sel)
    after = digest(encoded(item))
    if before == after:
        raise Hold("UNCHANGED")
    log = dict(
        **decision_key(desk.store, ident, version),
        at=millis(desk.now()),
        action="edit_" + kind,
        reason=plain(reason, jp=False),
        grant=row["grant"],
        before=before,
        after=after,
        **({"retention_until": row["retention_until"]} if "retention_until" in row else {}),
    )
    bind_draft(row)
    desk._commit(row, log)


def recheck(desk, day):
    # The early run can have three main drafts plus one reserve. Share
    # one clock across their checks and checkpoint each revision separately.
    limit = 4 if desk.permit.purpose == "early" else 1
    processed = 0
    result = None
    started = desk.clock.monotonic()
    for row in desk.rows():
        if row["state"] != "RECHECK" or row["due"] != day.isoformat():
            continue
        if retry_waiting(desk.store, desk.now(), row):
            continue
        if processed >= limit or desk.clock.monotonic() - started >= 450:
            break
        if desk.permit.purpose == "early":
            processed += 1
        try:
            check_news_version(desk.store, row)
        except Hold:
            row.update(state="HELD", issue="REVISION_MISMATCH")
            desk._commit(row)
            return dict(state="HELD")
        bind_draft(row)
        try:
            sel = _context(desk, row)
            draft = _validate(desk, row, sel)
            grants = (row["grant"],)
            reply = Calls(desk, day)(
                sel.event,
                "check",
                review_version=row["review_version"],
                reference=reference(sel, draft, grants),
                sentences=sentences(draft),
            )
            row["judge_profile"] = quality.profile()
            proof = verify_claims(draft, sel, grants, reply)
            _context(desk, row)
            warnings.set_proof(row["evidence"], asdict(proof))
            row["proof_binding"] = proof_binding(row)
            row.pop("retry_at_clock", None)
            row.update(state="READY", ready_at=millis(desk.now()), issue="")
        except Pause as exc:
            if exc.real_clock:
                row.update(
                    retry_at=max(exc.retry_at, real_now_ms(desk.store, desk.now())),
                    retry_at_clock="real",
                    issue=exc.reason,
                )
            else:
                row.pop("retry_at_clock", None)
                row.update(
                    retry_at=max(exc.retry_at, millis(desk.now()) + 900_000), issue=exc.reason
                )
            desk._commit(row)
            continue
        except Hold as exc:
            row.update(state="HELD", issue=exc.reason, judge_hold=isinstance(exc, JudgeHold))
        desk._commit(row)
        result = dict(state=row["state"])
        if desk.permit.purpose != "early":
            return result
    return result
