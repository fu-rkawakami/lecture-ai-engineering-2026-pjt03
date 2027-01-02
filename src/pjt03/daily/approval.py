"""Keep proof bindings, approval and post-publication supplements independent."""

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import (
    BODY_FIELDS,
    article_fields,
    check_answer_hints,
    parse_article,
    story_body,
)
from pjt03.editorial.selection import Hold, legacy_fields

# In a pinned ledger this row only counts the approvals. It has no text, permission or end.
# Every approval saves it, and an issue is final only if it has not changed since the selection.
APPROVAL_REVISION = ("DECISION", "APPROVAL_REVISION")


def _freshness(row):
    # Preserve both historical digests byte-for-byte when the version is absent.
    return [row["freshness_version"]] if "freshness_version" in row else []


def _draft_digest(row, version):
    # A held article has no proof yet. Bind this revision, including any pending AI edit.
    parts = [row["sk"], row["grant"], version, row["item"], row.get("candidate")]
    # A new selection is part of the draft. Do not alter the digest of a saved six-field draft.
    if "selection" in row and "related" not in row["selection"]:
        parts.append(row["selection"])
    return digest(encoded(parts))


def bind_draft(row, revision=None):
    if "article_format" in row["item"]:
        version = row.get("revision", 0) if revision is None else revision
        row["draft_binding"] = _draft_digest(row, version + 1)


def check_draft_version(row, entry=None):
    if not row or not isinstance(row.get("item"), dict):
        raise Hold("REVISION_MISMATCH")
    item = row["item"]
    # The immutable format belongs to the NEWS/CACHE record, outside editable content.
    owner = row if entry is None else entry
    if "draft_format" not in owner and "article_format" not in item and "draft_binding" not in row:
        if set(BODY_FIELDS) & item.keys() and not item.keys() >= set(BODY_FIELDS):
            raise Hold("REVISION_MISMATCH")
        return False
    selection = row.get("selection")
    old = legacy_fields(selection)
    if entry is None and (
        item.get("primary") != selection.get("primary")
        or {k: item[k] for k in ("related", "topic") if k in item} != old
    ):
        raise Hold("REVISION_MISMATCH")
    version = owner.get("revision")
    if (
        type(version) is not int
        or not row.get("sk")
        or not row.get("grant")
        or owner.get("draft_format") != "six"
        or item.get("article_format") != "six"
        or row.get("draft_binding") != _draft_digest(row, version)
        or item.get("question") is not None
        or row.get("with_question")
        or "question_issue" in row
        or "question_approval" in row
    ):
        raise Hold("REVISION_MISMATCH")
    fields = article_fields(item)
    parse_article({key: item[key] for key in fields if key in item})
    return True


def proof_binding(row):
    """Bind the checked article to its evidence. A quiz can be edited separately."""
    article = {k: v for k, v in row["item"].items() if k != "question"}
    return digest(
        encoded(
            ["proof-v1", row["sk"], row["grant"], article, row["evidence"], row.get("release")]
            + _freshness(row)
        )
    )


def article_seal(row):
    basis = row["evidence"]
    return digest(
        encoded(
            [row[k] for k in ("sk", "grant", "item", "published_at", "due", "with_question")]
            + _freshness(row)
            + ([row["release"]] if "release" in row else [])
            + [
                row.get("approved_at"),
                row.get("deadline"),
                (
                    row["retired_hash"]
                    if "retired_hash" in row and not basis["facts"]
                    else digest(encoded([basis["original_title"], basis["facts"]]))
                ),
                basis["reference"],
                basis["source_version"],
                basis["claims"],
            ]
            + ([["approval-v1", row["approval"]]] if "approval" in row else [])
        )
    )


def in_force(approval, target, at):
    """Whether an approval was given for this target and, in real time, has not ended.

    `approval` is a row or a question's record. One without a target belongs to the ledgers
    from before the pin, and only to them. This never checks the approved content itself.
    """
    if target is None:
        return "approval" not in approval
    given = approval.get("approval")
    return (
        type(given) is dict
        and given.get("target") == target
        and type(given.get("at")) is int
        and type(given.get("until")) is int
        and given["at"] <= at < given["until"]
    )


