"""Recheck archived paper-pilot drafts for local inspection only. Never grants publication."""

from dataclasses import asdict, dataclass

from pjt03.common.config import digest, encoded
from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.checks import Article, Question, article, check_hints, question
from pjt03.editorial.claims import reference, reference_for_catalog, verify_claims
from pjt03.editorial.events import Event
from pjt03.editorial.selection import TOPIC_BYTES, TOPIC_HASH, Hold, Selection, select


@dataclass(frozen=True)
class Paper:
    event: Event
    selection: Selection
    article: Article
    question: Question | None


def checked_rows(papers, report):
    """Bind the full batch to its manifest before selecting any display rows."""
    policy = report["policy"]
    events = pilot.load_batch(papers, policy["manifest"])
    if (
        policy["purpose"] != pilot.PURPOSE
        or policy["policy"] != pilot.POLICY
        or policy["topic_hash"] not in {TOPIC_HASH, digest(TOPIC_BYTES)}
    ):
        raise Hold("PERMISSION_DENIED")
    pairs = list(zip(events, report["rows"], strict=True))
    for event, row in pairs:
        if row["id"] != event.lead.version or row["event_id"] != event.event_id:
            raise Hold("REVISION_MISMATCH")
    return pairs


def proof_claims(proof):
    """Restore the judge wire format, including offsets inside split sentences."""
    claims = []
    for claim in proof["claims"]:
        end = len(claim["text"])
        if claims and claims[-1]["sentence"] == claim["sentence"]:
            end += claims[-1]["end"]
        claims.append(dict({k: v for k, v in claim.items() if k not in ("field", "text")}, end=end))
    return claims


def check_draft(event, row, policy) -> Paper:
    if row["status"] != "DRAFT":
        raise Hold("NOT_READY")
    selected = select(event, row["selection"], archived=True)
    draft = article(row["article"], selected, ())
    proof = row["proof"]
    grants = (digest(encoded(policy)),)
    # The first pilot predates lectures.json. Verify the ORIGINAL reference, then
    # replay every claim with today's checks. No archived grant is valid for delivery.
    archived = reference_for_catalog(selected, draft, grants, policy["topic_hash"])
    if archived != proof["reference"]:
        raise Hold("REVISION_MISMATCH")
    claims = proof_claims(proof)
    checked = verify_claims(
        draft, selected, grants, dict(reference=reference(selected, draft, grants), claims=claims)
    )
    if encoded(asdict(checked) | {"reference": archived}) != encoded(proof):
        raise Hold("REVISION_MISMATCH")
    quiz = None
    if "question" in row:
        quiz = question(row["question"], selected, ())
        check_hints(draft, quiz, selected)
    return Paper(event, selected, draft, quiz)
