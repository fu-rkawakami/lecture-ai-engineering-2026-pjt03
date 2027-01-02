"""Owner edits of rejected product drafts. No NEWS item until a full fresh check passes."""

from dataclasses import asdict

from pjt03.adapters.models import CONNECT_TIMEOUT, RESPONSE_SECONDS
from pjt03.common.attribution import publisher_name
from pjt03.common.clock import earliest, millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import source_end
from pjt03.daily import early, quality
from pjt03.daily.approval import bind_draft, check_draft_version
from pjt03.daily.calls import Pause
from pjt03.daily.desk import minute
from pjt03.daily.followup import _capacity, _source
from pjt03.daily.revision import fields_for
from pjt03.editorial import claims
from pjt03.editorial.bulletin_policy import check_detail
from pjt03.editorial.checks import article, article_fields, check_texts, six_article
from pjt03.editorial.selection import legacy_fields, plain, saved_selection
from pjt03.run_control.policy import LEASE_MS

PREFIX = "RELEASE_HOLD#"
MAX_BYTES = 340_000


def _key(day, identifier):
    return f"{PREFIX}{day}#{identifier}"


def _active(desk, day, entry):
    """Both the UI and the job must see the same live grant and the same edition."""
    now = desk.now()
    row = entry.get("draft")
    if (
        desk.store.settings != OperationsLedger("early")
        or not row
        or row["due"] != day.isoformat()
        or row["grant"] != desk.permit.grant
        or row["sk"] in desk.permit.excluded
        or day != early.issue_date(now, "early")
        or now >= minute(day, 6, 45)
        or millis(now) >= entry["expires_at"] * 1000
    ):
        return False
    desk.check(now)
    return desk._usable(row) and not desk.store.get("NEWS", row["sk"])


def _safe_findings(selection, findings, banned):
    # An untrusted judge can copy source text into the reason. Keep only the
    # structured positions in that case. No free text goes into another prompt.
    try:
        check_texts(selection, [i["reason"] for i in findings], banned)
    except Hold:
        return [dict(i, reason="") for i in findings]
    return findings


def save_hold(desk, day, event, row, sender):
    """Record only a validated, actionable final draft. Never reopen an old hold."""
    if (
        desk.store.settings != OperationsLedger("early")
        or row.get("status") != "HELD"
        or not row.get("held_article")
        or not row.get("held_findings")
    ):
        return
    rights = sender.rights
    story = event.lead
    sender.validate(event, desk.now())
    sk = _key(day, event.event_id)
    if desk.store.get("CACHE", sk):
        return
    selection = saved_selection(event, row["selection"])
    draft = article(row["held_article"], selection, desk.permit.banned)
    expiry = earliest(
        rights["review_until"],
        (story.published_at + early.MAX_AGE) // 1000,
        rights["until"] // 1000,
        desk.permit.until and desk.permit.until // 1000,
    )
    record = dict(
        sk=event.event_id,
        due=day.isoformat(),
        grant=desk.permit.grant,
        release=dict(rights=rights, version=story.version),
        review_until=rights["review_until"],
        published_at=story.published_at,
        description_hash=story.description_hash,
        selection=row["selection"],
        item=dict(
            url=story.url,
            source=publisher_name(story.announcement),
            **asdict(draft),
        ),
        evidence=dict(
            original_title=story.title, facts=list(story.facts), source_version=story.version
        ),
        state="HELD",
        issue=row["reason"],
        judge_hold=row.get("check_origin") == "judge",
        judge_profile=quality.profile(
            release=True, edition=day, source_kind=story.source.source_id, rights=rights
        ),
        findings=_safe_findings(selection, row["held_findings"], desk.permit.banned),
    )
    if "auto_repair" in row and "repair_comparison" in row:
        record["auto_repair"] = row["auto_repair"]
    if "repair_comparison" in row:
        record["repair_comparison"] = row["repair_comparison"]
    bind_draft(record, 0)
    end = source_end(event.event_id)
    entry = dict(
        pk="CACHE",
        sk=sk,
        draft=record,
        expires_at=expiry,
        **({"retention_until": end} if end is not None else {}),
    )
    if record["item"].get("article_format") == "six":
        entry["draft_format"] = "six"
    binding = desk.store.get("SETUP", "READY")
    if _active(desk, day, entry) and len(encoded(entry)) < MAX_BYTES:
        desk.store.commit(entry, active_grant=desk.permit.grant, setup_revision=binding["revision"])


