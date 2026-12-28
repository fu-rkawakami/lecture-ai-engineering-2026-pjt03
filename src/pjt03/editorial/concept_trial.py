"""Offline development helper for Issue #40 (K03/K04 concept explanation trials).

Reuses pinned entries from config/mechanisms.json, keeps the existing fixture_url
restriction, and never performs network calls, AWS access, or production writes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from pjt03.common.config import Hold, digest, encoded, fixture_url
from pjt03.editorial import claims, mechanisms
from pjt03.editorial.checks import Article, generated_article
from pjt03.editorial.selection import RELATIONS, Selection

ALLOWED_CONCEPTS: frozenset[tuple[str, int]] = frozenset({("K03", 3), ("K04", 4)})
NOT_APPLICABLE_REASONS: frozenset[str] = frozenset(
    {
        "UNSUPPORTED_CONCEPT",
        "RATE_LIMIT_ONLY",
        "SCORE_UPDATE_ONLY",
        "NO_TOPIC",
        "OTHER_VIEWPOINT_ONLY",
        "AMBIGUOUS",
        "INSUFFICIENT_FACTS",
    }
)
CONCEPT_CHECK_KEYS: tuple[str, ...] = (
    "principle_match",
    "relation_match",
    "correspondence_match",
    "condition_preserved",
    "causal_valid",
    "no_must_not_claim",
    "no_fact_in_principle",
)
_CHECK_HOLD_REASONS = {
    "principle_match": "PRINCIPLE_MISMATCH",
    "relation_match": "RELATION_MISMATCH",
    "correspondence_match": "CORRESPONDENCE_MISSING",
    "condition_preserved": "CONDITION_MISSING",
    "causal_valid": "INVALID_INFERENCE",
    "no_must_not_claim": "INVALID_INFERENCE",
    "no_fact_in_principle": "FACT_MIXED_IN_PRINCIPLE",
}


@dataclass(frozen=True)
class ApplicabilityPin:
    applicable: bool
    reason: str
    fact_indices: tuple[int, ...] = ()
    expected_relation: str | None = None
    mechanism_version: str | None = None
    manual_pin: bool = True


@dataclass(frozen=True)
class ConceptDecision:
    status: str  # "APPLICABLE" | "NOT_APPLICABLE"
    reason: str
    manual_pin: bool
    entry: dict | None = None


@dataclass(frozen=True)
class ConceptConnection:
    relation: str
    news_target: str
    lecture_target: str
    decision_impact: str
    sentence: str


@dataclass(frozen=True)
class AssembledDraft:
    article: Article
    entry: dict
    connection: ConceptConnection
    explanation_focus_chars: int
    manual_pin: bool


@dataclass(frozen=True)
class ConceptProof:
    reference: str
    article_digest: str
    mechanism_version: str
    pin_digest: str
    manual_pin: bool


@dataclass(frozen=True)
class ApprovalRecord:
    reference: str
    article_digest: str
    mechanism_version: str
    pin_digest: str
    owner_approved: bool


def _require_fixture_event(selection: Selection) -> None:
    if not selection.included or not all(fixture_url(s.url) for s in selection.event.stories):
        raise Hold("PURPOSE_DENIED")


def _pin_digest(pin: ApplicabilityPin) -> str:
    return digest(
        encoded(
            [
                "concept-pin-v1",
                pin.applicable,
                pin.reason,
                list(pin.fact_indices),
                pin.expected_relation,
                pin.mechanism_version,
                pin.manual_pin,
            ]
        )
    )


def _article_digest(article: Article) -> str:
    return digest(encoded(asdict(article)))


def validate_pin(selection: Selection, pin: ApplicabilityPin) -> ConceptDecision:
    """Validate pre-fixed applicability before any draft assembly or verification."""
    _require_fixture_event(selection)
    if type(pin.applicable) is not bool or type(pin.manual_pin) is not bool or not pin.manual_pin:
        raise Hold("PURPOSE_DENIED")
    if not pin.applicable:
        if pin.reason not in NOT_APPLICABLE_REASONS or pin.fact_indices != ():
            raise Hold("INVALID_PIN")
        return ConceptDecision(status="NOT_APPLICABLE", reason=pin.reason, manual_pin=True)
    if pin.reason != "MATCHED":
        raise Hold("INVALID_PIN")
    if (selection.topic, selection.primary) not in ALLOWED_CONCEPTS:
        raise Hold("UNSUPPORTED_CONCEPT")
    entry = mechanisms.lookup(selection)
    if entry is None:
        raise Hold("UNSUPPORTED_CONCEPT")
    if pin.mechanism_version != entry["version"]:
        raise Hold("REVISION_MISMATCH")
    if (
        type(pin.expected_relation) is not str
        or pin.expected_relation not in RELATIONS
        or pin.expected_relation != selection.relation
    ):
        raise Hold("RELATION_MISMATCH")
    fact_count = len(selection.event.lead.facts)
    if (
        not isinstance(pin.fact_indices, tuple)
        or not pin.fact_indices
        or any(type(i) is not int or not 0 <= i < fact_count for i in pin.fact_indices)
        or len(set(pin.fact_indices)) != len(pin.fact_indices)
    ):
        raise Hold("INVALID_PIN")
    return ConceptDecision(status="APPLICABLE", reason="MATCHED", manual_pin=True, entry=entry)


def _validate_connection(
    selection: Selection, pin: ApplicabilityPin, connection: ConceptConnection
) -> None:
    if (
        type(connection.relation) is not str
        or connection.relation not in RELATIONS
        or connection.relation != selection.relation
        or connection.relation != pin.expected_relation
    ):
        raise Hold("RELATION_MISMATCH")
    for value in (connection.news_target, connection.lecture_target, connection.decision_impact):
        if type(value) is not str or not value.strip():
            raise Hold("CORRESPONDENCE_MISSING")
    sent = connection.sentence
    if (
        type(sent) is not str
        or not sent.strip()
        or not sent.endswith("。")
        or sent.count("。") != 1
    ):
        raise Hold("CORRESPONDENCE_MISSING")


def assemble_article(
    base_article: Article,
    selection: Selection,
    banned: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
    *,
    principle_text: str | None = None,
) -> AssembledDraft:
    """Assemble explanation = pinned principle + 1-sentence connection, keeping other fields."""
    decision = validate_pin(selection, pin)
    if decision.status != "APPLICABLE" or decision.entry is None:
        raise Hold(decision.reason)
    entry = decision.entry
    _validate_connection(selection, pin, connection)
    if principle_text is not None and principle_text != entry["mechanism"]:
        raise Hold("PRINCIPLE_MISMATCH")
    explanation = entry["mechanism"] + connection.sentence
    candidate = Article(
        title=base_article.title,
        summary=base_article.summary,
        explanation=explanation,
        focus=base_article.focus,
        discussion=base_article.discussion,
    )
    checked = generated_article(asdict(candidate), selection, banned)
    return AssembledDraft(
        article=checked,
        entry=entry,
        connection=connection,
        explanation_focus_chars=len(checked.explanation) + len(checked.focus),
        manual_pin=True,
    )


def concept_reference(
    selection: Selection,
    article: Article,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    entry: dict,
) -> str:
    """Bind claims reference, pinned mechanism version, pin metadata, and check instructions."""
    base_ref = claims.reference(selection, article, grants)
    rule = digest(mechanisms.guide("check").encode("utf-8"))
    return digest(encoded(["concept-trial-v1", base_ref, entry["version"], _pin_digest(pin), rule]))


def build_check_bundle(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
) -> dict:
    """Build independent check inputs separating primary facts, pinned principle, and link."""
    decision = validate_pin(selection, pin)
    if decision.status != "APPLICABLE" or decision.entry is None:
        raise Hold(decision.reason)
    entry = decision.entry
    _validate_connection(selection, pin, connection)
    lead = selection.event.lead
    return dict(
        reference=concept_reference(selection, article, grants, pin, entry),
        source_data=dict(
            facts=list(lead.facts),
            title=lead.title,
            url=lead.url,
            version=lead.version,
        ),
        pinned_principle=dict(
            concept=entry["concept"],
            mechanism=entry["mechanism"],
            holds_when=entry["holds_when"],
            must_not_claim=entry["must_not_claim"],
            version=entry["version"],
            source=entry["source"],
        ),
        connection=dict(
            relation=connection.relation,
            news_target=connection.news_target,
            lecture_target=connection.lecture_target,
            decision_impact=connection.decision_impact,
        ),
        criteria=claims.criteria(selection, article),
        sentences=claims.sentences(article),
    )


def verify_check_reply(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    connection: ConceptConnection,
    reply: object,
) -> ConceptProof:
    """Verify check response against pinned principle, connection, and existing claims checks."""
    decision = validate_pin(selection, pin)
    if decision.status != "APPLICABLE" or decision.entry is None:
        raise Hold(decision.reason)
    entry = decision.entry
    _validate_connection(selection, pin, connection)
    if not isinstance(reply, dict) or reply.keys() != {"reference", "claims", "concept_check"}:
        raise Hold("UNVERIFIED")
    expected_ref = concept_reference(selection, article, grants, pin, entry)
    if reply["reference"] != expected_ref:
        raise Hold("REVISION_MISMATCH")
    if not article.explanation.startswith(entry["mechanism"]):
        raise Hold("PRINCIPLE_MISMATCH")
    check = reply["concept_check"]
    if not isinstance(check, dict) or set(check) != set(CONCEPT_CHECK_KEYS):
        raise Hold("UNVERIFIED")
    for key in CONCEPT_CHECK_KEYS:
        val = check[key]
        if type(val) is not bool:
            raise Hold("UNVERIFIED")
        if not val:
            raise Hold(_CHECK_HOLD_REASONS[key])
    # Delegate full sentence/claim/premise/numeric/evidence verification to existing claims.py.
    claims.verify_claims(
        article,
        selection,
        grants,
        {"reference": claims.reference(selection, article, grants), "claims": reply["claims"]},
    )
    return ConceptProof(
        reference=expected_ref,
        article_digest=_article_digest(article),
        mechanism_version=entry["version"],
        pin_digest=_pin_digest(pin),
        manual_pin=True,
    )


def approve(article: Article, proof: ConceptProof, *, owner_approved: bool) -> ApprovalRecord:
    """Record explicit owner approval bound to one exact article and proof version."""
    if type(owner_approved) is not bool or not owner_approved:
        raise Hold("UNAPPROVED")
    if proof.article_digest != _article_digest(article):
        raise Hold("REVISION_MISMATCH")
    return ApprovalRecord(
        reference=proof.reference,
        article_digest=proof.article_digest,
        mechanism_version=proof.mechanism_version,
        pin_digest=proof.pin_digest,
        owner_approved=True,
    )


def can_publish(
    article: Article,
    selection: Selection,
    grants: tuple[str, ...],
    pin: ApplicabilityPin,
    proof: ConceptProof | None,
    approval: ApprovalRecord | None,
) -> bool:
    """Return True only when current article, pin, mechanism version, proof, and approval match."""
    if proof is None or approval is None or approval.owner_approved is not True:
        return False
    try:
        decision = validate_pin(selection, pin)
        if decision.status != "APPLICABLE" or decision.entry is None:
            return False
        entry = decision.entry
        expected_ref = concept_reference(selection, article, grants, pin, entry)
        expected_art = _article_digest(article)
        expected_pin = _pin_digest(pin)
    except Hold:
        return False
    return (
        proof.reference == expected_ref
        and approval.reference == expected_ref
        and proof.article_digest == expected_art
        and approval.article_digest == expected_art
        and proof.mechanism_version == entry["version"]
        and approval.mechanism_version == entry["version"]
        and proof.pin_digest == expected_pin
        and approval.pin_digest == expected_pin
    )
