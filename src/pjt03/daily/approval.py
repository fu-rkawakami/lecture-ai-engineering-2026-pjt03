"""Keep proof bindings, approval and post-publication supplements independent."""

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import (
    ARTICLE_FIELDS,
    BODY_FIELDS,
    check_answer_hints,
    parse_article,
    story_body,
)
from pjt03.editorial.selection import Hold


def proof_binding(row):
    """Bind the checked article to its evidence. A quiz can be edited separately."""
    article = {k: v for k, v in row["item"].items() if k != "question"}
    return digest(
        encoded(["proof-v1", row["sk"], row["grant"], article, row["evidence"], row.get("release")])
    )


def article_seal(row):
    basis = row["evidence"]
    return digest(
        encoded(
            [row[k] for k in ("sk", "grant", "item", "published_at", "due", "with_question")]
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
    if row.get("seal") != article_seal(row):
        return False
    return _valid_supplement(row)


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
        or "release" in row
        or any(k in row["item"] for k in BODY_FIELDS)
        or type(body) is not dict
        or body.keys() != set(BODY_FIELDS)
    ):
        raise Hold("REVISION_MISMATCH")
    draft = parse_article({**{k: row["item"][k] for k in ARTICLE_FIELDS}, **body})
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