def _open(desk, day):
    night = desk.store.get("NIGHT", day.isoformat())
    # Match the review queue limit rather than the daily publication cap.
    return (
        night.get("state") in ("DONE", "PARTIAL")
        and night.get("grant") == desk.permit.grant
        and desk.taken(day.isoformat()) < desk.review_limit(day)
    )


def _id(entry):
    # Never allow a stale HELD form to act on the future NEWS v1.
    return digest(encoded([entry["sk"], entry["draft"]["grant"]]))


def _entries(desk, day):
    for entry in desk.store.query("CACHE", _key(day, "")):
        if "retention_until" in entry and "draft" in entry:
            # In a manual run the draft ends with the entry that holds it, also after promotion.
            entry["draft"]["retention_until"] = entry["retention_until"]
        if _active(desk, day, entry):
            yield entry


def samples(desk):
    from pjt03.operations import correction

    day = early.issue_date(desk.now(), "early")
    closed = desk.now() >= minute(day, 6, 30)
    available = None
    result = []
    for entry in _entries(desk, day):
        if available is None:
            available = _open(desk, day)
        row = entry["draft"]
        selection = row["selection"]
        reason = row.get("issue", "")
        # A failed direct check may leave no actionable sentence. The legacy
        # edit remains available, without offering an unusable proposal button.
        controls = {}
        if row["findings"] or row["state"] == "RECHECK":
            controls["correction"] = correction.view(desk, day, row, available)
        result.append(
            dict(
                **row["item"],
                **row["evidence"],
                id=_id(entry),
                version=entry["revision"],
                source_kind=row["release"]["rights"].get("source_kind", "official"),
                source_date=row["release"]["rights"].get("source_date"),
                release_granted=True,
                release_hold=True,
                state=row["state"],
                date=row["due"],
                primary=selection["primary"],
                **legacy_fields(selection),
                why=selection["reason"],
                strength=selection["strength"],
                issue=quality.HELD.get(reason, reason),
                findings=row["findings"],
                last_reason=row.get("last_reason", ""),
                repair_comparison=row.get("repair_comparison"),
                edit_closed=closed,
                manual_count=len(row.get("operator_log", ())),
                flags=[],
                claims=[],
                judge=quality.judge(row),
                edition=quality.edition(row),
                **controls,
                editable=row["state"] == "HELD"
                and not correction.proposing(row)
                and not closed
                and available
                and len(row.get("operator_log", ())) < 3,
                with_question=False,
            )
        )
    return result


def _save(desk, day, entry):
    bind_draft(entry["draft"], entry["revision"])
    if len(encoded(entry)) >= MAX_BYTES:
        raise Hold("STORAGE_LIMIT")
    binding = desk.store.get("SETUP", "READY")
    if not _active(desk, day, entry):
        raise Hold("PERMISSION_CHANGED")
    desk.store.commit(entry, active_grant=desk.permit.grant, setup_revision=binding["revision"])