def applies(approval, target, day, at):
    """Whether the issue of this day may newly carry what was approved."""
    if not in_force(approval, target, at):
        return False
    if target is None:
        return True
    first, last = (approval["approval"].get(k) for k in ("first", "last"))
    return type(first) is type(last) is str and "" < first <= day <= last


def is_approved(row):
    if row.get("seal") != article_seal(row):
        return False
    return _valid_supplement(row)


def question_approval(row, approved_at, scheduled_for, *, activated_revision=None, approval=None):
    """Sign an attachment without changing the morning seal or the reader's edition."""
    signature = digest(
        encoded(
            [
                "question-v1",
                row["seal"],
                row["published_revision"],
                row["listed"],
                approved_at,
                scheduled_for,
                activated_revision,
            ]
            + ([["approval-v1", approval]] if approval else [])
        )
    )
    return dict(
        **({"approval": approval} if approval else {}),
        approved_at=approved_at,
        scheduled_for=scheduled_for,
        activated_revision=activated_revision,
        digest=signature,
    )


def approved_attachment(row):
    """Ignore a damaged or detached quiz. Its article has an independent approval."""
    record = row.get("question_approval")
    if (
        type(record) is not dict
        or row.get("state") != "PUBLISHED"
        or row["with_question"]
        or not row["item"].get("question")
        or "supplement" in row
        or "published_revision" not in row
        or "listed" not in row
        or type(record.get("approved_at")) is not int
        or type(record.get("scheduled_for")) is not str
        or not is_approved(row)
    ):
        return None
    revision = record.get("activated_revision")
    if revision is not None and (
        type(revision) is not int or not row["published_revision"] < revision <= row["revision"]
    ):
        return None
    if record == question_approval(
        row,
        record["approved_at"],
        record["scheduled_for"],
        activated_revision=revision,
        approval=record.get("approval"),
    ):
        return record
    return None


def _valid_supplement(row):
    if "supplement" not in row:
        return True
    extra = row["supplement"]
    return (
        type(extra) is dict
        and extra.keys() == {"body", "approved_at", "approver", "digest"}
        and type(extra.get("body")) is dict
        and extra["body"].keys() == set(BODY_FIELDS)
        and type(extra.get("approved_at")) is int
        and extra["approved_at"] > 0
        and type(extra.get("approver")) is str
        and "published_revision" in row
        and extra.get("digest")
        == _supplement_hash(row, extra["body"], extra["approved_at"], extra["approver"])
    )


def _supplement_hash(row, body, approved_at, approver):
    return digest(
        encoded(
            ["supplement-v1", row["seal"], row["published_revision"], approved_at, approver, body]
        )
    )


def with_supplement(row, body, approved_at, *, owner):
    """Build a separately approved edition offline. Never rewrite morning evidence."""
    if (
        not isinstance(owner, str)
        or not owner.strip()
        or type(approved_at) is not int
        or approved_at <= 0
        or row["state"] != "PUBLISHED"
        or not is_approved(row)
        or "supplement" in row
        or "question_approval" in row
        or "release" in row
        or any(k in row["item"] for k in BODY_FIELDS)
        or type(body) is not dict
        or body.keys() != set(BODY_FIELDS)
    ):
        raise Hold("REVISION_MISMATCH")
    draft = parse_article({**{k: row["item"][k] for k in article_fields(row["item"])}, **body})
    if story_body(draft) != body:
        raise Hold("REVIEW_REQUIRED")
    if row["with_question"]:
        quiz = row["item"]["question"]
        choice, reason = quiz["answer"]
        check_answer_hints(
            draft, quiz["choices"][choice], quiz["reasons"][reason], row["item"]["why"]
        )
    edition = dict(row, published_revision=row["revision"] + 1)
    approver = digest(encoded(owner))
    edition["supplement"] = dict(
        body=dict(body),
        approved_at=approved_at,
        approver=approver,
        digest=_supplement_hash(edition, body, approved_at, approver),
    )
    return edition
