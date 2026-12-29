"""Keep proof bindings, approval and post-publication supplements independent."""

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import (
    BODY_FIELDS,
    article_fields,
    check_answer_hints,
    parse_article,
    story_body,
)
from pjt03.editorial.selection import Hold


def _freshness(row):
    # Preserve both historical digests byte-for-byte when the version is absent.
    return [row["freshness_version"]] if "freshness_version" in row else []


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
        )
    )


def is_approved(row):
    try:
        if row.get("seal") != article_seal(row):
            return False
    except KeyError, TypeError, ValueError, AttributeError:
        return False
    return _valid_supplement(row)


def question_approval(row, approved_at, scheduled_for, *, activated_revision=None):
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
        )
    )
    return dict(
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
        or row["state"] != "PUBLISHED"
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
        row, record["approved_at"], record["scheduled_for"], activated_revision=revision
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