def request(desk, data, review):
    """HTTP records the manual change only. The next job owns the model call."""
    if desk.store.settings != OperationsLedger("early"):
        raise Hold("PURPOSE_DENIED")
    from pjt03.operations import correction

    day = early.issue_date(desk.now(), "early")
    if desk.now() >= minute(day, 6, 30):
        raise Hold("WINDOW_CLOSED")
    entry = next((e for e in _entries(desk, day) if _id(e) == data["id"]), None)
    if not entry or entry["revision"] != data["version"] or entry["draft"]["state"] != "HELD":
        raise Hold("REVISION_MISMATCH")
    row = entry["draft"]
    six = check_draft_version(row, entry)
    if correction.proposing(row):
        raise Hold("REVISION_MISMATCH")
    if not _open(desk, day):
        raise Hold("DRAFT_LIMIT")
    if len(row.get("operator_log", ())) >= 3:
        raise Hold("RECHECK_LIMIT")
    sel, sender = _source(desk, day, row)
    values = data["changes"]
    if type(values) is not dict or values.keys() != fields_for(row["item"]).keys():
        raise Hold("INVALID_ACTION")
    parse = six_article if six else article
    changes = asdict(parse(values, sel, desk.permit.banned))
    if not six and getattr(sender, "detail_premises", False):
        check_detail(changes)
    fields = [k for k, v in changes.items() if row["item"][k] != v]
    if not fields:
        raise Hold("UNCHANGED")
    note = plain(data["reason"], jp=False)
    check_texts(sel, [note], desk.permit.banned)
    row.update(revision=entry["revision"])
    quality.record(row, desk.now(), "edit_article", review, fields=fields)
    for key in ("proposal_set", "last_revision", "revision_error_code"):
        row.pop(key, None)
    row["item"].update(changes)
    row.update(
        state="RECHECK",
        last_reason=note,
        findings=[],
        issue="",
        review_version=entry["revision"] + 1,
        retry_at=0,
    )
    _save(desk, day, entry)


def validate_request(desk, day, eid, version, lease_revision, *, generation=False):
    """Invoked on cache hits and again after reservation, before sending."""
    from pjt03.operations.correction import proposing

    entry = desk.store.get("CACHE", _key(day, eid))
    row = entry.get("draft", {})
    check_draft_version(row, entry)
    proposal = proposing(row)
    if generation and not (proposal or row.get("pending_revision") and "candidate" not in row):
        raise Hold("REVISION_MISMATCH")
    if (
        not _active(desk, day, entry)
        or entry["revision"] != lease_revision
        or row.get("state") != ("HELD" if generation and proposal else "RECHECK")
        or row.get("review_version") != version
        or entry["draft"].get("lease_until", 0) <= millis(desk.now())
        or not _open(desk, day)
    ):
        raise Hold("REVISION_MISMATCH")

    # A request may finish after the final wake. Leave room for both timeouts.
    deadline = min(
        entry["draft"]["lease_until"],
        entry["expires_at"] * 1000,
        millis(minute(day, 6, 30 if proposal else 45)),
    )
    if millis(desk.now()) + (CONNECT_TIMEOUT + RESPONSE_SECONDS) * 1000 >= deadline:
        raise Hold("WINDOW_CLOSED")
    return entry["expires_at"]


def _related(desk, day, entry, row, capacity, result):
    from pjt03.operations import discovery

    related = [entry, capacity]
    board = desk.store.get(discovery.BOARD, day.isoformat())
    if board.get("grant") == desk.permit.grant:
        for req in board.get("requests", ()):
            if req.get("rights") == row["release"]["rights"] and req["status"] == "DRAFT_HELD":
                discovery._outcome(board, req, "DRAFT_REVIEW", result)
                related.append(board)
                break
    return related


