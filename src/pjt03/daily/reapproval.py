"""Offer a saved approval again after its target has changed. Never repair or extend it."""

from dataclasses import dataclass
from datetime import datetime

from pjt03.common.clock import JST, millis
from pjt03.common.config import digest, encoded
from pjt03.daily import early, warnings
from pjt03.daily.approval import is_approved, proof_binding
from pjt03.daily.desk import approval_cutoff, check_news_version, decision_key
from pjt03.daily.read_model import any_source_stopped, is_article_stopped, is_legacy_article_id
from pjt03.editorial.selection import Hold

TARGET_CHANGED = "TARGET_CHANGED"
_DECIDED = ("approve", "approve_both")


@dataclass(frozen=True)
class Offer:
    view: dict  # What the operator confirms.
    row: dict  # The draft as it is approved again.
    days: list
    approval: dict
    end: int  # The real second that was shown. Nothing is offered or saved from then on.


def _for_another_target(row, target):
    """An approval for this target is never given twice, even after its end."""
    if "approval" not in row:
        return True  # From before the pin.
    given = row["approval"].get("target")
    return type(given) is dict and given != target


def _backed(store, row, proof):
    """Whether the saved decisions explain this version, its seal and every warning."""
    entries = row["operator_log"]
    start = max(i for i, entry in enumerate(entries) if entry["action"] in _DECIDED)
    entries = entries[start:]
    versions = [entry["version"] for entry in entries]
    version = versions[0]
    if (
        any(type(v) is not int or v < 1 for v in versions)
        or versions != list(range(version, version + len(versions)))
        or row["revision"] != version + len(versions)
    ):
        return False  # Damaged, or something else was saved in between.
    logs = []
    for entry in entries:
        key = decision_key(store, row["sk"], entry["version"])
        log = store.get(key["pk"], key["sk"])
        if log.get("action") != entry["action"] or log.get("grant") != row["grant"]:
            return False
        logs.append(log)
    first, last = logs[0], logs[-1]
    actions = {log["action"] for log in logs[1:]}
    if not actions <= {"approve_question", "edit_question"}:
        return False
    if "edit_question" in actions and "proof" not in first:
        return False  # The seal was made again, so nothing else names the approved article.
    if first.get("proof", proof) != proof or first.get("approval") != row.get("approval"):
        return False
    if last["action"] == "edit_question":
        if row["with_question"] or last["after"] != digest(encoded(row["item"])):
            return False
    elif last["seal"] != row["seal"]:
        return False
    # The ids name the version and the proof of that time, so none can be missing or added.
    reviewed = dict(row, revision=version, proof_binding=proof)
    warnings.require_reviews(reviewed, first.get("warning_reviews"))
    return True


def propose(desk, row, now, mornings=None, binding=None):
    """The same answer for the list and the decision, or None if it cannot be approved again.

    The list passes what it has read already, which is the same for all of its articles.
    """
    if (
        not desk.target
        or row["state"] != "APPROVED"
        or is_article_stopped(desk.store, row["sk"])
        or is_legacy_article_id(desk.store, row["sk"])
        or any_source_stopped(desk.store, row)
    ):
        return None
    try:
        if (
            not _for_another_target(row, desk.target)
            or not is_approved(row)
            or not row["evidence"]["facts"]
            or not row["evidence"]["reference"]
            or {"retired_hash", "expired", "archived_at"} & row.keys()
            # The times of the approved row. As a waiting draft it could be carried longer.
            or now > approval_cutoff(row)
            or millis(now) // 1000 >= early.evidence_end(row)
            or not desk._usable(row, binding)
        ):
            return None
        check_news_version(desk.store, row)
        proof = proof_binding(row)
        if not _backed(desk.store, row, proof):
            return None
        fresh = dict(row, state="READY", proof_binding=proof)
        days = desk._issue_days(fresh, now, mornings, binding)
        approval = desk._approval(fresh, days, binding)
        # Shown in whole seconds. Close at that moment, so that the list and the decision agree.
        end = approval["until"] // 1000
        if approval["at"] // 1000 >= end:
            return None
        view = dict(
            reason=TARGET_CHANGED,
            first_day=days[0],
            last_day=days[-1],
            approve_by=approval_cutoff(row).isoformat(),
            valid_until=datetime.fromtimestamp(end, JST).isoformat(),
        )
        warnings.attach(fresh, view)
    except Hold, KeyError, TypeError, ValueError, AttributeError, IndexError:
        return None  # A damaged or unexplained record stays as it is.
    # Nothing here changes by reading again. The seal binds the old approval and the source.
    parts = [desk.target, row["sk"], row["revision"], row["seal"], row["grant"], proof]
    view["confirmation"] = digest(encoded(["reapproval-v1", *parts, approval["until"], view]))
    return Offer(view, fresh, days, approval, end)
