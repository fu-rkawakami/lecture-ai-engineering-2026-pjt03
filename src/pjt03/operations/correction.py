"""Operator-only commands and views. POST writes receipts and work, never calls a model."""

import os
import re
from datetime import datetime

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily import early, quality
from pjt03.daily.desk import Desk, minute
from pjt03.daily.followup import _source
from pjt03.editorial.checks import check_texts
from pjt03.editorial.selection import plain
from pjt03.operations import release_edit as held
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

PROPOSE = "release/proposals"
REVISE = "release/revisions"
PATHS = (PROPOSE, REVISE)
UUID4 = re.compile("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
LIMIT = 3


class Queued(dict):
    """Carry HTTP 202 through both dashboard dispatchers without a public status field."""


def _identifier(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _validate(path, data):
    keys = {"id", "version", "idempotency_key"}
    if path == REVISE:
        keys.update(("proposal_set_id", "decisions", "instruction"))
    if (
        type(data) is not dict
        or data.keys() != keys
        or not _identifier(data["id"])
        or type(data["version"]) is not int
        or data["version"] < 1
        or not isinstance(data["idempotency_key"], str)
        or not UUID4.fullmatch(data["idempotency_key"])
    ):
        raise ApiError(400, "INVALID_INPUT")
    if path == REVISE:
        decisions = data["decisions"]
        if (
            not _identifier(data["proposal_set_id"])
            or type(decisions) is not list
            or not 1 <= len(decisions) <= 32
        ):
            raise ApiError(400, "INVALID_INPUT")
        ids = set()
        for d in decisions:
            if (
                type(d) is not dict
                or d.keys() != {"proposal_id", "decision"}
                or not _identifier(d["proposal_id"])
                or d["proposal_id"] in ids
                or d["decision"] not in ("accept", "skip")
            ):
                raise ApiError(400, "INVALID_INPUT")
            ids.add(d["proposal_id"])
        if type(data["instruction"]) is not str or len(data["instruction"]) > 300:
            raise ApiError(400, "INVALID_INSTRUCTION")


def proposing(row):
    return row.get("proposal_set", {}).get("state") == "PROPOSING"


def _blocked(desk, day, row, available):
    if row["state"] == "RECHECK" or proposing(row):
        return "PAUSED" if row["state"] == "RECHECK" and row.get("retry_at") else "IN_PROGRESS"
    if desk.now() >= minute(day, 6, 30):
        return "WINDOW_CLOSED"
    if len(row.get("operator_log", ())) >= LIMIT:
        return "RECHECK_LIMIT"
    if not available:
        return "DRAFT_LIMIT"
    return None


def _time(ms):
    return datetime.fromtimestamp(ms / 1000, JST).isoformat() if ms else None


def view(desk, day, row, available, *, previous=None):
    blocked = "INVALID_STATE" if previous else _blocked(desk, day, row, available)
    proposals = row.get("proposal_set")
    retry = _time(row.get("retry_at"))
    phase = "IDLE"
    if previous:
        proposals = None
        retry = None
    elif proposing(row):
        if desk.now() >= minute(day, 6, 30):
            blocked = "WINDOW_CLOSED"
            proposals = dict(proposals, state="EXPIRED", retry_at=None)
            retry = None
        else:
            phase = "PROPOSING"
    elif row["state"] == "RECHECK":
        phase = "PAUSED" if retry else "RECHECK"
    elif proposals and proposals["state"] == "READY_TO_REVIEW":
        if desk.now() >= datetime.fromisoformat(proposals["expires_at"]):
            proposals = dict(proposals, state="EXPIRED", items=[])
        elif blocked:
            proposals = None
    result = dict(
        phase=phase,
        proposal_set=proposals,
        blocked_reason=blocked,
        retry_at=retry,
        edit_until=minute(day, 6, 30).isoformat(),
        approval_until=minute(day, 6, 45).isoformat(),
        proposal_count=row.get("proposal_count", 0),
        manual_count=len(row.get("operator_log", ())),
    )
    if previous:
        result["previous_hold_id"] = previous
    elif row.get("revision_error_code"):
        result["revision_error_code"] = row["revision_error_code"]
    if "last_revision" in row:
        result["last_revision"] = row["last_revision"]
    return result


def attach_reviews(desk, articles):
    """A successful promotion leaves a short-lived private snapshot, never part of NEWS."""
    ready = {
        r["id"]: r
        for r in articles
        if r.get("state") == "READY"
        and r.get("release_granted")
        and not r.get("expired")
        and r.get("facts")
    }
    if not ready:
        return
    day = early.issue_date(desk.now(), "early")
    for entry in desk.store.query("CACHE", held._key(day, "")):
        review = entry.get("review")
        if (
            not review
            or review["grant"] != desk.permit.grant
            or entry["expires_at"] * 1000 <= millis(desk.now())
        ):
            continue
        item = ready.get(review["id"])
        if (
            item
            and item["version"] == review["version"]
            and item["source_version"] == review["source_version"]
            and item["id"] not in desk.permit.excluded
        ):
            item.update(release_hold=False, correction=review["correction"])


def _replay(receipt, fingerprint, now):
    if receipt["expires_at"] * 1000 <= millis(now):
        raise ApiError(409, "WINDOW_CLOSED")
    if receipt["fingerprint"] != fingerprint:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT")
    result = receipt["result"]
    return Queued(result) if result["outcome"] == "queued" else result


def _prepare(desk, day, entry, path, data):
    row = entry["draft"]
    version = entry["revision"]
    try:
        held.check_draft_version(row, entry)
    except Hold:
        raise ApiError(409, "REVISION_MISMATCH") from None
    if version != data["version"]:
        raise ApiError(409, "REVISION_MISMATCH")
    blocked = _blocked(desk, day, row, held._open(desk, day))
    if blocked:
        raise ApiError(409, blocked)
    sel, _ = _source(desk, day, row)
    if path == PROPOSE:
        if row.get("proposal_count", 0) >= LIMIT:
            raise ApiError(409, "PROPOSAL_LIMIT")
        if not any(f["field"] != "discussion" for f in row.get("findings", ())):
            raise ApiError(409, "INVALID_STATE")
        expires = min(entry["expires_at"] * 1000, millis(minute(day, 6, 30)))
        row["proposal_count"] = row.get("proposal_count", 0) + 1
        row["proposal_set"] = dict(
            id=digest(encoded([data["id"], version, data["idempotency_key"]])),
            base_version=version,
            state="PROPOSING",
            items=[],
            error_code=None,
            retry_at=None,
            expires_at=_time(expires),
        )
        phase = "PROPOSING"
    else:
        proposals = row.get("proposal_set")
        if (
            not proposals
            or proposals["id"] != data["proposal_set_id"]
            or proposals["state"] != "READY_TO_REVIEW"
            or desk.now() >= datetime.fromisoformat(proposals["expires_at"])
        ):
            raise ApiError(409, "PROPOSAL_SET_INVALID")
        decisions = data["decisions"]
        if {d["proposal_id"] for d in decisions} != {p["proposal_id"] for p in proposals["items"]}:
            raise ApiError(400, "INVALID_INPUT")
        instruction = data["instruction"].strip()
        if instruction:
            try:
                instruction = plain(instruction, jp=False)
                check_texts(sel, [instruction], desk.permit.banned)
            except Hold:
                raise ApiError(400, "INVALID_INSTRUCTION") from None
        if not instruction and all(d["decision"] == "skip" for d in decisions):
            return dict(id=data["id"], version=version, outcome="unchanged")
        if any(p["field"] == "discussion" for p in proposals["items"]):
            raise ApiError(409, "PROPOSAL_SET_INVALID")
        row["pending_revision"] = dict(
            proposal_set_id=proposals["id"],
            base_version=proposals["base_version"],
            decisions=decisions,
            proposals=proposals["items"],
            instruction=instruction,
        )
        row.pop("proposal_set")
        row["revision"] = version
        quality.record(row, desk.now(), "edit_article", None)
        row["state"] = "RECHECK"
        phase = "RECHECK"
    row.pop("revision_error_code", None)
    row.update(review_version=version + 1, retry_at=0)
    # Reserve headroom for the provider result, the previous draft and the comparison.
    if len(encoded(entry)) + len(encoded(row["item"])) + 96_000 >= held.MAX_BYTES:
        raise ApiError(409, "STORAGE_LIMIT")
    return Queued(id=data["id"], version=version + 1, outcome="queued", phase=phase)


def request(store, clock, path, data):
    if path not in PATHS or store.settings != OperationsLedger("early"):
        raise ApiError(403, "FORBIDDEN")
    _validate(path, data)
    desk = Desk(store, clock, active(store, clock.now()))
    now = desk.now()
    desk.check(now)
    day = early.issue_date(now, "early")
    actor = digest(encoded(os.environ["OWNER_SUB"]))
    key = "CORRECTION_RECEIPT#" + digest(
        encoded([desk.permit.grant, actor, path, data["idempotency_key"]])
    )
    fingerprint = digest(encoded(data))
    prior = store.get("CACHE", key)
    if prior:
        return _replay(prior, fingerprint, now)
    try:
        binding = store.get("SETUP", "READY")
        entry = next((e for e in held._entries(desk, day) if held._id(e) == data["id"]), None)
        if not entry:
            raise ApiError(409, "REVISION_MISMATCH")
        result = _prepare(desk, day, entry, path, data)
        receipt = dict(
            pk="CACHE",
            sk=key,
            actor=actor,
            at=now.isoformat(),
            operation=path,
            fingerprint=fingerprint,
            result=dict(result),
            expires_at=entry["expires_at"],
        )
        if desk.now() >= minute(day, 6, 30):
            raise ApiError(409, "WINDOW_CLOSED")
        if not held._active(desk, day, entry):
            raise ApiError(409, "PERMISSION_CHANGED")
        changes = [entry] if result["outcome"] == "queued" else []
        if changes:
            held.bind_draft(entry["draft"], entry["revision"])
        store.commit(
            receipt, *changes, active_grant=desk.permit.grant, setup_revision=binding["revision"]
        )
        return result
    except (Conflict, ApiError, Hold) as exc:
        # A concurrent identical POST may have committed after the first read,
        # even before our draft lookup or version check.
        prior = store.get("CACHE", key)
        if prior:
            return _replay(prior, fingerprint, desk.now())
        if isinstance(exc, ApiError):
            raise
        code = "REVISION_MISMATCH" if isinstance(exc, Conflict) else "PERMISSION_CHANGED"
        raise ApiError(409, code) from None