def recheck(desk, day):
    if desk.store.settings != OperationsLedger("early"):
        return None
    from pjt03.operations import correction, correction_worker
    from pjt03.run_control.costs import real_now_ms, retry_waiting

    for entry in _entries(desk, day):
        row = entry["draft"]
        proposal = correction.proposing(row)
        revising = "pending_revision" in row
        if (not proposal and row["state"] != "RECHECK") or retry_waiting(
            desk.store, desk.now(), row
        ):
            continue
        try:
            check_draft_version(row, entry)
        except Hold as exc:
            if proposal or revising:
                correction_worker.failed(row, exc)
            row.update(state="HELD", issue="REVISION_MISMATCH")
            desk.store.commit(
                entry,
                active_grant=desk.permit.grant,
                setup_revision=desk.store.get("SETUP", "READY")["revision"],
            )
            return dict(state="HELD")
        if proposal and desk.now() >= minute(day, 6, 30):
            correction_worker.failed(row, Hold("WINDOW_CLOSED"))
            row.pop("lease_until", None)
            _save(desk, day, entry)
            return dict(state="HELD")
        if not _open(desk, day):
            return None
        # Only one wake may change this edit. Keep the original review_version
        # across leases so an interrupted commit reuses the paid check.
        if row.get("lease_until", 0) > millis(desk.now()):
            return dict(state="WAITING")
        row.update(lease_until=millis(desk.now()) + LEASE_MS)
        _save(desk, day, entry)
        try:
            sel, sender = _source(desk, day, row)
            if proposal:
                correction_worker.propose(desk, day, entry, sel, sender)
                row.pop("lease_until", None)
                _save(desk, day, entry)
                return dict(state="HELD")
            if revising:
                draft = correction_worker.candidate(desk, day, entry, sel, sender)
            else:
                draft = article(
                    {k: row["item"][k] for k in article_fields(row["item"])},
                    sel,
                    desk.permit.banned,
                )
            detail = getattr(sender, "detail_premises", False)
            if detail and "article_format" not in row["item"]:
                check_detail(asdict(draft))
            grants = (desk.permit.grant,)
            reply = sender(
                sel.event,
                "check",
                review_version=row["review_version"],
                release_lease=entry["revision"],
                reference=claims.reference(sel, draft, grants),
                sentences=claims.sentences(draft),
            )
            proof = claims.verify_claims(draft, sel, grants, reply)
        except Pause as exc:
            if proposal or revising:
                correction_worker.pause(desk, day, row, exc)
            elif exc.real_clock:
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
        except Hold as exc:
            if not _active(desk, day, entry):
                continue
            issues = []
            number_gap = isinstance(exc, claims.EvidenceGap) and exc.detail
            if number_gap or isinstance(exc, (claims.JudgeHold, claims.NumberMismatch)):
                issues = _safe_findings(
                    sel,
                    claims.findings(draft, sel, grants, reply),
                    desk.permit.banned,
                )
            if proposal or revising and not issues:
                correction_worker.failed(row, exc)
            else:
                if revising:
                    try:
                        correction_worker.finish(desk, entry, issues)
                    except Hold as failure:
                        correction_worker.failed(row, failure)
                        row.pop("lease_until", None)
                        _save(desk, day, entry)
                        return dict(state="HELD")
                row.update(
                    state="HELD",
                    issue=exc.reason,
                    findings=issues,
                    judge_hold=isinstance(exc, claims.JudgeHold),
                )
        else:
            sender.validate(sel.event, desk.now())
            capacity = _capacity(desk, day.isoformat(), row["review_until"])
            if not _open(desk, day) or not _active(desk, day, entry):
                return None
            if revising:
                try:
                    correction_worker.finish(desk, entry, [])
                except Hold as failure:
                    correction_worker.failed(row, failure)
                    row.pop("lease_until", None)
                    _save(desk, day, entry)
                    return dict(state="HELD")
            result = dict(
                event_id=row["sk"],
                status="DRAFT",
                selection=row["selection"],
                article=asdict(draft),
                proof=asdict(proof),
                manual_history=row["operator_log"],
                product_corrected="auto_repair" in row,
            )
            if "repair_comparison" in row:
                result["repair_comparison"] = row["repair_comparison"]
            if "retention_until" in row:
                result["retention_until"] = row["retention_until"]
            if revising:
                entry["review"] = dict(
                    grant=row["grant"],
                    id=row["sk"],
                    version=1,
                    source_version=row["evidence"]["source_version"],
                    correction=correction.view(desk, day, row, False, previous=_id(entry)),
                )
            entry.pop("draft")
            related = _related(desk, day, entry, row, capacity, result)
            if not desk.enqueue(day, sel.event, result, release=row["release"], related=related):
                return None
            return dict(state="READY")
        row.pop("lease_until", None)
        _save(desk, day, entry)
        return dict(state=row["state"])
    return None
